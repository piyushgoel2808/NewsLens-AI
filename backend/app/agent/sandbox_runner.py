"""Isolated subprocess runner for sandboxed dynamic tool execution.

Invoked as: python -m app.agent.sandbox_runner or python sandbox_runner.py
Receives JSON payload on stdin, executes the analyze() function, and writes JSON to stdout.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import datetime
import json
import math
import re
import resource
import statistics
import sys
import traceback
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

try:
    import pandas as pd
    _orig_DataFrame = pd.DataFrame

    class SafeDataFrame(_orig_DataFrame):
        """Pandas DataFrame wrapper that normalizes date/datetime objects to ISO strings for safe equality filtering."""
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            for col in self.columns:
                if self[col].dtype == object and len(self) > 0:
                    first_val = self[col].dropna().iloc[0] if len(self[col].dropna()) > 0 else None
                    if isinstance(first_val, (datetime.date, datetime.datetime)):
                        self[col] = self[col].astype(str)

    pd.DataFrame = SafeDataFrame
except ImportError:
    pd = None

try:
    from sqlalchemy import text
except ImportError:
    text = None


# ---------------------------------------------------------------------------
# Safe Built-ins & Import Interceptor
# ---------------------------------------------------------------------------

try:
    from app.agent.sandbox import (
        FORBIDDEN_ATTRIBUTES,
        FORBIDDEN_SQL_PATTERNS,
    )
    from app.agent.sandbox import (
        FORBIDDEN_MODULES as BLOCKED_MODULES,
    )
except ImportError:
    import pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
    from app.agent.sandbox import (
        FORBIDDEN_ATTRIBUTES,
        FORBIDDEN_SQL_PATTERNS,
    )
    from app.agent.sandbox import (
        FORBIDDEN_MODULES as BLOCKED_MODULES,
    )

_orig_import = builtins.__import__
_orig_getattr = builtins.getattr


def _restricted_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    root = name.split(".")[0]
    if root in BLOCKED_MODULES:
        raise ImportError(f"Import of forbidden module '{name}' is blocked by sandbox security policy.")
    return _orig_import(name, globals, locals, fromlist, level)


def _safe_getattr(obj: Any, name: str, *default: Any) -> Any:
    """Restrict getattr in sandboxed code from accessing private or dunder attributes."""
    if not isinstance(name, str) or name.startswith("_") or name in FORBIDDEN_ATTRIBUTES:
        raise AttributeError(f"Access to private or dunder attribute '{name}' is blocked by sandbox policy.")
    return _orig_getattr(obj, name, *default)


_SQL_LITERAL_OR_COMMENT_RE = re.compile(
    r"'(?:\\.|''|[^'])*'|/\*[\s\S]*?\*/|--[^\n]*|#[^\n]*"
)

_FORBIDDEN_WRITE_SQL_WORDS: frozenset[str] = frozenset({
    "INSERT",
    "UPDATE",
    "DELETE",
    "REPLACE",
    "CREATE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "MERGE",
    "CALL",
    "DO",
    "LOAD",
    "HANDLER",
    "RENAME",
    "LOCK",
    "UNLOCK",
    "PRAGMA",
    "ATTACH",
    "DETACH",
    "VACUUM",
    "REINDEX",
    "SET",
    "USE",
    "EXEC",
    "EXECUTE",
    "PREPARE",
    "DEALLOCATE",
    "OUTFILE",
    "DUMPFILE",
})


def _validate_readonly_sql(statement: Any) -> None:
    """Enforce single-statement SELECT/WITH read-only SQL after stripping comments and string literals."""
    raw_sql = str(getattr(statement, "text", statement))

    def _replace_match(m: re.Match[str]) -> str:
        tok = m.group(0)
        return " '' " if tok.startswith("'") else " "

    scrubbed = _SQL_LITERAL_OR_COMMENT_RE.sub(_replace_match, raw_sql)
    normalized = re.sub(r"\s+", " ", scrubbed).strip().upper()

    if "/*" in normalized or "*/" in normalized:
        raise PermissionError(
            "Destructive SQL statement blocked by read-only sandbox guard: 'UNCLOSED_COMMENT'"
        )

    no_trail = normalized.rstrip(";").strip()
    if not no_trail or ";" in no_trail:
        raise PermissionError(
            "Destructive SQL statement blocked by read-only sandbox guard: 'MULTI_STATEMENT'"
        )

    for pattern in FORBIDDEN_SQL_PATTERNS:
        if pattern in no_trail:
            raise PermissionError(
                f"Destructive SQL statement blocked by read-only sandbox guard: '{pattern.strip()}'"
            )

    for word in re.findall(r"\b[A-Z_][A-Z0-9_]*\b", no_trail):
        if word in _FORBIDDEN_WRITE_SQL_WORDS:
            raise PermissionError(
                f"Destructive SQL statement blocked by read-only sandbox guard: '{word}'"
            )

    lead = no_trail.lstrip("( ").split(" ", 1)[0]
    if lead not in {"SELECT", "WITH"}:
        raise PermissionError(
            f"Destructive SQL statement blocked by read-only sandbox guard: '{lead}'"
        )


class _CompatRow(tuple[Any, ...]):
    """Tuple-compatible SQL result row supporting int indices, string column keys, and attribute access."""

    _col_map: dict[str, Any]

    def __new__(cls, row: Any) -> _CompatRow:
        if isinstance(row, _CompatRow):
            return row
        mapping = dict(getattr(row, "_mapping", {}) or {})
        values = tuple(row) if not isinstance(row, dict) else tuple(row.values())
        if not mapping and isinstance(row, dict):
            mapping = dict(row)
        inst = super().__new__(cls, values)
        object.__setattr__(inst, "_col_map", mapping)
        return inst

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._col_map[key]
        return super().__getitem__(key)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(f"Access to private attribute '{name}' is restricted.")
        col_map = object.__getattribute__(self, "_col_map")
        if name in col_map:
            return col_map[name]
        raise AttributeError(f"Row has no column '{name}'")

    def get(self, key: str, default: Any = None) -> Any:
        return self._col_map.get(key, default)

    def keys(self) -> list[str]:
        return list(self._col_map.keys())


def _wrap_row(row: Any) -> Any:
    if row is None or isinstance(row, _CompatRow):
        return row
    if hasattr(row, "_mapping") or isinstance(row, dict):
        return _CompatRow(row)
    return row


class _CompatResultProxy:
    """Result proxy wrapping rows with _CompatRow so tuple index and mapping key access both work."""

    def __init__(self, result: Any) -> None:
        self._result = result

    def fetchone(self) -> Any:
        return _wrap_row(self._result.fetchone())

    def fetchall(self) -> list[Any]:
        return [_wrap_row(r) for r in self._result.fetchall()]

    def fetchmany(self, size: int | None = None) -> list[Any]:
        rows = self._result.fetchmany(size) if size is not None else self._result.fetchmany()
        return [_wrap_row(r) for r in rows]

    def first(self) -> Any:
        return _wrap_row(self._result.first())

    def one(self) -> Any:
        return _wrap_row(self._result.one())

    def one_or_none(self) -> Any:
        return _wrap_row(self._result.one_or_none())

    def all(self) -> list[Any]:
        return [_wrap_row(r) for r in self._result.all()]

    def __iter__(self) -> Any:
        for row in self._result:
            yield _wrap_row(row)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._result, name)


class _ReadOnlySessionProxy:
    """Read-only proxy around SQLAlchemy AsyncSession that blocks mutations and destructive SQL."""

    def __init__(self, session: Any) -> None:
        self._session = session

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        _validate_readonly_sql(statement)
        res = await self._session.execute(statement, *args, **kwargs)
        if res is not None and not isinstance(res, (str, bytes, int, float, bool, list, tuple, dict)) and callable(getattr(res, "fetchall", None)):
            return _CompatResultProxy(res)
        return res

    async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        _validate_readonly_sql(statement)
        return await self._session.scalar(statement, *args, **kwargs)

    async def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        _validate_readonly_sql(statement)
        return await self._session.scalars(statement, *args, **kwargs)

    def add(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("Database session is strictly read-only in dynamic tool sandbox.")

    def add_all(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("Database session is strictly read-only in dynamic tool sandbox.")

    async def delete(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("Database session is strictly read-only in dynamic tool sandbox.")

    async def commit(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("Database session is strictly read-only in dynamic tool sandbox.")

    async def flush(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("Database session is strictly read-only in dynamic tool sandbox.")


# Safe builtins dictionary
SAFE_BUILTINS = dict(builtins.__dict__)
SAFE_BUILTINS["__import__"] = _restricted_import
SAFE_BUILTINS["getattr"] = _safe_getattr
SAFE_BUILTINS.pop("open", None)
SAFE_BUILTINS.pop("eval", None)
SAFE_BUILTINS.pop("exec", None)
SAFE_BUILTINS.pop("compile", None)
SAFE_BUILTINS.pop("globals", None)
SAFE_BUILTINS.pop("locals", None)
SAFE_BUILTINS.pop("vars", None)
SAFE_BUILTINS.pop("dir", None)
SAFE_BUILTINS.pop("setattr", None)
SAFE_BUILTINS.pop("delattr", None)
SAFE_BUILTINS.pop("exit", None)
SAFE_BUILTINS.pop("quit", None)


async def main() -> None:
    # 1. Read input payload from stdin
    try:
        raw_input = sys.stdin.read()
        if not raw_input:
            print(json.dumps({"success": False, "error": "No input payload received on stdin."}))
            return
        payload = json.loads(raw_input)
    except Exception as e:
        print(json.dumps({"success": False, "error": f"Failed to parse runner stdin: {e}"}))
        return

    code = payload.get("code", "")
    query = payload.get("query", "")
    context = payload.get("context", {})
    db_url = payload.get("db_url", "")
    max_memory_mb = payload.get("max_memory_mb", 256)

    # 2. Enforce memory limits if supported
    try:
        if hasattr(resource, "RLIMIT_AS"):
            mem_bytes = max_memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    except Exception:
        pass  # macOS may restrict RLIMIT_AS adjustments

    # 3. Compile and execute the user code in restricted scope
    exec_globals: dict[str, Any] = {
        "__builtins__": SAFE_BUILTINS,
        "__name__": "__dynamic_tool__",
        "re": re,
        "math": math,
        "statistics": statistics,
        "json": json,
        "datetime": datetime,
    }
    if np is not None:
        exec_globals["np"] = np
        exec_globals["numpy"] = np
    if pd is not None:
        exec_globals["pd"] = pd
        exec_globals["pandas"] = pd
    if text is not None:
        exec_globals["text"] = text

    try:
        compiled = compile(code, "<dynamic_tool>", "exec")
        # Use Python built-in exec in runner (which is restricted by SAFE_BUILTINS)
        builtins.exec(compiled, exec_globals)
    except Exception as e:
        err_out = {
            "success": False,
            "error": f"Compilation/Syntax Error: {type(e).__name__}: {e}",
            "traceback": traceback.format_exc(),
        }
        print(json.dumps(err_out))
        return

    analyze_fn = exec_globals.get("analyze")
    if not analyze_fn or not callable(analyze_fn):
        print(json.dumps({"success": False, "error": "Entrypoint function 'async def analyze(db, query, context)' was not found."}))
        return

    # 4. Manage database session (fail closed if DB URL is provided but unusable)
    engine = None
    session_maker = None

    if db_url:
        try:
            from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

            engine = create_async_engine(db_url, echo=False, pool_pre_ping=True)
            session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        except Exception as db_err:
            print(
                json.dumps(
                    {
                        "success": False,
                        "error": f"Read-only sandbox database initialization failed: {type(db_err).__name__}: {db_err}",
                    }
                )
            )
            return

    # 5. Execute analyze function
    try:
        if session_maker:
            async with session_maker() as session:
                if "sqlite" not in db_url.lower():
                    if text is None:
                        raise PermissionError(
                            "Failed to enforce read-only transaction mode: sqlalchemy text() unavailable."
                        )
                    try:
                        await session.execute(text("SET SESSION TRANSACTION READ ONLY"))
                    except Exception as ro_err:
                        raise PermissionError(
                            f"Failed to enforce read-only transaction mode: {type(ro_err).__name__}: {ro_err}"
                        ) from ro_err
                ro_session = _ReadOnlySessionProxy(session)
                if asyncio.iscoroutinefunction(analyze_fn):
                    result = await analyze_fn(ro_session, query, context)
                else:
                    result = analyze_fn(ro_session, query, context)
        else:
            # Execute without DB session (or with dummy session if DB was not configured)
            if asyncio.iscoroutinefunction(analyze_fn):
                result = await analyze_fn(None, query, context)
            else:
                result = analyze_fn(None, query, context)

        # 6. Normalize and serialize result
        if not isinstance(result, dict):
            result = {"summary": str(result), "data": [], "metadata": {}}

        print(json.dumps({"success": True, "output": result}, default=str))

    except Exception as e:
        err_out = {
            "success": False,
            "error": f"Runtime Error: {type(e).__name__}: {e}",
            "traceback": traceback.format_exc(),
        }
        print(json.dumps(err_out))
    finally:
        if engine:
            with contextlib.suppress(Exception):
                await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
