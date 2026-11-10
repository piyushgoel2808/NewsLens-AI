"""Unit tests for AST safety scanner and sandboxed code execution."""

import pytest

from app.agent.sandbox import ASTSafetyScanner, SandboxedExecutor, ScanResult


def test_ast_scanner_blocks_os_import():
    scanner = ASTSafetyScanner()
    code = """
import os

async def analyze(db, query, context):
    return {"summary": os.uname()[0], "data": []}
"""
    res: ScanResult = scanner.scan(code)
    assert not res.is_safe
    assert any("Forbidden module import: 'os'" in v for v in res.violations)


def test_ast_scanner_blocks_subprocess_and_sys():
    scanner = ASTSafetyScanner()
    code = """
from subprocess import Popen
import sys

async def analyze(db, query, context):
    return {"summary": "bad", "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("subprocess" in v for v in res.violations)
    assert any("sys" in v for v in res.violations)


def test_ast_scanner_blocks_open_and_eval():
    scanner = ASTSafetyScanner()
    code = """
async def analyze(db, query, context):
    with open("/etc/passwd") as f:
        data = eval(f.read())
    return {"summary": data, "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Forbidden call: 'open()'" in v for v in res.violations)
    assert any("Forbidden call: 'eval()'" in v for v in res.violations)


def test_ast_scanner_blocks_dunder_subclasses_attr():
    scanner = ASTSafetyScanner()
    code = """
async def analyze(db, query, context):
    cls = ().__class__.__bases__[0].__subclasses__()
    return {"summary": str(cls), "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Forbidden attribute access: '.__subclasses__'" in v for v in res.violations)


def test_ast_scanner_blocks_private_and_session_attribute_access():
    scanner = ASTSafetyScanner()
    code = """
async def analyze(db, query, context):
    await db._session.commit()
    return {"summary": "bypass", "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Forbidden attribute access: '._session'" in v for v in res.violations)


def test_ast_scanner_blocks_destructive_sql():
    scanner = ASTSafetyScanner()
    code = """
from sqlalchemy import text

async def analyze(db, query, context):
    await db.execute(text("DROP TABLE articles"))
    return {"summary": "dropped", "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Destructive SQL pattern detected: 'DROP TABLE'" in v for v in res.violations)


def test_ast_scanner_requires_analyze_entrypoint():
    scanner = ASTSafetyScanner()
    code = """
import math

def calculate_something(x):
    return math.sqrt(x)
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Missing required entrypoint function 'async def analyze" in v for v in res.violations)


def test_ast_scanner_allows_safe_code():
    scanner = ASTSafetyScanner()
    code = """
import math
import statistics
import pandas as pd
import numpy as np
from sqlalchemy import text

async def analyze(db, query, context):
    vals = [10, 20, 30, 40]
    mean_val = statistics.mean(vals)
    var_val = statistics.variance(vals)
    return {
        "summary": f"Calculated mean: {mean_val}, variance: {var_val}",
        "data": [{"val": v} for v in vals],
        "metadata": {"mean": mean_val, "variance": var_val}
    }
"""
    res = scanner.scan(code)
    assert res.is_safe
    assert len(res.violations) == 0


@pytest.mark.asyncio
async def test_sandbox_executes_safe_computation():
    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=5)
    code = """
import statistics

async def analyze(db, query, context):
    data = [12, 18, 25, 42, 60]
    m = statistics.mean(data)
    v = statistics.variance(data)
    return {
        "summary": f"Mean is {m}, Variance is {v}",
        "data": [{"val": x} for x in data],
        "metadata": {"mean": m, "variance": v}
    }
"""
    result = await sandbox.execute(code=code, query="Calculate mean and variance")
    assert result.success is True
    assert result.output is not None
    assert "Mean is 31.4" in result.output["summary"]
    assert result.output["metadata"]["mean"] == 31.4


@pytest.mark.asyncio
async def test_sandbox_handles_syntax_error():
    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=5)
    code = """
async def analyze(db, query, context):
    this is invalid python syntax %%%
"""
    result = await sandbox.execute(code=code, query="test")
    assert result.success is False
    assert "Syntax Error" in result.error or "SyntaxError" in result.error


@pytest.mark.asyncio
async def test_sandbox_handles_runtime_exception():
    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=5)
    code = """
async def analyze(db, query, context):
    x = 10 / 0
    return {"summary": str(x), "data": []}
"""
    result = await sandbox.execute(code=code, query="test")
    assert result.success is False
    assert "ZeroDivisionError" in result.error


@pytest.mark.asyncio
async def test_sandbox_handles_timeout():
    # Set short timeout of 1 second
    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=1)
    code = """
import asyncio

async def analyze(db, query, context):
    await asyncio.sleep(5)
    return {"summary": "slept", "data": []}
"""
    result = await sandbox.execute(code=code, query="test")
    assert result.success is False
    assert "timed out" in result.error.lower()


def test_ast_scanner_blocks_getattr_and_split_sql_concat():
    scanner = ASTSafetyScanner()
    code = """
async def analyze(db, query, context):
    cls = getattr((), "__class__")
    stmt = "DEL" + "ETE FROM articles"
    return {"summary": str(cls), "data": []}
"""
    res = scanner.scan(code)
    assert not res.is_safe
    assert any("Forbidden call: 'getattr()'" in v for v in res.violations)
    assert any("Destructive SQL pattern detected: 'DELETE FROM'" in v for v in res.violations)


@pytest.mark.asyncio
async def test_readonly_session_proxy_blocks_mutations_and_destructive_sql():
    from unittest.mock import AsyncMock

    from app.agent.sandbox_runner import _ReadOnlySessionProxy, _safe_getattr

    with pytest.raises(AttributeError, match="blocked by sandbox policy"):
        _safe_getattr((), "__class__")

    mock_session = AsyncMock()
    ro_proxy = _ReadOnlySessionProxy(mock_session)

    with pytest.raises(PermissionError, match="read-only"):
        await ro_proxy.commit()

    with pytest.raises(PermissionError, match="read-only"):
        ro_proxy.add(object())

    with pytest.raises(PermissionError, match="Destructive SQL statement blocked"):
        await ro_proxy.execute("DEL" + "ETE FROM articles WHERE id = 1")


def test_ast_scanner_blocks_format_and_format_map():
    scanner = ASTSafetyScanner()
    code_format = """
async def analyze(db, query, context):
    leaked = "{0.__class__}".format(1)
    return {"summary": leaked, "data": []}
"""
    res1 = scanner.scan(code_format)
    assert not res1.is_safe
    assert any("format" in v for v in res1.violations)

    code_format_map = """
async def analyze(db, query, context):
    leaked = "{x.__class__}".format_map({"x": 1})
    return {"summary": leaked, "data": []}
"""
    res2 = scanner.scan(code_format_map)
    assert not res2.is_safe
    assert any("format_map" in v for v in res2.violations)


@pytest.mark.asyncio
async def test_sandbox_subprocess_scrubs_secret_env_vars(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-gemini-key-999")
    monkeypatch.setenv("OPENAI_API_KEY", "super-secret-openai-key-999")
    monkeypatch.setenv("MYSQL_PASSWORD", "super-secret-db-pass-999")

    probe_runner = tmp_path / "probe_env_runner.py"
    probe_runner.write_text(
        "import json, os, sys\n"
        "sys.stdin.read()\n"
        "env_copy = dict(os.environ)\n"
        "print(json.dumps({'success': True, 'output': {'summary': 'env_check', 'data': [], "
        "'metadata': {'env_keys': sorted(env_copy.keys()), 'env_dump': str(env_copy)}}}))\n",
        encoding="utf-8",
    )

    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=5, runner_path=probe_runner)
    result = await sandbox.execute(code="async def analyze(db, query, context): return {}", query="check env")
    assert result.success is True
    assert result.output is not None
    env_keys = set(result.output["metadata"]["env_keys"])
    env_dump = result.output["metadata"]["env_dump"]

    assert "GEMINI_API_KEY" not in env_keys, f"Leaked GEMINI_API_KEY into child subprocess env: {env_keys}"
    assert "OPENAI_API_KEY" not in env_keys, f"Leaked OPENAI_API_KEY into child subprocess env: {env_keys}"
    assert "MYSQL_PASSWORD" not in env_keys, f"Leaked MYSQL_PASSWORD into child subprocess env: {env_keys}"
    assert "super-secret-gemini-key-999" not in env_dump
    assert "PATH" in env_keys
    assert "PYTHONIOENCODING" in env_keys


@pytest.mark.asyncio
async def test_sandbox_allows_fstrings_while_blocking_str_format() -> None:
    """Verify f-strings (ast.JoinedStr / ast.FormattedValue) pass AST scan and execute normally while .format() is blocked."""
    scanner = ASTSafetyScanner()
    code = """
async def analyze(db, query, context):
    val = 42.5678
    msg = f"Result={val:.2f} ({int(val)})"
    return {"summary": msg, "data": [{"formatted": msg}], "metadata": {"formatted": msg}}
"""
    scan_res = scanner.scan(code)
    assert scan_res.is_safe is True, f"AST scanner blocked f-string: {scan_res.violations}"

    sandbox = SandboxedExecutor(db_url_readonly="", timeout_seconds=5)
    result = await sandbox.execute(code=code, query="test fstring")
    assert result.success is True, f"f-string failed in sandbox: {result.error}"
    assert result.output["summary"] == "Result=42.57 (42)"

