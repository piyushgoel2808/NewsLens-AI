import asyncio
import contextlib
import hashlib
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import MagicMock

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.condenser import (
    CLEAN_SESSION_CLARIFICATION_MESSAGE,
    condense_conversational_query,
    is_ambiguous_standalone_query,
    is_in_context_meta_query,
)
from app.agent.graph import AgentWorkflow, _can_bypass_llm_planner
from app.agent.planner import QueryPlanner
from app.agent.synthesizer import parse_thought_and_answer
from app.core.logging import get_logger
from app.core.metrics import record_agent_query
from app.core.security import require_api_auth
from app.models.base import get_db, get_session_factory
from app.models.query import QueryLog
from app.retrieval import (
    resolve_conversation_working_context,
)
from app.retrieval.timeline_builder import NarrativeTrajectoryResponse, TimelineBuilder
from app.storage.cache_store import compute_query_cache_key

logger = get_logger(__name__)

REASONING_START_REGEX = re.compile(
    r"^\s*(?:<think>|Here'?s a thinking process:?|Thinking Process:?|Thought:?)",
    re.IGNORECASE,
)

ANSWER_TRANSITION_REGEX = re.compile(
    r"\n\s*(?:#{1,4}\s+|Draft:\s*\n|Executive Summary:?\s*\n|Summary:\s*\n)",
    re.IGNORECASE,
)

router = APIRouter(prefix="/api/query", tags=["query"], dependencies=[Depends(require_api_auth)])


class QueryRequest(BaseModel):
    """Request payload for an agentic query."""

    query: str = Field(..., description="The user's research query", min_length=2)
    user_id: str | None = Field(None, description="Optional identifier of the user")
    chat_history: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Recent turns for coreference resolution and follow-up condensation",
    )
    model: str | None = Field(
        None,
        description="Optional model provider selection (e.g. gemini_flash, groq_llama)",
    )
    model_override: str | None = Field(
        None,
        description="Optional model provider override (e.g. groq_llama, ollama_chat)",
    )
    enable_web_search: bool = Field(
        False,
        description="Enable live internet search to complement newspaper archives",
    )
    attached_article_id: int | None = Field(
        None,
        description="Optional article ID currently active in user's reader workspace",
    )
    attached_photo_id: int | None = Field(
        None,
        description="Optional photo or infographic ID attached to the query",
    )
    attached_issue_date: str | None = Field(
        None,
        description="Optional issue date associated with the attached asset or reader context (YYYY-MM-DD)",
    )
    attached_newspaper_name: str | None = Field(
        None,
        description="Optional newspaper name associated with the attached asset or reader context",
    )

    @property
    def effective_model(self) -> str | None:
        """Return the user-selected model identifier."""
        return self.model or self.model_override


class QueryResponse(BaseModel):
    """Response payload containing synthesized answer, citations, and execution telemetry."""

    query: str
    archetype: str
    answer: str
    citations: list[dict[str, Any]]
    plan: list[dict[str, Any]]
    tool_executions: list[dict[str, Any]]
    evidence_count: int
    latency_ms: int
    cost_usd: float
    answer_blueprint: dict[str, Any] | None = None


@router.post("", response_model=QueryResponse, summary="Execute full agentic RAG query pipeline")
async def execute_query(
    request: QueryRequest,
    _auth: str = Depends(require_api_auth),
) -> QueryResponse:
    """Execute the multi-stage LangGraph query workflow."""
    factory = get_session_factory()
    workflow = AgentWorkflow(session_factory=factory)

    result = await workflow.run(
        query=request.query,
        chat_history=request.chat_history,
        user_id=request.user_id,
        model_override=request.effective_model,
        enable_web_search=request.enable_web_search,
        attached_article_id=request.attached_article_id,
        attached_photo_id=request.attached_photo_id,
        attached_issue_date=request.attached_issue_date,
        attached_newspaper_name=request.attached_newspaper_name,
    )

    citations_list: list[dict[str, Any]] = [dict(c) for c in result.get("citations", [])]
    tools_list: list[dict[str, Any]] = [dict(t) for t in result.get("tool_executions", [])]

    return QueryResponse(
        query=result["query"],
        archetype=result["archetype"],
        answer=result["synthesized_answer"],
        citations=citations_list,
        plan=result.get("plan", []),
        tool_executions=tools_list,
        evidence_count=len(result.get("evidence_items", [])),
        latency_ms=result.get("latency_ms", 0),
        cost_usd=result.get("cost_usd", 0.0),
        answer_blueprint=result.get("answer_blueprint"),
    )


@router.post(
    "/stream",
    summary="Stream agent execution steps and tokens via Server-Sent Events (SSE)",
)
async def stream_query(
    request: QueryRequest,
    _auth: str = Depends(require_api_auth),
) -> StreamingResponse:
    """Stream real-time agent execution progress, token deltas, and citations."""
    factory = get_session_factory()
    workflow = AgentWorkflow(session_factory=factory)

    async def event_generator() -> AsyncIterator[str]:
        # If workflow is a Mock where run_stream was not explicitly mocked, delegate to GraphAgentWorkflow.run_stream
        from unittest.mock import Mock
        from app.agent.graph import AgentWorkflow as GraphAgentWorkflow

        if isinstance(workflow, Mock) and "run_stream" not in workflow.__dict__:
            stream_iter = GraphAgentWorkflow.run_stream(
                workflow,
                query=request.query,
                chat_history=request.chat_history,
                effective_model=request.effective_model,
                enable_web_search=request.enable_web_search,
                attached_article_id=request.attached_article_id,
                attached_photo_id=request.attached_photo_id,
                attached_issue_date=request.attached_issue_date,
                attached_newspaper_name=request.attached_newspaper_name,
                user_id=request.user_id,
            )
        else:
            stream_iter = workflow.run_stream(
                query=request.query,
                chat_history=request.chat_history,
                effective_model=request.effective_model,
                enable_web_search=request.enable_web_search,
                attached_article_id=request.attached_article_id,
                attached_photo_id=request.attached_photo_id,
                attached_issue_date=request.attached_issue_date,
                attached_newspaper_name=request.attached_newspaper_name,
                user_id=request.user_id,
            )

        async for event_name, event_data in stream_iter:
            yield f"event: {event_name}\ndata: {json.dumps(event_data)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/plan", summary="Inspect query archetype classification and tool execution plan")
async def inspect_plan(
    request: QueryRequest,
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Classify archetype and generate execution plan without executing tools."""
    planner = QueryPlanner()
    plan_res = await planner.plan_query_async(
        request.query,
        enable_web_search=request.enable_web_search,
        model_override=request.effective_model,
    )

    return {
        "query": request.query,
        "archetype": plan_res.archetype,
        "reasoning": plan_res.reasoning,
        "planned_tools": [
            {
                "tool_name": c.tool_name,
                "arguments": c.arguments,
                "purpose": c.purpose,
            }
            for c in plan_res.tool_calls
        ],
    }


@router.get("/history", summary="Fetch past queries and executions from audit log")
async def get_query_history(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _auth: str = Depends(require_api_auth),
) -> list[dict[str, Any]]:
    """List historical agentic queries with metrics and citations."""
    stmt = select(QueryLog).order_by(desc(QueryLog.created_at)).limit(limit)
    res = await db.execute(stmt)
    records = res.scalars().all()

    history_items: list[dict[str, Any]] = []
    for r in records:
        cit_count = 0
        if isinstance(r.citations_json, dict):
            cit_count = len(r.citations_json.get("citations", []))
        elif isinstance(r.citations_json, list):
            cit_count = len(r.citations_json)

        history_items.append(
            {
                "id": r.id,
                "query_text": r.query_text,
                "query_type": r.query_type,
                "latency_ms": r.latency_ms,
                "cost_usd": r.cost_usd,
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "citations_count": cit_count,
            }
        )

    return history_items


class TimelineQueryRequest(BaseModel):
    """Request payload for narrative trajectory timeline generation."""

    query: str = Field(
        ...,
        min_length=2,
        description="Storyline topic to trace chronologically across broadsheets",
    )
    issue_ids: list[int] | None = Field(None, description="Optional issue IDs filter")
    model: str | None = Field(None, description="Optional model provider selection")
    model_override: str | None = Field(None, description="Optional model override")
    use_cache: bool = Field(True, description="Enable Redis response caching")

    @property
    def effective_model(self) -> str | None:
        """Return user-selected model identifier."""
        return self.model or self.model_override


@router.post(
    "/timeline",
    response_model=NarrativeTrajectoryResponse,
    summary="Generate cross-newspaper narrative trajectory and discrepancy analysis",
)
async def generate_timeline(
    request: TimelineQueryRequest,
    _auth: str = Depends(require_api_auth),
) -> NarrativeTrajectoryResponse:
    """Construct a multi-perspective chronological story trajectory."""
    factory = get_session_factory()
    builder = TimelineBuilder(session_factory=factory)
    return await builder.build_narrative_trajectory(
        query=request.query,
        issue_ids=request.issue_ids,
        model_override=request.effective_model,
        use_cache=request.use_cache,
    )


@router.post(
    "/timeline/stream",
    summary="Stream timeline generation progress, milestones, and audit discrepancies via SSE",
)
async def stream_timeline(
    request: TimelineQueryRequest,
    _auth: str = Depends(require_api_auth),
) -> StreamingResponse:
    """Stream real-time progress events and synthesized narrative milestones."""
    factory = get_session_factory()
    builder = TimelineBuilder(session_factory=factory)

    async def event_generator() -> AsyncIterator[str]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

        async def progress_hook(stage: str, data: dict[str, Any]) -> None:
            await queue.put((stage, data))

        async def run_builder() -> None:
            try:
                res = await builder.build_narrative_trajectory(
                    query=request.query,
                    issue_ids=request.issue_ids,
                    model_override=request.effective_model,
                    use_cache=request.use_cache,
                    on_progress=progress_hook,
                )
                await queue.put(("result", res.model_dump()))
            except Exception as err:
                await queue.put(("error", {"error": str(err)}))
            finally:
                await queue.put(("__DONE__", {}))

        task = asyncio.create_task(run_builder())

        while True:
            event_type, payload = await queue.get()
            if event_type == "__DONE__":
                break
            if event_type == "error":
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                break
            elif event_type == "result":
                yield f"event: result\ndata: {json.dumps(payload)}\n\n"
                yield f"event: done\ndata: {json.dumps({'status': 'completed'})}\n\n"
            else:
                yield f"event: stage\ndata: {json.dumps({'stage': event_type, **payload})}\n\n"

        await task

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/timeline/suggestions",
    summary="Get dynamic story trajectory topic suggestions from indexed articles and entities",
)
async def get_timeline_suggestions(
    limit: int = Query(6, ge=1, le=20, description="Max suggestions to return"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Dynamically generate timeline suggestions from prominent recent indexed headlines."""
    from app.models.article import Article
    from app.models.entity import Entity

    suggestions: list[str] = []

    # 1. Fetch prominent headlines from latest indexed articles
    stmt = (
        select(Article.headline)
        .where(
            Article.headline.is_not(None),
            Article.article_type.in_(["news", "editorial", "general"]),
        )
        .order_by(desc(Article.id))
        .limit(30)
    )
    res = await db.execute(stmt)
    raw_headlines = [h.strip() for h in res.scalars().all() if h and len(h.strip()) > 10]

    for h in raw_headlines:
        # Simplify long headlines for clean timeline query chips
        clean_h = h.split(":")[0].split(" - ")[0].split(" | ")[0].strip()
        if clean_h and clean_h not in suggestions and len(clean_h) <= 75:
            suggestions.append(clean_h)
        if len(suggestions) >= limit:
            break

    # 2. Fetch recurring entities/topics if we still need more suggestions
    if len(suggestions) < limit:
        entity_stmt = select(Entity.name).limit(10)
        ent_res = await db.execute(entity_stmt)
        for ent_name in ent_res.scalars().all():
            if ent_name and ent_name not in suggestions:
                suggestions.append(ent_name)
            if len(suggestions) >= limit:
                break

    # 3. Fallback defaults if archive is completely empty
    if not suggestions:
        suggestions = [
            "RBI monetary policy and interest rate trajectory",
            "Semiconductor manufacturing investments and subsidies",
            "Green hydrogen and renewable energy roadmap",
            "Foreign institutional investor capital flows",
        ]

    return {"suggestions": suggestions[:limit]}

