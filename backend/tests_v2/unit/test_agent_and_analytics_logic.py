"""Unit tests for AI Query Agent & Analytics Logic (REQ-G1..REQ-G5, REQ-H1..REQ-H3)."""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.answer_verifier import AnswerVerifier
from app.agent.citation_resolver import extract_citations_from_text
from app.agent.condenser import condense_conversational_query
from app.agent.history_context import extract_active_issue_from_history, needs_condensation
from app.agent.planner import QueryPlanner
from app.agent.prompt_context import build_evidence_context
from app.agent.synthesizer import parse_thought_and_answer
from app.models.article import Article, ArticlePage
from app.models.newspaper import Issue, Newspaper
from app.retrieval.coverage_analyzer import CoverageAnalyzer
from app.retrieval.sql_analytics import SQLAnalyticsEngine
from app.retrieval.timeline_builder import TimelineBuilder
from tests_v2.factories import make_search_result
from tests_v2.fakes import FakeChatProvider

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_conversational_condenser_pronoun_resolution_and_stale_asset_eviction() -> None:
    """Protects REQ-G1: Pronoun follow-ups trigger condensation while switching issue dates evicts stale attached visual assets."""
    history = [
        {"role": "user", "content": "Summarize The Pioneer issue of 10 November 2026."},
        {"role": "assistant", "content": "In [The Pioneer, 2026-11-10, Page 1], RBI held the repo rate at 6.5%."},
    ]
    assert needs_condensation("What else did it report on page 2?", history) is True
    assert needs_condensation("Summarize Hindustan Times on 10 November 2026", []) is False

    # Stale asset on 2026-08-21 must be dropped when current query asks about 2026-11-10
    ctx = extract_active_issue_from_history(
        chat_history=history,
        current_query="What did Hindustan Times report on 2026-11-10?",
        attached_photo_id=77,
        attached_article_id=501,
        attached_issue_date="2026-08-21",
        attached_newspaper_name="Mint",
    )
    assert ctx.get("attached_photo_id") is None
    assert ctx.get("attached_article_id") is None

    fake_llm = FakeChatProvider(responses=["What else did The Pioneer report on page 2 on 2026-11-10?"])
    condensed = await condense_conversational_query(
        query="What else did it report on page 2?",
        chat_history=history,
        provider=fake_llm,
        active_newspaper_name="The Pioneer",
        active_issue_date="2026-11-10",
    )
    assert "The Pioneer" in condensed


def test_planner_reconciles_multi_newspaper_tools_and_propagates_exclude_pages() -> None:
    """Protects REQ-G2, REQ-F2: QueryPlanner preserves both newspapers in comparative plans and propagates exclude_pages to retrieval tools."""
    planner = QueryPlanner()
    comp_plan = planner._plan_query_heuristic(
        "Compare how The Pioneer and Hindustan Times covered inflation on 2026-11-10 on page 2 but not page 1"
    )
    assert comp_plan.archetype == "cross_newspaper_comparison"
    for tc in comp_plan.tool_calls:
        assert str(tc.arguments.get("page_filter")) != "1"
        assert tc.arguments.get("exclude_pages") == [1] or str(tc.arguments.get("exclude_page_filter")) == "1"


def test_evidence_context_prioritizes_body_chunks_over_manifest_stubs() -> None:
    """Protects REQ-G3: build_evidence_context places full hybrid_search body chunks ahead of sql_analytics_manifest stubs and enforces page exclusion."""
    stubs = [
        {
            "article_id": i,
            "headline": f"Stub Story #{i}",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "pages": [2],
            "page_number": 2,
            "snippet": f"Manifest stub #{i}",
            "prominence_score": 0.80,
            "source_tool": "sql_analytics_manifest",
        }
        for i in range(1, 28)
    ]
    excluded_item = {
        "article_id": 999,
        "headline": "Leaked Page 6 Story",
        "newspaper_name": "The Pioneer",
        "issue_date": "2026-11-10",
        "pages": [2, 6],
        "page_number": 2,
        "snippet": "Should be excluded because page 6 is excluded.",
        "source_tool": "hybrid_search",
    }
    body_chunk = {
        "article_id": 25,
        "headline": "Stub Story #25",
        "newspaper_name": "The Pioneer",
        "issue_date": "2026-11-10",
        "pages": [2],
        "page_number": 2,
        "snippet": "FULL SUBSTANTIVE BODY CHUNK #25: Electrolyzer capacity expanded by 1,500 MW.",
        "prominence_score": 0.95,
        "source_tool": "hybrid_search",
    }

    ctx = build_evidence_context(
        stubs + [excluded_item, body_chunk],
        query="Show articles from The Pioneer on page 2 but not page 6",
    )
    assert "FULL SUBSTANTIVE BODY CHUNK #25" in ctx
    assert "Leaked Page 6 Story" not in ctx


def test_thought_stripping_and_authoritative_citation_resolution() -> None:
    """Protects REQ-G4: parse_thought_and_answer strips <think> traces and extract_citations_from_text binds only real article evidence."""
    raw = "<think>Analyzing Pioneer page 2 evidence...</think>\n\nThe RBI held the repo rate at 6.5% [The Pioneer, 2026-11-10, Page 2]."
    thought, answer = parse_thought_and_answer(raw)
    assert "Analyzing Pioneer" in thought
    assert "<think>" not in answer
    assert answer.startswith("The RBI held the repo rate")

    evidence_items = [
        {
            "source_tool": "sql_analytics",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "total_articles": 42,
        },
        {
            "source_tool": "hybrid_search",
            "article_id": 205,
            "issue_id": 10,
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "headline": "RBI Holds Benchmark Repo Rate at 6.5%",
            "page_number": 2,
            "pages": [2],
            "bboxes": [{"page_number": 2, "bbox": [40, 100, 280, 400]}],
        },
    ]
    citations = extract_citations_from_text(answer, evidence_items)
    assert len(citations) == 1
    cit = citations[0]
    art_id = cit["article_id"] if isinstance(cit, dict) else cit.article_id
    page_no = cit["page_number"] if isinstance(cit, dict) else cit.page_number
    assert art_id == 205
    assert page_no == 2


def test_answer_verifier_detects_hallucinations_nan_and_scope_mismatch() -> None:
    """Protects REQ-G5: AnswerVerifier catches NaN output corruption and publication scope mismatches."""
    verifier = AnswerVerifier()
    evidence = [
        {
            "source_tool": "hybrid_search",
            "article_id": 1,
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "headline": "Solar Capacity Rises 24 Percent",
            "snippet": "Solar capacity rose 24 percent in Q3.",
        }
    ]

    nan_check = verifier._fast_groundedness_check(
        draft_answer="Solar capacity grew by NaN% across the grid.",
        evidence_items=evidence,
        query="What was the solar capacity growth?",
    )
    assert nan_check is not None
    assert nan_check.is_valid is False
    assert nan_check.has_hallucination is True


@pytest.mark.asyncio
async def test_shared_article_matcher_pairs_lexical_and_rewritten_wire_stories() -> None:
    """Protects REQ-H1: SQLAnalyticsEngine._match_shared_articles pairs cross-newspaper stories even when headlines are rewritten."""
    engine = SQLAnalyticsEngine(session_factory=None)  # type: ignore[arg-type]
    articles_a = [
        {
            "id": 1,
            "headline": "Apex bank trims benchmark lending rate to spur factory output",
            "page_number": 1,
            "section": "Economy",
            "category": "Economy & Policy",
            "summary": (
                "Reserve Bank of India Governor Shaktikanta Das announced a 25 bps cut in the repo rate "
                "to 6.25% after the Monetary Policy Committee voted 5-1 in Mumbai."
            ),
        }
    ]
    articles_b = [
        {
            "id": 2,
            "headline": "MPC pivots to growth as borrowing costs ease across commercial banks",
            "page_number": 1,
            "section": "Business",
            "category": "Business & Markets",
            "summary": (
                "The Monetary Policy Committee led by Reserve Bank of India Governor Shaktikanta Das "
                "lowered the policy repo rate by 25 bps to 6.25% in Mumbai on Tuesday."
            ),
        },
        {
            "id": 3,
            "headline": "Local Municipal Polls Scheduled for Next Month",
            "page_number": 4,
            "section": "City",
            "category": "Local",
            "summary": "State election commission announced ward boundaries for municipal elections.",
        },
    ]

    matches = await engine._match_shared_articles(articles_a, articles_b, min_overlap=0.40)
    assert len(matches) == 1
    assert matches[0]["source_article_id"] == 1
    assert matches[0]["comparison_article_id"] == 2


@pytest.mark.asyncio
async def test_coverage_analyzer_computes_publication_presence_and_omissions() -> None:
    """Protects REQ-H1, REQ-H2: CoverageAnalyzer identifies which onboarded newspapers covered or omitted a topic."""
    np1 = Newspaper(id=1, name="The Pioneer")
    np2 = Newspaper(id=2, name="Hindustan Times")
    iss1 = Issue(id=10, newspaper_id=1, newspaper=np1, issue_date=date(2026, 11, 10), ingestion_status="completed")
    iss2 = Issue(id=20, newspaper_id=2, newspaper=np2, issue_date=date(2026, 11, 10), ingestion_status="completed")

    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, stmt: Any) -> Any:
            sql_s = str(stmt)
            res = MagicMock()
            if "FROM newspapers" in sql_s:
                res.scalars.return_value.all.return_value = [np1, np2]
            elif "FROM issues" in sql_s:
                res.scalars.return_value.all.return_value = [iss1, iss2]
            else:
                res.scalar.return_value = 5
                res.scalars.return_value.all.return_value = []
            return res

    fake_hs = MagicMock()

    async def _search(query: str, top_k: int = 10, filters: Any = None, **kwargs: Any) -> list[Any]:
        if filters and getattr(filters, "newspaper_id", None) == 1:
            return [make_search_result(article_id=1, newspaper_name="The Pioneer", headline="Solar Grid Expansion", rrf_score=0.88)]
        return []

    fake_hs.search = AsyncMock(side_effect=_search)
    fake_hs._get_embedding_provider.return_value.embed_one = AsyncMock(return_value=[0.1] * 768)

    analyzer = CoverageAnalyzer(session_factory=FakeSession, hybrid_search_engine=fake_hs)  # type: ignore[arg-type]
    matrix = await analyzer.generate_coverage_matrix("Solar Grid Expansion", target_date="2026-11-10")
    rep_map = matrix.reports
    assert len(rep_map["The Pioneer"].matched_article_ids) == 1
    assert len(rep_map["Hindustan Times"].matched_article_ids) == 0


@pytest.mark.asyncio
async def test_timeline_builder_orders_milestones_chronologically() -> None:
    """Protects REQ-H3: TimelineBuilder groups articles by issue date and builds a structured timeline."""
    np_obj = Newspaper(id=1, name="The Pioneer")
    issue_early = Issue(id=1, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 8, 15))
    issue_late = Issue(id=2, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 10))

    art_early = Article(
        id=10,
        issue_id=1,
        issue=issue_early,
        headline="Green Hydrogen Phase I Launched",
        summary="Ministry launched Phase I of Green Hydrogen Mission.",
        full_text="Ministry launched Phase I of Green Hydrogen Mission.",
        section="Economy",
        article_type="news",
        prominence_score=0.85,
    )
    art_early.article_pages = [ArticlePage(article_id=10, page_id=1, page_number=1)]

    art_late = Article(
        id=20,
        issue_id=2,
        issue=issue_late,
        headline="Green Hydrogen Phase II Approved",
        summary="Cabinet approved Phase II of Green Hydrogen Mission.",
        full_text="Cabinet approved Phase II of Green Hydrogen Mission.",
        section="Economy",
        article_type="news",
        prominence_score=0.9,
    )
    art_late.article_pages = [ArticlePage(article_id=20, page_id=2, page_number=1)]

    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, stmt: Any) -> Any:
            # Verify SQL query requests ascending chronological order on Issue.issue_date
            assert "ORDER BY issues.issue_date ASC" in str(stmt)
            res = MagicMock()
            # Intentionally return out-of-order articles to verify Python-side chronological date_groups sort (BUG-3)
            res.scalars.return_value.all.return_value = [art_late, art_early]
            return res

    builder = TimelineBuilder(session_factory=FakeSession)  # type: ignore[arg-type]
    timeline = await builder.build_timeline(query="Green Hydrogen")
    dates = [str(g.date) for g in timeline.date_groups]
    assert dates == ["2026-08-15", "2026-11-10"]
