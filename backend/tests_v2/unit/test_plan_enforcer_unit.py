"""Unit tests for plan enforcer guardrails and tool completeness.

Protects: REQ-F1, REQ-F2, REQ-F3 [Audit #2, #5].
"""

from __future__ import annotations

from app.agent.models import PlannedToolCall
from app.agent.plan_enforcer import (
    _apply_post_plan_guardrails,
    _build_comparative_tool_calls,
    _deduplicate_tool_calls,
    _enforce_direct_tool_completeness,
    _extract_clean_entity,
)


def test_deduplicate_tool_calls_drops_duplicate_calls_and_preserves_unique() -> None:
    """Protects REQ-F1: Duplicate tool calls with identical arguments are pruned."""
    calls = [
        PlannedToolCall(tool_name="hybrid_search", arguments={"query": "inflation", "newspaper": "The Pioneer"}),
        PlannedToolCall(tool_name="hybrid_search", arguments={"query": "inflation", "newspaper": "The Pioneer"}),
        PlannedToolCall(tool_name="hybrid_search", arguments={"query": "gdp", "newspaper": "The Pioneer"}),
    ]
    deduped = _deduplicate_tool_calls(calls)
    assert len(deduped) == 2
    assert deduped[0].arguments["query"] == "inflation"
    assert deduped[1].arguments["query"] == "gdp"


def test_extract_clean_entity_strips_conversational_prefixes_and_publications() -> None:
    """Protects REQ-F1: Entity queries strip conversational search wrappers."""
    cleaned1 = _extract_clean_entity("mentions of Narendra Modi in The Indian Express")
    assert "Narendra Modi" in cleaned1
    assert "Indian Express" not in cleaned1

    cleaned2 = _extract_clean_entity("everything about Elon Musk in Hindustan Times")
    assert "Elon Musk" in cleaned2
    assert "Hindustan Times" not in cleaned2


def test_enforce_direct_tool_completeness_injects_catalog_and_manifest_tools() -> None:
    """Protects REQ-F1, REQ-F3: Multi-newspaper queries inject symmetric SQL analytics tools."""
    calls = [PlannedToolCall(tool_name="hybrid_search", arguments={"query": "news"})]
    extracted = {
        "target_newspapers": ["The Pioneer", "Hindustan Times"],
        "issue_date": "2026-11-10",
    }
    _enforce_direct_tool_completeness(
        tool_calls=calls,
        query="compare Pioneer and HT on inflation",
        archetype="cross_newspaper_comparison",
        extracted=extracted,
        is_comparative=True,
    )
    tools = [c.tool_name for c in calls]
    assert "sql_analytics" in tools
    pubs = [c.arguments.get("newspaper_name") for c in calls if c.tool_name == "sql_analytics"]
    assert "The Pioneer" in pubs
    assert "Hindustan Times" in pubs


def test_enforce_direct_tool_completeness_propagates_page_exclusions() -> None:
    """Protects REQ-F2 [Audit #2]: Negative page exclusions propagate into retrieval tool calls."""
    calls = [PlannedToolCall(tool_name="hybrid_search", arguments={"query": "stories"})]
    extracted = {"exclude_pages": [6]}
    _enforce_direct_tool_completeness(
        tool_calls=calls,
        query="stories but not page 6",
        archetype="factual_lookup",
        extracted=extracted,
        is_comparative=False,
    )
    assert calls[0].arguments.get("exclude_pages") == [6]
    assert calls[0].arguments.get("exclude_page_filter") == "6"


def test_build_comparative_tool_calls_balances_multi_newspaper_targets() -> None:
    """Protects REQ-F3: Comparative multi-publication queries inject symmetric tool calls."""
    calls = _build_comparative_tool_calls(
        query="inflation",
        src_np="The Pioneer",
        comp_np="Hindustan Times",
        target_dt="2026-11-10",
        target_pages=[],
        category_filter=None,
        is_diff=False,
        is_shared=False,
    )
    pubs = [c.arguments.get("newspaper_name") for c in calls if "newspaper_name" in c.arguments]
    assert "The Pioneer" in pubs
    assert "Hindustan Times" in pubs


def test_apply_post_plan_guardrails_injects_entity_search_for_profile_queries() -> None:
    """Protects REQ-F1: Entity mentions in query trigger entity_search tool injection."""
    calls = [PlannedToolCall(tool_name="hybrid_search", arguments={"query": "news"})]
    extracted = {"newspaper_name": "The Indian Express"}
    guarded = _apply_post_plan_guardrails(
        tool_calls=calls,
        query="mentions of Narendra Modi in The Indian Express",
        extracted=extracted,
    )
    tools = [c.tool_name for c in guarded]
    assert "entity_search" in tools
    ent_call = next(c for c in guarded if c.tool_name == "entity_search")
    assert ent_call.arguments.get("entity_name") == "Narendra Modi"
