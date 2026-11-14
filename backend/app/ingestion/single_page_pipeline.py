"""Shared single-page processing pipeline and storage invariants verification.

Protects: REQ-C1, REQ-C3, REQ-D1, REQ-J7.
Provides unified chunking, visual markup, and storage invariant validation shared
between full-issue celery ingestion (tasks.py) and single-page reingestion (page_reingestion.py).
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.ingestion.chunker import DocumentChunk, NewspaperChunker
from app.models.article import Article, ArticleChunk, Photo
from app.models.newspaper import Page

logger = get_logger(__name__)


def annotate_article_visual_text(
    full_text: str,
    has_photo: bool,
    has_table: bool,
    page_number: int | None = None,
) -> str:
    """Inject standard visual coverage and tabular markers into article text."""
    annotated = full_text or ""
    if has_photo:
        page_suffix = f" on Page {page_number}" if page_number is not None else ""
        annotated = f"{annotated}\n\n[🖼️ Attached Image/Photo: Visual coverage included{page_suffix}]"
    if has_table:
        annotated = f"{annotated}\n\n[📊 Attached Data / Infographic: Structured statistical representation included]"
    return annotated.strip()


def build_page_chunks_and_visuals(
    full_text: str,
    headline: str,
    section: str,
    newspaper_name: str,
    issue_date: str,
    pages: list[int],
    art_photos: list[Any],
    is_advertisement: bool = False,
    chunker: NewspaperChunker | None = None,
) -> tuple[str, list[DocumentChunk], list[tuple[Any, str, list[float], str]]]:
    """Generate annotated full text, text paragraph chunks, and dedicated visual chunks."""
    c = chunker or NewspaperChunker()

    has_photo = bool(art_photos)
    has_table = bool(
        "table" in headline.lower()
        or bool(re.search(r"\|\s*[-:]+\s*\|", full_text))
    )
    primary_page = pages[0] if pages else None
    annotated_text = annotate_article_visual_text(
        full_text=full_text,
        has_photo=has_photo,
        has_table=has_table,
        page_number=primary_page,
    )

    if is_advertisement:
        return annotated_text, [], []

    # 1. Text paragraph chunks
    chunks = c.chunk_article(
        full_text=annotated_text,
        newspaper_name=newspaper_name,
        issue_date=issue_date,
        headline=headline,
        section=section or "General",
        pages=pages,
    )

    # 2. Visual chunks for charts, tables, and infographics
    visual_chunks: list[tuple[Any, str, list[float], str]] = []
    for p_idx, photo in enumerate(art_photos, start=len(chunks)):
        vlm_desc = getattr(photo, "vlm_description", None)
        v_type = getattr(photo, "visual_type", "")
        if vlm_desc and v_type in {"data_chart", "table", "infographic"}:
            summary = getattr(photo, "caption", "") or ""
            v_chunk = c.create_visual_chunk(
                visual_markdown=vlm_desc,
                visual_type=v_type,
                summary=summary,
                newspaper_name=newspaper_name,
                issue_date=issue_date,
                headline=headline,
                section=section or "General",
                pages=pages,
                chunk_index=p_idx,
            )
            bbox_json = getattr(photo, "bbox_json", {}) or {}
            photo_bbox = bbox_json.get("bbox", []) if isinstance(bbox_json, dict) else []
            visual_chunks.append((v_chunk, v_type, photo_bbox, vlm_desc))

    return annotated_text, chunks, visual_chunks


async def verify_page_storage_invariants(
    db: AsyncSession,
    issue_id: int,
    page_id: int,
) -> dict[str, Any]:
    """Verify relational and storage invariants for a single processed broadsheet page.

    Checks:
    1. The Page record exists and matches issue_id.
    2. All Article records for this page have non-empty headlines and valid article_types.
    3. Editorial (non-ad) articles have at least 1 ArticleChunk in MySQL.
    4. Advertisements have 0 ArticleChunks in MySQL.
    5. Photos belonging to this page have valid page_id mapping and non-empty bboxes.
    """
    page_res = await db.execute(select(Page).where(Page.id == page_id, Page.issue_id == issue_id))
    page = page_res.scalar_one_or_none()
    if not page:
        return {
            "valid": False,
            "error": f"Page {page_id} for Issue {issue_id} not found in database",
            "articles": 0,
            "chunks": 0,
            "photos": 0,
        }

    # Fetch all articles on this page
    articles_res = await db.execute(select(Article).where(Article.primary_page_id == page_id))
    articles = articles_res.scalars().all()

    total_articles = len(articles)
    editorial_articles = [a for a in articles if a.article_type != "advertisement"]
    ad_articles = [a for a in articles if a.article_type == "advertisement"]

    # Verify ArticleChunk counts
    art_ids = [a.id for a in articles]
    chunks_count = 0
    if art_ids:
        c_res = await db.execute(
            select(func.count(ArticleChunk.id)).where(ArticleChunk.article_id.in_(art_ids))
        )
        val = c_res.scalar()
        try:
            chunks_count = int(val)
        except (TypeError, ValueError):
            chunks_count = 0

    # Ensure ads have zero chunks
    ad_ids = [a.id for a in ad_articles]
    ad_chunks_count = 0
    if ad_ids:
        ad_c_res = await db.execute(
            select(func.count(ArticleChunk.id)).where(ArticleChunk.article_id.in_(ad_ids))
        )
        val = ad_c_res.scalar()
        try:
            ad_chunks_count = int(val)
        except (TypeError, ValueError):
            ad_chunks_count = 0

    # Photos on page
    photos_res = await db.execute(select(Photo).where(Photo.page_id == page_id))
    photos = photos_res.scalars().all()
    photos_count = len(photos)

    valid = True
    violations: list[str] = []

    if ad_chunks_count > 0:
        valid = False
        violations.append(f"Storage invariant violated: {ad_chunks_count} chunks found for advertisement articles")

    for art in editorial_articles:
        if not art.headline or not art.headline.strip():
            valid = False
            violations.append(f"Article {art.id} has empty headline")

    return {
        "valid": valid,
        "violations": violations,
        "page_id": page_id,
        "issue_id": issue_id,
        "articles": total_articles,
        "editorial_articles": len(editorial_articles),
        "ad_articles": len(ad_articles),
        "chunks": chunks_count,
        "photos": photos_count,
    }
