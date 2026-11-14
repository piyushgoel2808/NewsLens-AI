from __future__ import annotations

import pytest

from app.ingestion.layout.segmenter import CrossPageAssembler
from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem


def _make_item(
    label: str,
    text: str,
    bbox: tuple[float, float, float, float] = (50.0, 100.0, 500.0, 150.0),
    page_number: int = 1,
) -> DoclingParsedItem:
    return DoclingParsedItem(
        label=label,
        text=text,
        bbox=bbox,
        page_number=page_number,
        level=1,
    )


def test_docling_assemble_articles_populates_jump_to_page_and_teaser() -> None:
    """Protects: REQ-C3, REQ-C4: Docling parser detects 'continued on page N' and front-page teasers."""
    parser = DoclingLayoutParser()

    # Story 1: Lead story with jump out to page 4
    items_p1 = [
        _make_item("title", "Cabinet Approves National Green Hydrogen Subsidy Package"),
        _make_item(
            "paragraph",
            "NEW DELHI: The Union Cabinet on Wednesday approved the second tranche of financial incentives "
            "for setting up 1,500 MW of electrolyzer manufacturing capacity under the National Green Hydrogen Mission. "
            "The program will be administered by the Ministry of New and Renewable Energy over five years. "
            "Continued on page 4.",
        ),
    ]

    # Story 2: Front-page teaser with 'Details on page 5'
    items_teaser = [
        _make_item("title", "Semiconductor Fab Groundbreaking", bbox=(50.0, 300.0, 250.0, 340.0)),
        _make_item(
            "paragraph",
            "Prime Minister to inaugurate India's first commercial chip plant in Dholera tomorrow. See page 5.",
            bbox=(50.0, 350.0, 250.0, 420.0),
        ),
    ]

    articles = parser.assemble_articles(
        page_number=1,
        items=items_p1 + items_teaser,
        width_px=800,
        height_px=1200,
    )

    lead_art = next(a for a in articles if "Green Hydrogen" in a.headline)
    assert lead_art.jump_to_page == 4
    assert not lead_art.is_teaser

    teaser_art = next(a for a in articles if "Semiconductor" in a.headline)
    assert teaser_art.jump_to_page == 5
    assert teaser_art.is_teaser


def test_docling_assemble_articles_populates_jump_from_page() -> None:
    """Protects: REQ-C3, REQ-C4: Docling parser detects 'continued from page N' on continuation pages."""
    parser = DoclingLayoutParser()

    items_p4 = [
        _make_item("title", "Green Hydrogen Subsidy Package", page_number=4),
        _make_item(
            "paragraph",
            "Continued from page 1. Industry bidders welcomed the revised incentive structure, "
            "noting that domestic electrolyzer manufacturing will reduce capital expenditure for green ammonia plants.",
            page_number=4,
        ),
    ]

    articles = parser.assemble_articles(
        page_number=4,
        items=items_p4,
        width_px=800,
        height_px=1200,
    )

    assert len(articles) == 1
    art = articles[0]
    assert art.jump_from_page == 1
    assert "Green Hydrogen" in art.headline


def test_docling_cross_page_assembler_end_to_end_stitching() -> None:
    """Protects: REQ-C4: CrossPageAssembler stitches Docling-parsed articles across pages end-to-end."""
    parser = DoclingLayoutParser()

    items_p1 = [
        _make_item("title", "Cabinet Approves National Green Hydrogen Subsidy Package", page_number=1),
        _make_item(
            "paragraph",
            "NEW DELHI: The Union Cabinet on Wednesday approved the second tranche of financial incentives. "
            "Continued on page 4.",
            page_number=1,
        ),
    ]

    items_p4 = [
        _make_item("title", "Green Hydrogen Subsidy Package", page_number=4),
        _make_item(
            "paragraph",
            "Continued from page 1. Industry bidders welcomed the revised incentive structure.",
            page_number=4,
        ),
    ]

    p1_articles = parser.assemble_articles(page_number=1, items=items_p1, width_px=800, height_px=1200)
    p4_articles = parser.assemble_articles(page_number=4, items=items_p4, width_px=800, height_px=1200)

    assembler = CrossPageAssembler()
    assembled = assembler.assemble_issue_articles({1: p1_articles, 4: p4_articles})

    assert len(assembled) == 1
    main_art = assembled[0]
    assert main_art.primary_page_number == 1
    assert len(main_art.pages_mapping) == 2
    assert main_art.pages_mapping[0].page_number == 1
    assert main_art.pages_mapping[1].page_number == 4
    assert "second tranche of financial incentives" in main_art.full_text
    assert "Industry bidders welcomed" in main_art.full_text


def test_docling_cross_page_assembler_negative_blocks_false_merge() -> None:
    """Protects: REQ-C4: CrossPageAssembler prevents unrelated stories on continuation page from false merging."""
    parser = DoclingLayoutParser()

    items_p1 = [
        _make_item("title", "National Green Hydrogen Mission Expands Subsidies", page_number=1),
        _make_item(
            "paragraph",
            "NEW DELHI: Bids invited for 1,500 MW electrolyzers. Continued on page 4.",
            page_number=1,
        ),
    ]

    # On page 4:
    # 1. Unrelated story on similar topic without jump marker
    # 2. Genuine continuation with jump marker
    # 3. Completely unrelated story
    items_p4 = [
        _make_item(
            "title",
            "Hydrogen Fuel Cell Commercial Buses Launched",
            bbox=(50.0, 50.0, 400.0, 90.0),
            page_number=4,
        ),
        _make_item(
            "paragraph",
            "Five hydrogen fuel cell buses were flagged off today for high-altitude passenger trials in Ladakh.",
            bbox=(50.0, 100.0, 400.0, 200.0),
            page_number=4,
        ),
        _make_item(
            "title",
            "National Green Hydrogen Mission Expands",
            bbox=(450.0, 50.0, 800.0, 90.0),
            page_number=4,
        ),
        _make_item(
            "paragraph",
            "Continued from page 1. The incentive package will reduce domestic green ammonia costs significantly.",
            bbox=(450.0, 100.0, 800.0, 250.0),
            page_number=4,
        ),
        _make_item(
            "title",
            "Local Municipal Election Dates Announced",
            bbox=(50.0, 300.0, 400.0, 340.0),
            page_number=4,
        ),
        _make_item(
            "paragraph",
            "State election commission notified voting schedules for 12 civic bodies across the capital region.",
            bbox=(50.0, 350.0, 400.0, 450.0),
            page_number=4,
        ),
    ]

    p1_articles = parser.assemble_articles(page_number=1, items=items_p1, width_px=800, height_px=1200)
    p4_articles = parser.assemble_articles(page_number=4, items=items_p4, width_px=800, height_px=1200)

    assembler = CrossPageAssembler()
    assembled = assembler.assemble_issue_articles({1: p1_articles, 4: p4_articles})

    # Exactly 3 assembled articles:
    # 1. Stitched Green Hydrogen story (P1 + P4)
    # 2. Hydrogen Fuel Cell Buses (P4 standalone)
    # 3. Local Municipal Election Dates (P4 standalone)
    assert len(assembled) == 3

    hydrogen_stitched = next(a for a in assembled if "Subsidies" in a.headline or "Incentive" in a.headline or "Bids invited" in a.full_text)
    assert len(hydrogen_stitched.pages_mapping) == 2
    assert "Ladakh" not in hydrogen_stitched.full_text

    bus_art = next(a for a in assembled if "Buses Launched" in a.headline)
    assert len(bus_art.pages_mapping) == 1
    assert bus_art.primary_page_number == 4

    muni_art = next(a for a in assembled if "Municipal" in a.headline)
    assert len(muni_art.pages_mapping) == 1
    assert muni_art.primary_page_number == 4
