"""Unit tests for ingestion layout detectors, media extraction geometry, and taxonomy classification.

Protects: REQ-B1, REQ-C5, REQ-D2, REQ-D3 [Audit #3, #5].
"""

from __future__ import annotations

from app.agent.extractor import find_matching_brand, get_brand_patterns, has_named_brand
from app.ingestion.classifier import ArticleClassifier
from app.ingestion.layout import AssembledArticle
from app.ingestion.media_extractor import MediaExtractor
from app.ingestion.metadata import _DATE_PATTERNS, _parse_extracted_date


def test_extractor_get_brand_patterns_resolves_all_major_indian_broadsheets() -> None:
    """Protects REQ-B1: Extractor brand patterns detect Pioneer, Hindustan Times, Indian Express, and Mint."""
    patterns = get_brand_patterns()
    assert len(patterns) >= 5
    assert has_named_brand("Front page of The Pioneer Delhi edition") is True
    assert has_named_brand("Special editorial in Hindustan Times") is True
    assert find_matching_brand("According to Mint markets coverage") == "Mint"
    assert find_matching_brand("Random text without newspaper name") is None


def test_classifier_classifies_by_section_and_topics() -> None:
    """Protects REQ-C5 [Audit #5]: Classifier assigns canonical category without Front Page corruption."""
    classifier = ArticleClassifier()
    art = AssembledArticle(
        headline="Sensex Surges 500 Points on Foreign Inflows",
        full_text="MUMBAI: Benchmark indices closed higher on Friday driven by IT and banking stocks.",
        primary_page_number=1,
        word_count=50,
        printed_section="Market",
    )
    res = classifier.classify_and_score(art, total_issue_pages=12, printed_section="Market")
    assert res.category in ("Business & Markets", "Business", "Economy")
    assert res.section != "Front Page"
    assert res.is_front_page is True


def test_media_extractor_rejects_distant_and_ad_photos() -> None:
    """Protects REQ-D2, REQ-D3 [Audit #3]: Photos far from any article envelope or with ad captions remain orphans."""
    ext = MediaExtractor(db=None)  # type: ignore[arg-type]
    envelopes = [(101, (40.0, 40.0, 300.0, 300.0), "Prime Minister Speaks")]

    # Ad caption rejects binding
    ad_bind = ext.resolve_photo_article_binding(
        photo_bbox=(50.0, 50.0, 150.0, 150.0),
        article_envelopes=envelopes,
        caption="Commercial Feature: Special Festive Sale",
    )
    assert ad_bind is None

    # Distant photo rejects binding
    dist_bind = ext.resolve_photo_article_binding(
        photo_bbox=(700.0, 800.0, 900.0, 1000.0),
        article_envelopes=envelopes,
        caption="Unrelated scenery",
        page_width_px=1000.0,
        page_height_px=1400.0,
    )
    assert dist_bind is None


def test_masthead_and_date_extraction_identifies_clean_metadata() -> None:
    """Protects REQ-B1: Extractor and date parsers extract brand and publication date from masthead text."""
    text = "THE PIONEER | NEW DELHI | TUESDAY, NOVEMBER 10, 2026 | VOL. 160 NO. 312"
    brand = find_matching_brand(text)
    assert brand == "The Pioneer"

    dt = None
    for pat in _DATE_PATTERNS:
        m = pat.search(text)
        if m:
            dt = _parse_extracted_date(m.groups())
            if dt:
                break
    assert dt is not None
    assert str(dt) == "2026-11-10"
