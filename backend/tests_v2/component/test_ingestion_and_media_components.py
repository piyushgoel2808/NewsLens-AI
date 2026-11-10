"""Component tests for Ingestion, Segmentation, Media Binding & Metadata Extraction (REQ-A1, REQ-A4, REQ-B4, REQ-C3, REQ-C7, REQ-D1, REQ-D2)."""

from __future__ import annotations

import io
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from app.ingestion.intake import IntakeService
from app.ingestion.layout.analyzer import BlockType, ReadingOrderResolver
from app.ingestion.layout.segmenter import ArticleSegmenter
from app.ingestion.media_extractor import MediaExtractor
from app.ingestion.metadata_extractor import MetadataExtractor
from app.ingestion.parsers.ocr import OCRService
from app.ingestion.single_pass_extractor import VisualRegionResult
from app.models.newspaper import Page
from app.providers.base import ExtractedPhotoData, OCRBlock
from tests_v2.factories import make_layout_element, make_synthetic_broadsheet_pdf, make_zip_archive
from tests_v2.fakes import FakeChatProvider, FakeOCREngine, InMemoryObjectStore, StatefulFakeSession

pytestmark = pytest.mark.component


@pytest.mark.asyncio
async def test_intake_service_single_pdf_deduplication_and_zip_batch(
    sample_broadsheet_pdf: bytes,
) -> None:
    """Protects REQ-A1, REQ-A2, REQ-A4: IntakeService persists valid PDFs, detects duplicates, and unpacks multi-PDF ZIP archives."""
    fake_db = StatefulFakeSession()
    fake_db.issue = None
    fake_minio = InMemoryObjectStore()
    fake_qdrant = MagicMock()

    intake = IntakeService(db=fake_db, minio=fake_minio, qdrant=fake_qdrant)  # type: ignore[arg-type]

    # 1. Initial upload creates Issue
    res1 = await intake.process_upload(
        file_bytes=sample_broadsheet_pdf,
        filename="Pioneer English Delhi 10-11.pdf",
        newspaper_name="The Pioneer",
        issue_date=date(2026, 11, 10),
        has_explicit_date=True,
    )
    assert len(res1.issues_created) == 1
    assert res1.skipped_duplicates == []

    # 2. Duplicate upload without force=True is skipped when existing_issue is present
    res_dup = await intake.process_upload(
        file_bytes=sample_broadsheet_pdf,
        filename="Pioneer English Delhi 10-11.pdf",
        newspaper_name="The Pioneer",
        issue_date=date(2026, 11, 10),
        force=False,
        has_explicit_date=True,
    )
    assert res_dup.issues_created == []
    assert len(res_dup.skipped_duplicates) == 1

    # 3. ZIP archive with 2 distinct valid PDFs + 1 __MACOSX junk file processes only the 2 valid PDFs
    orig_exec = fake_db.execute

    async def _no_existing_issue_exec(stmt: Any) -> Any:
        if "FROM issues" in str(stmt):
            res = MagicMock()
            res.scalar_one_or_none.return_value = None
            res.scalars.return_value.all.return_value = []
            return res
        return await orig_exec(stmt)

    fake_db.execute = _no_existing_issue_exec  # type: ignore[assignment]
    pdf_a = make_synthetic_broadsheet_pdf(masthead="THE HINDU | CHENNAI | 10 NOVEMBER 2026")
    pdf_b = make_synthetic_broadsheet_pdf(masthead="MINT | MUMBAI | 12 NOVEMBER 2026")
    zip_bytes = make_zip_archive({
        "The_Hindu_2026-11-10.pdf": pdf_a,
        "Mint_2026-11-12.pdf": pdf_b,
        "__MACOSX/._The_Hindu_2026-11-10.pdf": b"junk",
    })
    res_zip = await intake.process_upload(
        file_bytes=zip_bytes,
        filename="bundle.zip",
        newspaper_name="auto",
        issue_date=date(2026, 11, 10),
    )
    assert len(res_zip.issues_created) == 2
    fake_db.execute = orig_exec  # type: ignore[assignment]


def test_article_segmenter_separates_multicolumn_stories_and_preserves_briefs() -> None:
    """Protects REQ-C3: ArticleSegmenter groups headlines, bylines, and body blocks into distinct articles and keeps standalone briefs intact."""
    resolver = ReadingOrderResolver()
    elements = [
        make_layout_element(1, BlockType.HEADLINE, "Solar Grid Capacity Rises 24 Percent in Third Quarter", bbox=(40, 60, 280, 110), font_size=18.0),
        make_layout_element(2, BlockType.BYLINE, "By Our Energy Correspondent", bbox=(40, 115, 280, 135), font_size=9.5),
        make_layout_element(
            3,
            BlockType.BODY_TEXT,
            "NEW DELHI: Grid-connected solar installations expanded across Rajasthan and Gujarat as interstate transmission lines opened.",
            bbox=(40, 140, 280, 340),
            font_size=10.5,
        ),
        make_layout_element(4, BlockType.HEADLINE, "RBI Keeps Repo Rate Unchanged at 6.5 Percent", bbox=(320, 60, 560, 110), font_size=18.0),
        make_layout_element(
            5,
            BlockType.BODY_TEXT,
            "MUMBAI: The Monetary Policy Committee voted to hold benchmark lending rates steady while monitoring food prices.",
            bbox=(320, 120, 560, 340),
            font_size=10.5,
        ),
    ]
    ordered_blocks = resolver.resolve_reading_order(elements)
    segmenter = ArticleSegmenter()
    articles = segmenter.segment_page(page_number=1, ordered_blocks=ordered_blocks)
    assert len(articles) == 2
    headlines = [a.headline for a in articles]
    assert any("Solar Grid Capacity" in h for h in headlines)
    assert any("RBI Keeps Repo Rate" in h for h in headlines)


@pytest.mark.asyncio
async def test_media_extractor_spatial_and_caption_binding_with_table_persistence() -> None:
    """Protects REQ-D1, REQ-D2, REQ-C7: MediaExtractor binds photos/tables to matching articles via spatial proximity & caption overlap and creates ArticleTable rows."""
    fake_db = StatefulFakeSession()
    fake_minio = InMemoryObjectStore()

    img = Image.new("RGB", (800, 1200), color=(245, 245, 245))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    page_png = buf.getvalue()

    mock_single_pass = MagicMock()
    mock_single_pass.extract_all_regions = AsyncMock(
        return_value=[
            VisualRegionResult(
                region_id="media_0",
                visual_type="table",
                description="| Quarter | Repo Rate |\n|---|---|\n| Q3 | 6.50% |",
                key_metrics=["Repo Rate: 6.50%"],
                confidence=0.95,
            ),
            VisualRegionResult(
                region_id="media_1",
                visual_type="photo",
                description="Solar panels installed across Rajasthan desert grid.",
                key_metrics=[],
                confidence=0.92,
            ),
        ]
    )

    extractor = MediaExtractor(
        db=fake_db,  # type: ignore[arg-type]
        minio=fake_minio,
        single_pass_extractor=mock_single_pass,
    )

    envelopes = [
        (101, (40.0, 60.0, 380.0, 550.0), "RBI Holds Benchmark Repo Rate at 6.50 Percent"),
        (102, (420.0, 60.0, 760.0, 550.0), "Solar Panels Expand Across Rajasthan Grid"),
    ]
    media_items = [
        ExtractedPhotoData(bbox=(50.0, 200.0, 360.0, 480.0), caption="RBI repo rate table"),
        ExtractedPhotoData(bbox=(430.0, 200.0, 740.0, 480.0), caption="Rajasthan solar panels"),
    ]

    persisted = await extractor.extract_and_store_all_photos_single_pass(
        page_image_bytes=page_png,
        page_id=10,
        article_envelopes=envelopes,
        media_items=media_items,
    )
    assert len(persisted) == 2
    assert persisted[0][0] == 101
    assert persisted[1][0] == 102
    assert len(fake_db.photos) == 2
    assert len(fake_db.tables) == 1
    assert "6.50%" in fake_db.tables[0].extracted_json["markdown"]


def test_metadata_extractor_ner_topics_and_acronym_disambiguation() -> None:
    """Protects REQ-C7: MetadataExtractor extracts entities, topics, and summaries while classifying institutional acronyms (RBI, SEBI, ISRO) as org rather than person."""
    fake_db = StatefulFakeSession()
    extractor = MetadataExtractor(db=fake_db)  # type: ignore[arg-type]
    entities = extractor.extract_entities_from_text(
        text="MUMBAI: RBI and SEBI officials met Shaktikanta Das to review inflation policy.",
        headline="RBI Holds Repo Rate Steady at 6.5%",
    )
    ent_map = {e.name: e.type for e in entities}
    assert ent_map.get("RBI") == "org"
    assert ent_map.get("SEBI") == "org"
    assert ent_map.get("Shaktikanta Das") == "person"
    topics = extractor.extract_topics_from_text(
        text="Banking and stock market indices rallied after the central bank rate decision.",
        headline="RBI Banking Policy",
    )
    assert any(t.name in ("Banking", "Markets", "Stocks") for t in topics)


@pytest.mark.asyncio
async def test_ocr_service_updates_page_status_and_confidence() -> None:
    """Protects REQ-B4, REQ-C1: OCRService executes OCR on scanned page rasters and updates Page.ocr_confidence and ingestion_status."""
    fake_db = StatefulFakeSession()
    page_obj = Page(id=42, issue_id=1, page_number=1, ingestion_status="rasterized")
    fake_db.pages.append(page_obj)

    orig_exec = fake_db.execute

    async def _page_exec(stmt: Any) -> Any:
        res = MagicMock()
        res.scalar_one_or_none.return_value = page_obj
        return res

    fake_db.execute = _page_exec  # type: ignore[assignment]
    fake_ocr = FakeOCREngine(
        blocks=[
            OCRBlock(text="HINDUSTAN TIMES | 10 NOVEMBER 2026", bbox=(20, 10, 500, 40), confidence=0.96),
            OCRBlock(text="Clean energy investments rise across northern grid.", bbox=(20, 80, 500, 200), confidence=0.92),
        ],
        confidence=0.94,
    )
    service = OCRService(db=fake_db, ocr_engine=fake_ocr, minio=InMemoryObjectStore())  # type: ignore[arg-type]
    ocr_res = await service.process_page_ocr(page_id=42, image_bytes=b"fake-png")
    assert ocr_res.mean_confidence == 0.94
    assert page_obj.ocr_confidence == 0.94
    assert page_obj.ingestion_status == "ocr_done"
    fake_db.execute = orig_exec  # type: ignore[assignment]
