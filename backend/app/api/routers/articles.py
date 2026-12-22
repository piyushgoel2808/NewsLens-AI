"""FastAPI router for Article queries and inspection."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import get_logger
from app.core.security import build_signed_media_url, require_api_auth, require_media_auth
from app.models.article import Article
from app.models.base import get_db
from app.models.newspaper import Issue

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["articles"], dependencies=[Depends(require_api_auth)])
media_router = APIRouter(prefix="/api", tags=["media"], dependencies=[Depends(require_media_auth)])


@router.get("/articles/{article_id}", summary="Get detailed article with photos, tables, and pages")
async def get_article_details(
    article_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Retrieve full article text, metadata, page bounding boxes, and media assets."""
    stmt = (
        select(Article)
        .where(Article.id == article_id)
        .options(
            selectinload(Article.category),
            selectinload(Article.article_pages),
            selectinload(Article.photos),
            selectinload(Article.tables),
            selectinload(Article.chunks),
            selectinload(Article.issue).selectinload(Issue.newspaper),
        )
    )
    res = await db.execute(stmt)
    article = res.scalar_one_or_none()
    if not article:
        raise HTTPException(status_code=404, detail=f"Article {article_id} not found.")

    chunks_data = [
        {
            "id": c.id,
            "chunk_index": c.chunk_index,
            "text": c.text,
            "token_count": c.token_count,
            "embedding_vector_id": c.embedding_vector_id,
        }
        for c in sorted(article.chunks, key=lambda x: x.chunk_index)
    ]

    page_id_to_num = {ap.page_id: ap.page_number for ap in article.article_pages}

    return {
        "id": article.id,
        "issue_id": article.issue_id,
        "newspaper_name": (
            article.issue.newspaper.name if article.issue and article.issue.newspaper else "Unknown"
        ),
        "issue_date": str(article.issue.issue_date) if article.issue else "",
        "primary_page_id": article.primary_page_id,
        "headline": article.headline or "Untitled",
        "subheadline": article.subheadline,
        "byline_author": article.byline_author,
        "section": article.section,
        "category": article.category.name if article.category else article.section,
        "is_front_page": article.is_front_page,
        "article_type": article.article_type,
        "language": article.language,
        "prominence_score": article.prominence_score,
        "word_count": article.word_count,
        "summary": article.summary,
        "full_text": article.full_text,
        "pages": [
            {
                "page_id": ap.page_id,
                "page_number": ap.page_number,
                "bbox_json": ap.bbox_json,
                "block_order": ap.block_order,
            }
            for ap in sorted(article.article_pages, key=lambda x: x.block_order)
        ],
        "chunks": chunks_data,
        "photos": [
            {
                "id": ph.id,
                "caption": ph.caption,
                "vlm_description": ph.vlm_description,
                "visual_type": ph.visual_type,
                "object_key": ph.object_key,
                "bbox_json": ph.bbox_json,
                "page_id": ph.page_id,
                "page_number": page_id_to_num.get(ph.page_id),
                "image_url": build_signed_media_url(f"/api/photos/{ph.id}/image"),
            }
            for ph in article.photos
        ],
        "tables": [
            {
                "id": tb.id,
                "object_key": tb.object_key,
                "extracted_json": tb.extracted_json,
                "bbox_json": tb.bbox_json,
            }
            for tb in article.tables
        ],
    }


@media_router.get("/photos/{photo_id}/image", summary="Stream cropped article photo from MinIO")
async def get_photo_image(
    photo_id: int,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Stream cropped article image/photo PNG from MinIO object storage."""
    import io

    from app.core.config import get_settings
    from app.models.article import Photo
    from app.storage import get_object_store

    stmt = select(Photo).where(Photo.id == photo_id)
    res = await db.execute(stmt)
    photo = res.scalar_one_or_none()

    if not photo or not photo.object_key:
        raise HTTPException(status_code=404, detail=f"Photo {photo_id} not found")

    settings = get_settings()
    store = get_object_store(settings)
    image_bytes = await store.get(
        bucket=settings.minio.bucket_pages,
        key=photo.object_key,
    )

    if not image_bytes:
        raise HTTPException(status_code=404, detail="Photo object missing from storage")

    return StreamingResponse(
        io.BytesIO(image_bytes),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.post("/photos/{photo_id}/analyze", summary="Run on-demand VLM scene analysis on a photo")
async def analyze_photo_asset(
    photo_id: int,
    model: str | None = Query(None, description="Optional vision model / provider ID override"),
    request_data: dict[str, Any] | None = Body(None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Run on-demand VLM visual intelligence analysis on a specific photo asset."""
    from app.core.config import get_settings
    from app.ingestion.visual_extractor import VisualDataExtractor
    from app.models.article import Photo
    from app.storage import get_object_store

    stmt = select(Photo).where(Photo.id == photo_id)
    res = await db.execute(stmt)
    photo = res.scalar_one_or_none()

    if not photo or not photo.object_key:
        raise HTTPException(status_code=404, detail=f"Photo {photo_id} not found")

    settings = get_settings()
    store = get_object_store(settings)
    image_bytes = await store.get(
        bucket=settings.minio.bucket_pages,
        key=photo.object_key,
    )

    if not image_bytes:
        raise HTTPException(status_code=404, detail="Photo object missing from storage")

    # Resolve active vision model override if provided by caller/frontend
    vlm_model_id = model or (request_data.get("model") if isinstance(request_data, dict) else None)
    vision_provider = None
    if vlm_model_id:
        from app.providers.base import VisionModelProvider
        from app.providers.registry import get_registry
        reg = get_registry()
        try:
            if vlm_model_id in reg._model_config.providers:
                cand = reg.get_provider_by_id(vlm_model_id)
            elif vlm_model_id in reg._model_config.task_bindings:
                cand = reg.get_provider(vlm_model_id)
            else:
                cand = reg.get_chat_provider(vlm_model_id)
            if isinstance(cand, VisionModelProvider):
                vision_provider = cand
            else:
                logger.warning(
                    "Requested model %s does not support vision; falling back to bound default",
                    vlm_model_id,
                )
        except Exception as prov_err:
            logger.warning(
                "Could not resolve requested vision provider %s: %s, falling back to bound default",
                vlm_model_id,
                prov_err,
            )

    extractor = VisualDataExtractor(vision_provider=vision_provider)
    classification, extraction = await extractor.process_image_crop(
        image_bytes=image_bytes,
        ocr_text=photo.caption or "",
    )

    visual_type = classification.visual_type
    vlm_desc: str | None = None
    if extraction:
        desc_parts = [extraction.summary]
        if extraction.key_metrics:
            desc_parts.append("\nKey Visual Elements:\n• " + "\n• ".join(extraction.key_metrics))
        if extraction.markdown_table:
            desc_parts.append("\n" + extraction.markdown_table)
        vlm_desc = "\n".join(desc_parts)

    photo.visual_type = visual_type
    photo.vlm_description = vlm_desc
    await db.commit()
    await db.refresh(photo)

    return {
        "id": photo.id,
        "caption": photo.caption,
        "visual_type": photo.visual_type,
        "vlm_description": photo.vlm_description,
        "object_key": photo.object_key,
        "image_url": build_signed_media_url(f"/api/photos/{photo.id}/image"),
    }


@router.get(
    "/issues/{issue_id}/articles",
    summary="List all articles in an issue ordered by prominence",
)
async def list_issue_articles(
    issue_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """List all articles in an issue sorted by prominence score."""
    stmt = (
        select(Article)
        .where(Article.issue_id == issue_id)
        .order_by(desc(Article.prominence_score))
        .options(selectinload(Article.category), selectinload(Article.article_pages))
    )
    res = await db.execute(stmt)
    articles = res.scalars().all()

    return [
        {
            "id": a.id,
            "headline": a.headline,
            "subheadline": a.subheadline,
            "byline_author": a.byline_author,
            "section": a.section,
            "category": a.category.name if a.category else a.section,
            "is_front_page": a.is_front_page,
            "article_type": a.article_type,
            "prominence_score": a.prominence_score,
            "word_count": a.word_count,
            "pages_spanned": [ap.page_number for ap in a.article_pages],
        }
        for a in articles
    ]
