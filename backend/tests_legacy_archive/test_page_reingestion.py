"""Unit tests for the PageReingestionService and single-page re-ingest API endpoint."""

from __future__ import annotations

import pathlib
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import create_app
from app.ingestion.layout import SegmentedArticle
from app.ingestion.page_reingestion import PageReingestionService, check_is_advertisement_text
from app.models.article import Article
from app.models.base import get_db
from app.models.newspaper import Issue, Newspaper, Page


def create_dummy_pdf_bytes() -> bytes:
    """Create a minimal 2-page PDF in memory."""
    doc = pymupdf.open()
    page1 = doc.new_page(width=600, height=800)
    page1.insert_text((50, 100), "Headline: Major Tech Breakthrough Announced Today\nBy John Doe\nEngineers unveiled a new architecture.", fontsize=14)
    page2 = doc.new_page(width=600, height=800)
    page2.insert_text((50, 100), "Markets rally on rate cut hopes.", fontsize=14)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


class TestPageReingestionService:
    """Tests for PageReingestionService orchestration logic."""

    def test_check_is_advertisement_text(self) -> None:
        """Verify commercial advertisement detection heuristics."""
        assert check_is_advertisement_text("Public Notice for e-tender 2026") is True
        assert check_is_advertisement_text("Terms & Conditions apply. Limited period offer.") is True
        assert check_is_advertisement_text("Smarter steels for people and planet") is True
        assert check_is_advertisement_text("RBI cuts repo rate by 25 basis points in monetary policy") is False

    @pytest.mark.asyncio
    async def test_reingest_page_raises_on_missing_issue(self) -> None:
        """Verify ValueError is raised if issue_id does not exist."""
        mock_db = MagicMock()
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_res)

        service = PageReingestionService(db=mock_db)
        with pytest.raises(ValueError, match="Issue 9999 not found"):
            await service.reingest_page(issue_id=9999, page_number=1)

    @pytest.mark.asyncio
    async def test_reingest_page_raises_on_missing_page(self) -> None:
        """Verify ValueError is raised if page_number does not exist for the issue."""
        mock_db = MagicMock()
        mock_issue = MagicMock(spec=Issue)
        mock_issue.id = 10
        mock_issue.newspaper = None
        mock_issue.issue_date = "2026-08-30"
        mock_issue.language = "en"
        mock_issue.source_zip_id = 42

        # First query returns issue, second returns None for page
        res_issue = MagicMock()
        res_issue.scalar_one_or_none.return_value = mock_issue

        res_page = MagicMock()
        res_page.scalar_one_or_none.return_value = None

        mock_db.execute = AsyncMock(side_effect=[res_issue, res_page])

        service = PageReingestionService(db=mock_db)
        with pytest.raises(ValueError, match="Page 99 not found for Issue 10"):
            await service.reingest_page(issue_id=10, page_number=99)

    @pytest.mark.asyncio
    async def test_reingest_page_does_not_chunk_or_embed_advertisements(self) -> None:
        """Re-ingesting a page containing an advertisement must produce 0 ad chunks and 0 ad Qdrant vectors."""
        pioneer_pdf = pathlib.Path(__file__).resolve().parents[2] / "Newspaper demo" / "Pioneer English Delhi 10-11.pdf"
        src_doc = pymupdf.open(pioneer_pdf)
        sub_doc = pymupdf.open()
        sub_doc.insert_pdf(src_doc, from_page=3, to_page=3)
        demo_pdf_bytes = sub_doc.tobytes()
        pix = sub_doc[0].get_pixmap(dpi=72)
        png_bytes = pix.tobytes("png")
        sub_doc.close()
        src_doc.close()

        issue = Issue(
            id=1,
            newspaper_id=1,
            newspaper=Newspaper(id=1, name="The Pioneer", default_language="en"),
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            total_pages=1,
        )
        page = Page(
            id=10,
            issue_id=1,
            page_number=1,
            raster_object_key="pages/1/page_1.png",
            width_px=pix.width,
            height_px=pix.height,
            is_advertisement_page=False,
        )

        added_articles: list[Article] = []
        next_id = 500

        def _add(obj: Any) -> None:
            nonlocal next_id
            if getattr(obj, "id", None) is None and hasattr(obj, "id"):
                next_id += 1
                obj.id = next_id
            if isinstance(obj, Article):
                added_articles.append(obj)

        async def _execute(stmt: Any) -> Any:
            sql_s = str(stmt)
            r = MagicMock()
            if "FROM issues" in sql_s:
                r.scalar_one_or_none.return_value = issue
            elif "FROM pages" in sql_s:
                r.scalar_one_or_none.return_value = page
            else:
                r.scalar_one_or_none.return_value = None
                r.scalars.return_value.all.return_value = []
                r.all.return_value = []
            return r

        mock_db = MagicMock()
        mock_db.add = MagicMock(side_effect=_add)
        mock_db.flush = AsyncMock()
        mock_db.commit = AsyncMock()
        mock_db.delete = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=_execute)

        mock_minio = MagicMock()
        mock_minio.get = AsyncMock(return_value=png_bytes)

        mock_qdrant = MagicMock()
        service = PageReingestionService(db=mock_db, minio=mock_minio, qdrant=mock_qdrant)

        segmented_items = [
            SegmentedArticle(
                article_temp_id="p1_news",
                headline="Gaurav Bhatia slams Kharge over Diwali-Eid remark",
                body_text="BJP national spokesperson Gaurav Bhatia criticised Congress president Mallikarjun Kharge.",
                word_count=12,
                bbox_list=[(50.0, 50.0, 400.0, 300.0)],
            ),
            SegmentedArticle(
                article_temp_id="p1_ad",
                headline="[Advertisement] Mega Festive Sale Limited Period Offer",
                body_text="Special offer flat 50% off! Terms and conditions apply. No cost EMI available. Book now!",
                word_count=16,
                bbox_list=[(50.0, 400.0, 400.0, 750.0)],
            ),
        ]

        embedded_calls: list[dict[str, Any]] = []

        async def _spy_embed(**kwargs: Any) -> list[str]:
            embedded_calls.append(kwargs)
            return [f"vec_{kwargs['article_id']}_{i}" for i in range(len(kwargs.get("chunks", [])))]

        with (
            patch.object(service, "_fetch_original_pdf", new=AsyncMock(return_value=demo_pdf_bytes)),
            patch("app.ingestion.page_reingestion.DoclingLayoutParser") as mock_docling_cls,
            patch(
                "app.ingestion.media_extractor.MediaExtractor.extract_and_store_all_photos_single_pass",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.ingestion.metadata_extractor.MetadataExtractor.process_and_persist_metadata",
                new=AsyncMock(),
            ),
            patch(
                "app.ingestion.embedder.ArticleEmbedder.embed_and_index_chunks",
                new=AsyncMock(side_effect=_spy_embed),
            ),
        ):
            mock_docling = mock_docling_cls.return_value
            mock_docling.parse_docling_document.return_value = []
            mock_docling.assemble_articles.return_value = segmented_items
            mock_docling.extract_page_media_items.return_value = []

            res = await service.reingest_page(issue_id=1, page_number=1, parser_engine="docling")

        ad_articles = [a for a in added_articles if a.article_type == "advertisement"]
        assert len(ad_articles) == 1
        ad_embedded = [
            c
            for c in embedded_calls
            if c.get("article_type") == "advertisement" or c.get("article_id") == ad_articles[0].id
        ]
        assert len(ad_embedded) == 0, (
            f"Advertisement article (id={ad_articles[0].id}) was chunked and embedded into Qdrant during page re-ingestion: {ad_embedded}"
        )
        assert res["chunks_count"] == sum(len(c.get("chunks", [])) for c in embedded_calls)


class TestPageReingestAPI:
    """Tests for the REST API endpoint POST /api/issues/{issue_id}/pages/{page_number}/reingest."""

    @pytest.mark.asyncio
    async def test_api_reingest_returns_404_on_invalid_issue(self) -> None:
        """Test API handles missing issue with HTTP 404."""
        app = create_app()
        mock_db = MagicMock()
        res = MagicMock()
        res.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=res)

        async def override_get_db():
            yield mock_db

        app.dependency_overrides[get_db] = override_get_db

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post("/api/issues/9999/pages/1/reingest")
            assert resp.status_code == 404
            assert "Issue 9999 not found" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_api_reingest_success_mock(self) -> None:
        """Test API successfully returns summary dictionary on successful re-ingestion."""
        app = create_app()

        async def override_get_db():
            yield MagicMock()

        app.dependency_overrides[get_db] = override_get_db

        dummy_result: dict[str, Any] = {
            "status": "success",
            "issue_id": 91,
            "page_number": 1,
            "is_advertisement_page": False,
            "articles_count": 2,
            "photos_count": 1,
            "chunks_count": 3,
            "vectors_count": 3,
            "articles": [
                {
                    "id": 101,
                    "headline": "Bulk drug exporters fret as China tightens screws",
                    "article_type": "news",
                    "section": "Front Page",
                    "word_count": 19,
                    "prominence_score": 0.75,
                }
            ],
        }

        with patch("app.ingestion.page_reingestion.PageReingestionService.reingest_page", new=AsyncMock(return_value=dummy_result)):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.post("/api/issues/91/pages/1/reingest")
                assert resp.status_code == 200
                data = resp.json()
                assert data["status"] == "success"
                assert data["page_number"] == 1
                assert data["articles_count"] == 2
                assert data["vectors_count"] == 3
