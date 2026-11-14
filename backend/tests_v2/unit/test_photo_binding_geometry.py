"""Unit tests for calibrated photo-to-article binding, DPI coordinate alignment, and masthead filtering (REQ-D1..REQ-D3 [Stage 1.3])."""

from __future__ import annotations

from unittest.mock import MagicMock

import pymupdf
import pytest

from app.core.config import Settings
from app.ingestion.detector import PDFPageDetector
from app.ingestion.layout import ArticleSegmenter, LayoutAnalyzer
from app.ingestion.media_extractor import MediaExtractor
from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem

pytestmark = pytest.mark.unit


def _make_media_extractor(**settings_overrides: float) -> MediaExtractor:
    ext = MediaExtractor(db=MagicMock(), minio=MagicMock())
    if settings_overrides:
        ext._settings = Settings(**settings_overrides)
    return ext


def test_photo_directly_beside_article_binds_and_beats_farther_below_column() -> None:
    """Protects REQ-D1 [Stage 1.3]: A photo directly beside an article column (high v_overlap, h_overlap=0) binds to it rather than a farther below-column story."""
    media_ext = _make_media_extractor()
    envelopes = [
        (
            101,
            (420.0, 120.0, 820.0, 520.0),
            "Rail Corridor Expansion Clears Cabinet Review",
            [(420.0, 120.0, 820.0, 520.0)],
        ),
        (
            102,
            (80.0, 760.0, 390.0, 1200.0),
            "Municipal Water Supply Schedule Revised",
            [(80.0, 760.0, 390.0, 1200.0)],
        ),
    ]
    # Directly beside article 101 (dx=30px, v_overlap=1.0), while 260px above unrelated 102 in same X-column
    bound = media_ext.resolve_photo_article_binding(
        photo_bbox=(80.0, 150.0, 390.0, 480.0),
        article_envelopes=envelopes,
        caption="",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert bound == 101


def test_photo_inside_article_binds_and_giant_envelope_requires_block_hit() -> None:
    """Protects REQ-D1 [Stage 1.3]: Photos inside an article bind reliably, while >40%-page giant envelopes only earn containment inside constituent blocks."""
    media_ext = _make_media_extractor()
    envelopes = [
        (
            201,
            (40.0, 100.0, 1140.0, 1650.0),
            "Full-Spread Special Feature",
            [(40.0, 100.0, 320.0, 600.0), (880.0, 1100.0, 1140.0, 1650.0)],
        ),
        (
            202,
            (400.0, 550.0, 780.0, 1020.0),
            "Urban Transit Authority Adds Electric Buses",
            [(400.0, 550.0, 780.0, 1020.0)],
        ),
    ]
    # Photo sits inside article 202 (which also falls geographically inside 201's bounding box)
    bound = media_ext.resolve_photo_article_binding(
        photo_bbox=(440.0, 610.0, 740.0, 890.0),
        article_envelopes=envelopes,
        caption="",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert bound == 202


def test_photo_between_two_articles_without_caption_orphans_and_with_caption_binds() -> None:
    """Protects REQ-D1 [Stage 1.3]: An equidistant photo between two distinct articles orphans (None) when uncaptioned, but binds when a caption disambiguates."""
    media_ext = _make_media_extractor()
    envelopes = [
        (
            301,
            (80.0, 100.0, 520.0, 400.0),
            "Supreme Court Orders Air Quality Task Force",
            [(80.0, 100.0, 520.0, 400.0)],
        ),
        (
            302,
            (80.0, 600.0, 520.0, 900.0),
            "Reserve Bank Holds Benchmark Repo Rate Steady",
            [(80.0, 600.0, 520.0, 900.0)],
        ),
    ]
    mid_photo = (100.0, 430.0, 500.0, 570.0)  # Exactly dy=30px from both 301 and 302

    unbound = media_ext.resolve_photo_article_binding(
        photo_bbox=mid_photo,
        article_envelopes=envelopes,
        caption="",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert unbound is None

    disambiguated = media_ext.resolve_photo_article_binding(
        photo_bbox=mid_photo,
        article_envelopes=envelopes,
        caption="Reserve Bank officials review repo rate guidance in Mumbai.",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert disambiguated == 302


@pytest.mark.parametrize(
    "ad_caption",
    [
        "Advertisement: Festive Electronics Sale — Flat 50% Off",
        "Commercial Feature: Luxury Residences Opening This Weekend",
        "Promotional Feature: Book Now and Call Toll Free 1800-111-222",
    ],
)
def test_ad_photo_never_binds_to_news_article(ad_caption: str) -> None:
    """Protects REQ-D3 [Stage 1.3]: Advertisement or commercial-feature photos never bind to news articles even when spatially overlapping."""
    media_ext = _make_media_extractor()
    envelopes = [
        (401, (60.0, 100.0, 520.0, 600.0), "Parliament Passes Clean Energy Tariff Bill", [(60.0, 100.0, 520.0, 600.0)]),
    ]
    # Even if positioned directly over news article 401 with no [Advertisement] envelope on page
    assert media_ext.resolve_photo_article_binding((100.0, 200.0, 480.0, 450.0), envelopes, ad_caption, 1200.0, 1800.0) is None
    envelopes_with_ad = envelopes + [
        (402, (60.0, 650.0, 520.0, 1100.0), "[Advertisement] Mega Festive Sale", [(60.0, 650.0, 520.0, 1100.0)]),
    ]
    assert media_ext.resolve_photo_article_binding((100.0, 200.0, 480.0, 450.0), envelopes_with_ad, ad_caption, 1200.0, 1800.0) is None


def test_distant_same_column_photo_orphans_and_thresholds_come_from_config() -> None:
    """Protects REQ-D1 [Stage 1.3]: Column-aligned photos far below any article (> max distance) orphan instead of false-binding, using Settings thresholds."""
    media_ext = _make_media_extractor()
    envelopes = [
        (
            501,
            (60.0, 100.0, 520.0, 420.0),
            "Editorial Column on Urban Infrastructure",
            [(60.0, 100.0, 520.0, 420.0)],
        ),
    ]
    # Bottom-of-page standalone Pic Talk feature 1,100px below article in same X column
    bound = media_ext.resolve_photo_article_binding(
        photo_bbox=(60.0, 1520.0, 520.0, 1780.0),
        article_envelopes=envelopes,
        caption="",
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert bound is None

    # Config-driven threshold check: raising threshold above proximity score orphans a borderline distant item
    loose_ext = _make_media_extractor(photo_bind_score_threshold=0.20)
    strict_ext = _make_media_extractor(photo_bind_score_threshold=0.70)
    borderline = (60.0, 640.0, 520.0, 860.0)  # dy=220px -> prox~0.633, score~0.506
    assert loose_ext.resolve_photo_article_binding(borderline, envelopes, "", 1200.0, 1800.0) == 501
    assert strict_ext.resolve_photo_article_binding(borderline, envelopes, "", 1200.0, 1800.0) is None


def test_pdf_page_detector_keeps_top_lead_photo_at_y0_06h_and_strips_masthead() -> None:
    """Protects REQ-D3 [Stage 1.3]: Masthead strip filtering (y0 <= 0.05h and y1 <= 0.14h) never deletes a legitimate front-page lead photo at y0 ~ 0.06h."""
    doc = pymupdf.open()
    w_pt, h_pt = 600.0, 1000.0
    page = doc.new_page(width=w_pt, height=h_pt)

    # 1. Recurring top-masthead logo strip (y0=0.015h, y1=0.085h -> inside top 5%/14% zone)
    mast_pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 70), False)
    mast_pix.clear_with(180)
    page.insert_image(pymupdf.Rect(100, h_pt * 0.015, 500, h_pt * 0.085), pixmap=mast_pix)

    # 2. Large front-page lead photo starting right below header (y0=0.06h, y1=0.32h)
    lead_pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 320, 260), False)
    lead_pix.clear_with(90)
    page.insert_image(pymupdf.Rect(140, h_pt * 0.06, 460, h_pt * 0.32), pixmap=lead_pix)

    pdf_bytes = doc.tobytes()
    doc.close()

    res = PDFPageDetector().analyze_document_bytes(pdf_bytes, dpi=150)[0]
    scale = 150.0 / 72.0
    h_px = res.page_height * scale
    assert len(res.image_boxes) == 1
    assert res.image_boxes[0][1] == pytest.approx(h_px * 0.06, abs=5.0)
    assert res.image_boxes[0][3] == pytest.approx(h_px * 0.32, abs=5.0)


    # Compact top-zone lead photo extending well below 0.14h (y0=0.04h, y1=0.22h) must also survive
    doc2 = pymupdf.open()
    page2 = doc2.new_page(width=w_pt, height=h_pt)
    page2.insert_image(pymupdf.Rect(140, h_pt * 0.04, 460, h_pt * 0.22), pixmap=lead_pix)
    res2 = PDFPageDetector().analyze_document_bytes(doc2.tobytes(), dpi=150)[0]
    doc2.close()
    assert len(res2.image_boxes) == 1


def test_pdf_page_detector_blocks_and_image_boxes_share_dpi_pixel_space() -> None:
    """Protects REQ-C2, REQ-D1 [Stage 1.3]: DigitalTextBlock bboxes match image_boxes in DPI-scaled pixel coordinates so lower-right articles bind lower-right photos."""
    doc = pymupdf.open()
    page = doc.new_page(width=792.0, height=1224.0)
    page.insert_text((40, 40), "THE PIONEER | NEW DELHI | 10 NOVEMBER 2026 | PAGE 1", fontsize=11)
    page.insert_text((40, 130), "City Park Renovated For Morning Walkers", fontsize=18)
    page.insert_textbox(pymupdf.Rect(40, 165, 280, 380), "NEW DELHI: Municipal officials reopened the landscaped walking trail with solar lighting.", fontsize=10.5)
    page.insert_text((450, 760), "Metro Tunnel Breakthrough Reaches Station", fontsize=18)
    page.insert_textbox(
        pymupdf.Rect(450, 795, 750, 1080),
        "NEW DELHI: Engineers completed the underground metro tunnel breakthrough on Tuesday morning for the southern corridor.",
        fontsize=10.5,
    )
    img_pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 220, 160), False)
    img_pix.clear_with(120)
    page.insert_image(pymupdf.Rect(460, 865, 720, 1015), pixmap=img_pix)
    pdf_bytes = doc.tobytes()
    doc.close()

    res = PDFPageDetector().analyze_document_bytes(pdf_bytes, dpi=150)[0]
    scale = 150.0 / 72.0
    w_px, h_px = int(res.page_width * scale), int(res.page_height * scale)

    metro_blocks = [b for b in res.blocks if "Metro Tunnel" in b.text]
    assert metro_blocks
    assert metro_blocks[0].bbox[0] == pytest.approx(450.0 * scale, abs=15.0)
    assert metro_blocks[0].bbox[1] == pytest.approx(740.0 * scale, abs=30.0)
    assert len(res.image_boxes) == 1

    layout = LayoutAnalyzer().analyze_from_text_blocks(1, w_px, h_px, digital_blocks=res.blocks)
    articles = ArticleSegmenter().segment_page(1, ordered_blocks=layout.reading_order)
    envs = [
        (i + 1, (min(b[0] for b in a.bbox_list), min(b[1] for b in a.bbox_list), max(b[2] for b in a.bbox_list), max(b[3] for b in a.bbox_list)), a.headline, a.bbox_list)
        for i, a in enumerate(articles) if a.bbox_list
    ]
    metro_ids = [aid for aid, _env, hl, _b in envs if "Metro Tunnel" in hl]
    assert metro_ids
    assert _make_media_extractor().resolve_photo_article_binding(res.image_boxes[0], envs, "", float(w_px), float(h_px)) == metro_ids[0]


def test_docling_extract_page_media_items_strips_top_masthead_keeps_lead_photo() -> None:
    """Protects REQ-D3 [Stage 1.3]: Docling media extraction drops top-masthead strip banners when page height is supplied while preserving lead photos at y0 ~ 0.06h."""
    parser = DoclingLayoutParser(is_cloud=False)
    items = [
        DoclingParsedItem(label="picture", text="", bbox=(200.0, 25.0, 1600.0, 310.0), page_number=1),
        DoclingParsedItem(label="picture", text="", bbox=(120.0, 180.0, 960.0, 880.0), page_number=1),
        DoclingParsedItem(label="caption", text="Delegates gather for the summit.", bbox=(120.0, 890.0, 960.0, 940.0), page_number=1),
    ]
    media = parser.extract_page_media_items(items, page_height_px=3000.0)
    assert len(media) == 1
    assert media[0].bbox == (120.0, 180.0, 960.0, 880.0)
    assert media[0].caption == "Delegates gather for the summit."
