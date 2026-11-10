"""Component tests for Storage, Dual-Collection Qdrant Indexing, Deletion & Dual Object Store (REQ-E2, REQ-E3, REQ-F2, REQ-F3)."""

from __future__ import annotations

import uuid
from datetime import date
from unittest.mock import MagicMock

import pytest

from app.ingestion.chunker import DocumentChunk
from app.ingestion.embedder import ArticleEmbedder, ChunkIndexingItem
from app.ingestion.storage import DeletionService
from app.models.article import Article, Photo
from app.models.ingestion import IngestionJob
from app.models.newspaper import Issue, Newspaper, Page
from app.storage.base import VectorPoint
from app.storage.dual_store import DualSyncObjectStore
from app.storage.qdrant_store import QdrantStore
from tests_v2.fakes import FakeEmbeddingProvider, InMemoryObjectStore, StatefulFakeSession

pytestmark = pytest.mark.component


@pytest.mark.asyncio
async def test_qdrant_dual_collection_routing_and_filtering_in_memory(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E2, REQ-F2, REQ-F3: QdrantStore routes 768d vectors to article_chunks_v2_test and 1024d vectors to article_chunks_test, enforces date/brand/page filters, and deletes across both collections."""
    pt_768 = VectorPoint(
        id=str(uuid.uuid4()),
        vector=[0.25] * 768,
        payload={
            "article_id": 10,
            "issue_id": 1,
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "issue_date_int": 20261110,
            "page_numbers": [1],
            "headline": "Gemini 768d Story",
        },
    )
    pt_1024 = VectorPoint(
        id=str(uuid.uuid4()),
        vector=[0.25] * 1024,
        payload={
            "article_id": 20,
            "issue_id": 1,
            "newspaper_name": "Hindustan Times",
            "issue_date": "2026-11-10",
            "issue_date_int": 20261110,
            "page_numbers": [2],
            "headline": "BGE 1024d Story",
        },
    )

    await in_memory_qdrant.upsert([pt_768])
    await in_memory_qdrant.upsert([pt_1024])

    hits_768 = await in_memory_qdrant.search(
        query_vector=[0.25] * 768,
        top_k=5,
        filters={"newspaper_name": "The Pioneer", "issue_date": {"gte": "2026-11-01", "lte": "2026-11-15"}},
    )
    assert [h.article_id for h in hits_768] == [10]

    hits_1024 = await in_memory_qdrant.search(
        query_vector=[0.25] * 1024,
        top_k=5,
        filters={"newspaper_name": "Hindustan Times"},
    )
    assert [h.article_id for h in hits_1024] == [20]

    # Deleting issue_id=1 must purge from BOTH collections
    await in_memory_qdrant.delete_by_filter({"issue_id": 1})
    assert await in_memory_qdrant.search(query_vector=[0.25] * 768, top_k=5) == []
    assert await in_memory_qdrant.search(query_vector=[0.25] * 1024, top_k=5) == []


@pytest.mark.asyncio
async def test_article_embedder_indexes_chunks_and_visual_tables_into_qdrant(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E2, REQ-C7: ArticleEmbedder embeds text and visual table chunks, persists ArticleChunk rows, and indexes rich payloads in Qdrant."""
    fake_db = StatefulFakeSession()
    embedder = ArticleEmbedder(
        db=fake_db,  # type: ignore[arg-type]
        qdrant=in_memory_qdrant,
        embed_provider=FakeEmbeddingProvider(dim=768),
    )

    items = [
        ChunkIndexingItem(
            article_id=101,
            issue_id=5,
            newspaper_name="The Pioneer",
            issue_date="2026-11-10",
            headline="Green Hydrogen Electrolyzer Tender",
            section="Economy",
            article_type="news",
            prominence_score=0.90,
            page_numbers=[1, 4],
            entities=["MNRE", "New Delhi"],
            topics=["Clean Energy"],
            chunk=DocumentChunk(
                chunk_index=0,
                text="[Newspaper: The Pioneer | Date: 2026-11-10]\n\nElectrolyzer tender opened for 1,500 MW.",
                token_count=18,
                header_context="[Newspaper: The Pioneer | Date: 2026-11-10]",
                raw_text="Electrolyzer tender opened for 1,500 MW.",
            ),
        ),
        ChunkIndexingItem(
            article_id=101,
            issue_id=5,
            newspaper_name="The Pioneer",
            issue_date="2026-11-10",
            headline="Green Hydrogen Electrolyzer Tender",
            section="Economy",
            article_type="news",
            prominence_score=0.90,
            page_numbers=[1],
            entities=["MNRE"],
            topics=["Clean Energy"],
            chunk=DocumentChunk(
                chunk_index=1,
                text="| State | Capacity |\n|---|---|\n| Gujarat | 800 MW |",
                token_count=15,
                header_context="",
                raw_text="| State | Capacity |\n|---|---|\n| Gujarat | 800 MW |",
            ),
            has_table=True,
            chunk_type="visual",
            has_visual_data=True,
            visual_type="table",
            photo_description="| State | Capacity |\n|---|---|\n| Gujarat | 800 MW |",
        ),
    ]

    total = await embedder.bulk_embed_and_index_issue(items, batch_size=32)
    assert total == 2
    assert len(fake_db.article_chunks) == 2

    q_vec = await FakeEmbeddingProvider(dim=768).embed_one("Electrolyzer tender Gujarat 800 MW")
    results = await in_memory_qdrant.search(query_vector=q_vec, top_k=5, filters={"issue_id": 5})
    assert len(results) == 2
    assert any(r.payload.get("has_table") is True for r in results)


@pytest.mark.asyncio
async def test_deletion_service_purges_mysql_qdrant_and_minio_without_touching_siblings(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E3: DeletionService deletes target issue's DB rows, Qdrant vectors, and MinIO objects while preserving sibling job prefixes (e.g. job 1 vs job 10)."""
    fake_db = StatefulFakeSession()
    fake_minio = InMemoryObjectStore()

    np_obj = Newspaper(id=1, name="The Pioneer")
    issue_obj = Issue(id=1, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 10))
    page_obj = Page(id=11, issue_id=1, page_number=1, raster_object_key="pages/1/2026-11-10/Delhi/page_1.png")
    issue_obj.pages = [page_obj]
    art_obj = Article(id=101, issue_id=1, headline="Story 1")
    ph_obj = Photo(id=201, page_id=11, article_id=101, object_key="photos/11/photo_1.png")
    job_1 = IngestionJob(id=1, source_type="upload", status="completed", total_files=1)

    fake_db.issue = issue_obj
    fake_db.pages = [page_obj]
    fake_db.articles = [art_obj]
    fake_db.photos = [ph_obj]
    fake_db.jobs = [job_1]

    def _custom_exec_builder():
        orig = fake_db.execute

        async def _exec(stmt):
            sql_s = str(stmt)
            if "FROM ingestion_jobs" in sql_s:
                res = MagicMock()
                res.scalars.return_value.all.return_value = [job_1]
                return res
            if "FROM photos" in sql_s:
                res = MagicMock()
                res.scalars.return_value.all.return_value = [ph_obj]
                return res
            return await orig(stmt)

        return _exec

    fake_db.execute = _custom_exec_builder()  # type: ignore[assignment]

    from app.core.config import get_settings
    settings = get_settings()
    b_pages = settings.minio.bucket_pages
    b_orig = settings.minio.bucket_originals

    await fake_minio.put(b_pages, "pages/1/2026-11-10/Delhi/page_1.png", b"png")
    await fake_minio.put(b_pages, "photos/11/photo_1.png", b"crop")
    await fake_minio.put(b_orig, "originals/1/pioneer.pdf", b"pdf1")
    await fake_minio.put(b_orig, "originals/10/sibling_issue.pdf", b"pdf10")

    await in_memory_qdrant.upsert([
        VectorPoint(id=str(uuid.uuid4()), vector=[0.5] * 768, payload={"issue_id": 1, "article_id": 101}),
        VectorPoint(id=str(uuid.uuid4()), vector=[0.5] * 768, payload={"issue_id": 2, "article_id": 202}),
    ])

    service = DeletionService(db=fake_db, minio=fake_minio, qdrant=in_memory_qdrant)  # type: ignore[arg-type]
    summary = await service.delete_issue(issue_id=1)
    assert summary["status"] == "deleted"
    assert summary["deleted_vectors"] is True

    # Target issue's MinIO objects are gone, but sibling originals/10/ is untouched
    assert await fake_minio.list_objects(b_pages, prefix="photos/11/") == []
    assert await fake_minio.list_objects(b_orig, prefix="originals/1/") == []
    assert await fake_minio.list_objects(b_orig, prefix="originals/10/") == ["originals/10/sibling_issue.pdf"]

    # Target issue's vectors are gone, sibling issue_id=2 remains
    rem = await in_memory_qdrant.search(query_vector=[0.5] * 768, top_k=5)
    assert [r.article_id for r in rem] == [202]


@pytest.mark.asyncio
async def test_dual_sync_object_store_reads_local_first_and_falls_back_to_remote() -> None:
    """Protects REQ-E3: DualSyncObjectStore writes to both stores, serves hits from local store first, and falls back to cloud store on local miss."""
    local_store = InMemoryObjectStore()
    cloud_store = InMemoryObjectStore()
    dual = DualSyncObjectStore(primary_local=local_store, secondary_cloud=cloud_store)  # type: ignore[arg-type]

    await dual.put("newslens-test-pages", "pages/1/p1.png", b"page-bytes", "image/png")
    assert await local_store.get("newslens-test-pages", "pages/1/p1.png") == b"page-bytes"
    assert await cloud_store.get("newslens-test-pages", "pages/1/p1.png") == b"page-bytes"

    # Delete from local store and verify transparent fallback to cloud store
    await local_store.delete("newslens-test-pages", "pages/1/p1.png")
    fetched = await dual.get("newslens-test-pages", "pages/1/p1.png")
    assert fetched == b"page-bytes"
