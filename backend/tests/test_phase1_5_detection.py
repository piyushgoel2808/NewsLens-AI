"""Phase 1.5 regression tests: newspaper_aliases.yaml, brand priority, filename/OCR dates, and needs_review."""

from __future__ import annotations

import pathlib
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import Settings, get_settings
from app.ingestion.intake import IntakeService
from app.ingestion.metadata import extract_newspaper_and_date_consensus
from app.models.newspaper import Issue, Newspaper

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


@pytest.mark.asyncio
async def test_needs_review_flagged_on_conflict_or_low_confidence_without_blocking_ingestion() -> None:
    """Verify conflicting or low-confidence detection marks issue as needs_review without blocking ingestion."""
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

    # 2. Verify IntakeService does NOT block ingestion and records needs_review status + evidence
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
    assert created_issue.ingestion_status == "needs_review", (
        f"Expected Issue.ingestion_status='needs_review', got {created_issue.ingestion_status!r}"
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
