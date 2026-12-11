"""Regression tests for Audit P0 Group 4 findings (F-12, F-15)."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import OperationalError

from app.agent import archive_context
from app.agent.answer_verifier import AnswerVerificationResult
from app.agent.evaluator import EvaluationVerdict
from app.agent.graph import AgentWorkflow
from app.agent.models import PlannedToolCall, PlanResult
from app.core.config import get_settings
from app.models.newspaper import Issue, Newspaper
from app.retrieval.coverage_analyzer import CoverageAnalyzer, CoverageStatus
from app.retrieval.hybrid_search import HybridSearchResult
from app.retrieval.reranker import CrossEncoderReranker, HeuristicReranker


@pytest.mark.asyncio
async def test_f12_single_hit_rerank_scores_candidate_instead_of_copying_rrf_to_coverage() -> None:
    """F-12: Single-hit retrieval must be genuinely scored, not tagged with raw RRF (~0.016) causing NOT_FOUND."""
    query = "Sheikh Hasina passport application Delhi"
    matching_cand = {
        "article_id": 103,
        "headline": "Sheikh Hasina applies for new passport at Bangladesh High Commission in Delhi",
        "snippet": "Former Bangladeshi prime minister Sheikh Hasina formally applied for a new passport in New Delhi.",
        "rrf_score": 0.01639,
        "prominence_score": 0.80,
    }
    irrelevant_cand = {
        "article_id": 204,
        "headline": "Heavy monsoon rain lashes coastal Karnataka districts",
        "snippet": "Meteorological department issued orange alert for coastal towns.",
        "rrf_score": 0.01639,
        "prominence_score": 0.20,
    }

    # 1. HeuristicReranker must score 1-candidate input instead of copying rrf_score into rerank_score.
    h_res = HeuristicReranker().rerank(query, [dict(matching_cand)], top_k=5)
    assert len(h_res) == 1
    assert h_res[0]["rerank_score"] >= 0.35

    # 2. CrossEncoderReranker in free-tier heuristic mode must evaluate single candidate (not short-circuit to 0.01639).
    rr = CrossEncoderReranker()
    with patch.object(get_settings(), "render_free_tier", True):
        ce_free_res = await rr.rerank(query, [dict(matching_cand)], top_k=5)
    assert ce_free_res[0]["rerank_score"] >= 0.35

    # 3. CrossEncoderReranker with a neural model must invoke model.predict for 1 candidate as well.
    fake_model = MagicMock()
    fake_model.predict.return_value = [3.2]
    rr_neural = CrossEncoderReranker(model=fake_model)
    with patch.object(get_settings(), "render_free_tier", False):
        ce_neural_res = await rr_neural.rerank(query, [dict(matching_cand)], top_k=5)
    fake_model.predict.assert_called_once()
    assert ce_neural_res[0]["rerank_score"] >= 0.9

    # 4. CoverageAnalyzer integration: completed issue + 1 hit must report COVERED, not NOT_FOUND.
    np_obj = Newspaper(id=1, name="The Pioneer")
    iss_obj = Issue(id=102, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 10), ingestion_status="completed")

    class SingleIssueSession:
        async def __aenter__(self) -> SingleIssueSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def execute(self, stmt: object) -> MagicMock:
            res = MagicMock()
            res.scalars.return_value.all.return_value = [iss_obj]
            return res

    class SingleHitHybrid:
        def __init__(self, reranker: CrossEncoderReranker, cand: dict[str, object]) -> None:
            self._rr = reranker
            self._cand = cand

        async def search(self, query: str, top_k: int = 5, filters: object = None, rerank: bool = True, query_vector: object = None) -> list[HybridSearchResult]:
            reranked = await self._rr.rerank(query, [dict(self._cand)], top_k=top_k)
            c = reranked[0]
            return [
                HybridSearchResult(
                    article_id=int(c["article_id"]),
                    headline=str(c["headline"]),
                    subheadline=None,
                    byline_author="ASHOKE RAJ",
                    section="World",
                    article_type="news",
                    prominence_score=float(c["prominence_score"]),
                    rrf_score=float(c["rrf_score"]),
                    vector_rank=1,
                    keyword_rank=None,
                    snippet=str(c["snippet"]),
                    newspaper_name="The Pioneer",
                    issue_date="2026-11-10",
                    pages=[1],
                    issue_id=102,
                    rerank_score=c.get("rerank_score"),
                )
            ]

    with patch.object(get_settings(), "render_free_tier", True):
        ca_covered = CoverageAnalyzer(
            session_factory=lambda: SingleIssueSession(),  # type: ignore[arg-type]
            hybrid_search_engine=SingleHitHybrid(CrossEncoderReranker(), matching_cand),  # type: ignore[arg-type]
        )
        rep_covered = await ca_covered.analyze_newspaper_coverage(
            np_obj,
            "Sheikh Hasina passport application Delhi",
            target_date="2026-11-10",
            query_vector=[0.1] * 8,
        )
    assert rep_covered.status == CoverageStatus.COVERED
    assert rep_covered.matched_article_ids == [103]
    assert rep_covered.top_score >= 0.35

    # Irrelevant 1-hit scored low by neural CrossEncoder must still stay NOT_FOUND (no false positives).
    low_model = MagicMock()
    low_model.predict.return_value = [-4.0]
    with patch.object(get_settings(), "render_free_tier", False):
        ca_not_found = CoverageAnalyzer(
            session_factory=lambda: SingleIssueSession(),  # type: ignore[arg-type]
            hybrid_search_engine=SingleHitHybrid(CrossEncoderReranker(model=low_model), irrelevant_cand),  # type: ignore[arg-type]
        )
        rep_not_found = await ca_not_found.analyze_newspaper_coverage(
            np_obj,
            "Sheikh Hasina passport application Delhi",
            target_date="2026-11-10",
            query_vector=[0.1] * 8,
        )
    assert rep_not_found.status == CoverageStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_f15_agent_workflow_degrades_gracefully_when_db_unavailable() -> None:
    """F-15: AgentWorkflow.run(), run_stream(), and _log_query_node must degrade gracefully when MySQL is unavailable."""

    class BrokenSessionFactory:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        def __call__(self) -> BrokenSessionFactory:
            return self

        async def __aenter__(self) -> object:
            raise self._exc

        async def __aexit__(self, *args: object) -> None:
            return None

    # Reset in-memory archive metadata cache so get_archive_and_schema_context hits BrokenSessionFactory,
    # and always clear the poison fallback cache entry on exit so subsequent tests are unaffected.
    archive_context._ARCHIVE_CACHE["cached_at"] = 0.0
    archive_context._ARCHIVE_CACHE["context_str"] = ""
    archive_context._ARCHIVE_CACHE["metadata"] = None

    try:
        wf = AgentWorkflow(session_factory=BrokenSessionFactory(ConnectionRefusedError("Simulated MySQL :3306 connection refused")))  # type: ignore[arg-type]

        # 1. Direct _log_query_node call must not crash on ConnectionRefusedError or OperationalError.
        await wf._log_query_node({"query": "How many articles are in Mint?"})  # type: ignore[typeddict-item]
        wf._session_factory = BrokenSessionFactory(  # type: ignore[assignment]
            OperationalError("SELECT 1", {}, ConnectionRefusedError("2003, Can't connect to MySQL server"))
        )
        await wf._log_query_node({"query": "How many articles are in Mint?"})  # type: ignore[typeddict-item]

        # Restore ConnectionRefusedError factory for full workflow run() and run_stream() verification.
        wf._session_factory = BrokenSessionFactory(ConnectionRefusedError("Simulated MySQL :3306 connection refused"))  # type: ignore[assignment]

        async def _fake_stream(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
            yield "Database archive is temporarily unavailable."

        with (
            patch.object(wf._cache, "get_query", new=AsyncMock(return_value=None)),
            patch.object(wf._cache, "set_query", new=AsyncMock(return_value=False)),
            patch.object(
                wf._planner,
                "plan_query_async",
                new=AsyncMock(
                    return_value=PlanResult(
                        archetype="statistical_analytics",
                        reasoning="count query",
                        tool_calls=[
                            PlannedToolCall(
                                tool_name="sql_analytics",
                                arguments={"analysis_type": "archive_summary", "newspaper_name": "Mint"},
                                purpose="count Mint articles",
                            )
                        ],
                    )
                ),
            ),
            patch.object(
                wf._evaluator,
                "evaluate_evidence_async",
                new=AsyncMock(
                    return_value=EvaluationVerdict(
                        is_sufficient=True,
                        quality_score=0.9,
                        recommended_action="proceed_to_synthesis",
                    )
                ),
            ),
            patch.object(
                wf._synthesizer,
                "synthesize",
                new=AsyncMock(return_value=("No database records could be retrieved because storage is offline.", [], 0.0)),
            ),
            patch.object(
                wf._verifier,
                "verify_answer_async",
                new=AsyncMock(return_value=AnswerVerificationResult(is_valid=True, recommended_action="accept")),
            ),
            patch.object(wf._synthesizer, "synthesize_stream", side_effect=_fake_stream),
        ):
            state = await wf.run(query="How many articles are in Mint?", attached_article_id=1)
            assert "temporarily" in state["synthesized_answer"] or "offline" in state["synthesized_answer"]

            events = [ev async for ev in wf.run_stream(query="How many articles are in Mint?")]
            event_names = [name for name, _ in events]
            assert "done" in event_names
    finally:
        archive_context._ARCHIVE_CACHE["cached_at"] = 0.0
        archive_context._ARCHIVE_CACHE["context_str"] = ""
        archive_context._ARCHIVE_CACHE["metadata"] = None

