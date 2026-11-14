"""Unit tests for SQL analytics, coverage analyzer, event clustering, and hybrid search.

Protects: REQ-E1, REQ-H1, REQ-H2, REQ-H4.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.analytics.event_clustering import _compute_article_similarity
from app.models.newspaper import Newspaper
from app.retrieval.coverage_analyzer import CoverageAnalyzer, CoverageStatus
from app.retrieval.hybrid_search import SearchFilter, resolve_canonical_categories_for_query


def test_resolve_canonical_categories_for_query_maps_aliases() -> None:
    """Protects REQ-E1 [Audit #5]: Resolves user category keywords to canonical taxonomy categories."""
    assert "Sports" in resolve_canonical_categories_for_query("sports")
    resolved_finance = resolve_canonical_categories_for_query("finance")
    assert any("Business" in c or "Economy" in c for c in resolved_finance)
    assert resolve_canonical_categories_for_query(None) == []


def test_search_filters_dataclass_handles_empty_and_populated_fields() -> None:
    """Protects REQ-E1: SearchFilter defaults to empty collections without NoneType errors."""
    filters = SearchFilter(newspaper_name="The Pioneer", exclude_pages=[6])
    assert filters.newspaper_name == "The Pioneer"
    assert filters.exclude_pages == [6]
    assert filters.category_name is None
    assert filters.category_id is None


def test_event_clustering_similarity_computation_weights_entities_and_topics() -> None:
    """Protects REQ-H4: Similarity function scores shared entities higher than generic keyword overlap."""
    ent_a = {"rbi", "mumbai", "repo rate"}
    ent_b = {"rbi", "mumbai", "monetary policy"}
    top_a = {"economy", "banking"}
    top_b = {"economy", "banking"}
    words_a = {"rbi", "holds", "rate", "steady"}
    words_b = {"rbi", "retains", "benchmark", "rate"}

    sim_high = _compute_article_similarity(
        art_a=None,
        art_b=None,
        entities_a=ent_a,
        entities_b=ent_b,
        topics_a=top_a,
        topics_b=top_b,
        words_a=words_a,
        words_b=words_b,
    )
    sim_low = _compute_article_similarity(
        art_a=None,
        art_b=None,
        entities_a=ent_a,
        entities_b={"isro", "bengaluru"},
        topics_a=top_a,
        topics_b={"space", "science"},
        words_a=words_a,
        words_b={"rocket", "launch", "successful"},
    )
    assert sim_high > 0.5
    assert sim_low < 0.2


@pytest.mark.asyncio
async def test_coverage_analyzer_returns_no_issue_when_window_empty() -> None:
    """Protects REQ-H1, REQ-H2: Absence of uploaded broadsheet issues reports NO_ISSUE instead of NOT_FOUND."""
    fake_session_maker = MagicMock()
    fake_session = AsyncMock()
    fake_res = MagicMock()
    fake_res.scalars.return_value.all.return_value = []
    fake_session.execute = AsyncMock(return_value=fake_res)
    fake_session_maker.return_value.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session_maker.return_value.__aexit__ = AsyncMock()

    analyzer = CoverageAnalyzer(session_factory=fake_session_maker, hybrid_search_engine=MagicMock())
    np = Newspaper(id=1, name="The Pioneer")
    rep = await analyzer.analyze_newspaper_coverage(np, "Semiconductor subsidies", target_date="2026-11-10")
    assert rep.status in (CoverageStatus.NO_ISSUE, CoverageStatus.NO_ISSUE_UPLOADED)
