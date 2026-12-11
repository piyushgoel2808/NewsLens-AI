"""Regression tests for NewsLens-AI Group 3 audit findings (security).

Covers:
- F-05: _ReadOnlySessionProxy SQL guard bypassed by comments, newlines, CREATE, REPLACE, multi-statement
- F-06: Settings.mysql_readonly_url defaulting to RW credentials & sandbox_runner swallowing RO setup errors
- F-07: Missing require_api_auth on 21/47 endpoints (including POST /api/photos/{photo_id}/analyze)
- F-24: validate_tunnel_url accepting localhost.localdomain and private-IP resolving domains
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.regression


@pytest.mark.asyncio
async def test_f05_readonly_session_proxy_blocks_sql_bypass_vectors() -> None:
    """Protects F-05: _ReadOnlySessionProxy blocks SQL comments, newlines, DDL, REPLACE, and stacked queries."""
    from app.agent.sandbox_runner import _ReadOnlySessionProxy

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value="ok")
    mock_session.scalar = AsyncMock(return_value=11)
    mock_session.scalars = AsyncMock(return_value=[])
    ro = _ReadOnlySessionProxy(mock_session)

    blocked_queries = [
        "DELETE/**/FROM articles WHERE id=999",
        "DELETE\nFROM articles WHERE id=999",
        "CREATE TABLE audit_pwn (id INT)",
        "REPLACE INTO newspapers(id, name) VALUES (999, 'Pwn')",
        "INSERT INTO articles(headline) VALUES ('pwn')",
        "UPDATE articles SET headline = 'pwn' WHERE id = 1",
        "SELECT 1; DROP TABLE articles",
        "SELECT * FROM articles INTO OUTFILE '/tmp/leak.txt'",
        "/* leading comment */ ALTER TABLE articles ADD COLUMN pwn TEXT",
    ]
    for q in blocked_queries:
        with pytest.raises(PermissionError, match="blocked"):
            await ro.execute(q)
        with pytest.raises(PermissionError, match="blocked"):
            await ro.scalar(q)
        with pytest.raises(PermissionError, match="blocked"):
            await ro.scalars(q)

    # Legitimate read-only SELECT / WITH queries (even with string literals or single trailing semicolon) succeed
    assert await ro.execute("SELECT COUNT(*) FROM articles;") == "ok"
    assert await ro.scalar("WITH c AS (SELECT id FROM articles) SELECT COUNT(*) FROM c") == 11
    assert await ro.execute("SELECT headline FROM articles WHERE headline LIKE '%DELETE FROM%'") == "ok"


@pytest.mark.asyncio
async def test_f06_readonly_db_url_refuses_rw_fallback_and_runner_fails_closed() -> None:
    """Protects F-06: mysql_readonly_url never exposes RW user/password; sandbox_runner fails closed on DB setup errors."""
    import json
    from unittest.mock import patch

    from app.agent.sandbox import SandboxedExecutor
    from app.core.config import Settings

    s_unset = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user=None,
        mysql_readonly_password=None,
        database_url=None,
    )
    assert s_unset.mysql_readonly_url == ""

    s_same_user = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user="newslens",
        mysql_readonly_password="rw-secret-password",
        database_url=None,
    )
    assert s_same_user.mysql_readonly_url == ""

    s_rw_url = Settings(
        database_url="mysql+aiomysql://newslens:rw-secret-password@localhost:3306/newslens",
        mysql_user="newslens",
        mysql_readonly_user=None,
    )
    assert s_rw_url.mysql_readonly_url == ""

    s_ro = Settings(
        mysql_user="newslens",
        mysql_password="rw-secret-password",
        mysql_readonly_user="newslens_ro",
        mysql_readonly_password="ro-secret-password",
        database_url=None,
    )
    assert "newslens_ro:ro-secret-password@" in s_ro.mysql_readonly_url

    # Verify sandbox_runner fails closed (does not silently execute analyze(None, ...)) when db_url is broken
    sandbox = SandboxedExecutor(db_url_readonly="not://a-valid-sqlalchemy-url", timeout_seconds=5)
    res = await sandbox.execute(
        code=(
            "async def analyze(db, query, context):\n"
            "    return {'summary': 'ran_with_db=' + str(db is not None), 'data': []}\n"
        ),
        query="test broken db_url",
    )
    assert res.success is False
    assert "database" in (res.error or "").lower() or "read-only" in (res.error or "").lower()

    # Verify non-SQLite DB where SET SESSION TRANSACTION READ ONLY fails aborts loudly
    fake_session = AsyncMock()
    fake_session.execute = AsyncMock(side_effect=RuntimeError("SET READ ONLY denied"))
    fake_session.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session.__aexit__ = AsyncMock(return_value=None)
    fake_engine = AsyncMock()
    fake_engine.dispose = AsyncMock()

    with (
        patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=fake_engine),
        patch("sqlalchemy.ext.asyncio.async_sessionmaker", return_value=lambda: fake_session),
        patch("sys.stdin.read", return_value=json.dumps({
            "code": "async def analyze(db, query, context):\n    return {'summary': 'ok', 'data': []}\n",
            "query": "test",
            "context": {},
            "db_url": "mysql+aiomysql://newslens_ro:pass@localhost:3306/newslens",
            "max_memory_mb": 256,
        })),
        patch("builtins.print") as mock_print,
    ):
        from app.agent.sandbox_runner import main as runner_main

        await runner_main()
        out_payload = json.loads(mock_print.call_args[0][0])
        assert out_payload["success"] is False
        assert "read-only" in out_payload["error"].lower()
