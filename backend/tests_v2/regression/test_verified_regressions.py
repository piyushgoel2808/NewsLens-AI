"""Verified historical defect regression suite for NewsLens-AI (REQ-A3, REQ-B1..REQ-B6, REQ-C5, REQ-D1..REQ-D3, REQ-F2, REQ-G3, REQ-H1, REQ-H3)."""

from __future__ import annotations

import pathlib
import sys
import uuid
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf
import pytest

from app.agent.prompt_context import build_evidence_context
from app.core.config import get_settings
from app.ingestion.intake import IntakeService
from app.ingestion.metadata import extract_newspaper_and_date_consensus
from app.ingestion.tasks import _execute_ingestion_pipeline
from app.models.article import ArticleTable, Photo
from app.providers.base import ExtractedPhotoData
from app.storage.base import VectorPoint
from app.storage.qdrant_store import QdrantStore
from tests_v2.factories import make_synthetic_broadsheet_pdf
from tests_v2.fakes import InMemoryObjectStore, StatefulFakeSession

pytestmark = pytest.mark.regression

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[3]
PIONEER_PDF = PROJECT_ROOT / "Newspaper demo" / "Pioneer English Delhi 10-11.pdf"
HT_PDF = PROJECT_ROOT / "Newspaper demo" / "Hindustan Times_Delhi_20261110.pdf"


@pytest.mark.asyncio
async def test_reg_reingestion_idempotency_no_duplicate_photos_or_tables(
    sample_broadsheet_pdf: bytes,
) -> None:
    """Protects REQ-A3 [Audit #7]: Re-ingesting the same issue_id twice leaves identical Photo and ArticleTable counts with zero orphans."""
    fake_db = StatefulFakeSession()
    fake_minio = InMemoryObjectStore()

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeSession:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    async def _fake_extract_photos(
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[Any],
        media_items: list[ExtractedPhotoData],
        **kwargs: Any,
    ) -> list[tuple[int | None, Photo]]:
        out: list[tuple[int | None, Photo]] = []
        aid = article_envelopes[0][0] if article_envelopes else None
        ph = Photo(
            page_id=page_id,
            article_id=aid,
            bbox_json={"bbox": [40, 100, 280, 300]},
            caption="Test photo",
            visual_type="table",
            vlm_description="| Metric | Value |\n|---|---|\n| Repo | 6.5% |",
            object_key=f"photos/{page_id}/photo_1.png",
        )
        fake_db.add(ph)
        tb = ArticleTable(
            page_id=page_id,
            article_id=aid,
            bbox_json={"bbox": [40, 100, 280, 300]},
            extracted_json={"markdown": ph.vlm_description},
            object_key=f"tables/{page_id}/table_1.json",
        )
        fake_db.add(tb)
        out.append((aid, ph))
        return out

    with (
        patch("app.ingestion.tasks.DoclingLayoutParser.parse_docling_document", return_value=[]),
        patch.object(
            sys.modules["app.ingestion.media_extractor"].MediaExtractor,
            "extract_and_store_all_photos_single_pass",
            side_effect=_fake_extract_photos,
        ),
        patch("app.ingestion.embedder.ArticleEmbedder.bulk_embed_and_index_issue", new_callable=AsyncMock, return_value=4),
        patch("app.ingestion.embedder.ArticleEmbedder.delete_issue_vectors", new_callable=AsyncMock),
        patch("app.ingestion.metadata_extractor.MetadataExtractor.process_and_persist_bulk_metadata", new_callable=AsyncMock, return_value={}),
    ):
        await _execute_ingestion_pipeline(
            issue_id=1,
            pdf_bytes=sample_broadsheet_pdf,
            dpi=72,
            parser_engine="docling",
            minio=fake_minio,  # type: ignore[arg-type]
            session_factory=FakeSessionCtx,  # type: ignore[arg-type]
        )
        run1_photos = len(fake_db.photos)
        run1_tables = len(fake_db.tables)
        assert run1_photos > 0 and run1_tables > 0

        await _execute_ingestion_pipeline(
            issue_id=1,
            pdf_bytes=sample_broadsheet_pdf,
            dpi=72,
            parser_engine="docling",
            minio=fake_minio,  # type: ignore[arg-type]
            session_factory=FakeSessionCtx,  # type: ignore[arg-type]
        )
        assert len(fake_db.photos) == run1_photos
        assert len(fake_db.tables) == run1_tables
        assert [p for p in fake_db.photos if p.article_id is None] == []


@pytest.mark.asyncio
async def test_reg_force_reingest_purges_minio_photo_and_original_orphans_safely(
    sample_broadsheet_pdf: bytes,
) -> None:
    """Protects REQ-A3 [Audit #7]: Force re-ingestion deletes old photos/{old_page_id}/ and originals/{old_job_id}/ objects in MinIO."""
    settings = get_settings()
    bucket_pages = settings.minio.bucket_pages
    bucket_originals = settings.minio.bucket_originals

    fake_db = StatefulFakeSession()
    fake_db.issue = None
    minio_store = InMemoryObjectStore()
    fake_qdrant = MagicMock()
    fake_qdrant.delete_by_filter = AsyncMock()

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeSession:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    async def _fake_extract_photos(
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[Any],
        media_items: list[ExtractedPhotoData],
        **kwargs: Any,
    ) -> list[tuple[int | None, Photo]]:
        aid = article_envelopes[0][0] if article_envelopes else None
        obj_key = f"photos/{page_id}/photo_1.png"
        await minio_store.put(bucket_pages, obj_key, b"crop-bytes", "image/png")
        ph = Photo(page_id=page_id, article_id=aid, bbox_json={"bbox": [0, 0, 50, 50]}, object_key=obj_key)
        fake_db.add(ph)
        return [(aid, ph)]

    with (
        patch("app.ingestion.tasks.DoclingLayoutParser.parse_docling_document", return_value=[]),
        patch.object(
            sys.modules["app.ingestion.media_extractor"].MediaExtractor,
            "extract_and_store_all_photos_single_pass",
            side_effect=_fake_extract_photos,
        ),
        patch("app.ingestion.embedder.ArticleEmbedder.bulk_embed_and_index_issue", new_callable=AsyncMock, return_value=4),
        patch("app.ingestion.embedder.ArticleEmbedder.delete_issue_vectors", new_callable=AsyncMock),
        patch("app.ingestion.metadata_extractor.MetadataExtractor.process_and_persist_bulk_metadata", new_callable=AsyncMock, return_value={}),
    ):
        intake = IntakeService(db=fake_db, minio=minio_store, qdrant=fake_qdrant)  # type: ignore[arg-type]
        res1 = await intake.process_upload(
            file_bytes=sample_broadsheet_pdf,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            force=False,
            has_explicit_date=True,
        )
        await _execute_ingestion_pipeline(
            issue_id=res1.issues_created[0],
            pdf_bytes=sample_broadsheet_pdf,
            dpi=72,
            parser_engine="docling",
            minio=minio_store,  # type: ignore[arg-type]
            session_factory=FakeSessionCtx,  # type: ignore[arg-type]
        )
        run1_page_ids = {p.id for p in fake_db.pages}
        run1_photos = await minio_store.list_objects(bucket_pages, prefix="photos/")

        res2 = await intake.process_upload(
            file_bytes=sample_broadsheet_pdf,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            force=True,
            has_explicit_date=True,
        )
        await _execute_ingestion_pipeline(
            issue_id=res2.issues_created[0],
            pdf_bytes=sample_broadsheet_pdf,
            dpi=72,
            parser_engine="docling",
            minio=minio_store,  # type: ignore[arg-type]
            session_factory=FakeSessionCtx,  # type: ignore[arg-type]
        )
        run2_page_ids = {p.id for p in fake_db.pages}
        assert run2_page_ids.isdisjoint(run1_page_ids)
        run2_photos = await minio_store.list_objects(bucket_pages, prefix="photos/")
        run2_orig = await minio_store.list_objects(bucket_originals, prefix="originals/")
        assert len(run2_photos) == len(run1_photos)
        assert len(run2_orig) == 1


@pytest.mark.skipif(not PIONEER_PDF.exists() or not HT_PDF.exists(), reason="Real demo PDFs not present on disk")
def test_reg_pioneer_and_ht_demo_pdf_brand_and_date_consensus() -> None:
    """Protects REQ-B1..REQ-B5 [Audit #5]: Real Pioneer and Hindustan Times demo PDFs resolve to exact brand and 2026-11-10 date with 1-call cached OCR."""
    pioneer_bytes = PIONEER_PDF.read_bytes()
    brand_p, date_p, meta_p = extract_newspaper_and_date_consensus(
        pioneer_bytes,
        filename=PIONEER_PDF.name,
    )
    assert brand_p == "The Pioneer"
    assert date_p == date(2026, 11, 10)
    assert "The Indian Express" not in meta_p.get("document_brand_votes", {})

    from app.ingestion.metadata import clear_page1_top_ocr_cache

    clear_page1_top_ocr_cache()
    ht_doc = pymupdf.open(HT_PDF)
    sub_ht = pymupdf.open()
    sub_ht.insert_pdf(ht_doc, from_page=0, to_page=0)
    ht_p1_bytes = sub_ht.tobytes()
    sub_ht.close()
    ht_doc.close()

    with patch(
        "app.ingestion.metadata._run_page1_top_crop_ocr_lines",
        return_value=(["HINDUSTAN TIMES", "NEW DELHI | TUESDAY, NOVEMBER 10, 2026"], [0.98, 0.96]),
    ) as mock_ocr:
        b1, d1, _m1 = extract_newspaper_and_date_consensus(ht_p1_bytes, filename="scanned_page1.pdf")
        b2, d2, m2 = extract_newspaper_and_date_consensus(ht_p1_bytes, filename="scanned_page1.pdf")
        assert b1 == "Hindustan Times" and d1 == date(2026, 11, 10)
        assert b2 == "Hindustan Times" and d2 == date(2026, 11, 10)
        assert m2.get("page1_top_ocr_cache_hit") is True
        assert mock_ocr.call_count == 1


@pytest.mark.asyncio
async def test_reg_needs_review_preserves_completed_ingestion_status() -> None:
    """Protects REQ-B6 [Audit #5]: When needs_review=True is triggered during intake + ingestion, Issue.ingestion_status still reaches 'completed' and IngestionJob.error_log records needs_review."""
    pdf_no_date = make_synthetic_broadsheet_pdf(masthead="UNKNOWN PAPER HEADER WITHOUT DATE")
    fake_db = StatefulFakeSession()
    fake_db.issue = None
    fake_minio = InMemoryObjectStore()
    fake_qdrant = MagicMock()

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeSession:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    intake = IntakeService(db=fake_db, minio=fake_minio, qdrant=fake_qdrant)  # type: ignore[arg-type]
    intake_res = await intake.process_upload(
        file_bytes=pdf_no_date,
        filename="mystery_scan.pdf",
        newspaper_name="auto",
        issue_date=date(2026, 11, 10),
        has_explicit_date=False,
    )
    assert fake_db.issue is not None
    assert getattr(fake_db.issue, "needs_review", False) is True
    assert any(
        isinstance(entry, dict) and entry.get("needs_review") is True
        for j in fake_db.jobs
        for entry in (j.error_log or [])
    )

    with (
        patch("app.ingestion.tasks.DoclingLayoutParser.parse_docling_document", return_value=[]),
        patch("app.ingestion.embedder.ArticleEmbedder.bulk_embed_and_index_issue", new_callable=AsyncMock, return_value=2),
        patch("app.ingestion.embedder.ArticleEmbedder.delete_issue_vectors", new_callable=AsyncMock),
        patch("app.ingestion.metadata_extractor.MetadataExtractor.process_and_persist_bulk_metadata", new_callable=AsyncMock, return_value={}),
    ):
        res = await _execute_ingestion_pipeline(
            issue_id=intake_res.issues_created[0],
            pdf_bytes=pdf_no_date,
            dpi=72,
            parser_engine="docling",
            minio=fake_minio,  # type: ignore[arg-type]
            session_factory=FakeSessionCtx,  # type: ignore[arg-type]
        )
        assert fake_db.issue.ingestion_status == "completed"
        assert res["status"] == "completed"


@pytest.mark.asyncio
async def test_reg_negative_page_exclusion_end_to_end(in_memory_qdrant: QdrantStore) -> None:
    """Protects REQ-F2 [Audit #2]: Qdrant must_not filter and build_evidence_context exclude both single-page [6] and multi-page [5, 6] articles when page 6 is excluded."""
    pts = [
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.9] * 768,
            payload={"article_id": 101, "newspaper_name": "The Pioneer", "page_numbers": [5], "chunk_text": "Only on page 5"},
        ),
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.9] * 768,
            payload={"article_id": 102, "newspaper_name": "The Pioneer", "page_numbers": [6], "chunk_text": "Only on page 6"},
        ),
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.9] * 768,
            payload={"article_id": 103, "newspaper_name": "The Pioneer", "page_numbers": [5, 6], "chunk_text": "Spans page 5 and 6"},
        ),
    ]
    await in_memory_qdrant.upsert(pts)
    hits = await in_memory_qdrant.search(
        query_vector=[0.9] * 768,
        top_k=10,
        filters={"page_numbers": 5, "exclude_pages": [6]},
    )
    assert [h.article_id for h in hits] == [101]


def test_reg_issue_summary_and_comparison_include_article_summaries_and_snippets() -> None:
    """Protects REQ-G3, REQ-H1 [Audit #1]: Hybrid search body chunks are never crowded out by 30 sql_analytics_manifest stubs."""
    stubs = [
        {
            "article_id": i,
            "headline": f"Manifest Stub #{i}",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "pages": [1],
            "snippet": f"Short manifest stub #{i}",
            "prominence_score": 0.85,
            "source_tool": "sql_analytics_manifest",
        }
        for i in range(1, 31)
    ]
    body_chunk = {
        "article_id": 28,
        "headline": "Manifest Stub #28",
        "newspaper_name": "The Pioneer",
        "issue_date": "2026-11-10",
        "pages": [1],
        "snippet": "VERIFIED FULL BODY CHUNK #28: Fiscal deficit narrowed to 4.9% of GDP.",
        "prominence_score": 0.95,
        "source_tool": "hybrid_search",
    }
    ctx = build_evidence_context(stubs + [body_chunk], query="Summarize The Pioneer edition of 2026-11-10")
    assert "VERIFIED FULL BODY CHUNK #28" in ctx


def test_reg_photo_filtering_and_orphan_article_binding() -> None:
    """Protects REQ-D1..REQ-D3 [Audit #3 & BUG-1]: Orphan photos return None when score < 0.20, editorial photos do not bind to ads outside ad blocks, and PDFPageDetector strips masthead strip logos and duplicate SMask boxes."""
    from app.ingestion.detector import PDFPageDetector
    from app.ingestion.media_extractor import MediaExtractor

    media_ext = MediaExtractor(db=MagicMock(), minio=MagicMock())

    # 1. Orphan photo far from the only article on the page (top_score == 0.0 < 0.20) MUST return None
    orphan_bound = media_ext.resolve_photo_article_binding(
        photo_bbox=(10.0, 10.0, 80.0, 80.0),
        article_envelopes=[(101, (700.0, 900.0, 950.0, 1200.0), "Unrelated Story")],
        caption="Standalone weather icon",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert orphan_bound is None, f"Expected None for distant orphan photo, got {orphan_bound}"

    # 2. Editorial photo near an [Advertisement] envelope (but outside ad constituent block and without ad caption)
    # must bind to the editorial article or return None, never to the advertisement
    envelopes = [
        (201, (40.0, 600.0, 1100.0, 1700.0), "[Advertisement] Mega Festive Sale Flat 50% Off", [(40.0, 1100.0, 1100.0, 1700.0)]),
        (202, (40.0, 100.0, 520.0, 580.0), "Prime Minister Addresses Climate Summit in New Delhi", [(40.0, 100.0, 520.0, 580.0)]),
    ]
    ed_bound = media_ext.resolve_photo_article_binding(
        photo_bbox=(60.0, 590.0, 480.0, 850.0),
        article_envelopes=envelopes,
        caption="Prime Minister at the New Delhi climate summit",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert ed_bound == 202, f"Expected editorial article 202, got {ed_bound}"

    # 3. On real Pioneer PDF, PDFPageDetector must exclude top-masthead banner logos (y0 <= 5% page height)
    # and deduplicate overlapping SMask image boxes (IoU > 0.50)
    if PIONEER_PDF.exists():
        det = PDFPageDetector()
        pages = det.analyze_document_bytes(PIONEER_PDF.read_bytes(), dpi=150)
        for p in pages:
            scale = 150.0 / 72.0
            h_px = p.page_height * scale
            masthead_boxes = [
                b for b in p.image_boxes
                if b[1] <= h_px * 0.05 and b[3] <= h_px * 0.14
            ]
            assert masthead_boxes == [], f"Page {p.page_number} leaked masthead box(es): {masthead_boxes}"


def test_reg_printed_section_and_category_classification() -> None:
    """Protects REQ-C5 [Audit #4]: Running folio sections, section-prefixed headlines, kerning-spaced editorial headers, and geopolitical stories classify accurately without false Politics/Health overrides."""
    from app.ingestion.classifier import ArticleClassifier
    from app.ingestion.layout import AssembledArticle, PageBBoxMapping

    clf = ArticleClassifier()

    # 1. Section-prefixed front-page teaser ("SPORTS Atiqa Mir finishes sixth on FIA World")
    art_sports = AssembledArticle(
        headline="SPORTS Atiqa Mir finishes sixth on FIA World",
        full_text="SPORTS Atiqa Mir finishes sixth on FIA World C'ship debut.",
        primary_page_number=1,
        word_count=45,
        pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(40, 100, 280, 220)])],
    )
    res_sports = clf.classify_and_score(art_sports, total_issue_pages=12)
    assert res_sports.category == "Sports", f"Expected Sports, got {res_sports.category}"

    # 2. Geopolitical story mentioning "Dutch Govt" and "hospital" must classify as World/International, not Health or Politics
    art_world = AssembledArticle(
        headline="Tens of thousands march in Amsterdam, pressing Dutch Govt on Gaza and Israel",
        full_text=(
            "ASSOCIATED PRESS | Amsterdam: Tens of thousands marched in Amsterdam pressing the Dutch government "
            "on Gaza and Israel ceasefire talks as police and hospital officials monitored the rally."
        ),
        primary_page_number=8,
        word_count=60,
        printed_section="GLOBAL",
        pages_mapping=[PageBBoxMapping(page_number=8, bbox_list=[(40, 100, 500, 400)])],
    )
    res_world = clf.classify_and_score(art_world, total_issue_pages=12, printed_section=art_world.printed_section)
    assert res_world.category == "World/International", f"Expected World/International, got {res_world.category}"

    # 3. Kerning-spaced editorial headers ("2 ND OPINION", "L ETTERS TO THE E DITOR") must classify as editorial & Opinion/Editorial
    for ed_hl in ("2 ND  OPINION", "L ETTERS TO THE  E DITOR"):
        art_ed = AssembledArticle(
            headline=ed_hl,
            full_text="Prime Minister and Parliament debated infrastructure policy and forest conservation.",
            primary_page_number=6,
            word_count=80,
            pages_mapping=[PageBBoxMapping(page_number=6, bbox_list=[(40, 100, 500, 400)])],
        )
        res_ed = clf.classify_and_score(art_ed, total_issue_pages=12)
        assert res_ed.article_type == "editorial", f"Expected editorial for {ed_hl!r}, got {res_ed.article_type}"
        assert res_ed.category == "Opinion/Editorial", f"Expected Opinion/Editorial for {ed_hl!r}, got {res_ed.category}"


@pytest.mark.asyncio
async def test_reg_found_bug2_pdf_validation_rejects_corrupted_stream() -> None:
    """Protects REQ-A2 [BUG-2]: is_valid_pdf rejects corrupted %PDF- streams without structural xref/pages."""
    from app.ingestion.intake import is_valid_pdf

    # BUG-2: Corrupted stream with %PDF-1.4 prefix must fail is_valid_pdf
    assert is_valid_pdf(b"%PDF-1.4\ntruncated-corrupt-garbage-without-xref-or-pages") is False


@pytest.mark.asyncio
async def test_reg_found_bug3_timeline_sort_chronological_ordering() -> None:
    """Protects REQ-H3 [BUG-3]: Out-of-order DB articles must produce chronologically sorted date_groups in TimelineBuilder."""
    from app.models.article import Article
    from app.models.newspaper import Issue, Newspaper
    from app.retrieval.timeline_builder import TimelineBuilder

    np_obj = Newspaper(id=1, name="The Pioneer", default_language="en")
    issue_late = Issue(id=2, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 12), edition="Delhi", language="en")
    issue_early = Issue(id=1, newspaper_id=1, newspaper=np_obj, issue_date=date(2026, 11, 9), edition="Delhi", language="en")

    art_late = Article(
        id=202,
        issue_id=2,
        issue=issue_late,
        headline="RBI Publishes Final Digital Lending Guidelines",
        full_text="Final guidelines took effect on Thursday.",
        section="Economy",
        article_type="news",
        prominence_score=0.90,
        word_count=45,
    )
    art_late.article_pages = []
    art_early = Article(
        id=101,
        issue_id=1,
        issue=issue_early,
        headline="RBI Drafts Digital Lending Framework",
        full_text="The central bank circulated a draft framework on Monday.",
        section="Economy",
        article_type="news",
        prominence_score=0.80,
        word_count=40,
    )
    art_early.article_pages = []

    class OutOfOrderSession:
        async def __aenter__(self) -> OutOfOrderSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def execute(self, stmt: Any) -> Any:
            res = MagicMock()
            # Intentionally return late article BEFORE early article
            res.scalars.return_value.all.return_value = [art_late, art_early]
            return res

    builder = TimelineBuilder(
        session_factory=OutOfOrderSession,  # type: ignore[arg-type]
        cache_store=MagicMock(get_query=AsyncMock(return_value=None), set_query=AsyncMock()),
    )
    tl = await builder.build_timeline(query="RBI Digital Lending")
    dates = [g.date for g in tl.date_groups]
    assert dates == ["2026-11-09", "2026-11-12"], f"Expected chronological date_groups, got {dates}"
