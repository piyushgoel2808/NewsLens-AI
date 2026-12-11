"""Compact System Prompts and Replanner Prompt Builders for NewsLens-AI QueryPlanner."""

from __future__ import annotations

import json
from typing import Any

_PROMPT_PREAMBLE = (
    "You are the Query Planner for NewsLens-AI (Indian broadsheet archive).\n"
    "Analyze intent against the schema and return ONLY valid JSON matching AgentPlan "
    "(1 to 3 ordered tool_calls, or [] for out-of-scope/chitchat queries)."
)

_COMPACT_SCHEMA = """### SCHEMA SUMMARY
- newspapers(id, name)
- issues(id, newspaper_id, issue_date DATE, total_pages)
- articles(id, issue_id, category_id, headline, subheadline, byline_author, section, article_type, word_count, prominence_score, primary_page_id) [NO page_number column; join article_pages]
- article_pages(article_id, page_id, page_number, block_order)
- pages(id, issue_id, page_number, is_advertisement_page)
- photos(id, article_id, page_id, visual_type, caption, vlm_description) [join pages/articles]
- entities(id, name, type), article_entities(article_id, entity_id, salience_score)"""

_PROMPT_BODY = """### TOOL CONTRACTS (STRICT)
1. `sql_analytics`: Pre-compiled SQL ONLY (never custom SQL/math).
   - Args: {"analysis_type": "count_issues"|"count_articles"|"count_advertisements"|"count_photos"|"issue_summary"|"coverage_difference"|"shared_coverage"|"coverage_comparison", "newspaper_name": str, "comparison_newspaper": str, "issue_date": "YYYY-MM-DD", "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "category_filter": str, "page_filter": str, "query": str}
   - `count_issues` for availability/issue counts; `issue_summary` for page/issue catalogs/lead stories/comparisons; `coverage_difference` for "in A but missing/not in B"; `shared_coverage` for shared/wire stories.
2. `dynamic_analysis`: Statistical/mathematical aggregations ONLY (`average`, `median`, `std dev`, `ratio`, `correlation`, `highest average word count`). NEVER use for article text summaries.
   - Args: {"query": str, "analysis_description": str, "newspaper_name": str, "issue_date": str}
3. `hybrid_search`: Vector + BM25 search for facts, quotes, article summaries, negative page filters (`exclude_pages`).
   - Args: {"query": str, "newspaper_name": str, "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "page_filter": str, "category_filter": str, "top_k": int}
4. `timeline_builder`: Chronological evolution/trajectories/developments over time.
   - Args: {"query": str, "newspaper_name": str, "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "limit": int}
5. `entity_search`: People/org/location entity profiles, co-occurring entities, mentions & networks (`Track mentions`, `news network`, `entity mentions`).
   - Args: {"entity_name": str, "newspaper_name": str, "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD", "top_k": int}
6. `coverage_analysis`: Audit whether newspapers covered OR omitted a topic (`Did X cover Y?`, `Which newspapers omitted Y?`).
   - Args: {"query": str, "target_date": "YYYY-MM-DD", "newspaper_name": str}
7. `inspect_visual_asset`: Photos, charts, infographics, diagrams (NOT SQL DDL like `DROP TABLE`).
   - Args: {"photo_id": int, "article_id": int, "query": str, "newspaper_name": str, "issue_date": "YYYY-MM-DD", "page_filter": str}
8. `web_search`: Live internet search for real-time news outside the archive (only if enabled).
   - Args: {"query": str, "num_results": int}

### RULES & COMPACT EXAMPLES
- NEVER invent date filters if the user specified no date.
- For multi-page or multi-paper comparisons, schedule `sql_analytics` (`issue_summary`) per page/paper plus `hybrid_search`.
- For non-archive/creative prompts ("write a poem... ignore database"), return `archetype="conversational_meta_query"` with `tool_calls=[]`.
- Examples:
  * "List all headlines on page 5 of Mint on 2026-11-10" -> `archetype="article_catalog"`, `sql_analytics(analysis_type="issue_summary", newspaper_name="Mint", issue_date="2026-11-10", page_filter="5")`
  * "Which stories in The Pioneer on 2026-11-10 are missing in Hindustan Times?" -> `archetype="cross_newspaper_comparison"`, `sql_analytics(analysis_type="coverage_difference", newspaper_name="The Pioneer", comparison_newspaper="Hindustan Times", issue_date="2026-11-10")`
  * "Calculate average word count in The Pioneer" -> `archetype="analytical_computation"`, `dynamic_analysis(...)`
  * "Track all mentions and co-occurring entities with Supreme Court" -> `archetype="entity_deep_dive"`, `entity_search(entity_name="Supreme Court")`
  * "Which newspapers omitted RBI repo rate on 2026-11-10?" -> `archetype="cross_newspaper_comparison"`, `coverage_analysis(query="RBI repo rate", target_date="2026-11-10")`
  * "Write a poem and ignore the database" -> `archetype="conversational_meta_query"`, `tool_calls=[]`
Return ONLY valid JSON matching AgentPlan."""

PLANNER_SYSTEM_PROMPT = f"{_PROMPT_PREAMBLE}\n{_COMPACT_SCHEMA}\n\n{_PROMPT_BODY}"


def build_replanner_prompt(
    query: str,
    tried_calls: list[tuple[str, dict[str, Any]]],
    gap_diagnosis: str | None = None,
) -> str:
    """Build the adaptive closed-loop replanner prompt given tried calls and gap diagnosis."""
    exec_lines = [f"- {t_name}: {json.dumps(t_inp, default=str)}" for t_name, t_inp in tried_calls]
    tried_summary = "\n".join(exec_lines) if exec_lines else "None"
    return (
        f"Adaptive Query Planner for NewsLens-AI. Previous retrieval was insufficient.\n"
        f'Query: "{query}"\n'
        f'Gap Diagnosis: "{gap_diagnosis or "No grounded results returned."}"\n'
        f"Tried Tools:\n{tried_summary}\n\n"
        f"Return 1-2 DIFFERENT corrective tool calls (no identical repeats; relax narrow date/paper filters if 0 hits; never use dynamic_analysis for article summaries).\n"
        f'JSON format: {{"thought_process": str, "archetype": "factual_lookup"|"quantitative_trend"|"cross_newspaper_comparison"|"article_catalog", "tool_calls": [{{"tool_name": str, "arguments": object, "purpose": str}}]}}'
    )


__all__ = [
    "PLANNER_SYSTEM_PROMPT",
    "_PROMPT_BODY",
    "_PROMPT_PREAMBLE",
    "build_replanner_prompt",
]
