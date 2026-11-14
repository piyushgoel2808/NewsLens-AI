"""Unit and segmentation tests for headline section kicker stripping (Stage 1.1)."""

from __future__ import annotations

import pytest

from app.ingestion.classifier import ArticleClassifier
from app.ingestion.layout import (
    ArticleSegmenter,
    AssembledArticle,
    BlockType,
    OrderedReadingBlock,
    PageBBoxMapping,
)
from app.ingestion.layout.slugs import extract_kicker_and_clean_headline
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


@pytest.mark.parametrize(
    ("raw", "expected_hl", "expected_kicker"),
    [
        (
            "SPORTS Atiqa Mir finishes sixth on FIA World",
            "Atiqa Mir finishes sixth on FIA World",
            "SPORTS",
        ),
        (
            "PAGE 8 GLOBAL Union Minister Rijiju attends Hajj Conference in Saudi",
            "Union Minister Rijiju attends Hajj Conference in Saudi",
            "PAGE 8 GLOBAL",
        ),
        (
            "PAGE 5 NATION Gaurav Bhatia slams Kharge over Diwali-Eid remark",
            "Gaurav Bhatia slams Kharge over Diwali-Eid remark",
            "PAGE 5 NATION",
        ),
        (
            "PAGE 11 LAW&JUSTICE Public servant in custody over 48 hrs deemed suspended: SC",
            "Public servant in custody over 48 hrs deemed suspended: SC",
            "PAGE 11 LAW&JUSTICE",
        ),
        (
            "PAGE 10 TECHAIDE Cotton, cables and code: Lessons for digital sovereignty",
            "Cotton, cables and code: Lessons for digital sovereignty",
            "PAGE 10 TECHAIDE",
        ),
        (
            "Sports: India seals five-match series in Mumbai",
            "India seals five-match series in Mumbai",
            "Sports",
        ),
        (
            "SPORTS | Atiqa Mir finishes sixth on FIA World",
            "Atiqa Mir finishes sixth on FIA World",
            "SPORTS",
        ),
        (
            "Pg. 4 Business - RBI holds policy repo rate steady",
            "RBI holds policy repo rate steady",
            "Pg. 4 Business",
        ),
        (
            "OUR VIEW: Why rate cuts must wait until monsoon data",
            "Why rate cuts must wait until monsoon data",
            "OUR VIEW",
        ),
    ],
)
def test_extract_kicker_strips_section_and_page_kickers(
    raw: str, expected_hl: str, expected_kicker: str
) -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.1]: Section kickers and PAGE-prefixed kickers are stripped from headlines."""
    clean_hl, kicker = extract_kicker_and_clean_headline(raw)
    assert clean_hl == expected_hl
    assert kicker == expected_kicker


@pytest.mark.parametrize(
    "normal_headline",
    [
        "Global warming threatens Himalayan glaciers this decade",
        "World Bank raises India growth outlook for fiscal year",
        "Sports ministry approves new grassroots athletic centres",
        "GLOBAL MARKETS RALLY ON RATE CUT EXPECTATIONS",
        "Business leaders urge faster customs clearance at ports",
    ],
)
def test_extract_kicker_does_not_strip_normal_headline_words(normal_headline: str) -> None:
    """Protects REQ-C3 [Stage 1.1]: Titlecase or all-caps adjective openers without delimiters are not falsely stripped."""
    clean_hl, kicker = extract_kicker_and_clean_headline(normal_headline)
    assert clean_hl == normal_headline
    assert kicker is None


def test_docling_assemble_strips_kickers_and_preserves_printed_section_for_classification() -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.1]: Docling strips kickers from single and split teaser blocks and feeds printed_section to classifier."""
    parser = _BareDoclingParser()
    items = [
        # Single-block kicker teaser
        DoclingParsedItem(
            label="section_header",
            text="SPORTS Atiqa Mir finishes sixth on FIA World",
            bbox=(1400.0, 220.0, 1700.0, 310.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="text",
            text="Young Indian karting racer Atiqa Mir finished sixth overall at the FIA World Championship debut.",
            bbox=(1400.0, 320.0, 1700.0, 420.0),
            page_number=1,
        ),
        # Split PAGE N + SECTION Headline teaser (as emitted by local Docling on Pioneer p1)
        DoclingParsedItem(
            label="section_header",
            text="PAGE 8",
            bbox=(650.0, 410.0, 730.0, 435.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="text",
            text="GLOBAL Union Minister Rijiju attends Hajj Conference in Saudi",
            bbox=(590.0, 443.0, 800.0, 553.0),
            page_number=1,
        ),
        # Another split teaser with PAGE 5 NATION
        DoclingParsedItem(
            label="section_header",
            text="PAGE 5",
            bbox=(250.0, 410.0, 325.0, 435.0),
            page_number=1,
        ),
        DoclingParsedItem(
            label="text",
            text="NATION Gaurav Bhatia slams Kharge over Diwali-Eid remark",
            bbox=(190.0, 443.0, 386.0, 553.0),
            page_number=1,
        ),
    ]

    segs = parser.assemble_articles(
        page_number=1,
        items=items,
        width_px=1972,
        height_px=3083,
    )
    assert len(segs) == 3

    hl_map = {s.headline: s for s in segs}
    assert "Atiqa Mir finishes sixth on FIA World" in hl_map
    assert "Union Minister Rijiju attends Hajj Conference in Saudi" in hl_map
    assert "Gaurav Bhatia slams Kharge over Diwali-Eid remark" in hl_map

    for s in segs:
        assert not s.headline.startswith(("SPORTS ", "PAGE ", "GLOBAL ", "NATION "))

    clf = ArticleClassifier()
    sports_seg = hl_map["Atiqa Mir finishes sixth on FIA World"]
    global_seg = hl_map["Union Minister Rijiju attends Hajj Conference in Saudi"]
    nation_seg = hl_map["Gaurav Bhatia slams Kharge over Diwali-Eid remark"]

    assert sports_seg.printed_section and "SPORT" in sports_seg.printed_section.upper()
    assert global_seg.printed_section and "GLOBAL" in global_seg.printed_section.upper()
    assert nation_seg.printed_section and "NATION" in nation_seg.printed_section.upper()

    for seg, expected_cat in [
        (sports_seg, "Sports"),
        (global_seg, "World/International"),
        (nation_seg, "Politics"),
    ]:
        assembled = AssembledArticle(
            headline=seg.headline,
            subheadline=seg.subheadline,
            full_text=seg.body_text,
            primary_page_number=1,
            word_count=seg.word_count,
            pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=seg.bbox_list)],
            printed_section=seg.printed_section,
        )
        res = clf.classify_and_score(assembled, total_issue_pages=12)
        assert res.category == expected_cat


def test_segmenter_strips_kickers_and_sets_printed_section() -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.1]: ArticleSegmenter strips section kickers and populates printed_section."""
    seg = ArticleSegmenter()
    blocks = [
        OrderedReadingBlock(
            reading_order_index=0,
            element_id=1,
            block_type=BlockType.HEADLINE,
            text="PAGE 8 GLOBAL Union Minister Rijiju attends Hajj Conference in Saudi",
            bbox=(50.0, 80.0, 450.0, 140.0),
        ),
        OrderedReadingBlock(
            reading_order_index=1,
            element_id=2,
            block_type=BlockType.BODY_TEXT,
            text="Minority Affairs Minister Kiren Rijiju joined delegates at the international summit on Sunday.",
            bbox=(50.0, 150.0, 450.0, 260.0),
        ),
        OrderedReadingBlock(
            reading_order_index=2,
            element_id=3,
            block_type=BlockType.HEADLINE,
            text="SPORTS Atiqa Mir finishes sixth on FIA World",
            bbox=(520.0, 80.0, 920.0, 140.0),
        ),
        OrderedReadingBlock(
            reading_order_index=3,
            element_id=4,
            block_type=BlockType.BODY_TEXT,
            text="Atiqa Mir clocked strong lap times across all heats during her championship race weekend.",
            bbox=(520.0, 150.0, 920.0, 260.0),
        ),
    ]

    arts = seg.segment_page(page_number=1, ordered_blocks=blocks)
    assert len(arts) == 2
    assert arts[0].headline == "Union Minister Rijiju attends Hajj Conference in Saudi"
    assert arts[0].printed_section and "GLOBAL" in arts[0].printed_section.upper()
    assert arts[1].headline == "Atiqa Mir finishes sixth on FIA World"
    assert arts[1].printed_section and "SPORT" in arts[1].printed_section.upper()
