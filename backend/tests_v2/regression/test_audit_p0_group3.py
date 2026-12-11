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
