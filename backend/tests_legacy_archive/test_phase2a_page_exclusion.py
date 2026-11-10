"""Phase 2A Fix 2.2 regression tests: End-to-end negative page exclusion."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from qdrant_client import AsyncQdrantClient

from app.agent.extractor import extract_parameters_from_query
from app.agent.fallback_presenter import generate_deterministic_summary
from app.agent.planner import QueryPlanner
from app.agent.prompt_context import build_evidence_context, build_synthesizer_user_prompt
from app.agent.tool_factory import reconcile_and_sanitize_arguments
from app.core.config import QdrantSettings
from app.storage.base import VectorPoint
from app.storage.mysql_fulltext import MySQLFullTextSearch
from app.storage.qdrant_store import QdrantStore


def test_extractor_parses_include_and_exclude_pages_across_phrasings() -> None:
    """Verify negative page phrases populate exclude_pages without polluting include_pages/target_pages."""
    cases = [
        ("Show articles on page 5 but not page 6", [5], [6]),
        ("articles on pages 1 and 2 excluding page 3", [1, 2], [3]),
        ("page 4 except page 5", [4], [5]),
        ("page 5, not on page 6", [5], [6]),
        ("articles from page 3 without page 4", [3], [4]),
    ]
    for query, expected_inc, expected_exc in cases:
        params = extract_parameters_from_query(query)
        assert params.get("include_pages") == expected_inc, f"Failed include_pages for: {query!r} -> {params}"
        assert params.get("exclude_pages") == expected_exc, f"Failed exclude_pages for: {query!r} -> {params}"
        assert params.get("target_pages") == [str(p) for p in expected_inc], f"Failed target_pages for: {query!r} -> {params}"
        for ex_p in expected_exc:
            assert str(ex_p) not in params.get("target_pages", []), f"Excluded page {ex_p} leaked into target_pages for {query!r}"

    # Regression checks on positive page queries
    p_single = extract_parameters_from_query("Show articles on page 5")
    assert p_single.get("include_pages") == [5]
    assert not p_single.get("exclude_pages")
    assert p_single.get("page_filter") == "5"

    p_multi = extract_parameters_from_query("Compare pages 1, 2 and 4")
    assert p_multi.get("include_pages") == [1, 2, 4]
    assert not p_multi.get("exclude_pages")
    assert p_multi.get("target_pages") == ["1", "2", "4"]

    p_range = extract_parameters_from_query("Articles on pages 2 to 4")
    assert p_range.get("include_pages") == [2, 3, 4]
    assert not p_range.get("exclude_pages")

    p_front = extract_parameters_from_query("What is on the front page?")
    assert p_front.get("include_pages") == [1]
    assert not p_front.get("exclude_pages")


def test_planner_and_reconciler_propagate_exclude_pages_without_positive_call_for_excluded_page() -> None:
    """Verify heuristic planner and reconciler propagate exclude_pages and never create a positive call for page 6."""
    query = "Show articles from The Pioneer on 2026-08-01 on page 5 but not page 6"
    planner = QueryPlanner()
    plan_res = planner._plan_query_heuristic(query)

    assert plan_res.tool_calls, "Expected planned tool calls"
    for call in plan_res.tool_calls:
        # Must NEVER schedule a positive page_filter='6' tool call
        assert str(call.arguments.get("page_filter")) != "6", f"Excluded page 6 scheduled positively in {call}"
        assert (
            call.arguments.get("exclude_pages") == [6]
            or str(call.arguments.get("exclude_page_filter")) == "6"
        ), f"Expected exclude_pages=[6] or exclude_page_filter='6' on {call}"

    extracted = extract_parameters_from_query(query)
    reconciled_hs = reconcile_and_sanitize_arguments(
        "hybrid_search",
        {"query": query, "page_filter": "6"},
        extracted,
        query,
    )
    assert reconciled_hs.get("page_filter") == "5"
    assert reconciled_hs.get("exclude_pages") == [6]


@pytest.mark.asyncio
async def test_qdrant_in_memory_excludes_single_and_multipage_articles_on_excluded_page() -> None:
    """Verify against real QdrantClient(':memory:') that exclude_pages filters out both [6] and multi-page [5, 6]."""
    store = QdrantStore.__new__(QdrantStore)
    store._settings = QdrantSettings(collection_name="test_chunks", collection_name_v2="test_chunks_v2")
    store._embedding_dim = 4
    store._collection = "test_chunks"
    store._collection_v2 = "test_chunks"
    store._client = AsyncQdrantClient(location=":memory:")

    await store._ensure_single_collection("test_chunks", 4)

    points = [
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.9, 0.1, 0.0, 0.0],
            payload={
                "article_id": 101,
                "issue_id": 1,
                "newspaper_name": "The Pioneer",
                "issue_date": "2026-08-01",
                "page_numbers": [5],
                "chunk_text": "Article 101 exclusively on page 5.",
            },
        ),
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.88, 0.12, 0.0, 0.0],
            payload={
                "article_id": 102,
                "issue_id": 1,
                "newspaper_name": "The Pioneer",
                "issue_date": "2026-08-01",
                "page_numbers": [6],
                "chunk_text": "Article 102 exclusively on page 6.",
            },
        ),
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.92, 0.08, 0.0, 0.0],
            payload={
                "article_id": 103,
                "issue_id": 1,
                "newspaper_name": "The Pioneer",
                "issue_date": "2026-08-01",
                "page_numbers": [5, 6],
                "chunk_text": "Article 103 starting on page 5 and continuing onto page 6.",
            },
        ),
    ]
    await store.upsert(points, collection_name="test_chunks")

    results = await store.search(
        query_vector=[0.9, 0.1, 0.0, 0.0],
        top_k=10,
        filters={
            "page_numbers": 5,
            "exclude_pages": [6],
        },
        collection_name="test_chunks",
    )
    returned_article_ids = [r.article_id for r in results]
    assert returned_article_ids == [101], f"Expected only [101], got {returned_article_ids}"
    await store.close()


@pytest.mark.asyncio
async def test_mysql_fulltext_and_evidence_context_enforce_page_exclusion_and_note() -> None:
    """Verify MySQLFullTextSearch SQL excludes multi-page articles and prompt/summary state exclusion constraint."""
    executed_sqls: list[tuple[str, dict]] = []

    mock_session = AsyncMock()

    async def _fake_execute(stmt, params=None):
        executed_sqls.append((str(stmt), dict(params or {})))
        res = MagicMock()
        res.fetchall.return_value = []
        return res

    mock_session.execute.side_effect = _fake_execute
    mock_cm = AsyncMock()
    mock_cm.__aenter__.return_value = mock_session
    mock_cm.__aexit__.return_value = False

    ft = MySQLFullTextSearch(session_factory=lambda: mock_cm)
    await ft.search(
        "economic policy",
        top_k=5,
        filters={"page_number": 5, "exclude_pages": [6]},
    )

    assert executed_sqls, "Expected SQL query to be executed"
    sql_text, sql_params = executed_sqls[0]
    assert "NOT EXISTS" in sql_text and "article_pages" in sql_text, f"Expected NOT EXISTS article_pages subquery in: {sql_text}"

    # Verify post-retrieval safety net in build_evidence_context and constraint note in prompt & fallback summary
    raw_items = [
        {
            "article_id": 101,
            "headline": "Valid Page 5 Story",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-08-01",
            "pages": [5],
            "page_number": 5,
            "snippet": "Exclusive reporting from page 5.",
            "source_tool": "hybrid_search",
        },
        {
            "article_id": 103,
            "headline": "Leaked Multi-Page Story 5-6",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-08-01",
            "pages": [5, 6],
            "page_number": 5,
            "snippet": "Story that spans page 5 and page 6.",
            "source_tool": "hybrid_search",
        },
    ]
    query = "Show articles on page 5 but not page 6"
    ctx = build_evidence_context(raw_items, query=query)
    assert "Valid Page 5 Story" in ctx
    assert "Leaked Multi-Page Story 5-6" not in ctx

    prompt = build_synthesizer_user_prompt(query, "article_catalog", [raw_items[0]], ctx)
    assert "excluding page 6" in prompt.lower()

    det_summary = generate_deterministic_summary(query, [raw_items[0]], archetype="article_catalog")
    assert "excluding page 6" in det_summary.lower()
