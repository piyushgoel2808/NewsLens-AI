"""Analytics and quality assessment router.

Provides endpoints for:
- Chunk quality evaluation (/api/analytics/chunk-quality)
"""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.event_clustering import (
    cluster_articles_into_events,
    get_common_events,
    get_top_events,
)
from app.core.security import require_api_auth
from app.evaluation.chunk_quality import evaluate_chunks_collection
from app.models.article import Article, ArticleChunk
from app.models.base import get_db
from app.models.newspaper import Issue

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/chunk-quality", summary="Evaluate chunk quality metrics and review status for an issue")
async def get_chunk_quality_metrics(
    issue_id: int = Query(..., description="Target issue ID to inspect"),
    db: AsyncSession = Depends(get_db),
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Retrieve aggregate and per-chunk quality metrics for an ingested issue."""
    # 1. Verify issue exists
    res = await db.execute(select(Issue).where(Issue.id == issue_id))
    issue = res.scalar_one_or_none()
    if not issue:
        raise HTTPException(status_code=404, detail=f"Issue {issue_id} not found")

    # 2. Fetch chunks belonging to this issue
    stmt = (
        select(ArticleChunk)
        .join(Article, Article.id == ArticleChunk.article_id)
        .where(Article.issue_id == issue_id)
        .order_by(ArticleChunk.article_id, ArticleChunk.chunk_index)
    )
    chunks_res = await db.execute(stmt)
    chunks = chunks_res.scalars().all()

    # 3. Evaluate collection quality
    report = evaluate_chunks_collection(chunks, issue_id=issue_id)
    return report.to_dict()


@router.get("/events/top", summary="Retrieve top events ranked by broadsheet diversity and article volume")
async def get_top_events_endpoint(
    start_date: date | None = Query(None, description="Start date filter"),
    end_date: date | None = Query(None, description="End date filter"),
    limit: int = Query(10, ge=1, le=50, description="Max events to return"),
    db: AsyncSession = Depends(get_db),
    _auth: str = Depends(require_api_auth),
) -> list[dict[str, Any]]:
    """Get top news events across all publications."""
    return await get_top_events(db, start_date=start_date, end_date=end_date, limit=limit)


@router.get("/events/common", summary="Retrieve events covered by at least two distinct broadsheets")
async def get_common_events_endpoint(
    start_date: date | None = Query(None, description="Start date filter"),
    end_date: date | None = Query(None, description="End date filter"),
    limit: int = Query(20, ge=1, le=50, description="Max events to return"),
    db: AsyncSession = Depends(get_db),
    _auth: str = Depends(require_api_auth),
) -> list[dict[str, Any]]:
    """Get common shared events covered across two or more broadsheets."""
    return await get_common_events(db, start_date=start_date, end_date=end_date, limit=limit)


@router.post("/events/cluster", summary="Trigger article clustering into events")
async def trigger_event_clustering_endpoint(
    issue_ids: list[int] | None = Query(None, description="Optional issue IDs to cluster"),
    threshold: float = Query(0.35, ge=0.1, le=0.9, description="Similarity threshold"),
    db: AsyncSession = Depends(get_db),
    _auth: str = Depends(require_api_auth),
) -> dict[str, Any]:
    """Execute clustering of broadsheet articles into coherent Event entities."""
    events = await cluster_articles_into_events(db, issue_ids=issue_ids, threshold=threshold)
    return {
        "status": "success",
        "events_created": len(events),
        "event_ids": [e.id for e in events],
    }
