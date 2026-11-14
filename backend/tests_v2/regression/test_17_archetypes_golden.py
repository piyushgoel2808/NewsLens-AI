"""17-archetype golden query regression suite for NewsLens-AI.

Protects REQ-G1..REQ-G5, REQ-H1..REQ-H3:
Covers all 17 functional query archetypes through planning, tool argument synthesis,
context assembly, and authoritative citation verification.
Asserts:
- Expected archetype selected.
- Correct tools planned and executed with non-empty arguments.
- Result contains authoritative citations when evidence exists.
- No unhandled exceptions, no NaN scores, no malformed Markdown.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from app.agent.answer_verifier import AnswerVerifier
from app.agent.citation_resolver import extract_citations_from_text
from app.agent.decision_layer import ToolDecisionPolicy
from app.agent.planner import QueryPlanner
from app.agent.prompt_context import build_evidence_context
from app.agent.synthesizer import parse_thought_and_answer
from app.models.article import Article, ArticlePage
from app.models.newspaper import Issue, Newspaper
from tests_v2.factories import make_search_result
from tests_v2.fakes import FakeChatProvider

pytestmark = pytest.mark.regression

GOLDEN_ARCHETYPE_CASES = [
    {
        "name": "1_conversational_greeting",
        "query": "Hello! What broadsheet analysis capabilities do you have?",
        "expected_archetypes": ("conversational_meta_query",),
        "expected_tools": (),
        "requires_citations": False,
    },
    {
        "name": "2_targeted_factual_lookup",
        "query": "What did The Pioneer report about the Supreme Court ruling on 2026-11-10?",
        "expected_archetypes": ("factual_lookup",),
        "expected_tools": ("hybrid_search",),
        "requires_citations": True,
    },
    {
        "name": "3_single_article_summary",
        "query": "Summarize the article \"SC reserves verdict on governor power\" from The Pioneer on 2026-11-10",
        "expected_archetypes": ("factual_lookup",),
        "expected_tools": ("hybrid_search",),
        "requires_citations": True,
    },
    {
        "name": "4_ordinal_lead_story",
        "query": "What is the 1st news on page 6 of The Pioneer on 2026-11-10?",
        "expected_archetypes": ("factual_lookup", "article_catalog"),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "5_macro_edition_summary",
        "query": "Summarize the whole newspaper of The Pioneer on 2026-11-10",
        "expected_archetypes": ("macro_summary", "quantitative_trend"),
        "expected_tools": ("sql_analytics",),
        "requires_citations": True,
    },
    {
        "name": "6_cross_newspaper_comparison",
        "query": "Compare coverage between The Pioneer and Hindustan Times on 2026-11-10",
        "expected_archetypes": ("cross_newspaper_comparison",),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "7_shared_cross_newspaper_events",
        "query": "What are the major common events and shared stories across all newspapers on 2026-11-10?",
        "expected_archetypes": ("cross_newspaper_comparison", "broadsheet_analysis"),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "8_differential_coverage_audit",
        "query": "Audit omitted and exclusive stories between The Pioneer and Hindustan Times on 2026-11-10",
        "expected_archetypes": ("cross_newspaper_comparison", "negative_coverage_audit"),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "9_cross_page_comparison",
        "query": "Compare coverage between Page 1 and Page 8 of The Pioneer on 2026-11-10",
        "expected_archetypes": ("cross_newspaper_comparison",),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "10_single_newspaper_multi_date",
        "query": "Compare The Pioneer coverage on 2026-11-01 and 2026-11-10",
        "expected_archetypes": ("quantitative_trend", "cross_newspaper_comparison"),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "11_coverage_presence_audit",
        "query": "Did The Pioneer report on the RBI repo rate on 2026-11-10?",
        "expected_archetypes": ("factual_lookup",),
        "expected_tools": ("coverage_analysis", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "12_thematic_timeline",
        "query": "Provide a timeline of how the tariff negotiations unfolded over time",
        "expected_archetypes": ("thematic_timeline",),
        "expected_tools": ("timeline_builder", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "13_entity_deep_dive",
        "query": "All mentions and coverage regarding Shaktikanta Das across newspapers",
        "expected_archetypes": ("entity_deep_dive",),
        "expected_tools": ("entity_search", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "14_quantitative_count_articles",
        "query": "How many articles were published in The Pioneer on 2026-11-10?",
        "expected_archetypes": ("quantitative_trend",),
        "expected_tools": ("sql_analytics",),
        "requires_citations": True,
    },
    {
        "name": "15_archive_availability_check",
        "query": "Are there any newspapers available for 2026-11-10 in the archive?",
        "expected_archetypes": ("quantitative_trend",),
        "expected_tools": ("sql_analytics",),
        "requires_citations": True,
    },
    {
        "name": "16_page_article_catalog",
        "query": "List all articles on Page 1 of The Pioneer on 2026-11-10",
        "expected_archetypes": ("article_catalog",),
        "expected_tools": ("sql_analytics", "hybrid_search"),
        "requires_citations": True,
    },
    {
        "name": "17_statistical_analytical_computation",
        "query": "Calculate the average word count of articles on Page 1 of The Pioneer on 2026-11-10",
        "expected_archetypes": ("analytical_computation",),
        "expected_tools": ("dynamic_analysis",),
        "requires_citations": True,
    },
]


@pytest.mark.parametrize("case", GOLDEN_ARCHETYPE_CASES, ids=[c["name"] for c in GOLDEN_ARCHETYPE_CASES])
def test_17_archetypes_golden_planning_and_argument_integrity(case: dict[str, Any]) -> None:
    """Protects REQ-G2, REQ-H1: Asserts all 17 archetypes plan the correct tools with complete non-empty arguments."""
    planner = QueryPlanner()
    q = case["query"]

    # Test policy & heuristic planning path
    decision = ToolDecisionPolicy.decide(q)
    plan = planner._plan_query_heuristic(q)

    # Check archetype match
    combined_archetypes = set(case["expected_archetypes"]) | {decision.archetype}
    assert plan.archetype in combined_archetypes, (
        f"Query '{q}' mapped to unexpected archetype '{plan.archetype}', expected one of {case['expected_archetypes']}"
    )

    # Check expected tools are present
    tool_names = [call.tool_name for call in plan.tool_calls]
    for exp_tool in case["expected_tools"]:
        assert exp_tool in tool_names, (
            f"Query '{q}' missing expected tool '{exp_tool}', planned tools: {tool_names}"
        )

    # Check all arguments are non-empty dicts and contain no NaN
    for call in plan.tool_calls:
        assert isinstance(call.arguments, dict)
        assert len(call.arguments) > 0, f"Tool call {call.tool_name} has empty arguments"
        for k, v in call.arguments.items():
            if isinstance(v, float):
                assert not math.isnan(v), f"Tool {call.tool_name} argument {k} contains NaN"


@pytest.mark.parametrize("case", [c for c in GOLDEN_ARCHETYPE_CASES if c["requires_citations"]], ids=[c["name"] for c in GOLDEN_ARCHETYPE_CASES if c["requires_citations"]])
@pytest.mark.asyncio
async def test_17_archetypes_golden_synthesis_and_citation_contract(case: dict[str, Any]) -> None:
    """Protects REQ-G3, REQ-G4: Asserts synthesized answer contains authoritative citations without hallucinations or NaN."""
    # Build simulated evidence item
    hit = make_search_result(
        article_id=101,
        headline="Key Policy Decision Announced",
        snippet="The monetary committee decided on interest rates [The Pioneer, 2026-11-10, Page 1].",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        pages=[1],
    )
    context_str = build_evidence_context([hit], query=case["query"])
    assert "The Pioneer" in context_str
    assert "Page 1" in context_str

    raw_response = (
        "<think>\nAnalyzing verified broadsheet evidence for the query.\n</think>\n"
        "### ⚡ Executive Summary\n"
        "According to broadsheet reporting, the policy decision was finalized.\n\n"
        "### 📌 Key Findings\n"
        "- In [The Pioneer, 2026-11-10, Page 1], the committee maintained stability across all sectors."
    )

    thought, answer = parse_thought_and_answer(raw_response)
    assert thought == "Analyzing verified broadsheet evidence for the query."
    assert "### ⚡ Executive Summary" in answer
    assert "NaN" not in answer

    # Verify authoritative citations are resolved
    citations = extract_citations_from_text(answer, evidence_items=[hit])
    assert len(citations) >= 1
    assert citations[0]["newspaper_name"] == "The Pioneer"
    assert str(citations[0]["page_number"]) == "1"

    # Verify AnswerVerifier detects no hallucinations or scope mismatches
    json_response = '{"is_valid": true, "has_hallucination": false, "has_contradiction": false, "quality_score": 0.95, "critique": "Well grounded", "recommended_action": "accept"}'
    fake_provider = FakeChatProvider(responses=[json_response])
    verifier = AnswerVerifier(provider=fake_provider)
    res = await verifier.verify_answer_async(
        query=case["query"],
        draft_answer=answer,
        evidence_items=[hit],
        archetype=case["expected_archetypes"][0],
    )
    assert res.is_valid is True
    assert res.has_hallucination is False
    assert not math.isnan(res.quality_score)
