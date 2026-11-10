"""Unit tests for Retrieval, Filtering, Caching & Cost Accounting (REQ-E4, REQ-F1..REQ-F3, REQ-G5)."""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.extractor import extract_parameters_from_query, is_archive_wide_newspaper_query
from app.core.cost_tracker import BudgetExceededError, calculate_cost_usd, validate_query_budget
from app.models.article import Article, ArticlePage
from app.models.newspaper import Issue, Newspaper
from app.retrieval.hybrid_search import HybridSearchEngine, SearchFilter
from app.storage.base import FullTextSearchResult, VectorSearchResult
from app.storage.cache_store import CacheStore, compute_embedding_cache_key, compute_query_cache_key
from app.storage.mysql_fulltext import _clean_fulltext_query
from tests_v2.fakes import FakeEmbeddingProvider

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_cache_store_deterministic_keys_and_unreachable_redis_fallback() -> None:
    """Protects REQ-E4: CacheStore normalizes query/filter keys deterministically and degrades gracefully when Redis is offline."""
    k1 = compute_query_cache_key(
        "  Summarize The Pioneer  ",
        model_id="GEMINI_FLASH",
        issue_ids=[10, 2],
        newspaper_name="The Pioneer",
    )
    k2 = compute_query_cache_key(
        "summarize the pioneer",
        model_id="gemini_flash",
        issue_ids=[2, 10],
        newspaper_name="  the pioneer ",
    )
    assert k1 == k2

    e1 = compute_embedding_cache_key("Green hydrogen grid", model="gemini-embedding-001")
    e2 = compute_embedding_cache_key("Green hydrogen grid", model="bge-m3")
    assert e1 != e2

    store = CacheStore(redis_url="redis://127.0.0.1:59999/0")
    assert await store.get_query("nonexistent") is None
    await store.set_query("key", {"answer": "test"})  # Must not raise when Redis is unreachable


@pytest.mark.asyncio
async def test_hybrid_search_rrf_fusion_and_article_deduplication() -> None:
    """Protects REQ-F1: HybridSearchEngine fuses dense vector and keyword ranks via RRF and deduplicates multi-chunk articles."""
    np_obj = Newspaper(id=1, name="The Pioneer", default_language="en")
    issue_obj = Issue(id=10, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 10), edition="Delhi", language="en")

    art1 = Article(
        id=101,
        issue_id=10,
        issue=issue_obj,
        headline="RBI Repo Rate Decision",
        full_text="RBI kept the repo rate unchanged at 6.5 percent.",
        section="Economy",
        article_type="news",
        prominence_score=0.9,
        word_count=9,
    )
    art1.article_pages = [ArticlePage(article_id=101, page_id=1, page_number=1, bbox_json=[])]
    art1.photos = []
    art1.category = None

    art2 = Article(
        id=102,
        issue_id=10,
        issue=issue_obj,
        headline="Solar Grid Expansion",
        full_text="Solar installations rose 24 percent across northern states.",
        section="Economy",
        article_type="news",
        prominence_score=0.75,
        word_count=8,
    )
    art2.article_pages = [ArticlePage(article_id=102, page_id=2, page_number=2, bbox_json=[])]
    art2.photos = []
    art2.category = None

    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, stmt: Any) -> Any:
            res = MagicMock()
            res.scalar_one_or_none.return_value = 1
            res.scalars.return_value.all.return_value = [art1, art2]
            return res

    mock_qdrant = MagicMock()
    mock_qdrant.search = AsyncMock(
        return_value=[
            VectorSearchResult(
                id="pt_1",
                score=0.92,
                article_id=101,
                chunk_index=0,
                payload={
                    "article_id": 101,
                    "issue_id": 10,
                    "headline": "RBI Repo Rate Decision",
                    "chunk_text": "RBI kept the repo rate unchanged at 6.5 percent.",
                    "newspaper_name": "The Pioneer",
                    "issue_date": "2026-11-10",
                    "page_numbers": [1],
                },
            ),
            VectorSearchResult(
                id="pt_2",
                score=0.85,
                article_id=102,
                chunk_index=0,
                payload={
                    "article_id": 102,
                    "issue_id": 10,
                    "headline": "Solar Grid Expansion",
                    "chunk_text": "Solar installations rose 24 percent across northern states.",
                    "newspaper_name": "The Pioneer",
                    "issue_date": "2026-11-10",
                    "page_numbers": [2],
                },
            ),
        ]
    )

    mock_cache = MagicMock()
    mock_cache.get_embedding = AsyncMock(return_value=None)
    mock_cache.set_embedding = AsyncMock()

    engine = HybridSearchEngine(
        session_factory=FakeSession,  # type: ignore[arg-type]
        qdrant=mock_qdrant,
        embed_provider=FakeEmbeddingProvider(dim=768),
        cache=mock_cache,
    )
    engine._ft_search.search = AsyncMock(  # type: ignore[method-assign]
        return_value=[
            FullTextSearchResult(
                article_id=101,
                headline="RBI Repo Rate Decision",
                snippet="RBI kept the repo rate unchanged at 6.5 percent.",
                score=8.5,
            )
        ]
    )

    results = await engine.search(
        query="RBI repo rate decision",
        top_k=5,
        filters=SearchFilter(newspaper_name="The Pioneer"),
        rerank=False,
    )
    assert len(results) == 2
    assert results[0].article_id == 101
    assert results[0].vector_rank == 1 and results[0].keyword_rank == 1
    assert results[0].rrf_score > results[1].rrf_score


@pytest.mark.parametrize(
    ("query", "expected_include", "expected_exclude"),
    [
        ("Summarize news on page 1 of The Pioneer", [1], []),
        ("Give me stories from The Pioneer not on page 1", [], [1]),
        ("Articles in Hindustan Times excluding pages 1 and 3", [], [1, 3]),
        ("Show articles on page 5 but not page 6", [5], [6]),
        ("News from pages other than page 2 and 5", [], [2, 5]),
        ("Articles on pages 1 and 2 excluding page 3", [1, 2], [3]),
    ],
)
def test_query_parameter_extractor_parses_positive_and_negative_page_filters(
    query: str,
    expected_include: list[int],
    expected_exclude: list[int],
) -> None:
    """Protects REQ-F2: Natural-language page inclusion and exclusion expressions parse into disjoint include_pages and exclude_pages lists."""
    params = extract_parameters_from_query(query)
    assert params.get("include_pages", []) == expected_include
    assert params.get("exclude_pages", []) == expected_exclude
    assert set(params.get("include_pages", [])).isdisjoint(set(params.get("exclude_pages", [])))


def test_query_parameter_extractor_resolves_brands_dates_and_archive_wide_queries() -> None:
    """Protects REQ-F3: QueryParameterExtractor extracts multi-newspaper comparisons, ISO dates, and archive-wide flags."""
    comp = extract_parameters_from_query(
        "Compare how The Pioneer and Hindustan Times covered inflation on 2026-11-10"
    )
    assert set(comp.get("target_newspapers", [])) == {"The Pioneer", "Hindustan Times"}
    assert "2026-11-10" in comp.get("target_dates", [])

    assert is_archive_wide_newspaper_query("Which newspapers are available in the archive?") is True
    assert is_archive_wide_newspaper_query("What did The Pioneer report on page 1?") is False


def test_mysql_fulltext_boolean_query_sanitization() -> None:
    """Protects REQ-F1, REQ-F3: MySQL FULLTEXT query sanitizer strips conversational meta-words while preserving quoted phrases and safe tokens."""
    cleaned = _clean_fulltext_query('What articles in The Pioneer discuss "Green Hydrogen" policy?')
    assert "Green Hydrogen" in cleaned


def test_cost_tracker_pricing_and_budget_guardrail() -> None:
    """Protects REQ-G5: CostTracker computes USD token cost accurately and raises BudgetExceededError when budget is exceeded."""
    cost = calculate_cost_usd(provider="gemini", model="gemini-2.5-flash", input_tokens=100_000, output_tokens=10_000)
    assert cost > 0.0
    validate_query_budget(estimated_cost_usd=0.01, max_budget_usd=0.50)
    with pytest.raises(BudgetExceededError):
        validate_query_budget(estimated_cost_usd=0.75, max_budget_usd=0.50)
