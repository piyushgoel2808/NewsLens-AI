"""Regression tests for NewsLens-AI P0/quick-win audit findings (Group 0).

Covers:
- F-14: MediaExtractor.store_table_metadata silently dropping uploads due to missing json import
- F-19: ToolExecutor hybrid_search fallback dropping exclude_pages filter
- F-20: EvidenceEvaluator dropping real articles containing substring 'error' (e.g. 'terror')
- F-22: EventClustering splitting comma-joined group_concat headlines on '|'
- F-17: plan_enforcer checking non-existent 'timeline' tool instead of 'timeline_builder'
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests_v2.fakes import InMemoryObjectStore

pytestmark = pytest.mark.regression


@pytest.mark.asyncio
async def test_f14_media_extractor_store_table_metadata_uploads_json_and_logs_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Protects F-14: store_table_metadata serializes table_data as JSON and logs object store failures."""
    from app.ingestion.media_extractor import MediaExtractor

    fake_db = MagicMock()
    fake_db.add = MagicMock()
    fake_db.flush = AsyncMock()
    minio = InMemoryObjectStore()

    ext = MediaExtractor(db=fake_db, minio=minio)  # type: ignore[arg-type]
    table_payload: dict[str, Any] = {"headers": ["Station", "AQI"], "rows": [["Mundka", 3744]]}

    rec = await ext.store_table_metadata(
        page_id=10,
        article_id=101,
        bbox=(10.0, 20.0, 300.0, 400.0),
        table_data=table_payload,
        table_index=1,
    )

    assert rec.object_key == "tables/10/table_1.json"
    uploaded_bytes = await minio.get(ext._settings.minio.bucket_pages, "tables/10/table_1.json")
    assert json.loads(uploaded_bytes.decode("utf-8")) == table_payload

    failing_minio = MagicMock()
    failing_minio.put = AsyncMock(side_effect=RuntimeError("MinIO down"))
    ext_err = MediaExtractor(db=fake_db, minio=failing_minio)  # type: ignore[arg-type]
    with caplog.at_level("WARNING"):
        await ext_err.store_table_metadata(
            page_id=10,
            article_id=101,
            bbox=(10.0, 20.0, 300.0, 400.0),
            table_data=table_payload,
            table_index=2,
        )
    assert any("table metadata" in rec.message.lower() for rec in caplog.records)


@pytest.mark.asyncio
async def test_f19_executor_category_fallback_preserves_exclude_pages() -> None:
    """Protects F-19: zero-hit category fallback in _execute_hybrid_search retains exclude_pages."""
    from app.agent.executor import ToolExecutor

    fake_hit = SimpleNamespace(
        article_id=101,
        issue_id=1,
        headline="Delhi AQI spikes",
        subheadline=None,
        byline_author="Staff",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        pages=[1],
        bboxes=[],
        snippet="Air quality worsened across the capital.",
        prominence_score=0.9,
        section="Front Page",
        word_count=50,
        photos=[],
        has_visual_data=False,
        visual_type=None,
        parent_article_text="Full body",
    )
    mock_hybrid = MagicMock()
    mock_hybrid.search = AsyncMock(side_effect=[[], [fake_hit]])

    executor = ToolExecutor(
        session_factory=MagicMock(),
        hybrid_search=mock_hybrid,
        entity_search=MagicMock(),
        timeline_builder=MagicMock(),
        sql_analytics=MagicMock(),
        coverage_analyzer=MagicMock(),
        web_search=MagicMock(),
    )

    items, hits = await executor._execute_hybrid_search(
        {
            "query": "Delhi air quality",
            "category_filter": "Politics",
            "exclude_pages": [4, 6],
            "top_k": 5,
        }
    )

    assert hits == 1 and len(items) == 1
    assert mock_hybrid.search.call_count == 2
    first_filters = mock_hybrid.search.call_args_list[0].kwargs["filters"]
    second_filters = mock_hybrid.search.call_args_list[1].kwargs["filters"]
    assert first_filters.exclude_pages == [4, 6]
    assert second_filters.category_name is None
    assert second_filters.exclude_pages == [4, 6]


def test_f20_evaluator_preserves_articles_with_error_substring() -> None:
    """Protects F-20: legitimate articles containing 'terror'/'error' are kept while synthetic tool errors are rejected."""
    from app.agent.evaluator import EvidenceEvaluator, is_structural_or_relevant_evidence

    terror_article = {
        "article_id": 101,
        "headline": "Counter-terror unit investigates Delhi blast",
        "snippet": "Security agencies launched a terror probe across three districts.",
        "prominence_score": 0.9,
        "source_tool": "hybrid_search",
        "newspaper_name": "The Pioneer",
        "issue_date": "2026-11-10",
    }
    journalism_error_article = {
        "article_id": 102,
        "headline": "Trial error overturned by High Court",
        "snippet": "Polling margin of error was estimated at 1.5 percent.",
        "prominence_score": 0.85,
        "source_tool": "hybrid_search",
        "newspaper_name": "Hindustan Times",
        "issue_date": "2026-11-10",
    }

    assert is_structural_or_relevant_evidence(terror_article, "factual_lookup") is True
    assert is_structural_or_relevant_evidence(journalism_error_article, "factual_lookup") is True

    synthetic_err_1 = {
        "article_id": 0,
        "headline": "Issue Summary Error: Issue not found",
        "snippet": "Could not locate issue.",
        "source_tool": "sql_analytics",
    }
    synthetic_err_2 = {
        "article_id": 0,
        "headline": "Tool failure",
        "snippet": "⚠️ Failed to execute query",
        "source_tool": "sql_analytics",
    }
    synthetic_err_3 = {
        "article_id": 103,
        "headline": "Lookup status",
        "snippet": "Error: connection timed out",
        "source_tool": "web_search",
    }
    assert is_structural_or_relevant_evidence(synthetic_err_1, "factual_lookup") is False
    assert is_structural_or_relevant_evidence(synthetic_err_2, "factual_lookup") is False
    assert is_structural_or_relevant_evidence(synthetic_err_3, "factual_lookup") is False

    ev = EvidenceEvaluator(
        entity_search=MagicMock(),
        web_search=MagicMock(),
    )
    kept = ev.filter_evidence([terror_article, synthetic_err_1], query="Delhi terror probe", archetype="factual_lookup")
    assert [it["article_id"] for it in kept] == [101]


@pytest.mark.asyncio
async def test_f22_event_clustering_returns_distinct_headlines_without_pipe_bug() -> None:
    """Protects F-22: get_top_events and get_common_events return separate sample_headlines even with commas."""
    from datetime import date

    from sqlalchemy import create_engine
    from sqlalchemy.dialects.mysql import JSON as MySQLJSON
    from sqlalchemy.dialects.mysql import LONGTEXT
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import Session

    import app.models.article  # noqa: F401
    import app.models.entity  # noqa: F401
    import app.models.newspaper  # noqa: F401
    from app.analytics.event_clustering import get_common_events, get_top_events
    from app.models.article import Article
    from app.models.entity import ArticleEvent, Event
    from app.models.newspaper import Issue, Newspaper

    @compiles(LONGTEXT, "sqlite")
    def _compile_longtext(type_: Any, compiler: Any, **kw: Any) -> str:
        return "TEXT"

    @compiles(MySQLJSON, "sqlite")
    def _compile_json(type_: Any, compiler: Any, **kw: Any) -> str:
        return "TEXT"

    class _SyncSessionAdapter:
        def __init__(self, session: Session) -> None:
            self._s = session

        async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> Any:
            return self._s.execute(stmt, *args, **kwargs)

    engine = create_engine("sqlite:///:memory:")
    for tbl in (
        Newspaper.__table__,
        Issue.__table__,
        Article.__table__,
        Event.__table__,
        ArticleEvent.__table__,
    ):
        tbl.create(engine)

    with Session(engine) as sync_db:
        np1 = Newspaper(id=1, name="The Pioneer", default_language="en")
        np2 = Newspaper(id=2, name="Hindustan Times", default_language="en")
        iss1 = Issue(id=1, newspaper_id=1, issue_date=date(2026, 11, 10), edition="Delhi", language="en")
        iss2 = Issue(id=2, newspaper_id=2, issue_date=date(2026, 11, 10), edition="Delhi", language="en")
        a1 = Article(
            id=1,
            issue_id=1,
            headline="Delhi wakes up to toxic smog, AQI breaches 2,283",
            full_text="Smog blanketed Delhi.",
            article_type="news",
            word_count=20,
            prominence_score=0.95,
        )
        a2 = Article(
            id=2,
            issue_id=2,
            headline="Capital chokes on Diwali haze, schools shut",
            full_text="Visibility dropped across NCR.",
            article_type="news",
            word_count=25,
            prominence_score=0.90,
        )
        ev = Event(id=10, name="Delhi AQI Crisis", canonical_date=date(2026, 11, 10))
        sync_db.add_all([np1, np2, iss1, iss2, a1, a2, ev])
        sync_db.flush()
        sync_db.add_all([ArticleEvent(article_id=1, event_id=10), ArticleEvent(article_id=2, event_id=10)])
        sync_db.commit()

        async_db = _SyncSessionAdapter(sync_db)
        top_events = await get_top_events(async_db, limit=5)  # type: ignore[arg-type]
        common_events = await get_common_events(async_db, limit=5)  # type: ignore[arg-type]

        expected = {
            "Delhi wakes up to toxic smog, AQI breaches 2,283",
            "Capital chokes on Diwali haze, schools shut",
        }
        assert len(top_events) == 1
        assert len(top_events[0]["sample_headlines"]) == 2
        assert set(top_events[0]["sample_headlines"]) == expected

        assert len(common_events) == 1
        assert len(common_events[0]["sample_headlines"]) == 2
        assert set(common_events[0]["sample_headlines"]) == expected


def test_f17_plan_enforcer_recognizes_timeline_builder_without_spurious_hybrid_search() -> None:
    """Protects F-17: _apply_post_plan_guardrails recognizes 'timeline_builder' (not typo 'timeline')."""
    from app.agent.models import PlannedToolCall
    from app.agent.plan_enforcer import _apply_post_plan_guardrails

    calls = [
        PlannedToolCall(
            tool_name="timeline_builder",
            arguments={"query": "Delhi air pollution November 2026", "limit": 25},
        )
    ]
    guarded = _apply_post_plan_guardrails(
        tool_calls=calls,
        query="Show the chronological timeline of Delhi air pollution in November 2026",
        extracted={},
    )
    assert [c.tool_name for c in guarded] == ["timeline_builder"]
