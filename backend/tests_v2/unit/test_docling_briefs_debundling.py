"""Unit and synthetic PDF Docling tests for briefs debundling (Stage 2 Item 1, #4)."""

from __future__ import annotations

import pymupdf
import pytest

from app.ingestion.layout import SegmentedArticle, debundle_shorts_article
from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem

pytestmark = pytest.mark.unit


class _BareDoclingParser(DoclingLayoutParser):
    """Subclass skipping heavy ML converter init to test pure assembly logic."""

    def __init__(self) -> None:
        self._do_ocr = False
        self._do_table_structure = False
        self._options = None
        self._converter = None
        self._client = None
        self._is_cloud = False


def _long_prose(prefix: str, repeat: int = 8) -> str:
    sentence = (
        f"{prefix} utilities across western corridors expanded substation automation, "
        "battery dispatch telemetry, and transformer monitoring to lower peak evening transmission losses."
    )
    return " ".join([sentence] * repeat)


@pytest.mark.parametrize("banner", ["SHORTS", "IN BRIEF", "DIGEST", "SNIPPETS", "QUICK READS"])
def test_docling_debundles_1_to_4_word_briefs_under_brief_headers(banner: str) -> None:
    """Protects REQ-C3 [#4]: Under brief/digest banners, 1-to-4 word heads start discrete briefs instead of collapsing into internal subheads."""
    parser = _BareDoclingParser()
    items = [
        DoclingParsedItem(label="section_header", text=banner, bbox=(40.0, 80.0, 260.0, 105.0), page_number=3),
        DoclingParsedItem(label="section_header", text="Aviation", bbox=(40.0, 120.0, 140.0, 140.0), page_number=3),
        DoclingParsedItem(
            label="text",
            text="Domestic airlines carried 1.3 crore passengers in October, rising eleven percent year on year across trunk routes.",
            bbox=(40.0, 145.0, 260.0, 200.0),
            page_number=3,
        ),
        DoclingParsedItem(label="section_header", text="RBI holds rate", bbox=(40.0, 215.0, 190.0, 235.0), page_number=3),
        DoclingParsedItem(
            label="text",
            text="The central bank kept the benchmark repo rate steady at 6.5 percent while tracking monsoon food prices.",
            bbox=(40.0, 240.0, 260.0, 295.0),
            page_number=3,
        ),
        DoclingParsedItem(label="section_header", text="Metro opens Monday", bbox=(40.0, 310.0, 210.0, 330.0), page_number=3),
        DoclingParsedItem(
            label="text",
            text="East Delhi commuters can board the extended blue line from six in the morning with five-minute headway.",
            bbox=(40.0, 335.0, 260.0, 390.0),
            page_number=3,
        ),
        DoclingParsedItem(label="section_header", text="Gold hits new high", bbox=(40.0, 405.0, 220.0, 425.0), page_number=3),
        DoclingParsedItem(
            label="text",
            text="Bullion climbed 450 rupees per ten grams in local trade ahead of festival retail demand.",
            bbox=(40.0, 430.0, 260.0, 485.0),
            page_number=3,
        ),
    ]

    articles = parser.assemble_articles(page_number=3, items=items, width_px=1000, height_px=1400)
    assert len(articles) == 4, f"Expected 4 debundled briefs under {banner!r}, got {len(articles)}: {[a.headline for a in articles]}"
    headlines = [a.headline for a in articles]
    assert headlines == ["Aviation", "RBI holds rate", "Metro opens Monday", "Gold hits new high"]
    for art in articles:
        assert "### " not in art.body_text
    assert "airlines carried 1.3 crore" in articles[0].body_text
    assert "bullion climbed" in articles[3].body_text.lower()


def test_docling_debundles_1_to_4_word_heads_after_complete_short_item_without_banner() -> None:
    """Protects REQ-C3 [#4]: Even without an explicit brief banner, 1-to-4 word brief heads after a complete short item start new briefs."""
    parser = _BareDoclingParser()
    items = [
        DoclingParsedItem(label="section_header", text="Rupee rises today", bbox=(40.0, 120.0, 210.0, 142.0), page_number=4),
        DoclingParsedItem(
            label="text",
            text="The domestic currency gained nine paise against the dollar after foreign portfolio inflows resumed in equities.",
            bbox=(40.0, 148.0, 260.0, 210.0),
            page_number=4,
        ),
        DoclingParsedItem(label="section_header", text="Metro opens Monday", bbox=(40.0, 225.0, 220.0, 247.0), page_number=4),
        DoclingParsedItem(
            label="text",
            text="Commuters can use QR tickets across all twelve interchange stations beginning Monday morning.",
            bbox=(40.0, 252.0, 260.0, 310.0),
            page_number=4,
        ),
        DoclingParsedItem(label="section_header", text="Wheat sowing speeds up", bbox=(40.0, 325.0, 240.0, 347.0), page_number=4),
        DoclingParsedItem(
            label="text",
            text="Rabi wheat acreage expanded four percent across Punjab and Haryana backed by favorable soil moisture.",
            bbox=(40.0, 352.0, 260.0, 415.0),
            page_number=4,
        ),
    ]

    articles = parser.assemble_articles(page_number=4, items=items, width_px=1000, height_px=1400)
    assert [a.headline for a in articles] == [
        "Rupee rises today",
        "Metro opens Monday",
        "Wheat sowing speeds up",
    ]


def test_docling_splits_dateline_at_column_start_after_complete_short_item() -> None:
    """Protects REQ-C3 [#4]: A column-start dateline following a complete short item starts a new brief rather than appending blindly."""
    parser = _BareDoclingParser()
    items = [
        DoclingParsedItem(label="section_header", text="DIGEST", bbox=(40.0, 90.0, 260.0, 115.0), page_number=5),
        DoclingParsedItem(
            label="text",
            text="NEW DELHI: The aviation ministry cleared night landing slots at three regional airports on Tuesday.",
            bbox=(40.0, 125.0, 260.0, 185.0),
            page_number=5,
        ),
        DoclingParsedItem(
            label="text",
            text="MUMBAI: Western Railway will run twelve special suburban services during the weekend maintenance block.",
            bbox=(40.0, 195.0, 260.0, 255.0),
            page_number=5,
        ),
        DoclingParsedItem(
            label="text",
            text="BENGALURU — State utilities signed 400 MW battery storage agreements for evening peak demand.",
            bbox=(290.0, 125.0, 510.0, 185.0),
            page_number=5,
        ),
    ]

    articles = parser.assemble_articles(page_number=5, items=items, width_px=1000, height_px=1400)
    assert len(articles) == 3, f"Expected 3 dateline briefs, got {len(articles)}: {[a.headline for a in articles]}"
    assert "NEW DELHI:" in articles[0].body_text and "MUMBAI:" not in articles[0].body_text
    assert "MUMBAI:" in articles[1].body_text and "BENGALURU" not in articles[1].body_text
    assert "BENGALURU" in articles[2].body_text


def test_shared_debundler_handles_docling_blocks_without_type_mismatch() -> None:
    """Protects REQ-C3 [#4]: Docling output passes through the shared debundler cleanly without RawBlock/DoclingParsedItem type mismatch."""
    doc_item = DoclingParsedItem(
        label="text",
        text=(
            "• NEW DELHI: Ports cleared a record 120 million tonnes of coastal cargo during October.\n\n"
            "• CHENNAI: Automakers rolled out two budget electric hatchbacks for fleet operators.\n\n"
            "• PUNE: Heavy rains prompted reservoir authorities to release 5,000 cusecs downstream."
        ),
        bbox=(40.0, 120.0, 280.0, 420.0),
        page_number=7,
    )
    bundled = SegmentedArticle(
        article_temp_id="doc_p7_1",
        headline="IN BRIEF",
        body_text=doc_item.text,
        word_count=len(doc_item.text.split()),
        bbox_list=[doc_item.bbox],
        raw_blocks=[doc_item],
        section="News Briefs",
        printed_section="News Briefs",
    )

    split_articles = debundle_shorts_article(bundled, page_number=7, start_idx=1)
    assert len(split_articles) == 3
    for brief in split_articles:
        assert brief.headline.startswith("[Shorts]")
        assert brief.section == "News Briefs"
        assert brief.printed_section == "News Briefs"


def test_docling_preserves_long_single_article_with_short_bold_subhead() -> None:
    """Protects REQ-C3 [#4]: Negative case — a long single article containing a 1-to-4 word internal subhead remains ONE article."""
    parser = _BareDoclingParser()
    items = [
        DoclingParsedItem(
            label="section_header",
            text="National Solar Corridor Cuts Industrial Grid Losses Across Western States",
            bbox=(40.0, 90.0, 680.0, 130.0),
            page_number=2,
        ),
        DoclingParsedItem(label="text", text="By Siddharth Roy", bbox=(40.0, 136.0, 220.0, 152.0), page_number=2),
        DoclingParsedItem(
            label="text",
            text=_long_prose("NEW DELHI: State transmission", repeat=5),
            bbox=(40.0, 160.0, 340.0, 420.0),
            page_number=2,
        ),
        DoclingParsedItem(
            label="section_header",
            text="STRONG FOUNDATION",
            bbox=(40.0, 430.0, 220.0, 450.0),
            page_number=2,
        ),
        DoclingParsedItem(
            label="text",
            text=_long_prose("Western industrial", repeat=4),
            bbox=(40.0, 458.0, 340.0, 620.0),
            page_number=2,
        ),
        DoclingParsedItem(
            label="section_header",
            text="Grid Storage Economics",
            bbox=(40.0, 628.0, 240.0, 648.0),
            page_number=2,
        ),
        DoclingParsedItem(
            label="text",
            text=_long_prose("Tariff planners", repeat=4),
            bbox=(40.0, 655.0, 340.0, 820.0),
            page_number=2,
        ),
    ]

    articles = parser.assemble_articles(page_number=2, items=items, width_px=1000, height_px=1400)
    assert len(articles) == 1, f"Long single article with internal subhead split into {len(articles)}: {[a.headline for a in articles]}"
    assert articles[0].headline == "National Solar Corridor Cuts Industrial Grid Losses Across Western States"
    assert "STRONG FOUNDATION" in articles[0].body_text
    assert "Grid Storage Economics" in articles[0].body_text
    assert "Western industrial" in articles[0].body_text


def test_docling_preserves_long_article_even_after_narrow_shorts_sidebar() -> None:
    """Protects REQ-C3 [#4]: A narrow SHORTS sidebar must not cause a separate long multi-column feature on the same page to split."""
    parser = _BareDoclingParser()
    items = [
        DoclingParsedItem(label="section_header", text="SHORTS", bbox=(40.0, 100.0, 180.0, 125.0), page_number=8),
        DoclingParsedItem(label="section_header", text="RBI holds rate", bbox=(40.0, 135.0, 210.0, 155.0), page_number=8),
        DoclingParsedItem(
            label="text",
            text="MUMBAI: Policy rates remained unchanged at 6.5 percent as core inflation moderated.",
            bbox=(40.0, 160.0, 230.0, 220.0),
            page_number=8,
        ),
        DoclingParsedItem(
            label="section_header",
            text="White House under brief lockdown after car crash",
            bbox=(300.0, 100.0, 880.0, 140.0),
            page_number=8,
        ),
        DoclingParsedItem(
            label="text",
            text=_long_prose("WASHINGTON: Secret Service officers", repeat=5),
            bbox=(300.0, 150.0, 580.0, 410.0),
            page_number=8,
        ),
        DoclingParsedItem(label="section_header", text="THE WAY AHEAD", bbox=(300.0, 420.0, 460.0, 442.0), page_number=8),
        DoclingParsedItem(
            label="text",
            text=_long_prose("Security agencies reviewed perimeter", repeat=6),
            bbox=(300.0, 450.0, 580.0, 720.0),
            page_number=8,
        ),
    ]

    articles = parser.assemble_articles(page_number=8, items=items, width_px=1000, height_px=1400)
    assert len(articles) == 2
    assert articles[0].headline == "RBI holds rate"
    assert articles[1].headline == "White House under brief lockdown after car crash"
    assert "THE WAY AHEAD" in articles[1].body_text


def test_docling_synthetic_briefs_pdf_debundles_all_four_briefs() -> None:
    """Protects REQ-C3 [#4]: Local DoclingDocument conversion + assembly debundles a real synthetic PDF briefs column from 1 merged item to 4 briefs."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=840)
    page.insert_text((40, 100), "SHORTS", fontsize=14)
    y = 135
    brief_specs = [
        ("RBI holds rate", "MUMBAI: The central bank kept benchmark repo rate steady at 6.5 percent on Tuesday amid resilient growth."),
        ("Metro opens Monday", "NEW DELHI: Commuters in east Delhi can board extended blue line trains from six in the morning."),
        ("Gold hits peak", "JAIPUR: Gold bullion touched a fresh record in domestic trade ahead of the winter wedding season."),
        ("ISRO tests thruster", "BENGALURU: Engineers completed a 120 second hot fire test of the upper stage green propellant engine."),
    ]
    for hl, body in brief_specs:
        page.insert_text((40, y), hl, fontsize=11)
        page.insert_textbox(pymupdf.Rect(40, y + 8, 280, y + 85), body, fontsize=9)
        y += 95
    pdf_bytes = doc.tobytes()
    doc.close()

    parser = DoclingLayoutParser(do_ocr=False, do_table_structure=False, is_cloud=False)
    items = parser.parse_docling_document(pdf_bytes=pdf_bytes, page_number=1, width_px=600, height_px=840)
    articles = parser.assemble_articles(page_number=1, items=items, width_px=600, height_px=840)

    assert len(articles) == 4, f"Before=1 bundled item; expected After=4 briefs, got {len(articles)}: {[a.headline for a in articles]}"
    headlines = [a.headline for a in articles]
    for expected_hl, expected_body in brief_specs:
        assert expected_hl in headlines, f"Missing brief {expected_hl!r} in {headlines!r}"
        matched = next(a for a in articles if a.headline == expected_hl)
        assert expected_body.split(":")[1].strip()[:30] in matched.body_text
