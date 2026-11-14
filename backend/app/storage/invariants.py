"""Shared storage invariants checker.

Validates complete relational, vector, and object storage invariants for an issue:
1. Every non-ad article in MySQL has >= 1 chunk in MySQL article_chunks and >= 1 point in Qdrant.
2. Every ad article has 0 chunks in MySQL and 0 points in Qdrant.
3. Every article_photos row has a reachable object in MinIO and a valid bounding box.
4. Every article_tables row has structured_data JSON and a reachable crop in MinIO.
5. No orphan points in Qdrant with mismatched issue_id or article_id not in MySQL.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.article import Article, ArticleChunk, ArticleTable, Photo
from app.models.newspaper import Page
from app.storage.minio_store import MinioStore
from app.storage.qdrant_store import QdrantArticleStore

logger = get_logger(__name__)


def _is_valid_bbox(bbox_json: Any) -> bool:
    """Validate that bbox has 4 coordinates with positive width and height."""
    if not bbox_json:
        return False
    box: list[Any] | tuple[Any, ...] | None = None
    if isinstance(bbox_json, dict):
        if "bbox" in bbox_json and isinstance(bbox_json["bbox"], (list, tuple)) and len(bbox_json["bbox"]) >= 4:
            box = bbox_json["bbox"]
        elif all(k in bbox_json for k in ("x0", "y0", "x1", "y1")):
            box = [bbox_json["x0"], bbox_json["y0"], bbox_json["x1"], bbox_json["y1"]]
    elif isinstance(bbox_json, (list, tuple)) and len(bbox_json) >= 4:
        box = bbox_json

    if box is None or len(box) < 4:
        return False

    try:
        x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
        return x1 > x0 and y1 > y0
    except (ValueError, TypeError):
        return False


@dataclass
class InvariantReport:
    """Report detailing invariant validation outcomes for a broadsheet issue."""

    issue_id: int
    is_valid: bool
    violations: list[str] = field(default_factory=list)
    articles_checked: int = 0
    editorial_articles: int = 0
    ad_articles: int = 0
    chunks_checked: int = 0
    qdrant_points_checked: int = 0
    photos_checked: int = 0
    tables_checked: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def verify_storage_invariants(
    db: AsyncSession,
    qdrant: QdrantArticleStore,
    minio: MinioStore,
    issue_id: int,
) -> InvariantReport:
    """Verify complete storage invariants across MySQL, Qdrant, and MinIO for an issue."""
    violations: list[str] = []
    settings = get_settings()
    bucket_pages = (
        getattr(getattr(minio, "_settings", None), "bucket_pages", None)
        or settings.minio.bucket_pages
    )

    # 1. Fetch articles from MySQL
    articles_res = await db.execute(
        select(Article).where(Article.issue_id == issue_id)
    )
    articles = list(articles_res.scalars().all())
    editorial_arts = [a for a in articles if a.article_type != "advertisement"]
    ad_arts = [a for a in articles if a.article_type == "advertisement"]
    all_art_ids = {a.id for a in articles}
    editorial_ids = {a.id for a in editorial_arts}
    ad_ids = {a.id for a in ad_arts}

    # 2. Check MySQL article_chunks
    chunk_counts_res = await db.execute(
        select(ArticleChunk.article_id, func.count(ArticleChunk.id))
        .where(ArticleChunk.article_id.in_(all_art_ids if all_art_ids else [-1]))
        .group_by(ArticleChunk.article_id)
    )
    chunk_counts_map: dict[int, int] = dict(chunk_counts_res.all())
    total_mysql_chunks = sum(chunk_counts_map.values())

    # Every non-ad article must have >= 1 chunk
    for a in editorial_arts:
        c_count = chunk_counts_map.get(a.id, 0)
        if c_count < 1:
            violations.append(
                f"Non-ad article {a.id} ('{(a.headline or '')[:30]}') has 0 chunks in MySQL"
            )

    # Every ad article must have 0 chunks
    for a in ad_arts:
        c_count = chunk_counts_map.get(a.id, 0)
        if c_count > 0:
            violations.append(
                f"Advertisement article {a.id} has {c_count} chunks in MySQL (expected 0)"
            )

    # 3. Check Qdrant points
    qdrant_points: list[Any] = []
    try:
        qdrant_points = await qdrant.scroll(
            filters={"issue_id": issue_id},
            limit=5000,
        )
    except Exception as ex:
        violations.append(f"Failed to scroll Qdrant points for issue {issue_id}: {ex}")

    qdrant_art_counts: dict[int, int] = {}
    for pt in qdrant_points:
        payload = pt.payload or {}
        pt_issue = payload.get("issue_id")
        pt_art = payload.get("article_id")

        if pt_issue != issue_id:
            violations.append(
                f"Qdrant point {pt.id} has mismatched issue_id {pt_issue} (expected {issue_id})"
            )

        if pt_art is None or pt_art not in all_art_ids:
            violations.append(
                f"Orphan point {pt.id} in Qdrant references non-existent article {pt_art}"
            )
        else:
            qdrant_art_counts[pt_art] = qdrant_art_counts.get(pt_art, 0) + 1

    # Every non-ad article must have >= 1 point in Qdrant
    for a in editorial_arts:
        q_count = qdrant_art_counts.get(a.id, 0)
        if q_count < 1:
            violations.append(
                f"Non-ad article {a.id} ('{(a.headline or '')[:30]}') has 0 points in Qdrant"
            )

    # Every ad article must have 0 points in Qdrant
    for a in ad_arts:
        q_count = qdrant_art_counts.get(a.id, 0)
        if q_count > 0:
            violations.append(
                f"Advertisement article {a.id} has {q_count} points in Qdrant (expected 0)"
            )

    # 4. Check Photos (article_photos / photos)
    photos_res = await db.execute(
        select(Photo).join(Page, Photo.page_id == Page.id).where(Page.issue_id == issue_id)
    )
    photos = list(photos_res.scalars().all())
    for p in photos:
        # Check valid bbox
        if not _is_valid_bbox(p.bbox_json):
            violations.append(
                f"Photo {p.id} on page {p.page_id} has invalid bbox: {p.bbox_json}"
            )

        # Check reachable object in MinIO
        if not p.object_key:
            violations.append(f"Photo {p.id} has missing or empty object_key")
        else:
            try:
                exists = await minio.exists(bucket_pages, p.object_key)
                if not exists:
                    violations.append(
                        f"Photo {p.id} object not found in MinIO bucket '{bucket_pages}': {p.object_key}"
                    )
            except Exception as ex:
                violations.append(f"MinIO check failed for Photo {p.id} ({p.object_key}): {ex}")

    # 5. Check Tables (article_tables / tables)
    tables_res = await db.execute(
        select(ArticleTable).join(Page, ArticleTable.page_id == Page.id).where(Page.issue_id == issue_id)
    )
    tables = list(tables_res.scalars().all())
    for t in tables:
        # Check structured_data / extracted_json
        if not t.extracted_json:
            violations.append(f"Table {t.id} has empty extracted_json/structured_data")

        # Check reachable crop in MinIO
        if not t.object_key:
            violations.append(f"Table {t.id} has missing or empty object_key")
        else:
            try:
                exists = await minio.exists(bucket_pages, t.object_key)
                if not exists:
                    violations.append(
                        f"Table {t.id} crop not found in MinIO bucket '{bucket_pages}': {t.object_key}"
                    )
            except Exception as ex:
                violations.append(f"MinIO check failed for Table {t.id} ({t.object_key}): {ex}")

    is_valid = len(violations) == 0
    report = InvariantReport(
        issue_id=issue_id,
        is_valid=is_valid,
        violations=violations,
        articles_checked=len(articles),
        editorial_articles=len(editorial_arts),
        ad_articles=len(ad_arts),
        chunks_checked=total_mysql_chunks,
        qdrant_points_checked=len(qdrant_points),
        photos_checked=len(photos),
        tables_checked=len(tables),
    )

    if not is_valid:
        logger.warning(
            "Storage invariants failed for issue",
            extra={
                "issue_id": issue_id,
                "violations_count": len(violations),
                "violations": violations[:10],
            },
        )
    else:
        logger.info(
            "Storage invariants verified successfully for issue",
            extra={
                "issue_id": issue_id,
                "articles": len(articles),
                "chunks": total_mysql_chunks,
                "qdrant_points": len(qdrant_points),
                "photos": len(photos),
                "tables": len(tables),
            },
        )

    return report
