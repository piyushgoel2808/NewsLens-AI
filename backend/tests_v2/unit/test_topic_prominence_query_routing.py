"""Tests for topic prominence, coverage query routing, and debundling boundaries.

Protects Stage A.1 and Stage A.2:
- Topic prominence and topic coverage queries must NOT be misclassified as archive-wide newspaper count queries.
- Archive roster queries ('which newspapers are available?') must still route to count_issues.
- Long single articles with internal subheads must NOT be split by debundle_shorts_article.
"""

from __future__ import annotations

import pytest

from app.agent.decision_layer import ToolDecisionPolicy
from app.agent.extractor import is_archive_wide_newspaper_query
from app.ingestion.layout import SegmentedArticle, debundle_shorts_article


def test_topic_prominence_query_not_classified_as_archive_wide_count() -> None:
    """Stage A.1: 'Which newspaper gave the most prominence to X' is a prominence/coverage query, not count_issues."""
    q_prom = "Which newspaper gave the most prominence to Delhi pollution or elections on 2026-11-10?"
    assert is_archive_wide_newspaper_query(q_prom) is False, (
        f"Prominence query should not be archive-wide count: {q_prom}"
    )

    policy = ToolDecisionPolicy()
    decision = policy.decide(q_prom)
    assert decision.intent in ("prominence_analysis", "coverage_comparison", "cross_newspaper_comparison")
    assert decision.recommended_analysis_type != "count_issues"
    assert "hybrid_search" in decision.selected_tools or "sql_analytics" in decision.selected_tools


def test_topic_coverage_query_not_classified_as_archive_wide_count() -> None:
    """Stage A.1: 'Which newspapers covered topic X' asks about topic coverage, not archive inventory."""
    q_cov = "Which newspapers covered Scan to, with page numbers?"
    assert is_archive_wide_newspaper_query(q_cov) is False, (
        f"Topic coverage query should not be archive-wide count: {q_cov}"
    )

    policy = ToolDecisionPolicy()
    decision = policy.decide(q_cov)
    assert decision.intent in ("coverage_presence_audit", "coverage_analysis", "cross_newspaper_comparison", "coverage_difference")
    assert decision.recommended_analysis_type != "count_issues"


def test_archive_availability_queries_still_route_to_count_issues() -> None:
    """Stage A.1: Genuine roster queries still route to count_issues."""
    roster_queries = [
        "Which newspapers are available in the archive for 2026-11-10?",
        "What newspapers do you have in the database?",
        "List all newspapers published on 2026-11-10",
        "How many newspapers are in the archive?",
    ]
    for q in roster_queries:
        assert is_archive_wide_newspaper_query(q) is True, f"Failed on roster query: {q}"


def test_shared_debundler_does_not_split_long_article_with_short_subhead() -> None:
    """Stage A.2: Negative test — a long article (300 words) with an internal subhead remains ONE article."""
    body = (
        "MUMBAI: Equity markets opened on a bullish note on Tuesday with benchmark indices surging to fresh records. "
        "Foreign institutional investors continued their aggressive buying streak across banking and capital goods sectors. "
        "The rally was underpinned by strong corporate earnings and robust consumer demand during the festival season.\n\n"
        "### Key Growth Drivers\n\n"
        "Industrial production numbers released by the national statistical office showed broad-based expansion across primary manufacturing clusters. "
        "Automakers reported double-digit sales growth while steel manufacturers saw robust infrastructure consumption. "
        "Financial institutions expanded credit delivery to MSMEs backed by favorable interest rate expectations."
    )
    long_art = SegmentedArticle(
        article_temp_id="art_101",
        headline="Markets Surge to Record Highs Backed by Robust Inflows",
        subheadline="Industrial Production Expands Across Primary Clusters",
        body_text=body,
        word_count=len(body.split()),
        bbox_list=[(40.0, 100.0, 320.0, 750.0)],
        section="Business",
        printed_section="Economy & Markets",
    )

    debundled = debundle_shorts_article(long_art, page_number=3, start_idx=1)
    assert len(debundled) == 1, (
        f"Expected long article with subhead to remain 1 article, got {len(debundled)}: {[a.headline for a in debundled]}"
    )
    assert debundled[0].headline == "Markets Surge to Record Highs Backed by Robust Inflows"
    assert "Key Growth Drivers" in debundled[0].body_text
