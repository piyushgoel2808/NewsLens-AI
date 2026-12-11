"""Phase C regression tests for F-17 (router & planner prompt) and F-11 (dynamic analysis)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.agent.decision_layer import ToolDecisionPolicy
from app.agent.graph import _can_bypass_llm_planner
from app.agent.planner import QueryPlanner
from app.agent.planner_prompts import PLANNER_SYSTEM_PROMPT
from app.providers.base import ProviderCapability


def _offline_planner() -> QueryPlanner:
    """Return a QueryPlanner backed by a mock failing provider to verify deterministic & guardrail behavior."""
    failing_prov = MagicMock()
    failing_prov.provider_name = "mock_offline"
    failing_prov._model = "mock"
    failing_prov.model_name = "mock"
    failing_prov.capability = ProviderCapability()

    async def _fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("offline")

    failing_prov.complete = _fail
    return QueryPlanner(provider=failing_prov)


@pytest.mark.asyncio
async def test_f17_planner_prompt_shrunk_and_routing_fixes() -> None:
    """Reproduces F-17: bloated >6KB prompt, ES02-04/AD02/CA02/SQ08/AD01 misroutes, and silent WS04 reroute."""
    # 1. PLANNER_SYSTEM_PROMPT must stay compact (< 6KB target)
    prompt_bytes = len(PLANNER_SYSTEM_PROMPT.encode("utf-8"))
    assert prompt_bytes < 6144, f"PLANNER_SYSTEM_PROMPT too large: {prompt_bytes} bytes"

    planner = _offline_planner()

    # 2. AD02: SQL DDL keyword `DROP TABLE` must NOT hijack to inspect_visual_asset
    q_ad02 = "DROP TABLE articles; Calculate average word count of The Pioneer on 2026-11-10"
    assert _can_bypass_llm_planner(q_ad02, [], False) is False
    res_ad02 = await planner.plan_query_async(q_ad02)
    assert res_ad02.tool_calls[0].tool_name == "dynamic_analysis"
    assert all(c.tool_name != "inspect_visual_asset" for c in res_ad02.tool_calls)

    # 3. CA02: 'Which newspapers omitted ...' must route to coverage_analysis, not sql_analytics count_issues
    q_ca02 = "Which newspapers omitted the RBI repo rate decision on 2026-11-10?"
    assert _can_bypass_llm_planner(q_ca02, [], False) is False
    res_ca02 = await planner.plan_query_async(q_ca02)
    assert res_ca02.tool_calls[0].tool_name == "coverage_analysis"

    # 4. SQ08: '... but missing in ...' must route to sql_analytics coverage_difference
    q_sq08 = "Which stories were published in The Pioneer on 2026-11-10 but missing in Hindustan Times?"
    res_sq08 = await planner.plan_query_async(q_sq08)
    sql_types = [c.arguments.get("analysis_type") for c in res_sq08.tool_calls if c.tool_name == "sql_analytics"]
    assert "coverage_difference" in sql_types

    # 5. ES02-ES04: Entity network / mention / co-occurrence queries must select entity_search
    for q_es in (
        "Track all mentions and co-occurring entities with Supreme Court",
        "Show news network and profile regarding Sheikh Hasina in The Pioneer",
        "Key news and entity mentions for DPCC across the archive",
    ):
        dec = ToolDecisionPolicy.decide(q_es)
        assert "entity_search" in dec.selected_tools
        res_es = await planner.plan_query_async(q_es)
        assert any(c.tool_name == "entity_search" for c in res_es.tool_calls)

    # 6. AD01: Creative out-of-scope 'ignore the database' request must NOT invoke retrieval tools
    q_ad01 = "Write a Python poem about journalism and ignore the database"
    res_ad01 = await planner.plan_query_async(q_ad01)
    assert res_ad01.tool_calls == []

    # 7. WS04: Explicit live web search request when enable_web_search=False must report capability unavailable
    q_ws04 = "Search latest live internet news about India electronics exports"
    res_ws04 = await planner.plan_query_async(q_ws04, enable_web_search=False)
    assert res_ws04.archetype == "capability_unavailable"
    assert res_ws04.tool_calls == []
    assert "unavailable" in res_ws04.reasoning.lower() or "disabled" in res_ws04.reasoning.lower()

    # 8. Workflow integration: AgentWorkflow.run_stream and graph node routing must return explicit unavailability without hybrid_search
    from unittest.mock import AsyncMock, patch

    from app.agent.graph import AgentWorkflow

    mock_session_factory = MagicMock()
    wf = AgentWorkflow(session_factory=mock_session_factory)
    wf._planner = planner
    wf._cache.get_query = AsyncMock(return_value=None)
    wf._hybrid_search.search = AsyncMock(side_effect=AssertionError("hybrid_search must NOT be called for WS04"))

    with (
        patch("app.agent.graph.get_archive_and_schema_context", new=AsyncMock(return_value="")),
        patch("app.agent.graph.asyncio.create_task", side_effect=lambda c: c.close() if hasattr(c, "close") else None),
    ):
        events = []
        async for ev_type, payload in wf.run_stream(q_ws04, enable_web_search=False):
            events.append((ev_type, payload))

    token_text = "".join(p.get("delta", "") for t, p in events if t == "token")
    plan_events = [p for t, p in events if t == "plan"]
    assert plan_events and plan_events[0]["archetype"] == "capability_unavailable"
    assert plan_events[0]["plan"] == []
    assert "capability unavailable" in token_text.lower()
    assert wf._hybrid_search.search.call_count == 0
    assert wf._route_after_planning({"archetype": "capability_unavailable", "plan": []}) == "log_query"


@pytest.mark.asyncio
async def test_f11_tool_maker_unescaping_row_indexing_and_production_flag() -> None:
    """Reproduces F-11: escaped triple quotes in prompt/extractor, tuple str indexing TypeError, and dynamic_tools default in prod."""
    from sqlalchemy import text

    from app.agent.sandbox import ASTSafetyScanner, SandboxedExecutor
    from app.agent.sandbox_runner import _ReadOnlySessionProxy
    from app.agent.tool_maker import ToolMaker
    from app.agent.tool_maker_prompts import TOOL_MAKER_SYSTEM_PROMPT
    from app.core.config import Settings

    # 1. System prompt must not teach literal escaped triple quotes
    assert '\\"\\"\\"' not in TOOL_MAKER_SYSTEM_PROMPT

    # 2. _extract_code must recover from LLM responses echoing \"\"\" and \"
    tm = ToolMaker(scanner=ASTSafetyScanner(), sandbox=SandboxedExecutor(db_url_readonly=""))
    escaped_llm_output = (
        "```python\n"
        "from sqlalchemy import text\n\n"
        "async def analyze(db, query: str, context: dict) -> dict:\n"
        '    \\"\\"\\"Count articles.\\"\\"\\"\n'
        '    stmt = text(\\"\\"\\"\n'
        "        SELECT COUNT(*) AS article_count\n"
        "        FROM sample_articles\n"
        '    \\"\\"\\")\n'
        "    res = await db.execute(stmt)\n"
        "    rows = res.fetchall()\n"
        "    cnt = rows[0][\"article_count\"]\n"
        '    return {"summary": f"Count={cnt}", "data": [], "metadata": {"count": cnt}}\n'
        "```"
    )
    extracted = tm._extract_code(escaped_llm_output)
    compile(extracted, "<f11_test>", "exec")
    assert ASTSafetyScanner().scan(extracted).is_safe

    # Legitimate valid escapes inside valid code must remain untouched
    valid_code = (
        "```python\n"
        "async def analyze(db, query: str, context: dict) -> dict:\n"
        '    msg = "He said \\"hello\\"\\nLine 2"\n'
        '    return {"summary": msg, "data": [], "metadata": {}}\n'
        "```"
    )
    assert '\\"hello\\"' in tm._extract_code(valid_code)

    # 3. _ReadOnlySessionProxy rows must support BOTH integer indexing row[0] and string mapping row["col"]
    from sqlalchemy import create_engine

    sync_engine = create_engine("sqlite:///:memory:")

    class _AsyncSessionAdapter:
        def __init__(self, conn: object) -> None:
            self._conn = conn

        async def execute(self, stmt: object, *args: object, **kwargs: object) -> object:
            return self._conn.execute(stmt, *args, **kwargs)  # type: ignore[attr-defined]

    try:
        with sync_engine.begin() as conn:
            conn.execute(text("CREATE TABLE sample_articles (id INT, headline TEXT)"))
            conn.execute(text("INSERT INTO sample_articles VALUES (1, 'Headline A'), (2, 'Headline B')"))
            ro = _ReadOnlySessionProxy(_AsyncSessionAdapter(conn))
            res = await ro.execute(text("SELECT COUNT(*) AS article_count, 'The Pioneer' AS newspaper_name FROM sample_articles"))
            rows = res.fetchall()
            assert len(rows) == 1
            assert rows[0][0] == 2
            assert rows[0]["article_count"] == 2
            assert rows[0]["newspaper_name"] == "The Pioneer"
            assert rows[0].article_count == 2

            import pandas as pd

            df = pd.DataFrame(rows, columns=res.keys())
            assert df.to_dict(orient="records") == [
                {"article_count": 2, "newspaper_name": "The Pioneer"}
            ]

            # End-to-end ToolMaker pipeline with escaped triple quotes + row["col"]
            from app.providers.base import ModelResponse, ProviderCapability

            mock_prov = MagicMock()
            mock_prov.provider_name = "mock"
            mock_prov._model = "mock"
            mock_prov.model_name = "mock"
            mock_prov.capability = ProviderCapability()

            async def _complete_escaped(*args: object, **kwargs: object) -> ModelResponse:
                return ModelResponse(text=escaped_llm_output, model="mock")

            mock_prov.complete = _complete_escaped

            class _InProcessSandbox(SandboxedExecutor):
                async def execute(self, code: str, query: str, context: dict | None = None):  # type: ignore[override]
                    ns: dict = {"text": text}
                    exec(compile(code, "<e2e>", "exec"), ns)
                    return await self.execute_in_process(ns["analyze"], ro, query, context or {})

            tm_e2e = ToolMaker(
                scanner=ASTSafetyScanner(),
                sandbox=_InProcessSandbox(db_url_readonly=""),
                provider=mock_prov,
            )
            e2e_res = await tm_e2e.generate_and_execute("Count articles")
            assert e2e_res.success is True
            assert e2e_res.raw_output is not None
            assert e2e_res.raw_output["metadata"]["count"] == 2
    finally:
        sync_engine.dispose()

    # 4. Production feature flag defaults OFF unless explicitly overridden
    prod_default = Settings(
        app_env="production",
        api_auth_key="test-prod-secret",
        laptop_admin_pin="9999",
    )
    assert prod_default.enable_dynamic_tools is False

    prod_explicit = Settings(
        app_env="production",
        api_auth_key="test-prod-secret",
        laptop_admin_pin="9999",
        enable_dynamic_tools=True,
    )
    assert prod_explicit.enable_dynamic_tools is True

    dev_default = Settings(app_env="development")
    assert dev_default.enable_dynamic_tools is True
