"""CLI maintenance commands for NewsLens-AI (payload backfill, index maintenance)."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.logging import get_logger
from app.ingestion.metadata_extractor import extract_primary_location
from app.models.article import Article
from app.models.entity import ArticleEntity
from app.storage.qdrant_store import QdrantStore

logger = get_logger(__name__)


async def backfill_qdrant_payloads(
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    qdrant: QdrantStore | None = None,
    issue_id: int | None = None,
    batch_size: int = 100,
    ensure_indexes: bool = True,
    dry_run: bool = False,
) -> dict[str, int]:
    """Backfill canonical category, author, location, newspaper_id, and is_front_page on Qdrant points.

    Reads authoritative relational metadata from MySQL and updates Qdrant payloads in-place
    via ``set_payload`` without re-embedding any vectors or calling paid external APIs.
    """
    settings = get_settings()
    local_engine = None
    owns_qdrant = qdrant is None

    if session_factory is None:
        local_engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
        session_factory = async_sessionmaker(local_engine, expire_on_commit=False, class_=AsyncSession)

    if qdrant is None:
        qdrant = QdrantStore(settings.qdrant)

    articles_scanned = 0
    points_updated = 0
    collections_touched = 0

    try:
        cols_resp = await qdrant._client.get_collections()
        existing_cols = [c.name for c in cols_resp.collections]
        if not existing_cols:
            return {
                "articles_scanned": 0,
                "points_updated": 0,
                "collections_touched": 0,
            }

        if ensure_indexes and not dry_run:
            for col_name in existing_cols:
                dim = 768 if col_name == qdrant._collection_v2 else 1024
                await qdrant._ensure_single_collection(col_name, dim)
                collections_touched += 1

        async with session_factory() as db:
            offset = 0
            while True:
                stmt = (
                    select(Article)
                    .options(
                        selectinload(Article.category),
                        selectinload(Article.article_pages),
                        selectinload(Article.chunks),
                        selectinload(Article.article_entities).selectinload(ArticleEntity.entity),
                        selectinload(Article.issue),
                    )
                    .order_by(Article.id)
                    .offset(offset)
                    .limit(batch_size)
                )
                if issue_id is not None:
                    stmt = stmt.where(Article.issue_id == issue_id)

                res = await db.execute(stmt)
                articles: Sequence[Article] = res.scalars().all()
                if not articles:
                    break

                for art in articles:
                    articles_scanned += 1
                    category_name = art.category.name if art.category else (
                        art.section if (art.section and art.section != "Front Page") else None
                    )
                    topical_section = (
                        art.section
                        if (art.section and art.section != "Front Page")
                        else (category_name or "General")
                    )
                    entity_proxies = [
                        type(
                            "_EntProxy",
                            (),
                            {
                                "name": ae.entity.name,
                                "type": ae.entity.type,
                                "salience_score": ae.salience_score,
                            },
                        )()
                        for ae in (art.article_entities or [])
                        if ae.entity is not None
                    ]
                    location = extract_primary_location(
                        entities=entity_proxies,
                        full_text=art.full_text,
                    )
                    payload_updates: dict[str, Any] = {
                        "category": category_name,
                        "section": topical_section,
                        "author": art.byline_author or "",
                        "location": location,
                        "newspaper_id": art.issue.newspaper_id if art.issue else None,
                        "is_front_page": art.is_front_page,
                    }

                    cand_ids = [
                        c.embedding_vector_id
                        for c in (art.chunks or [])
                        if c.embedding_vector_id
                    ]
                    for col_name in existing_cols:
                        found_ids: list[Any] = []
                        if cand_ids:
                            try:
                                retrieved = await qdrant._client.retrieve(
                                    collection_name=col_name,
                                    ids=cand_ids,
                                    with_payload=False,
                                    with_vectors=False,
                                )
                                found_ids = [r.id for r in retrieved]
                            except Exception:
                                found_ids = []

                        if not found_ids:
                            art_filter = qdrant._build_filter({"article_id": art.id})
                            try:
                                scrolled, _ = await qdrant._client.scroll(
                                    collection_name=col_name,
                                    scroll_filter=art_filter,
                                    limit=200,
                                    with_payload=False,
                                    with_vectors=False,
                                )
                                found_ids = [r.id for r in scrolled]
                            except Exception:
                                found_ids = []

                        if found_ids:
                            if not dry_run:
                                await qdrant._client.set_payload(
                                    collection_name=col_name,
                                    payload=payload_updates,
                                    points=found_ids,
                                )
                            points_updated += len(found_ids)

                if len(articles) < batch_size:
                    break
                offset += batch_size

        logger.info(
            "Qdrant payload backfill finished",
            extra={
                "articles_scanned": articles_scanned,
                "points_updated": points_updated,
                "collections_touched": collections_touched,
                "dry_run": dry_run,
            },
        )
        return {
            "articles_scanned": articles_scanned,
            "points_updated": points_updated,
            "collections_touched": collections_touched,
        }
    finally:
        if owns_qdrant:
            await qdrant.close()
        if local_engine is not None:
            await local_engine.dispose()


def reindex_qdrant_main(argv: list[str] | None = None) -> int:
    """Entrypoint for ``reindex-qdrant`` CLI to backfill Qdrant payloads without re-embedding."""
    parser = argparse.ArgumentParser(
        description="Backfill Qdrant payload fields (category, author, location, newspaper_id, is_front_page) and payload keyword indexes without re-embedding.",
    )
    parser.add_argument("--issue-id", type=int, default=None, help="Limit backfill to a single issue ID")
    parser.add_argument("--batch-size", type=int, default=100, help="Articles per MySQL batch (default: 100)")
    parser.add_argument("--dry-run", action="store_true", help="Count matching Qdrant points without modifying payloads")
    parser.add_argument(
        "--no-ensure-indexes",
        action="store_true",
        help="Skip ensuring Qdrant payload keyword/integer/bool indexes",
    )
    args = parser.parse_args(argv)

    stats = asyncio.run(
        backfill_qdrant_payloads(
            issue_id=args.issue_id,
            batch_size=args.batch_size,
            ensure_indexes=not args.no_ensure_indexes,
            dry_run=args.dry_run,
        )
    )
    print(
        f"reindex-qdrant complete: articles_scanned={stats['articles_scanned']}, "
        f"points_updated={stats['points_updated']}, collections_touched={stats['collections_touched']}"
    )
    return 0


__all__ = ["backfill_qdrant_payloads", "reindex_qdrant_main"]


if __name__ == "__main__":
    raise SystemExit(reindex_qdrant_main())
