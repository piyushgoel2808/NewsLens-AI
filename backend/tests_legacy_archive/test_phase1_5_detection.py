"""Phase 1.5 regression tests: newspaper_aliases.yaml, brand priority, filename/OCR dates, and needs_review."""

from __future__ import annotations

import pathlib
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf
import pytest

from app.core.config import Settings, get_settings
from app.ingestion.intake import IntakeService
from app.ingestion.metadata import extract_newspaper_and_date_consensus
from app.models.ingestion import IngestionJob
from app.models.newspaper import Issue, Newspaper
from app.retrieval.coverage_analyzer import CoverageAnalyzer, CoverageStatus

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEMO_DIR = PROJECT_ROOT / "Newspaper demo"
PIONEER_PDF = DEMO_DIR / "Pioneer English Delhi 10-11.pdf"
HT_PDF = DEMO_DIR / "Hindustan Times_Delhi_20261110.pdf"


def test_newspaper_aliases_yaml_loads_and_every_entry_resolves_from_realistic_filename(
    tmp_path: pathlib.Path,
) -> None:
    """Verify newspaper_aliases.yaml is loaded via Settings, overridable via env, and resolves every required brand."""
    settings = get_settings()
    aliases_map = settings.load_newspaper_aliases()

    required_canonical_brands = {
        "The Pioneer",
        "Hindustan Times",
        "The Hindu",
        "The Times of India",
        "The Indian Express",
        "Business Standard",
        "Mint",
        "The Economic Times",
        "Deccan Herald",
        "The Telegraph",
        "The Tribune",
        "Dainik Jagran",
        "Amar Ujala",
    }
    missing = required_canonical_brands - set(aliases_map.keys())
    assert not missing, f"Missing required canonical newspapers in newspaper_aliases.yaml: {missing}"

    # Verify every single canonical entry in newspaper_aliases.yaml resolves from a realistic filename
    minimal_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    for canonical_name, aliases in aliases_map.items():
        assert len(aliases) > 0, f"No aliases configured for {canonical_name}"
        sample_alias = aliases[0].replace(" ", "_")
        realistic_filename = f"{sample_alias}_Delhi_20261110.pdf"
        det_brand, det_date, _telem = extract_newspaper_and_date_consensus(
            pdf_bytes=minimal_pdf,
            max_pages=1,
            filename=realistic_filename,
        )
        assert det_brand == canonical_name, (
            f"Filename {realistic_filename!r} resolved to {det_brand!r}, expected {canonical_name!r}"
        )
        assert det_date == date(2026, 11, 10)

    # Verify NEWSPAPER_ALIASES_PATH override works
    custom_yaml = tmp_path / "custom_aliases.yaml"
    custom_yaml.write_text(
        'newspapers:\n  "Custom Metro Daily":\n    - "CUSTOM METRO"\n    - "CMD"\n',
        encoding="utf-8",
    )
    custom_settings = Settings(newspaper_aliases_path=str(custom_yaml))
    custom_map = custom_settings.load_newspaper_aliases()
    assert "Custom Metro Daily" in custom_map


def test_pioneer_demo_pdf_resolves_to_the_pioneer_not_indian_express() -> None:
    """Verify Pioneer English Delhi 10-11.pdf resolves to 'The Pioneer' and date 2026-11-10."""
    pdf_bytes = PIONEER_PDF.read_bytes()

    # 1. With real demo filename
    brand, dt, telem = extract_newspaper_and_date_consensus(
        pdf_bytes=pdf_bytes,
        max_pages=15,
        filename=PIONEER_PDF.name,
    )
    assert brand == "The Pioneer", f"Expected 'The Pioneer', got {brand!r} (votes={telem.get('brand_votes')})"
    assert dt == date(2026, 11, 10), f"Expected 2026-11-10, got {dt!r}"
    assert telem.get("needs_review") is False
    # Syndicated mentions of The Wall Street Journal in body columns must not receive brand votes
    assert "The Wall Street Journal" not in (telem.get("document_brand_votes") or {}), (
        f"Expected 0 document brand votes for WSJ on Pioneer, got {telem.get('document_brand_votes')}"
    )

    # 2. Even without filename (from Page 1 header / dailypioneer.com vs single Page 2 body mention)
    brand_no_fn, dt_no_fn, telem_no_fn = extract_newspaper_and_date_consensus(
        pdf_bytes=pdf_bytes,
        max_pages=15,
        filename=None,
    )
    assert brand_no_fn == "The Pioneer", (
        f"Without filename, expected 'The Pioneer', got {brand_no_fn!r} (votes={telem_no_fn.get('brand_votes')})"
    )
    assert dt_no_fn == date(2026, 11, 10)


def test_ht_demo_pdf_date_from_filename_and_cached_page1_top_crop_ocr() -> None:
    """Verify HT demo PDF resolves 2026-11-10 from filename and Page 1 top-crop OCR (capped at 1 cached OCR call)."""
    from app.ingestion.metadata import clear_page1_top_ocr_cache
    clear_page1_top_ocr_cache()
    ht_bytes = HT_PDF.read_bytes()

    ocr_call_counter = {"count": 0}

    def _mock_top_crop_ocr(image_bytes: bytes, filename: str | None = None) -> tuple[list[str], list[float]]:
        ocr_call_counter["count"] += 1
        return (
            [
                "HINDUSTAN TIMES",
                "NEW DELHI, TUESDAY, NOVEMBER 10, 2026",
            ],
            [0.98, 0.96],
        )

    with patch("app.ingestion.metadata._run_page1_top_crop_ocr_lines", side_effect=_mock_top_crop_ocr):
        # First call on scanned HT PDF (with generic filename so it must use Page 1 top-crop OCR for date)
        brand1, dt1, telem1 = extract_newspaper_and_date_consensus(
            pdf_bytes=ht_bytes,
            max_pages=15,
            filename="Hindustan Times_Delhi_20261110.pdf",
        )
        assert brand1 == "Hindustan Times"
        assert dt1 == date(2026, 11, 10)
        assert telem1.get("needs_review") is False
        assert ocr_call_counter["count"] <= 1

        # Second call on the same PDF bytes (simulating IntakeService followed by tasks.py) must hit cache
        brand2, dt2, telem2 = extract_newspaper_and_date_consensus(
            pdf_bytes=ht_bytes,
            max_pages=15,
            filename="scan_unlabeled.pdf",
        )
        assert brand2 == "Hindustan Times"
        assert dt2 == date(2026, 11, 10)
        assert ocr_call_counter["count"] == 1, (
            f"Expected Page 1 top-crop OCR to be called at most once across both runs, got {ocr_call_counter['count']}"
        )


def test_filename_starting_with_date_resolves_brand_and_date() -> None:
    """Negative/edge test 1: Filename starting with compact date (20261110_hindustan_times.pdf)."""
    minimal_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    brand, dt, telem = extract_newspaper_and_date_consensus(
        pdf_bytes=minimal_pdf,
        max_pages=1,
        filename="20261110_hindustan_times.pdf",
    )
    assert brand == "Hindustan Times"
    assert dt == date(2026, 11, 10)
    assert telem.get("needs_review") is False


def test_non_date_digit_runs_and_ambiguous_8_digit_rule() -> None:
    """Negative test 2: Non-date digit runs (issue_20240131_v2, scan_12345678, phone numbers) and DDMMYYYY vs YYYYMMDD."""
    minimal_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"

    for non_date_fn in (
        "issue_20240131_v2.pdf",
        "scan_12345678.pdf",
        "contact_9876543210.pdf",
        "tel_9120261110.pdf",
        "id_2026111099.pdf",
        "invalid_31022026.pdf",  # Feb 31 is not a valid calendar date
    ):
        _brand, dt, telem = extract_newspaper_and_date_consensus(
            pdf_bytes=minimal_pdf,
            max_pages=1,
            filename=non_date_fn,
        )
        assert dt is None, f"Expected no date for {non_date_fn!r}, but got {dt!r}"
        assert telem.get("needs_review") is True

    # Documented rule for 8-digit numbers:
    # - YYYYMMDD when first 4 digits are in 2020..2035 and month/day are valid (20261110 -> 2026-11-10)
    # - DDMMYYYY when last 4 digits are in 2020..2035 and day (01..31) / month (01..12) are valid (10112026 -> 2026-11-10)
    _, dt_ymd, _ = extract_newspaper_and_date_consensus(
        pdf_bytes=minimal_pdf,
        max_pages=1,
        filename="Hindustan_Times_20261110.pdf",
    )
    assert dt_ymd == date(2026, 11, 10)

    _, dt_dmy, _ = extract_newspaper_and_date_consensus(
        pdf_bytes=minimal_pdf,
        max_pages=1,
        filename="Hindustan_Times_10112026.pdf",
    )
    assert dt_dmy == date(2026, 11, 10)


def test_ambiguous_10_11_filename_requires_page_text_corroboration() -> None:
    """Negative test 3: Ambiguous '10-11' in filename alone must NOT guess a full date without page corroboration."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 40), "THE PIONEER - NEW DELHI EDITION", fontsize=14)
    pdf_without_date = doc.tobytes()
    doc.close()

    brand, dt, telem = extract_newspaper_and_date_consensus(
        pdf_bytes=pdf_without_date,
        max_pages=1,
        filename="Pioneer English Delhi 10-11.pdf",
    )
    assert brand == "The Pioneer"
    assert dt is None, f"Ambiguous '10-11' without year or page text must not invent a date, got {dt!r}"
    assert telem.get("needs_review") is True
    assert "missing_publication_date" in (telem.get("needs_review_reasons") or [])


def test_syndicated_body_mentions_do_not_vote_for_brand_or_trigger_needs_review() -> None:
    """Negative test 4: 3 syndicated mentions of another paper in page body must NOT count as brand votes or trigger needs_review."""
    doc = pymupdf.open()
    for p_idx in range(3):
        page = doc.new_page(width=1000, height=1500)
        # Running folio at top 4% (y=50)
        page.insert_text((60, 50), "TUESDAY, NOVEMBER 10, 2026", fontsize=11)
        # Syndicated article starting below folio zone (y=160..600, i.e. 10.6%..40% of page height)
        page.insert_text(
            (60, 160),
            "By Arrangement with The Wall Street Journal\n"
            "NEW YORK: According to The Wall Street Journal, global bond yields shifted.\n"
            "Analysts quoted by The Wall Street Journal noted steady institutional demand.",
            fontsize=11,
        )
    pdf_bytes = doc.tobytes()
    doc.close()

    brand, dt, telem = extract_newspaper_and_date_consensus(
        pdf_bytes=pdf_bytes,
        max_pages=3,
        filename="Pioneer English Delhi 10-11.pdf",
    )
    assert brand == "The Pioneer"
    assert dt == date(2026, 11, 10)
    assert "The Wall Street Journal" not in (telem.get("document_brand_votes") or {}), (
        f"Body mentions of The Wall Street Journal must not count as brand votes: {telem.get('document_brand_votes')}"
    )
    assert telem.get("needs_review") is False, (
        f"Syndicated body mentions must not trigger needs_review: {telem.get('needs_review_reasons')}"
    )


@pytest.mark.asyncio
async def test_needs_review_flagged_without_breaking_ingestion_status_consumers() -> None:
    """Verify needs_review does NOT overwrite Issue.ingestion_status into a non-completed state that breaks consumers."""
    pioneer_bytes = PIONEER_PDF.read_bytes()

    # 1. Conflict between filename ('The Hindu') and multi-page PDF consensus ('The Pioneer')
    brand, dt, telem = extract_newspaper_and_date_consensus(
        pdf_bytes=pioneer_bytes,
        max_pages=15,
        filename="The_Hindu_Delhi_20261110.pdf",
    )
    assert dt == date(2026, 11, 10)
    assert telem.get("needs_review") is True, f"Expected needs_review=True on conflict, got {telem}"
    assert telem.get("needs_review_reasons"), "Expected non-empty needs_review_reasons"

    # 2. Verify IntakeService keeps Issue.ingestion_status='pending' (not 'needs_review') while recording
    # needs_review on IngestionJob.error_log and issue.needs_review attribute so downstream consumers don't break
    mock_db = AsyncMock()
    mock_minio = AsyncMock()
    mock_qdrant = MagicMock()

    mock_all_news = MagicMock()
    mock_all_news.scalars.return_value.all.return_value = []
    mock_np_res = MagicMock()
    mock_np_res.scalar_one_or_none.return_value = Newspaper(id=1, name=brand or "The Pioneer")
    mock_issue_res = MagicMock()
    mock_issue_res.scalar_one_or_none.return_value = None
    mock_db.execute.side_effect = [mock_all_news, mock_np_res, mock_issue_res]

    added_objects: list[Any] = []

    def _capture_add(obj: Any) -> None:
        if getattr(obj, "id", None) is None and hasattr(obj, "id"):
            obj.id = len(added_objects) + 1
        added_objects.append(obj)

    mock_db.add = MagicMock(side_effect=_capture_add)

    intake = IntakeService(db=mock_db, minio=mock_minio, qdrant=mock_qdrant)
    intake_res = await intake.process_upload(
        file_bytes=pioneer_bytes,
        filename="The_Hindu_Delhi_20261110.pdf",
        newspaper_name="auto",
        issue_date=date(2026, 11, 10),
        edition="Delhi",
        language="en",
        force=False,
        has_explicit_date=False,
    )
    assert len(intake_res.issues_created) == 1
    created_issue = next(o for o in added_objects if isinstance(o, Issue))
    created_job = next(o for o in added_objects if isinstance(o, IngestionJob))

    assert created_issue.ingestion_status == "pending", (
        f"Issue.ingestion_status must stay 'pending' at intake (not 'needs_review'), got {created_issue.ingestion_status!r}"
    )
    assert getattr(created_issue, "needs_review", False) is True
    assert any(entry.get("needs_review") is True for entry in (created_job.error_log or []))

    # 3. Verify that once pipeline completes, Issue.ingestion_status == 'completed' so CoverageAnalyzer
    # does NOT return PROCESSING_ERROR on a completed issue that had needs_review=True
    created_issue.ingestion_status = "completed"
    mock_cov_session = AsyncMock()
    mock_cov_res = MagicMock()
    mock_cov_res.scalars.return_value.all.return_value = [created_issue]
    mock_cov_session.execute.return_value = mock_cov_res
    mock_cov_cm = AsyncMock()
    mock_cov_cm.__aenter__.return_value = mock_cov_session
    mock_cov_cm.__aexit__.return_value = None

    mock_hybrid = AsyncMock()
    mock_hybrid.search.return_value = []
    analyzer = CoverageAnalyzer(session_factory=lambda: mock_cov_cm, hybrid_search_engine=mock_hybrid)
    report = await analyzer.analyze_newspaper_coverage(
        newspaper=Newspaper(id=1, name="The Pioneer"),
        query_or_event="inflation",
        target_date="2026-11-10",
    )
    assert report.status == CoverageStatus.NOT_FOUND, (
        f"Expected NOT_FOUND for completed issue with 0 hits, got {report.status}"
    )


def test_query_extractor_resolves_pioneer_and_hindustan_times_from_aliases() -> None:
    """Verify baseline queries referencing Pioneer and Hindustan Times resolve to canonical newspaper names."""
    from app.agent.extractor import extract_parameters_from_query

    q_comp = extract_parameters_from_query("Compare Hindustan Times and Pioneer on 2026-11-10")
    assert q_comp.get("target_newspapers") == ["Hindustan Times", "The Pioneer"]
    assert q_comp.get("issue_date") == "2026-11-10"

    q_sum = extract_parameters_from_query("Summarize the Pioneer edition of 2026-11-10")
    assert q_sum.get("newspaper_name") == "The Pioneer"

    q_titles = extract_parameters_from_query("List all article titles from Pioneer")
    assert q_titles.get("newspaper_name") == "The Pioneer"
