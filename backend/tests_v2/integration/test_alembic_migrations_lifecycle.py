"""Integration test for Alembic migrations completeness, upgrade-with-data, and rollback.

Protects: Stage B.1: Production Safety - Migrations & Rollback.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.core.config import get_settings

pytestmark = pytest.mark.integration


def _is_port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except Exception:
        return False
    finally:
        s.close()


def test_alembic_upgrade_with_data_and_rollback_lifecycle() -> None:
    """Protects Stage B.1: Alembic upgrade/downgrade cycle preserves data integrity without destroying data."""
    settings = get_settings()
    if not _is_port_open(settings.database.host, settings.database.port):
        pytest.skip(f"Local MySQL {settings.database.host}:{settings.database.port} not reachable")
    sync_url = settings.database.sync_url
    assert "newslens_test" in sync_url, "Safety Guard: Must run against newslens_test database only!"

    engine = create_engine(sync_url)

    # 1. Insert canary issue under current schema
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO newspapers (id, name) VALUES (99901, 'Canary Newspaper') "
                "ON DUPLICATE KEY UPDATE name='Canary Newspaper'"
            )
        )
        conn.execute(
            text(
                "INSERT INTO issues (id, newspaper_id, issue_date, ingestion_status, needs_review) "
                "VALUES (99901, 99901, '2026-11-10', 'completed', 1) "
                "ON DUPLICATE KEY UPDATE needs_review=1, ingestion_status='completed'"
            )
        )
        conn.execute(
            text(
                "INSERT INTO articles (id, issue_id, headline, article_type, prominence_score, word_count) "
                "VALUES (99901, 99901, 'Canary Headline', 'news', 0.9, 100) "
                "ON DUPLICATE KEY UPDATE headline='Canary Headline'"
            )
        )

    backend_dir = Path(__file__).resolve().parent.parent.parent
    env = os.environ.copy()
    env["TESTING"] = "true"
    env["MYSQL_DB"] = "newslens_test"
    env["DATABASE_URL"] = ""

    # 2. Test rollback 006 -> 005
    res_down1 = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "-1"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_down1.returncode == 0, f"Alembic downgrade -1 failed: {res_down1.stderr}"

    # Verify canary data still exists and valid under 005
    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, needs_review FROM issues WHERE id = 99901")).fetchone()
        assert row is not None
        assert row[0] == 99901
        assert row[1] == 1

        art_row = conn.execute(text("SELECT id, headline, article_type FROM articles WHERE id = 99901")).fetchone()
        assert art_row is not None
        assert art_row[1] == "Canary Headline"

    # 3. Test re-upgrade back to head (006)
    res_up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_up.returncode == 0, f"Alembic upgrade head failed: {res_up.stderr}"

    # Verify canary data preserved under head
    with engine.connect() as conn:
        row_head = conn.execute(text("SELECT id, needs_review FROM issues WHERE id = 99901")).fetchone()
        assert row_head is not None
        assert row_head[1] == 1

    # Cleanup canary test rows
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM articles WHERE id = 99901"))
        conn.execute(text("DELETE FROM issues WHERE id = 99901"))
        conn.execute(text("DELETE FROM newspapers WHERE id = 99901"))
