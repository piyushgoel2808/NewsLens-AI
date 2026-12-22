"""Component tests for Agent Evaluation, Provider Cascade, Synthesis & FastAPI Contracts (REQ-G2..REQ-G5, REQ-I2, REQ-I5)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.evaluator import EvidenceEvaluator
from app.agent.synthesizer import AnswerSynthesizer
from app.agent.tool_critic import ToolCritic
from app.api.main import create_app
from app.providers.base import Message, ProviderError
from app.providers.cascade import CascadeChatProvider
from app.providers.openrouter_provider import KeyRotator
from tests_v2.fakes import FakeChatProvider

pytestmark = pytest.mark.component


@pytest.mark.asyncio
async def test_provider_cascade_failover_and_openrouter_key_rotator_cooldown() -> None:
    """Protects REQ-G5: CascadeChatProvider fails over when primary provider errors, and KeyRotator cools down rate-limited keys."""
    primary = FakeChatProvider(
        responses=[ProviderError("Primary provider 503 timeout")],
        provider_name="primary_failing",
    )
    backup = FakeChatProvider(
        responses=["Backup provider succeeded with verified answer."],
        provider_name="secondary_healthy",
    )
    cascade = CascadeChatProvider(providers=[primary, backup])
    resp = await cascade.complete([Message(role="user", content="Summarize page 1")])
    assert "Backup provider succeeded" in resp.text
    assert len(primary.calls) == 1 and len(backup.calls) == 1

    rotator = KeyRotator(["key_a", "key_b"])
    first_key, _idx1 = await rotator.get_next_key()
    assert first_key == "key_a"
    await rotator.mark_rate_limited("key_a", cooldown_seconds=60.0)
    second_key, _idx2 = await rotator.get_next_key()
    assert second_key == "key_b"


def test_evaluator_and_tool_critic_audit_evidence_gaps_and_reject_invalid_outputs() -> None:
    """Protects REQ-G2, REQ-G5: EvidenceEvaluator detects missing comparison newspaper evidence and ToolCritic rejects NaN/empty dynamic tool outputs."""
    evaluator = EvidenceEvaluator(entity_search=MagicMock(), web_search=MagicMock())
    partial_evidence = [
        {
            "source_tool": "hybrid_search",
            "article_id": 1,
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "headline": "Pioneer Inflation Story",
            "snippet": "Inflation stood at 5.4 percent.",
        }
    ]
    state = {
        "query": "Compare how The Pioneer and Hindustan Times covered inflation on 2026-11-10",
        "archetype": "cross_newspaper_comparison",
    }
    verdict = evaluator.audit_evidence_sufficiency(
        evidence=partial_evidence,
        state=state,  # type: ignore[arg-type]
    )
    assert verdict.is_sufficient is False
    assert "Hindustan Times" in str(verdict.to_dict())

    critic = ToolCritic()
    bad_nan_result = {
        "summary": "Calculated average inflation: NaN%",
        "data": [{"val": float("nan")}],
        "metadata": {},
    }
    scorecard = critic.evaluate(
        code="async def analyze(db, query, context): return {}",
        raw_output=bad_nan_result,
        query="Calculate average inflation",
        context={},
    )
    assert scorecard.is_acceptable is False


@pytest.mark.asyncio
async def test_synthesizer_generates_grounded_response_with_citations() -> None:
    """Protects REQ-G3, REQ-G4: AnswerSynthesizer strips <think> traces, synthesizes evidence, and extracts structured citations."""
    fake_llm = FakeChatProvider(
        responses=[
            "<think>Checking evidence from The Pioneer Page 1...</think>\n\n"
            "According to the report, solar capacity rose 24 percent in Q3 [The Pioneer, 2026-11-10, Page 1]."
        ]
    )
    synthesizer = AnswerSynthesizer(provider=fake_llm)
    evidence = [
        {
            "source_tool": "hybrid_search",
            "article_id": 301,
            "issue_id": 10,
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "headline": "Solar Capacity Surges 24 Percent",
            "page_number": 1,
            "pages": [1],
            "snippet": "Solar capacity rose 24 percent in Q3 across northern states.",
            "bboxes": [{"page_number": 1, "bbox": [40, 100, 280, 400]}],
        }
    ]
    with patch.object(synthesizer, "_get_provider_candidates", return_value=[fake_llm]):
        answer_text, citations, _cost = await synthesizer.synthesize(
            query="How much did solar capacity rise?",
            archetype="factual_lookup",
            evidence_items=evidence,
        )
    assert "<think>" not in answer_text
    assert "24 percent" in answer_text
    assert len(citations) >= 1
    cit = citations[0]
    art_id = cit["article_id"] if isinstance(cit, dict) else cit.article_id
    assert art_id == 301


@pytest.mark.asyncio
async def test_health_and_settings_model_binding_api_contracts() -> None:
    """Protects REQ-I5, REQ-J6: /health reports service status and /api/settings/model-bindings supports GET, valid PUT, invalid 400 rejection, and POST reset."""
    app = create_app()
    transport = ASGITransport(app=app)

    with (
        patch("app.api.routers.health._check_mysql", new_callable=AsyncMock, return_value={"status": "up"}),
        patch("app.api.routers.health._check_qdrant", new_callable=AsyncMock, return_value={"status": "up"}),
        patch("app.api.routers.health._check_minio", new_callable=AsyncMock, return_value={"status": "up"}),
        patch("app.api.routers.health._check_redis", new_callable=AsyncMock, return_value={"status": "down", "error": "unreachable"}),
    ):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            h_resp = await client.get("/health")
            assert h_resp.status_code == 200
            h_json = h_resp.json()
            assert h_json["status"] == "degraded"
            assert "dependencies" in h_json

            get_b = await client.get("/api/settings/model-bindings")
            assert get_b.status_code == 200
            assert "task_bindings" in get_b.json()

            put_ok = await client.put(
                "/api/settings/model-bindings",
                json={"task_bindings": {"query_planner": "gemini_flash"}},
            )
            assert put_ok.status_code == 200
            assert put_ok.json()["task_bindings"]["query_planner"] == "gemini_flash"

            put_bad = await client.put(
                "/api/settings/model-bindings",
                json={"task_bindings": {"query_planner": "non_existent_provider_999"}},
            )
            assert put_bad.status_code == 400

            reset_resp = await client.post("/api/settings/model-bindings/reset")
            assert reset_resp.status_code == 200


@pytest.mark.asyncio
async def test_query_stream_sse_contract_emits_stage_tokens_citations_and_done() -> None:
    """Protects REQ-G4, REQ-I2: POST /api/query/stream streams well-formed SSE events (stage, plan, token, citations, done)."""
    app = create_app()
    transport = ASGITransport(app=app)

    mock_wf = MagicMock()
    mock_wf._cache.get_query = AsyncMock(
        return_value={
            "synthesized_answer": "RBI held the benchmark repo rate at 6.5% [The Pioneer, 2026-11-10, Page 1].",
            "archetype": "factual_lookup",
            "plan": [{"tool_name": "hybrid_search", "arguments": {"query": "RBI repo rate"}}],
            "citations": [
                {
                    "article_id": 101,
                    "issue_id": 1,
                    "newspaper_name": "The Pioneer",
                    "issue_date": "2026-11-10",
                    "page_number": 1,
                    "headline": "RBI Repo Rate Decision",
                    "bboxes": [],
                }
            ],
            "cost_usd": 0.0001,
        }
    )

    from app.agent.graph import AgentWorkflow

    mock_wf.run_stream = lambda **kw: AgentWorkflow.run_stream(mock_wf, **kw)
    with patch("app.api.routers.query.AgentWorkflow", return_value=mock_wf):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/query/stream",
                json={"query": "What did RBI decide on the repo rate in The Pioneer on 2026-11-10?"},
            )
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")
            body = resp.text
            assert "event: stage" in body
            assert "event: plan" in body
            assert "RBI held the benchmark repo rate" in body
            assert "event: citations" in body
            assert "event: done" in body
