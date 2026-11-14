from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.newspaper import Issue, Newspaper
from app.retrieval.coverage_analyzer import (
    CoverageAnalyzer,
    CoverageMatrix,
    CoverageStatus,
    PublicationCoverageReport,
)
from app.retrieval.formatters import format_coverage_matrix_snippet
from tests_v2.factories import make_search_result


class FakeSession:
    def __init__(self, newspapers: list[Newspaper], issues_by_np: dict[int, list[Issue]]) -> None:
        self.newspapers = newspapers
        self.issues_by_np = issues_by_np

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass

    async def execute(self, stmt: Any) -> Any:
        sql_s = str(stmt)
        res = MagicMock()
        if "FROM newspapers" in sql_s:
            res.scalars.return_value.all.return_value = list(self.newspapers)
        elif "FROM issues" in sql_s:
            matched_issues: list[Issue] = []
            for np_id, issues in self.issues_by_np.items():
                if f"issues.newspaper_id = {np_id}" in sql_s or f"newspaper_id = {np_id}" in sql_s:
                    matched_issues = list(issues)
                    break
            else:
                for np in self.newspapers:
                    matched_issues.extend(self.issues_by_np.get(np.id, []))
            res.scalars.return_value.all.return_value = matched_issues
        else:
            res.scalars.return_value.all.return_value = []
        return res


@pytest.mark.asyncio
async def test_coverage_analyzer_scopes_omission_to_completed_issues_only() -> None:
    """Protects: REQ-H1, REQ-H2: Verified omission (NOT_FOUND) is only returned when issue is completed."""
    np = Newspaper(id=1, name="The Pioneer")
    iss = Issue(id=10, newspaper_id=1, newspaper=np, issue_date=date(2026, 11, 10), ingestion_status="completed")

    def session_maker() -> FakeSession:
        return FakeSession(newspapers=[np], issues_by_np={1: [iss]})

    fake_hs = MagicMock()
    fake_hs.search = AsyncMock(return_value=[])

    analyzer = CoverageAnalyzer(session_factory=session_maker, hybrid_search_engine=fake_hs)  # type: ignore[arg-type]
    report = await analyzer.analyze_newspaper_coverage(np, "Semiconductor Fabrication", target_date="2026-11-10")

    assert report.status == CoverageStatus.NOT_FOUND
    assert report.confidence >= 0.90
    assert "confirmed omission" in report.audit_notes.lower()


@pytest.mark.asyncio
async def test_coverage_analyzer_marks_no_issue_uploaded_when_no_issue_in_window() -> None:
    """Protects: REQ-H1, REQ-H2: Distinguish no issue uploaded from confirmed omission (NOT_FOUND)."""
    np = Newspaper(id=2, name="The Hindu")

    def session_maker() -> FakeSession:
        return FakeSession(newspapers=[np], issues_by_np={2: []})

    fake_hs = MagicMock()
    fake_hs.search = AsyncMock(return_value=[])

    analyzer = CoverageAnalyzer(session_factory=session_maker, hybrid_search_engine=fake_hs)  # type: ignore[arg-type]
    report = await analyzer.analyze_newspaper_coverage(np, "Semiconductor Fabrication", target_date="2026-11-10")

    assert report.status in (CoverageStatus.NO_ISSUE, CoverageStatus.NO_ISSUE_UPLOADED)
    assert report.confidence == 0.0
    assert "no newspaper issue uploaded in this date window" in report.audit_notes.lower()


@pytest.mark.asyncio
async def test_coverage_analyzer_marks_processing_error_when_issue_not_completed() -> None:
    """Protects: REQ-H1, REQ-H2: Issue in window with pending or failed status returns PROCESSING_ERROR."""
    np = Newspaper(id=3, name="Hindustan Times")
    iss_failed = Issue(id=30, newspaper_id=3, newspaper=np, issue_date=date(2026, 11, 10), ingestion_status="failed")

    def session_maker() -> FakeSession:
        return FakeSession(newspapers=[np], issues_by_np={3: [iss_failed]})

    fake_hs = MagicMock()
    fake_hs.search = AsyncMock(return_value=[])

    analyzer = CoverageAnalyzer(session_factory=session_maker, hybrid_search_engine=fake_hs)  # type: ignore[arg-type]
    report = await analyzer.analyze_newspaper_coverage(np, "Semiconductor Fabrication", target_date="2026-11-10")

    assert report.status == CoverageStatus.PROCESSING_ERROR
    assert report.confidence == 0.0
    assert "not fully ingested" in report.audit_notes.lower()


@pytest.mark.asyncio
async def test_coverage_matrix_includes_all_publications_and_tracks_no_issue_uploaded() -> None:
    """Protects: REQ-H1, REQ-H2: CoverageMatrix audits all publications and groups no_issue_uploaded."""
    np1 = Newspaper(id=1, name="The Pioneer")
    np2 = Newspaper(id=2, name="The Hindu")
    np3 = Newspaper(id=3, name="Indian Express")
    np4 = Newspaper(id=4, name="Times of India")

    iss1 = Issue(id=10, newspaper_id=1, newspaper=np1, issue_date=date(2026, 11, 10), ingestion_status="completed")
    iss2 = Issue(id=20, newspaper_id=2, newspaper=np2, issue_date=date(2026, 11, 10), ingestion_status="completed")
    iss4 = Issue(id=40, newspaper_id=4, newspaper=np4, issue_date=date(2026, 11, 10), ingestion_status="processing")

    issues_by_np = {
        1: [iss1],
        2: [iss2],
        3: [],
        4: [iss4],
    }

    class MatrixFakeSession:
        async def __aenter__(self) -> MatrixFakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, stmt: Any) -> Any:
            sql_s = str(stmt)
            res = MagicMock()
            if "FROM newspapers" in sql_s:
                res.scalars.return_value.all.return_value = [np1, np2, np3, np4]
            elif "FROM issues" in sql_s:
                params = stmt.compile().params if hasattr(stmt, "compile") else {}
                nid = next((v for k, v in params.items() if "newspaper_id" in k), None)
                if nid is not None and nid in issues_by_np:
                    res.scalars.return_value.all.return_value = list(issues_by_np[nid])
                else:
                    res.scalars.return_value.all.return_value = []
            else:
                res.scalars.return_value.all.return_value = []
            return res

    fake_hs = MagicMock()

    async def _search(query: str, top_k: int = 10, filters: Any = None, **kwargs: Any) -> list[Any]:
        if filters and getattr(filters, "newspaper_id", None) == 1:
            return [make_search_result(article_id=1, newspaper_name="The Pioneer", headline="Chip Plant Opens", rrf_score=0.9)]
        return []

    fake_hs.search = AsyncMock(side_effect=_search)
    fake_hs._get_embedding_provider.return_value.embed_one = AsyncMock(return_value=[0.1] * 768)

    analyzer = CoverageAnalyzer(session_factory=MatrixFakeSession, hybrid_search_engine=fake_hs)  # type: ignore[arg-type]
    matrix = await analyzer.generate_coverage_matrix("Chip Plant Opens", target_date="2026-11-10")

    assert matrix.total_publications == 4
    assert matrix.covered_count == 1
    assert matrix.not_found_count == 1
    assert matrix.processing_error_count == 1
    assert matrix.no_issue_count == 1
    assert "Indian Express" in matrix.no_issue_uploaded

    # Format snippet check
    snippet = format_coverage_matrix_snippet(matrix)
    assert "• Newspapers with no issue uploaded in this window: Indian Express" in snippet
    assert "• Indian Express: [NO_ISSUE]" in snippet or "• Indian Express: [NO_ISSUE_UPLOADED]" in snippet
