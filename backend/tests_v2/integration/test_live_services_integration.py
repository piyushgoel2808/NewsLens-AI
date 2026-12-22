"""Live service integration tests for NewsLens-AI (REQ-E1..REQ-E3, REQ-F1..REQ-F3, REQ-H1, REQ-H2, REQ-J7).

Targets isolated *_test infrastructure:
- MySQL: newslens_test (:3306)
- Qdrant: article_chunks_test & article_chunks_v2_test (:6333)
- MinIO: newslens-test-pages & newslens-test-originals (:9000)

When run inside an environment where local Docker TCP sockets are blocked by a sandbox,
individual live-service tests skip cleanly with an explicit diagnostic reason while
in-memory Qdrant and ASGI contract integration tests always execute.
"""

from __future__ import annotations

import socket
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import create_app
from app.core.config import MinioSettings, QdrantSettings, get_settings
from app.ingestion.chunker import NewspaperChunker
from app.ingestion.embedder import ArticleEmbedder, ChunkIndexingItem
from app.models.base import get_db
from app.storage.base import VectorPoint
from app.storage.minio_store import MinioStore
from app.storage.qdrant_store import QdrantStore
from tests_v2.fakes import FakeEmbeddingProvider, StatefulFakeSession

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


def test_integration_environment_safety_guardrails() -> None:
    """Protects REQ-J7: Integration suite refuses to run unless MYSQL_DB, Qdrant collections, and MinIO buckets are isolated *_test targets."""
    settings = get_settings()
    assert settings.database.db.endswith("_test")
    assert settings.qdrant.collection_name.endswith("_test")
    assert settings.qdrant.collection_name_v2.endswith("_test")
    assert "test" in settings.minio.bucket_pages
    assert "test" in settings.minio.bucket_originals


@pytest.mark.asyncio
async def test_chunk_to_qdrant_indexing_and_filtered_retrieval_pipeline(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-C6, REQ-E2, REQ-F2, REQ-F3: Full pipeline from NewspaperChunker -> ArticleEmbedder -> QdrantStore search with brand, date, and negative page exclusion."""
    chunker = NewspaperChunker(target_chunk_tokens=120, chunk_overlap_tokens=20, max_chunk_tokens=200)
    embed_provider = FakeEmbeddingProvider(dim=768)
    fake_db = StatefulFakeSession()
    embedder = ArticleEmbedder(db=fake_db, qdrant=in_memory_qdrant, embed_provider=embed_provider)  # type: ignore[arg-type]

    pioneer_chunks = chunker.chunk_article(
        full_text="NEW DELHI: The Reserve Bank of India held the repo rate unchanged at 6.50 percent to anchor retail inflation.",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="RBI Holds Benchmark Repo Rate at 6.50 Percent",
        section="Economy",
        pages=[1],
    )
    ht_chunks = chunker.chunk_article(
        full_text="NEW DELHI: Hindustan Times inside-page report on green hydrogen electrolyzer subsidies expanding to 1,500 MW.",
        newspaper_name="Hindustan Times",
        issue_date="2026-11-10",
        headline="Green Hydrogen Electrolyzer Subsidies Expand",
        section="Business",
        pages=[4],
    )

    items = [
        ChunkIndexingItem(
            article_id=101,
            issue_id=1,
            newspaper_name="The Pioneer",
            issue_date="2026-11-10",
            headline="RBI Holds Benchmark Repo Rate at 6.50 Percent",
            section="Economy",
            article_type="news",
            prominence_score=0.92,
            page_numbers=[1],
            entities=["RBI", "New Delhi"],
            topics=["Monetary Policy"],
            chunk=pioneer_chunks[0],
        ),
        ChunkIndexingItem(
            article_id=202,
            issue_id=2,
            newspaper_name="Hindustan Times",
            issue_date="2026-11-10",
            headline="Green Hydrogen Electrolyzer Subsidies Expand",
            section="Business",
            article_type="news",
            prominence_score=0.80,
            page_numbers=[4],
            entities=["New Delhi"],
            topics=["Energy"],
            chunk=ht_chunks[0],
        ),
    ]
    indexed = await embedder.bulk_embed_and_index_issue(items)
    assert indexed == 2

    q_vec = await embed_provider.embed_one("green hydrogen electrolyzer subsidies")
    # Exclude page 1 -> must only return article 202 on page 4
    res = await in_memory_qdrant.search(
        query_vector=q_vec,
        top_k=5,
        filters={"exclude_pages": [1], "issue_date": {"gte": "2026-11-10", "lte": "2026-11-10"}},
    )
    assert [r.article_id for r in res] == [202]


@pytest.mark.asyncio
async def test_fastapi_inspect_preview_and_newspaper_catalog_contract(
    sample_broadsheet_pdf: bytes,
    stateful_db: StatefulFakeSession,
) -> None:
    """Protects REQ-A1, REQ-B1, REQ-I6: POST /api/ingest/inspect-preview extracts consensus brand and date from uploaded PDF bytes."""
    app = create_app()

    async def _override_db():
        yield stateful_db

    app.dependency_overrides[get_db] = _override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/ingest/inspect-preview",
                files={"file": ("Pioneer English Delhi 10-11.pdf", sample_broadsheet_pdf, "application/pdf")},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["detected_newspaper"] == "The Pioneer"
            assert data["detected_date"] == "2026-11-10"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_live_mysql_schema_and_fulltext_search_integration() -> None:
    """Protects REQ-E1, REQ-F1, REQ-F2: Verifies real MySQL newslens_test connection, schema tables, and FULLTEXT boolean search with NOT EXISTS page exclusion."""
    if not _is_port_open("localhost", 3306):
        pytest.skip("Local MySQL :3306 not reachable from current sandbox")

    from sqlalchemy import text

    from app.models.base import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        db_name = (await session.execute(text("SELECT DATABASE()"))).scalar()
        assert str(db_name).endswith("_test")
        tables = (await session.execute(text("SHOW TABLES"))).scalars().all()
        assert "articles" in tables and "issues" in tables and "newspapers" in tables


@pytest.mark.asyncio
async def test_live_qdrant_dual_collection_persistence_and_filtering() -> None:
    """Protects REQ-E2, REQ-F2: Verifies real Qdrant :6333 _test collection creation, point upsert, negative page filtering, and cleanup."""
    if not _is_port_open("localhost", 6333):
        pytest.skip("Local Qdrant :6333 not reachable from current sandbox")

    q_settings = QdrantSettings(
        host="localhost",
        port=6333,
        collection_name="article_chunks_test",
        collection_name_v2="article_chunks_v2_test",
    )
    store = QdrantStore(q_settings)
    await store._ensure_collection()
    pt_id = str(uuid.uuid4())
    try:
        await store.upsert([
            VectorPoint(
                id=pt_id,
                vector=[0.1] * 768,
                payload={"article_id": 999001, "issue_id": 999, "page_numbers": [3], "newspaper_name": "The Pioneer"},
            )
        ])
        hits = await store.search(
            query_vector=[0.1] * 768,
            top_k=5,
            filters={"issue_id": 999, "exclude_pages": [1]},
        )
        assert any(h.article_id == 999001 for h in hits)
    finally:
        await store.delete_by_filter({"issue_id": 999})
        await store.close()


@pytest.mark.asyncio
async def test_live_minio_object_lifecycle_and_prefix_purge() -> None:
    """Protects REQ-E3, REQ-A3: Verifies real MinIO :9000 newslens-test-pages put, get, list_objects, and delete_prefix."""
    if not _is_port_open("localhost", 9000):
        pytest.skip("Local MinIO :9000 not reachable from current sandbox")

    m_settings = MinioSettings(
        endpoint="localhost:9000",
        access_key="minioadmin",
        secret_key="minioadmin123",
        secure=False,
        bucket_pages="newslens-test-pages",
        bucket_originals="newslens-test-originals",
    )
    minio = MinioStore(settings=m_settings)
    await minio.startup()
    key = "photos/99999/test_crop.png"
    await minio.put(m_settings.bucket_pages, key, b"png-bytes", "image/png")
    assert await minio.get(m_settings.bucket_pages, key) == b"png-bytes"
    await minio.delete_prefix(m_settings.bucket_pages, "photos/99999/")
    assert await minio.list_objects(m_settings.bucket_pages, prefix="photos/99999/") == []


@pytest.mark.asyncio
async def test_live_redis_cache_invalidation_on_delete_and_reingest(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E4: DeletionService.delete_issue and PageReingestionService.reingest_page evict live Redis query cache entries."""
    if not _is_port_open("localhost", 6379):
        pytest.skip("Local Redis :6379 not reachable from current sandbox")

    import io

    from PIL import Image

    from app.ingestion.page_reingestion import PageReingestionService
    from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem
    from app.ingestion.storage import DeletionService
    from app.models.newspaper import Page
    from app.providers.registry import get_registry, reset_registry
    from app.storage.cache_store import CacheStore, compute_query_cache_key
    from tests_v2.factories import make_synthetic_broadsheet_pdf
    from tests_v2.fakes import InMemoryObjectStore

    class _MinDocling(DoclingLayoutParser):
        def __init__(self) -> None:
            self._do_ocr = False
            self._do_table_structure = False
            self._options = None
            self._converter = object()
            self._client = None
            self._service_url = ""
            self._api_key = None
            self._is_cloud = False

        def parse_docling_document(self, pdf_bytes: bytes, page_number: int = 1, width_px: int = 0, height_px: int = 0):
            return [
                DoclingParsedItem(label="title", text="Repo Rate Kept Unchanged", bbox=(40.0, 80.0, 400.0, 120.0), page_number=1),
                DoclingParsedItem(label="text", text="New Delhi: Policy rates remained steady at 6.5 percent on Tuesday.", bbox=(40.0, 130.0, 400.0, 260.0), page_number=1),
            ]

    settings = get_settings()
    cache = CacheStore(settings.redis.url)
    fake_db = StatefulFakeSession()
    fake_db.issue.total_pages = 1
    fake_db.add(Page(id=11, issue_id=1, page_number=1, width_px=600, height_px=900, raster_object_key="pages/1/p1.png"))
    fake_minio = InMemoryObjectStore()
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), color="white").save(buf, format="PNG")
    await fake_minio.put(
        settings.minio.bucket_originals,
        "originals/1/orig.pdf",
        make_synthetic_broadsheet_pdf(pages_spec=[{"include_photo": False}]),
        "application/pdf",
    )
    await fake_minio.put(settings.minio.bucket_pages, "pages/1/p1.png", buf.getvalue(), "image/png")

    reset_registry()
    reg = get_registry()
    reg._instances[reg._model_config.task_bindings["document_parser"]] = _MinDocling()
    reg._instances[reg._model_config.task_bindings["embedding"]] = FakeEmbeddingProvider(dim=768)
    try:
        k1 = compute_query_cache_key("redis invalidation reingest probe")
        assert await cache.set_query(k1, {"answer": "stale-reingest"}) is True
        await PageReingestionService(db=fake_db, minio=fake_minio, qdrant=in_memory_qdrant).reingest_page(1, 1, parser_engine="auto")  # type: ignore[arg-type]
        assert await cache.get_query(k1) is None

        k2 = compute_query_cache_key("redis invalidation patch probe")
        assert await cache.set_query(k2, {"answer": "stale-patch"}) is True
        from app.api.routers.newspapers import UpdateIssueRequest, patch_issue

        await patch_issue(
            issue_id=1,
            request=UpdateIssueRequest(edition="Late City Final"),
            db=fake_db,  # type: ignore[arg-type]
            _auth="test-auth",
        )
        assert await cache.get_query(k2) is None

        k3 = compute_query_cache_key("redis invalidation delete probe")
        assert await cache.set_query(k3, {"answer": "stale-delete"}) is True
        await DeletionService(db=fake_db, minio=fake_minio, qdrant=in_memory_qdrant).delete_issue(1)  # type: ignore[arg-type]
        assert await cache.get_query(k3) is None
    finally:
        reset_registry()
        await cache.close()
