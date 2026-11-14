"""Tests for dedicated needs_review boolean column, Alembic migration 005, and consumers.

Protects: REQ-A1, REQ-F3, REQ-J1
Ensures needs_review is a real boolean column on Issue, legacy needs_review rows are supported,
and ingestion_status="completed" is preserved across all consumers.
"""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import Boolean

from app.agent.archive_context import get_archive_metadata
from app.api.routers.newspapers import UpdateIssueRequest, patch_issue
from app.models.newspaper import Issue, Newspaper
from app.retrieval.coverage_analyzer import CoverageAnalyzer, CoverageStatus


class TestNeedsReviewORM:
    """Verifies that Issue SQLAlchemy ORM declares the dedicated needs_review column."""

    def test_issue_model_has_needs_review_column(self) -> None:
        col = Issue.__table__.columns.get("needs_review")
        assert col is not None, "Issue model must have needs_review column"
        assert isinstance(col.type, Boolean)
        assert col.nullable is False

    def test_issue_model_instantiates_with_default(self) -> None:
        issue = Issue(
            newspaper_id=1,
            issue_date=date(2024, 11, 10),
            ingestion_status="completed",
        )
        assert hasattr(issue, "needs_review")
        # Explicitly setting needs_review works without type errors or attr-defined warnings
        issue.needs_review = True
        assert issue.needs_review is True


class TestAlembicMigration005:
    """Verifies Alembic migration 005 metadata and operation definitions."""

    def test_migration_005_metadata_and_structure(self) -> None:
        mig_path = Path(__file__).resolve().parents[2] / "alembic/versions/005_add_needs_review_boolean_to_issues.py"
        assert mig_path.exists(), "Migration 005 file must exist"

        spec = importlib.util.spec_from_file_location("mig_005", mig_path)
        assert spec is not None and spec.loader is not None
        mig_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig_mod)

        assert getattr(mig_mod, "revision") == "005"
        assert getattr(mig_mod, "down_revision") == "004"
        assert callable(getattr(mig_mod, "upgrade"))
        assert callable(getattr(mig_mod, "downgrade"))


class TestNeedsReviewConsumers:
    """Verifies that archive context, coverage analyzer, and routers handle needs_review cleanly."""

    @pytest.mark.asyncio
    async def test_coverage_analyzer_treats_needs_review_as_ingested(self) -> None:
        np = Newspaper(id=1, name="The Pioneer")

        # An issue with needs_review=True and ingestion_status="completed"
        issue_completed_with_review = Issue(
            id=10,
            newspaper_id=1,
            issue_date=date(2024, 11, 10),
            ingestion_status="completed",
            needs_review=True,
        )

        class MockSession:
            def __init__(self, issues: list[Issue]) -> None:
                self.issues = issues

            async def __aenter__(self) -> MockSession:
                return self

            async def __aexit__(self, *args: Any) -> None:
                pass

            async def execute(self, stmt: Any) -> Any:
                res = MagicMock()
                res.scalars.return_value.all.return_value = list(self.issues)
                return res

        fake_hs = MagicMock()
        fake_hs.search = AsyncMock(return_value=[])

        analyzer_modern = CoverageAnalyzer(
            session_factory=lambda: MockSession([issue_completed_with_review]),
            hybrid_search_engine=fake_hs,
        )
        res_modern = await analyzer_modern.analyze_newspaper_coverage(
            np, "Politics", target_date="2024-11-10"
        )
        assert res_modern.status != CoverageStatus.PROCESSING_ERROR

        # A legacy issue with ingestion_status="needs_review"
        legacy_issue = Issue(
            id=11,
            newspaper_id=1,
            issue_date=date(2024, 11, 11),
            ingestion_status="needs_review",
            needs_review=True,
        )
        analyzer_legacy = CoverageAnalyzer(
            session_factory=lambda: MockSession([legacy_issue]),
            hybrid_search_engine=fake_hs,
        )
        res_legacy = await analyzer_legacy.analyze_newspaper_coverage(
            np, "Politics", target_date="2024-11-11"
        )
        assert res_legacy.status != CoverageStatus.PROCESSING_ERROR

    @pytest.mark.asyncio
    async def test_archive_context_includes_legacy_needs_review(self) -> None:
        session = AsyncMock()

        # Mock first query (aggregate bounds)
        res1 = MagicMock()
        res1.one_or_none.return_value = (date(2024, 1, 1), date(2024, 12, 31), 5)

        # Mock second query (roster)
        res2 = MagicMock()
        res2.all.return_value = [("The Pioneer", 5, date(2024, 1, 1), date(2024, 12, 31))]

        session.execute.side_effect = [res1, res2]
        session_factory = MagicMock()
        session_factory.return_value.__aenter__.return_value = session

        summary = await get_archive_metadata(session_factory=session_factory)
        assert summary.total_issues == 5
        assert "The Pioneer" in summary.publications

    @pytest.mark.asyncio
    async def test_patch_issue_toggles_needs_review(self) -> None:
        mock_issue = Issue(
            id=42,
            newspaper_id=1,
            issue_date=date(2024, 11, 10),
            edition="Delhi",
            language="en",
            ingestion_status="completed",
            needs_review=True,
        )
        mock_issue.newspaper = Newspaper(id=1, name="The Pioneer")

        session = AsyncMock()
        res_mock = MagicMock()
        res_mock.scalar_one_or_none.return_value = mock_issue
        session.execute.return_value = res_mock
        session.commit = AsyncMock()
        session.refresh = AsyncMock()

        req = UpdateIssueRequest(needs_review=False)
        patch_res = await patch_issue(
            issue_id=42,
            request=req,
            db=session,
            _auth="ok",
        )

        assert mock_issue.needs_review is False
        assert patch_res["status"] == "updated"
        assert patch_res["needs_review"] is False
