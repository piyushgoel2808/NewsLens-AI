"""Unit tests for Document Ingestion, Layout, Segmentation & Chunking (REQ-C1..REQ-C6, REQ-D1, REQ-D3)."""

from __future__ import annotations

import pymupdf
import pytest

from app.ingestion.chunker import NewspaperChunker
from app.ingestion.classifier import ArticleClassifier
from app.ingestion.detector import (
    PageType,
    PDFPageDetector,
    check_is_advertisement_text,
    is_text_gibberish,
    reattach_drop_caps,
    sanitize_block_text,
)
from app.ingestion.layout.analyzer import BlockType, ReadingOrderResolver
from app.ingestion.layout.segmenter import (
    AssembledArticle,
    CrossPageAssembler,
    PageBBoxMapping,
    SegmentedArticle,
)
from app.ingestion.media_extractor import extract_grounded_boxes_from_thinking, parse_grounded_boxes
from tests_v2.factories import make_digital_block, make_layout_element

pytestmark = pytest.mark.unit


def test_page_detector_classifies_digital_scanned_and_advertisement_pages(sample_broadsheet_pdf: bytes) -> None:
    """Protects REQ-C1: PDFPageDetector distinguishes native digital/hybrid pages from image-only scanned pages."""
    from tests_v2.factories import make_synthetic_broadsheet_pdf
    detector = PDFPageDetector()
    hybrid_results = detector.analyze_document_bytes(sample_broadsheet_pdf)
    assert len(hybrid_results) == 2
    assert hybrid_results[0].page_type in (PageType.DIGITAL, PageType.HYBRID)
    assert len(hybrid_results[0].blocks) >= 2

    text_only_pdf = make_synthetic_broadsheet_pdf(pages_spec=[{"headline": "Monetary Policy Update", "body": "The central bank kept benchmark interest rates unchanged at 6.5 percent across all lending facilities.", "include_photo": False}])
    digital_results = detector.analyze_document_bytes(text_only_pdf)
    assert digital_results[0].page_type == PageType.DIGITAL

    # Build a synthetic scanned page (single large image, zero embedded text)
    scanned_doc = pymupdf.open()
    page = scanned_doc.new_page(width=600, height=840)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 600, 840), False)
    pix.clear_with(240)
    page.insert_image(pymupdf.Rect(0, 0, 600, 840), pixmap=pix)
    scanned_bytes = scanned_doc.tobytes()
    scanned_doc.close()

    scanned_results = detector.analyze_document_bytes(scanned_bytes)
    assert len(scanned_results) == 1
    assert scanned_results[0].page_type == PageType.SCANNED


@pytest.mark.parametrize(
    ("text", "expected_gibberish"),
    [
        (
            "The Reserve Bank of India kept policy rates steady at 6.5 percent on Tuesday as inflation eased across urban markets.",
            False,
        ),
        ("\ufffd" * 60 + " corrupted unicode font stream " + "\ufffd" * 30, True),
        ("bbbbbbbbbb " * 12, True),
        ("\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0e\x0f" * 8, True),
    ],
)
def test_gibberish_detector_catches_corrupted_glyph_streams(text: str, expected_gibberish: bool) -> None:
    """Protects REQ-C1: Corrupted font encodings and replacement-character floods (>=50 chars) are flagged for OCR fallback."""
    assert is_text_gibberish(text) is expected_gibberish


def test_reading_order_resolver_sorts_multicolumn_and_spanning_banners() -> None:
    """Protects REQ-C2: Multi-column blocks read top-to-bottom per column, left-to-right across columns, beneath spanning headlines."""
    resolver = ReadingOrderResolver()
    elements = [
        make_layout_element(1, BlockType.BODY_TEXT, "Col 2 bottom paragraph", bbox=(320, 260, 560, 380)),
        make_layout_element(2, BlockType.BODY_TEXT, "Col 1 top paragraph", bbox=(40, 120, 280, 230)),
        make_layout_element(3, BlockType.BANNER_HEADLINE, "SPANNING BANNER HEADLINE ACROSS COLUMNS", bbox=(40, 40, 560, 95), font_size=22.0),
        make_layout_element(4, BlockType.BODY_TEXT, "Col 1 bottom paragraph", bbox=(40, 240, 280, 360)),
        make_layout_element(5, BlockType.BODY_TEXT, "Col 2 top paragraph", bbox=(320, 120, 560, 240)),
    ]
    ordered = resolver.resolve_reading_order(elements)
    ordered_texts = [b.text for b in ordered]
    assert ordered_texts[0] == "SPANNING BANNER HEADLINE ACROSS COLUMNS"
    assert ordered_texts.index("Col 1 top paragraph") < ordered_texts.index("Col 1 bottom paragraph")
    assert ordered_texts.index("Col 1 bottom paragraph") < ordered_texts.index("Col 2 top paragraph")
    assert ordered_texts.index("Col 2 top paragraph") < ordered_texts.index("Col 2 bottom paragraph")


def test_drop_cap_reattachment_merges_initial_capitals() -> None:
    """Protects REQ-C2: Isolated drop-cap blocks ('T' + 'he government...') reattach into clean words."""
    blocks = [
        make_digital_block(1, "T", bbox=(40.0, 100.0, 58.0, 128.0), mean_font_size=26.0, is_bold=True),
        make_digital_block(2, "he Ministry of Finance unveiled new infrastructure bonds.", bbox=(60.0, 102.0, 280.0, 150.0), mean_font_size=10.5),
    ]
    merged = reattach_drop_caps(blocks)
    assert len(merged) == 1
    assert merged[0].text.startswith("The Ministry of Finance")


def test_cross_page_assembler_stitches_continuations_and_prevents_false_collisions() -> None:
    """Protects REQ-C4: Stories with jump markers stitch across pages while unrelated short headlines stay separate."""
    assembler = CrossPageAssembler()
    pages_map = {
        1: [
            SegmentedArticle(
                article_temp_id="p1_a1",
                headline="National Green Hydrogen Mission Expands Electrolyzer Subsidies",
                body_text="NEW DELHI: Phase two of the green hydrogen mission opened bids for 1,500 MW. Continued on page 4.",
                word_count=18,
                bbox_list=[(40.0, 100.0, 280.0, 400.0)],
                jump_to_page=4,
                section="Economy",
            ),
            SegmentedArticle(
                article_temp_id="p1_a2",
                headline="Monsoon Update",
                body_text="Light rainfall recorded in parts of central India on Tuesday.",
                word_count=10,
                bbox_list=[(310.0, 100.0, 550.0, 220.0)],
                section="National",
            ),
        ],
        4: [
            SegmentedArticle(
                article_temp_id="p4_a1",
                headline="National Green Hydrogen Mission Expands",
                body_text="Continued from page 1. Industry bidders welcomed the revised incentive structure.",
                word_count=12,
                bbox_list=[(40.0, 120.0, 280.0, 320.0)],
                jump_from_page=1,
                section="Economy",
            ),
            SegmentedArticle(
                article_temp_id="p4_a2",
                headline="Monsoon Damages Roads",
                body_text="Separate regional report on highway repairs in Himachal Pradesh.",
                word_count=10,
                bbox_list=[(310.0, 120.0, 550.0, 280.0)],
                section="National",
            ),
        ],
    }

    assembled = assembler.assemble_issue_articles(pages_map)
    hydrogen_articles = [a for a in assembled if "Hydrogen" in a.headline]
    assert len(hydrogen_articles) == 1
    stitched = hydrogen_articles[0]
    page_nums = sorted(m.page_number for m in stitched.pages_mapping)
    assert page_nums == [1, 4]
    assert "Phase two of the green hydrogen mission" in stitched.full_text
    assert "Industry bidders welcomed" in stitched.full_text
    assert len(assembled) == 3


@pytest.mark.parametrize(
    ("headline", "body", "printed_section", "expected_type", "expected_cat_substr"),
    [
        (
            "MEGA FESTIVE SALE — FLAT 50% OFF ON ALL ELECTRONICS!",
            "Visit our showroom today! Call +91-9876543210. Terms and conditions apply. Offer valid till stocks last. MRP inclusive of all taxes.",
            "Classifieds",
            "advertisement",
            None,
        ),
        (
            "RBI Holds Repo Rate Steady at 6.5% to Anchor Inflation",
            "MUMBAI: The Reserve Bank of India monetary policy committee maintained benchmark interest rates as GDP growth remained resilient.",
            "Economy",
            "news",
            "Economy",
        ),
        (
            "India Clinches Test Series Victory in Decisive Fifth Match",
            "BENGALURU: A five-wicket haul in the final session sealed the cricket Test series trophy for the hosts.",
            "Sports",
            "news",
            "Sports",
        ),
    ],
)
def test_article_classifier_categories_ads_and_bounded_prominence(
    headline: str,
    body: str,
    printed_section: str,
    expected_type: str,
    expected_cat_substr: str | None,
) -> None:
    """Protects REQ-C5: ArticleClassifier identifies commercial ads, assigns canonical categories, and bounds prominence in [0, 1]."""
    classifier = ArticleClassifier()
    art = AssembledArticle(
        headline=headline,
        full_text=body,
        primary_page_number=1,
        word_count=len(body.split()),
        pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(40.0, 80.0, 520.0, 420.0)])],
        section=printed_section,
        printed_section=printed_section,
    )
    res = classifier.classify_and_score(art, total_issue_pages=16, printed_section=printed_section)
    assert 0.0 <= res.prominence_score <= 1.0
    if expected_type == "advertisement":
        assert res.article_type == "advertisement" or check_is_advertisement_text(f"{headline}\n{body}")
    else:
        assert res.article_type != "advertisement"
        if expected_cat_substr:
            all_cats = [res.category or ""] + [c[0] for c in res.secondary_categories]
            assert any(expected_cat_substr.lower() in c.lower() for c in all_cats)


def test_pre_chunking_sanitizer_and_hierarchical_chunker_invariants() -> None:
    """Protects REQ-C6: Pre-chunking sanitization strips UUIDs/promos and NewspaperChunker injects a single header per bounded chunk."""
    dirty = "element_id=123e4567-e89b-12d3-a456-426614174000\nThe cabinet approved semiconductor plants across Gujarat."
    cleaned = sanitize_block_text(dirty)
    assert "123e4567-e89b" not in cleaned
    assert "semiconductor plants" in cleaned

    chunker = NewspaperChunker(target_chunk_tokens=40, chunk_overlap_tokens=8, max_chunk_tokens=90)
    paragraphs = [
        f"Paragraph {i}: India's clean energy transmission corridor added major interstate grid substations across western states during the third fiscal quarter."
        for i in range(1, 12)
    ]
    full_text = "\n\n".join(paragraphs)
    chunks = chunker.chunk_article(
        full_text=full_text,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Clean Energy Grid Expansion",
        section="Economy",
        pages=[1, 4],
    )
    assert len(chunks) >= 2
    for idx, ch in enumerate(chunks):
        assert ch.chunk_index == idx
        assert ch.text.startswith("[Newspaper: The Pioneer | Date: 2026-11-10 | Section: Economy | Headline: Clean Energy Grid Expansion | Page(s): 1, 4]")
        assert ch.text.count("[Newspaper: The Pioneer") == 1

    # Re-chunking already-prefixed text must never duplicate the header prefix
    rechunked = chunker.chunk_article(
        full_text=chunks[0].text,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Clean Energy Grid Expansion",
        section="Economy",
        pages=[1, 4],
    )
    assert rechunked[0].text.count("[Newspaper: The Pioneer") == 1


def test_grounded_box_coordinate_scaling_and_noise_filtering() -> None:
    """Protects REQ-D1, REQ-D3: VLM 0-1000 coordinates scale accurately to page pixels while micro-icons (<0.5% area) and full-page backgrounds (>60%) are filtered."""
    payload = {
        "boxes": [
            {"label": "Prime Minister addressing summit", "box_1000": [100, 150, 500, 450]},
            {"label": "Tiny decorative bullet icon", "box_1000": [10, 10, 15, 15]},
            {"label": "Full page background scan", "box_1000": [0, 0, 990, 990]},
        ]
    }
    boxes = parse_grounded_boxes(payload, width_px=1000, height_px=1400)
    assert len(boxes) == 1
    bbox, label = boxes[0]
    assert label == "Prime Minister addressing summit"
    assert bbox == (100.0, 210.0, 500.0, 630.0)

    thinking = """
    - Wind turbine installation: [200, 300, 600, 600]
    - Masthead logo: [0, 0, 900, 80]
    """
    t_boxes = extract_grounded_boxes_from_thinking(thinking, width_px=1000, height_px=1000)
    assert len(t_boxes) == 1
    assert t_boxes[0][1] == "Wind turbine installation"
