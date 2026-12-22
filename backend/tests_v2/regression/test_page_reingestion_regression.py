"""Regression tests for single-page re-ingestion ([Audit #6])."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image

from app.core.config import get_settings
from app.ingestion.page_reingestion import PageReingestionService
from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem
from app.models.newspaper import Page
from app.providers.registry import get_registry, reset_registry
from app.storage.qdrant_store import QdrantStore
from tests_v2.factories import make_synthetic_broadsheet_pdf
from tests_v2.fakes import FakeEmbeddingProvider, InMemoryObjectStore, StatefulFakeSession

pytestmark = pytest.mark.regression


class _BoundaryDoclingParser(DoclingLayoutParser):
    """Lightweight DoclingLayoutParser subclass that returns scripted items without loading ML weights."""

    def __init__(self, items: list[DoclingParsedItem]) -> None:
        self._do_ocr = False
        self._do_table_structure = False
        self._options = None
        self._converter = object()
        self._client = None
        self._service_url = ""
        self._api_key = None
        self._is_cloud = False
        self._scripted_items = list(items)

    def parse_docling_document(
        self,
        pdf_bytes: bytes,
        page_number: int = 1,
        width_px: int = 0,
        height_px: int = 0,
    ) -> list[DoclingParsedItem]:
        return list(self._scripted_items)


def _blank_png_bytes(width: int = 600, height: int = 900) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color="white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_reg_page_reingestion_stores_ad_in_sql_only_and_indexes_news_only(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-A3, REQ-C5 [Audit #6]: PageReingestionService.reingest_page stores commercial ads in SQL only with 0 ad chunks/vectors while indexing editorial news."""
    settings = get_settings()
    fake_db = StatefulFakeSession()
    assert fake_db.issue is not None
    fake_db.issue.total_pages = 1
    page = Page(
        id=10,
        issue_id=fake_db.issue.id,
        page_number=1,
        width_px=600,
        height_px=900,
        raster_object_key="pages/1/page_1.png",
        ingestion_status="indexed",
        is_advertisement_page=False,
    )
    fake_db.add(page)

    pdf_bytes = make_synthetic_broadsheet_pdf(
        pages_spec=[
            {
                "header": "THE PIONEER | NEW DELHI | NOVEMBER 10, 2026",
                "headline": "Central Bank Announces Liquidity Support Window",
                "body": "The central bank announced a targeted liquidity support window on Tuesday to stabilize money markets.",
                "include_photo": False,
            }
        ]
    )
    fake_minio = InMemoryObjectStore()
    await fake_minio.put(settings.minio.bucket_originals, "originals/1/orig.pdf", pdf_bytes, "application/pdf")
    await fake_minio.put(settings.minio.bucket_pages, "pages/1/page_1.png", _blank_png_bytes(), "image/png")

    items = [
        DoclingParsedItem(
            label="title",
            text="Central Bank Announces Liquidity Support Window",
            bbox=(40.0, 120.0, 270.0, 170.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "New Delhi: The central bank announced a targeted liquidity support window on Tuesday "
                "to stabilize money markets and support productive lending across industrial corridors."
            ),
            bbox=(40.0, 180.0, 270.0, 460.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="title",
            text="Mega Festive Offer Discount Showroom Sale",
            bbox=(320.0, 120.0, 560.0, 170.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="text",
            text="Limited period offer and festive offer discount at our showroom today call toll free.",
            bbox=(320.0, 180.0, 560.0, 420.0),
            page_number=1,
        ),
    ]

    reset_registry()
    reg = get_registry()
    doc_pid = reg._model_config.task_bindings["document_parser"]
    emb_pid = reg._model_config.task_bindings["embedding"]
    reg._instances[doc_pid] = _BoundaryDoclingParser(items)
    reg._instances[emb_pid] = FakeEmbeddingProvider(dim=768)

    try:
        service = PageReingestionService(
            db=fake_db,  # type: ignore[arg-type]
            minio=fake_minio,  # type: ignore[arg-type]
            qdrant=in_memory_qdrant,
        )
        result: dict[str, Any] = await service.reingest_page(
            issue_id=fake_db.issue.id,
            page_number=1,
            parser_engine="auto",
        )
    finally:
        reset_registry()

    assert result["status"] == "success"
    ad_articles = [a for a in fake_db.articles if a.article_type == "advertisement"]
    news_articles = [a for a in fake_db.articles if a.article_type != "advertisement"]
    assert len(ad_articles) == 1
    assert len(news_articles) == 1

    ad_ids = {a.id for a in ad_articles}
    news_ids = {a.id for a in news_articles}

    ad_chunks = [c for c in fake_db.article_chunks if c.article_id in ad_ids]
    news_chunks = [c for c in fake_db.article_chunks if c.article_id in news_ids]
    assert ad_chunks == [], f"Expected 0 SQL chunks for advertisement articles, got {len(ad_chunks)}"
    assert len(news_chunks) >= 1

    qdrant_points, _ = await in_memory_qdrant._client.scroll(
        collection_name=in_memory_qdrant._collection_v2,
        limit=100,
        with_payload=True,
    )
    ad_points = [p for p in qdrant_points if (p.payload or {}).get("article_id") in ad_ids]
    news_points = [p for p in qdrant_points if (p.payload or {}).get("article_id") in news_ids]
    assert ad_points == [], f"Expected 0 Qdrant points for advertisement articles, got {len(ad_points)}"
    assert len(news_points) == len(news_chunks)
