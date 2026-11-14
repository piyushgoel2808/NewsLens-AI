"""Integration tests for reindex-qdrant payload backfill without re-embedding (Stage 2.2 / Audit #5)."""

from __future__ import annotations

import socket
import uuid
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.cli import backfill_qdrant_payloads
from app.core.config import get_settings
from app.models.article import Article, ArticleCategory, ArticleChunk, ArticlePage
from app.models.entity import ArticleEntity, Entity
from app.models.newspaper import Issue, Newspaper, Page
from app.storage.base import VectorPoint
from app.storage.qdrant_store import QdrantStore

pytestmark = pytest.mark.integration


def _is_port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except Exception:
        return False
    finally:
        s.close()


@pytest.mark.asyncio
async def test_reindex_qdrant_backfills_payload_fields_without_reembedding(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E2 [Audit #5]: backfill_qdrant_payloads populates category, author, location, newspaper_id, and is_front_page on existing Qdrant points with zero re-embedding calls."""
    if not _is_port_open("localhost", 3306):
        pytest.skip("Local MySQL :3306 not reachable from current sandbox")

    settings = get_settings()
    assert settings.database.db.endswith("_test")
    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    suffix = uuid.uuid4().hex[:8]
    created_ids: dict[str, int] = {}
    point_id = str(uuid.uuid4())
    # Use a unit vector so Qdrant Cosine normalization preserves values bit-for-bit
    original_vec = [0.6, 0.8] + [0.0] * 766

    try:
        async with session_factory() as db:
            np_row = Newspaper(name=f"Stage22 Paper {suffix}", default_language="en")
            db.add(np_row)
            await db.flush()
            created_ids["newspaper_id"] = np_row.id

            issue_row = Issue(
                newspaper_id=np_row.id,
                issue_date=date(2026, 11, 10),
                edition="Delhi",
                language="en",
                total_pages=2,
                ingestion_status="completed",
            )
            db.add(issue_row)
            await db.flush()
            created_ids["issue_id"] = issue_row.id

            page_row = Page(issue_id=issue_row.id, page_number=1, is_advertisement_page=False)
            db.add(page_row)
            await db.flush()

            cat_row = (
                await db.execute(select(ArticleCategory).where(ArticleCategory.name == "Sports"))
            ).scalar_one_or_none()
            if cat_row is None:
                cat_row = ArticleCategory(name="Sports")
                db.add(cat_row)
                await db.flush()

            art_row = Article(
                issue_id=issue_row.id,
                primary_page_id=page_row.id,
                category_id=cat_row.id,
                category_confidence=0.92,
                headline="Atiqa Mir finishes sixth on FIA World",
                byline_author="Rohan Sen",
                section="Sports",
                printed_section="SPORTS",
                article_type="news",
                language="en",
                prominence_score=0.9,
                word_count=80,
                full_text="NEW DELHI: Atiqa Mir clocked strong lap times in the FIA World championship.",
            )
            db.add(art_row)
            await db.flush()
            db.add(ArticlePage(article_id=art_row.id, page_id=page_row.id, page_number=1, block_order=1))

            loc_ent = (
                await db.execute(select(Entity).where(Entity.name == "New Delhi", Entity.type == "location"))
            ).scalar_one_or_none()
            if loc_ent is None:
                loc_ent = Entity(name="New Delhi", type="location")
                db.add(loc_ent)
                await db.flush()
                created_ids["entity_id"] = loc_ent.id
            db.add(ArticleEntity(article_id=art_row.id, entity_id=loc_ent.id, mention_count=1, salience_score=0.9))

            db.add(
                ArticleChunk(
                    article_id=art_row.id,
                    chunk_index=0,
                    chunk_type="text",
                    text="NEW DELHI: Atiqa Mir clocked strong lap times in the FIA World championship.",
                    token_count=14,
                    embedding_vector_id=point_id,
                )
            )
            await db.commit()

        await in_memory_qdrant.upsert(
            [
                VectorPoint(
                    id=point_id,
                    vector=original_vec,
                    payload={
                        "article_id": art_row.id,
                        "issue_id": issue_row.id,
                        "newspaper_name": np_row.name,
                        "issue_date": "2026-11-10",
                        "headline": art_row.headline,
                        "section": "Front Page",
                        "page_numbers": [1],
                    },
                )
            ]
        )

        dry = await backfill_qdrant_payloads(
            session_factory=session_factory, qdrant=in_memory_qdrant, issue_id=issue_row.id, dry_run=True
        )
        assert dry["points_updated"] == 1

        stats = await backfill_qdrant_payloads(
            session_factory=session_factory, qdrant=in_memory_qdrant, issue_id=issue_row.id
        )
        assert stats["points_updated"] == 1
        assert stats["articles_scanned"] == 1

        records, _ = await in_memory_qdrant._client.scroll(
            collection_name=in_memory_qdrant.get_collection_name(768),
            scroll_filter=in_memory_qdrant._build_filter({"article_id": art_row.id}),
            with_payload=True,
            with_vectors=True,
            limit=5,
        )
        assert len(records) == 1
        assert records[0].payload is not None
        assert records[0].payload["category"] == "Sports"
        assert records[0].payload["section"] == "Sports"
        assert records[0].payload["author"] == "Rohan Sen"
        assert records[0].payload["location"] == "New Delhi"
        assert records[0].payload["newspaper_id"] == np_row.id
        assert records[0].payload["is_front_page"] is True
        assert records[0].vector[:3] == pytest.approx([0.6, 0.8, 0.0], abs=1e-5)
    finally:
        async with session_factory() as db:
            if "newspaper_id" in created_ids:
                np_del = await db.get(Newspaper, created_ids["newspaper_id"])
                if np_del:
                    await db.delete(np_del)
            if "entity_id" in created_ids:
                ent_del = await db.get(Entity, created_ids["entity_id"])
                if ent_del:
                    await db.delete(ent_del)
            await db.commit()
        await engine.dispose()
