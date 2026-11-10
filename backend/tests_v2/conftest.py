"""Root conftest.py for NewsLens-AI tests_v2."""

from __future__ import annotations

import os
import pathlib
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

os.environ["TESTING"] = "true"
os.environ["MYSQL_HOST"] = os.environ.get("MYSQL_HOST", "localhost")
os.environ["MYSQL_DB"] = "newslens_test"
os.environ["DATABASE_URL"] = ""
os.environ["QDRANT_COLLECTION_NAME"] = "article_chunks_test"
os.environ["QDRANT_COLLECTION_NAME_V2"] = "article_chunks_v2_test"
os.environ["MINIO_BUCKET_PAGES"] = "newslens-test-pages"
os.environ["MINIO_BUCKET_ORIGINALS"] = "newslens-test-originals"

from app.core.config import QdrantSettings, Settings, get_settings
from app.storage.qdrant_store import QdrantStore
from tests_v2.factories import make_synthetic_broadsheet_pdf
from tests_v2.fakes import (
    FakeChatProvider,
    FakeEmbeddingProvider,
    FakeOCREngine,
    InMemoryObjectStore,
    StatefulFakeSession,
)

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEMO_DIR = PROJECT_ROOT / "Newspaper demo"
PIONEER_DEMO_PDF = DEMO_DIR / "Pioneer English Delhi 10-11.pdf"
HT_DEMO_PDF = DEMO_DIR / "Hindustan Times_Delhi_20261110.pdf"


def pytest_configure(config: pytest.Config) -> None:
    """Verify isolated test environment guardrails before any test executes (REQ-J7)."""
    settings = get_settings()
    settings.mysql_db = "newslens_test"
    settings.database_url = None
    settings.testing = True
    settings.qdrant_collection_name = "article_chunks_test"
    settings.qdrant_collection_name_v2 = "article_chunks_v2_test"
    settings.minio_bucket_pages = "newslens-test-pages"
    settings.minio_bucket_originals = "newslens-test-originals"

    assert settings.database.db.endswith("_test"), (
        f"Refusing to run: MYSQL_DB={settings.database.db!r} must end with '_test'"
    )
    assert settings.qdrant.collection_name.endswith("_test") and settings.qdrant.collection_name_v2.endswith("_test"), (
        f"Refusing to run: Qdrant collections ({settings.qdrant.collection_name!r}, {settings.qdrant.collection_name_v2!r}) must end with '_test'"
    )
    assert "test" in settings.minio.bucket_pages and "test" in settings.minio.bucket_originals, (
        "Refusing to run: MinIO buckets must contain 'test'"
    )

    config.addinivalue_line("markers", "unit: Fast isolated deterministic unit tests")
    config.addinivalue_line("markers", "component: Component interaction tests with boundary fakes")
    config.addinivalue_line("markers", "integration: Live service / database integration tests")
    config.addinivalue_line("markers", "security: Security boundary and hardening tests")
    config.addinivalue_line("markers", "regression: Verified historical defect regression tests")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def test_settings() -> Settings:
    """Return an isolated Settings instance pointing strictly to *_test stores."""
    return Settings(
        mysql_host="localhost",
        mysql_db="newslens_test",
        database_url=None,
        qdrant_collection_name="article_chunks_test",
        qdrant_collection_name_v2="article_chunks_v2_test",
        minio_bucket_pages="newslens-test-pages",
        minio_bucket_originals="newslens-test-originals",
        testing=True,
    )


@pytest.fixture
def fake_chat() -> FakeChatProvider:
    return FakeChatProvider()


@pytest.fixture
def fake_embed_768() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(dim=768, name="fake_embed_768")


@pytest.fixture
def fake_embed_1024() -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(dim=1024, name="fake_embed_1024")


@pytest.fixture
def fake_ocr() -> FakeOCREngine:
    return FakeOCREngine()


@pytest.fixture
def in_memory_minio() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def stateful_db() -> StatefulFakeSession:
    return StatefulFakeSession()


@pytest.fixture
async def in_memory_qdrant() -> AsyncGenerator[QdrantStore, None]:
    """Real QdrantStore backed by AsyncQdrantClient(location=':memory:') with dual collections."""
    from qdrant_client import AsyncQdrantClient

    q_settings = QdrantSettings(
        host="localhost",
        port=6333,
        collection_name="article_chunks_test",
        collection_name_v2="article_chunks_v2_test",
    )
    store = QdrantStore.__new__(QdrantStore)
    store._settings = q_settings
    store._embedding_dim = 1024
    store._collection = "article_chunks_test"
    store._collection_v2 = "article_chunks_v2_test"
    store._client = AsyncQdrantClient(location=":memory:")
    await store._ensure_single_collection("article_chunks_test", 1024)
    await store._ensure_single_collection("article_chunks_v2_test", 768)
    try:
        yield store
    finally:
        await store._client.close()


@pytest.fixture
def sample_broadsheet_pdf() -> bytes:
    """Return a 2-page synthetic digital broadsheet PDF."""
    return make_synthetic_broadsheet_pdf(
        pages_spec=[
            {
                "header": "THE PIONEER | NEW DELHI | TUESDAY, 10 NOVEMBER 2026 | PAGE 1",
                "headline": "Solar and Green Hydrogen Capacity Surges Across Northern Grid",
                "body": (
                    "NEW DELHI: The Ministry of New and Renewable Energy announced on Tuesday that "
                    "grid-connected solar and green hydrogen electrolyzer installations rose 24 percent "
                    "in the third quarter. Officials credited faster transmission approvals. Continued on page 2."
                ),
                "col2_headline": "RBI Holds Benchmark Repo Rate Steady at 6.5 Percent",
                "col2_body": (
                    "MUMBAI: The Monetary Policy Committee voted 5-1 to keep the policy repo rate unchanged "
                    "at 6.50 percent while monitoring retail food inflation trends across urban centers."
                ),
                "footer": "Printed and published at The Indian Express (P) Ltd., New Delhi.",
            },
            {
                "header": "THE PIONEER | NEW DELHI | TUESDAY, 10 NOVEMBER 2026 | PAGE 2",
                "headline": "Solar and Green Hydrogen Capacity Surges (Continued from page 1)",
                "body": (
                    "Continued from page 1. State utilities in Rajasthan and Gujarat signed long-term "
                    "power purchase agreements covering 3,200 MW of round-the-clock renewable supply."
                ),
                "col2_headline": "MEGA FESTIVE CARNIVAL SALE — FLAT 50% OFF!",
                "col2_body": (
                    "Sponsored Advertisement: Visit our showroom today! Call +91-9876543210. "
                    "Terms and conditions apply. Limited period offer."
                ),
            },
        ]
    )


@pytest.fixture
async def api_client() -> AsyncGenerator[AsyncClient, None]:
    """FastAPI AsyncClient with external startup hooks stubbed for fast, isolated testing."""
    with (
        patch("app.api.main.init_db"),
        patch("app.api.main.close_db", new_callable=AsyncMock),
        patch("app.storage.minio_store.MinioStore.startup", new_callable=AsyncMock),
        patch("app.storage.qdrant_store.QdrantStore._ensure_collection", new_callable=AsyncMock),
    ):
        from app.api.main import app

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
