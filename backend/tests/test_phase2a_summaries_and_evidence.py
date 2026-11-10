"""Phase 2A (Fix 2.1) regression tests: substantive issue summaries, evidence budgeting, and shared coverage matching."""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.prompt_context import build_evidence_context
from app.agent.sql_dispatcher import SQLAnalyticsDispatcher
from app.models.article import Article, ArticleCategory, ArticlePage
from app.models.newspaper import Issue, Newspaper, Page
from app.retrieval.sql_analytics import SQLAnalyticsEngine


@pytest.mark.asyncio
async def test_list_issue_articles_includes_summary_and_sql_substr_snippet_ordered_by_prominence() -> None:
    """Verify list_issue_articles includes summary & <=350-char snippet and _exec_sql_issue_summary surfaces it."""
    np_obj = Newspaper(id=1, name="The Pioneer")
    p1 = Page(id=10, issue_id=1, page_number=1)
    p5 = Page(id=15, issue_id=1, page_number=5)
    issue_obj = Issue(
        id=1,
        newspaper_id=1,
        issue_date=date(2026, 11, 10),
        edition="Delhi",
        ingestion_status="completed",
    )
    issue_obj.newspaper = np_obj
    issue_obj.pages = [p1, p5]

    long_body_lead = (
        "The Union Cabinet on Tuesday approved a Rs 12,400 crore clean-air transit corridor across Delhi-NCR, "
        "mandating electric bus procurement and real-time particulate monitoring at 45 arterial junctions. "
        + ("Additional policy details on emission norms and industrial boilers. " * 20)
    )
    art_minor = Article(
        id=101,
        issue_id=1,
        primary_page_id=10,
        headline="Local civic notice on park timings",
        section="City",
        article_type="news",
        prominence_score=0.35,
        word_count=85,
        summary=None,
        full_text="Municipal corporation updated morning park timings across South Delhi.",
    )
    art_minor.category = ArticleCategory(id=1, name="Local/Metro")
    art_minor.article_pages = [ArticlePage(article_id=101, page_id=10, page_number=1)]
    art_minor.article_topics = []

    art_lead = Article(
        id=102,
        issue_id=1,
        primary_page_id=15,
        headline="Cabinet clears Rs 12,400 crore clean-air transit corridor for NCR",
        section="National",
        article_type="news",
        prominence_score=0.95,
        word_count=540,
        summary="Union Cabinet approved a Rs 12,400 crore clean-air transit corridor across Delhi-NCR with electric buses.",
        full_text=long_body_lead,
    )
    art_lead.category = ArticleCategory(id=2, name="Economy & Policy")
    art_lead.article_pages = [ArticlePage(article_id=102, page_id=15, page_number=5)]
    art_lead.article_topics = []

    mock_session = AsyncMock()
    res_issue = MagicMock()
    res_issue.scalars.return_value.first.return_value = issue_obj

    res_arts = MagicMock()
    # Return minor first from DB mock to verify prominence sorting or SQL ordering places lead first
    res_arts.scalars.return_value.all.return_value = [art_minor, art_lead]
    mock_session.execute.side_effect = [res_issue, res_arts]

    mock_cm = AsyncMock()
    mock_cm.__aenter__.return_value = mock_session
    mock_cm.__aexit__.return_value = None

    engine = SQLAnalyticsEngine(session_factory=lambda: mock_cm)
    summary = await engine.list_issue_articles(issue_id=1)

    articles = summary["articles"]
    assert len(articles) == 2
    # Lead story (prominence 0.95) must be ordered before minor story (0.35)
    assert articles[0]["id"] == 102, f"Expected lead article 102 first, got {[a['id'] for a in articles]}"
    assert articles[0]["summary"] == art_lead.summary
    assert articles[0].get("snippet"), "Expected non-empty snippet in list_issue_articles manifest entry"
    assert len(articles[0]["snippet"]) <= 350

    # Article without precomputed summary must still get a <=350-char body snippet
    assert articles[1]["id"] == 101
    assert "Municipal corporation updated morning park timings" in (articles[1].get("snippet") or "")
    assert len(articles[1]["snippet"]) <= 350

    # Verify SQLAnalyticsDispatcher._exec_sql_issue_summary includes the summary/snippet in manifest items
    mock_session.execute.side_effect = [res_issue, res_arts]
    dispatcher = SQLAnalyticsDispatcher(sql_analytics=engine)
    items, hits, _ctx = await dispatcher._exec_sql_issue_summary(
        args={"issue_id": 1, "query": "Summarize the Pioneer edition of 2026-11-10"},
        state={"query": "Summarize the Pioneer edition of 2026-11-10"},  # type: ignore[arg-type]
        active_issue_id=1,
        active_newspaper_name="The Pioneer",
        active_issue_date="2026-11-10",
    )
    assert hits == 2
    manifest_stubs = [it for it in items if it.get("source_tool") == "sql_analytics_manifest"]
    assert len(manifest_stubs) == 2
    assert "Rs 12,400 crore clean-air transit corridor" in manifest_stubs[0]["snippet"]


def test_build_evidence_context_prioritizes_body_chunks_over_manifest_stubs_for_single_and_comparative_queries() -> None:
    """Verify hybrid_search body chunks are never crowded out by 30 sql_analytics_manifest stubs."""
    # 1. Single-newspaper summary query: 30 manifest stubs first, followed by 8 hybrid_search body chunks
    stubs_single: list[dict[str, Any]] = [
        {
            "article_id": i,
            "headline": f"Stub Story #{i} on Civic Affairs",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "pages": [1 + (i % 6)],
            "snippet": f'"Stub Story #{i}" published in The Pioneer on Page {1 + (i % 6)}.',
            "prominence_score": 0.85,
            "source_tool": "sql_analytics_manifest",
        }
        for i in range(1, 31)
    ]
    body_chunks_single: list[dict[str, Any]] = [
        {
            "article_id": i,
            "headline": f"Stub Story #{i} on Civic Affairs",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "pages": [1 + (i % 6)],
            "snippet": f"FULL BODY CHUNK #{i}: Detailed investigative reporting with facts, quotes, and numbers.",
            "parent_article_text": f"FULL BODY CHUNK #{i}: Detailed investigative reporting with facts, quotes, and numbers.",
            "prominence_score": 0.90,
            "source_tool": "hybrid_search",
        }
        for i in range(21, 29)
    ]

    # Pass stubs BEFORE body chunks (the exact order ToolExecutor produces when sql_analytics runs first)
    ctx_single = build_evidence_context(
        stubs_single + body_chunks_single,
        query="Summarize the Pioneer edition of 2026-11-10",
    )
    for i in range(21, 29):
        assert f"FULL BODY CHUNK #{i}" in ctx_single, (
            f"Body chunk #{i} was crowded out by manifest stubs in single-issue summary context!"
        )

    # 2. Cross-newspaper comparison query: 20 stubs per newspaper + 6 body chunks per newspaper at the end
    comp_items: list[dict[str, Any]] = []
    for pub_idx, pub in enumerate(("Hindustan Times", "The Pioneer"), start=1):
        for i in range(1, 21):
            art_id = pub_idx * 100 + i
            comp_items.append(
                {
                    "article_id": art_id,
                    "headline": f"{pub} Headline #{i}",
                    "newspaper_name": pub,
                    "issue_date": "2026-11-10",
                    "pages": [1 + (i % 8)],
                    "snippet": f'"{pub} Headline #{i}" published in {pub}.',
                    "prominence_score": 0.85,
                    "source_tool": "sql_analytics_manifest",
                }
            )
        for i in range(15, 21):
            art_id = pub_idx * 100 + i
            comp_items.append(
                {
                    "article_id": art_id,
                    "headline": f"{pub} Headline #{i}",
                    "newspaper_name": pub,
                    "issue_date": "2026-11-10",
                    "pages": [1 + (i % 8)],
                    "snippet": f"SUBSTANTIVE COMPARATIVE BODY [{pub} #{i}]: Key fiscal deficit and policy numbers.",
                    "prominence_score": 0.92,
                    "source_tool": "hybrid_search",
                }
            )

    ctx_comp = build_evidence_context(
        comp_items,
        query="Compare Hindustan Times and Pioneer on 2026-11-10",
    )
    for pub in ("Hindustan Times", "The Pioneer"):
        for i in range(15, 21):
            assert f"SUBSTANTIVE COMPARATIVE BODY [{pub} #{i}]" in ctx_comp, (
                f"Comparative body chunk [{pub} #{i}] was crowded out by manifest stubs!"
            )


@pytest.mark.asyncio
async def test_match_shared_articles_matches_rewritten_headlines_via_summary_and_entity_overlap() -> None:
    """Verify _match_shared_articles detects shared stories when headlines are rewritten but summaries share facts."""
    engine = SQLAnalyticsEngine(session_factory=None)  # type: ignore[arg-type]

    source_articles = [
        {
            "id": 501,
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
    comp_articles = [
        {
            "id": 601,
            "headline": "MPC pivots to growth as borrowing costs ease across commercial banks",
            "page_number": 1,
            "section": "Business",
            "category": "Business & Markets",
            "summary": (
                "The Monetary Policy Committee led by Reserve Bank of India Governor Shaktikanta Das "
                "lowered the policy repo rate by 25 bps to 6.25% in Mumbai on Tuesday."
            ),
        }
    ]

    shared = await engine._match_shared_articles(source_articles, comp_articles, min_overlap=0.40)
    assert len(shared) == 1, f"Expected 1 shared story from summary/snippet overlap, got {shared}"
    assert shared[0]["source_article_id"] == 501
    assert shared[0]["comparison_article_id"] == 601
    assert "6.25%" in shared[0]["source_snippet"]
    assert "6.25%" in shared[0]["comparison_snippet"]
