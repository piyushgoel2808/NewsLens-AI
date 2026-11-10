"""Unit tests for PDF Intake & Newspaper Detection (REQ-A1, REQ-A2, REQ-B1..REQ-B6)."""

from __future__ import annotations

from datetime import date

import pymupdf
import pytest

from app.agent.extractor import extract_parameters_from_query
from app.core.config import get_settings
from app.ingestion.intake import compute_sha256, is_valid_pdf
from app.ingestion.metadata import (
    extract_newspaper_and_date_consensus,
    strip_dates_and_metadata,
)
from app.ingestion.storage import compress_pdf_bytes
from tests_v2.factories import make_synthetic_broadsheet_pdf

pytestmark = pytest.mark.unit


def test_pdf_validation_and_sha256_hashing(sample_broadsheet_pdf: bytes) -> None:
    """Protects REQ-A1, REQ-A2: Valid PDFs pass magic header checks and produce deterministic SHA-256; non-PDF bytes fail."""
    assert is_valid_pdf(sample_broadsheet_pdf) is True
    digest1 = compute_sha256(sample_broadsheet_pdf)
    digest2 = compute_sha256(sample_broadsheet_pdf)
    assert len(digest1) == 64 and digest1 == digest2

    for bad_payload in [b"", b"not a pdf", b"<html>error</html>", b"PK\x03\x04ziparchive"]:
        assert is_valid_pdf(bad_payload) is False


def test_compress_pdf_bytes_handles_valid_and_corrupt_streams(sample_broadsheet_pdf: bytes) -> None:
    """Protects REQ-A1, REQ-A2: Pre-ingestion PDF compression preserves readable pages and degrades safely on corrupt streams."""
    compressed, stats = compress_pdf_bytes(sample_broadsheet_pdf)
    assert is_valid_pdf(compressed) is True
    assert stats["original_bytes"] == len(sample_broadsheet_pdf)

    raw_corrupt = b"%PDF-1.4\nbroken-xref-stream"
    fallback_bytes, err_stats = compress_pdf_bytes(raw_corrupt)
    assert fallback_bytes == raw_corrupt
    assert err_stats["saved_bytes"] == 0


@pytest.mark.parametrize(
    ("filename", "query_text", "expected_brand"),
    [
        ("Hindustan Times_Delhi_20261110.pdf", "Summarize HT front page stories", "Hindustan Times"),
        ("Pioneer English Delhi 10-11.pdf", "What did The Pioneer report on inflation?", "The Pioneer"),
        ("ET_Mumbai_2026-08-27.pdf", "Compare Economic Times coverage", "The Economic Times"),
        ("The_Hindu_Chennai_15_Aug_2026.pdf", "Articles in The Hindu today", "The Hindu"),
        ("Mint_Delhi_20260730.pdf", "Livemint banking analysis", "Mint"),
        ("Indian_Express_2026_11_10.pdf", "IE editorial stories", "The Indian Express"),
    ],
)
def test_canonical_brand_alias_resolution_from_filenames_and_queries(
    filename: str,
    query_text: str,
    expected_brand: str,
) -> None:
    """Protects REQ-B1: newspaper_aliases.yaml resolves canonical brands consistently across ingestion and query extraction."""
    aliases = get_settings().load_newspaper_aliases()
    assert expected_brand in aliases

    pdf_bytes = make_synthetic_broadsheet_pdf(masthead="GENERIC NEWS HEADER")
    brand, _dt, _meta = extract_newspaper_and_date_consensus(pdf_bytes, filename=filename)
    assert brand == expected_brand

    params = extract_parameters_from_query(query_text)
    assert expected_brand in params.get("target_newspapers", []) or params.get("newspaper_name") == expected_brand


@pytest.mark.parametrize(
    ("filename", "header_text", "expected_date"),
    [
        ("Hindustan Times_Delhi_20261110.pdf", "NEW DELHI", date(2026, 11, 10)),
        ("Edition_10112026.pdf", "NEW DELHI", date(2026, 11, 10)),
        ("Broadsheet_2026_08_27.pdf", "MUMBAI", date(2026, 8, 27)),
        ("Paper_30_July_2026.pdf", "CHENNAI", date(2026, 7, 30)),
        ("issue_20240131_v2.pdf", "NEW DELHI", None),
        ("scan_12345678_tel_9120261110.pdf", "NEW DELHI", None),
    ],
)
def test_publication_date_extraction_and_non_date_token_rejection(
    filename: str,
    header_text: str,
    expected_date: date | None,
) -> None:
    """Protects REQ-B2: Multi-format dates are extracted while version/scan/phone digit runs are rejected."""
    pdf_bytes = make_synthetic_broadsheet_pdf(masthead=f"THE HINDU | {header_text}")
    _brand, detected_date, _meta = extract_newspaper_and_date_consensus(pdf_bytes, filename=filename)
    assert detected_date == expected_date


def test_ambiguous_short_date_requires_page_text_corroboration() -> None:
    """Protects REQ-B3: Short DD-MM filename token '10-11' resolves only when corroborated by page text."""
    uncorroborated_pdf = make_synthetic_broadsheet_pdf(masthead="THE PIONEER | NEW DELHI | PAGE 1")
    brand1, date1, meta1 = extract_newspaper_and_date_consensus(
        uncorroborated_pdf,
        filename="Pioneer English Delhi 10-11.pdf",
    )
    assert brand1 == "The Pioneer"
    assert date1 is None
    assert meta1["needs_review"] is True

    corroborated_pdf = make_synthetic_broadsheet_pdf(
        masthead="THE PIONEER | NEW DELHI | TUESDAY, 10 NOVEMBER 2026 | PAGE 1"
    )
    brand2, date2, meta2 = extract_newspaper_and_date_consensus(
        corroborated_pdf,
        filename="Pioneer English Delhi 10-11.pdf",
    )
    assert brand2 == "The Pioneer"
    assert date2 == date(2026, 11, 10)
    assert meta2["needs_review"] is False


def test_printer_imprint_and_syndicated_wire_credits_do_not_vote_for_brand() -> None:
    """Protects REQ-B5: Printer contractor imprints in footers and syndicated wire credits in body text never count as brand votes."""
    pdf_bytes = make_synthetic_broadsheet_pdf(
        pages_spec=[
            {
                "header": "THE PIONEER | NEW DELHI | 10 NOVEMBER 2026 | WWW.DAILYPIONEER.COM",
                "headline": "Global Markets React to Federal Reserve Signals",
                "body": (
                    "By arrangement with The Wall Street Journal and reported by The New York Times, "
                    "analysts according to The Washington Post expect rate stability."
                ),
                "footer": "Printed and published by XYZ and printed at The Indian Express (P) Ltd., Noida.",
            }
        ]
    )
    brand, pub_date, meta = extract_newspaper_and_date_consensus(
        pdf_bytes,
        filename="Pioneer English Delhi 10-11.pdf",
    )
    assert brand == "The Pioneer"
    assert pub_date == date(2026, 11, 10)
    doc_votes = meta.get("document_brand_votes", {})
    assert "The Indian Express" not in doc_votes
    assert "The Wall Street Journal" not in doc_votes
    assert "The New York Times" not in doc_votes
    assert meta["needs_review"] is False


def test_consensus_flags_needs_review_on_brand_conflict_or_missing_date() -> None:
    """Protects REQ-B6: Conflicting filename vs multi-page running folio brands set needs_review=True with clear reasons."""
    doc = pymupdf.open()
    for pno in range(1, 5):
        page = doc.new_page(width=600, height=840)
        page.insert_text(
            pymupdf.Point(36, 28),
            f"THE HINDU | CHENNAI | TUESDAY, 10 NOVEMBER 2026 | PAGE {pno}",
            fontsize=10,
        )
    conflict_pdf = doc.tobytes()
    doc.close()

    brand, pub_date, meta = extract_newspaper_and_date_consensus(
        conflict_pdf,
        filename="Hindustan_Times_2026-11-10.pdf",
    )
    assert pub_date == date(2026, 11, 10)
    assert meta["needs_review"] is True
    assert any("brand_conflict" in r for r in meta["needs_review_reasons"])
    assert brand == "The Hindu"


def test_strip_dates_and_metadata_cleans_running_folios() -> None:
    """Protects REQ-B2: strip_dates_and_metadata removes dates, days, volumes, and prices while preserving section titles."""
    raw = "THE PIONEER | WEDNESDAY, 10 NOVEMBER 2026 | VOL. 14 NO. 22 | RS. 5.00 | NATIONAL POLITICS"
    cleaned = strip_dates_and_metadata(raw)
    assert "2026" not in cleaned
    assert "NOVEMBER" not in cleaned.upper()
    assert "VOL." not in cleaned.upper()
    assert "NATIONAL POLITICS" in cleaned
