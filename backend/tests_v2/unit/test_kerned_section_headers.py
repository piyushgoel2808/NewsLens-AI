"""Unit and Page-6 layout tests for kerned section headers (Stage 1.2)."""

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
from app.ingestion.layout.slugs import (
    is_valid_headline_candidate,
    normalize_kerned_text,
)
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
    ("raw", "expected"),
    [
        ("2 ND  OPINION", "2ND OPINION"),
        ("2 ND OPINION", "2ND OPINION"),
        ("L ETTERS TO THE  E DITOR", "LETTERS TO THE EDITOR"),
        ("E DITOR'S T AKE", "EDITOR'S TAKE"),
        ("S P O R T S", "SPORTS"),
        ("A NEW ECONOMIC POLICY", "A NEW ECONOMIC POLICY"),
        ("I AM READY FOR TESTS", "I AM READY FOR TESTS"),
    ],
)
def test_normalize_kerned_text_collapses_kerning_without_breaking_prose(
    raw: str, expected: str
) -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.2]: De-kerning collapses wide-tracked uppercase labels without corrupting valid prose."""
    assert normalize_kerned_text(raw) == expected


@pytest.mark.parametrize(
    "banner",
    [
        "2 ND  OPINION",
        "2ND OPINION",
        "L ETTERS TO THE  E DITOR",
        "LETTERS TO THE EDITOR",
        "Editor's TAKE",
        "E DITOR'S T AKE",
        "O P I N I O N",
    ],
)
def test_kerned_section_labels_are_rejected_as_headline_candidates(banner: str) -> None:
    """Protects REQ-C3 [Stage 1.2]: Kerned and normal section banners cannot become standalone article headlines."""
    assert is_valid_headline_candidate(banner) is False


def test_pioneer_page6_layout_handles_kerned_opinion_and_letters_headers() -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.2]: Pioneer Page-6 kerned labels set Opinion/Editorial context without becoming articles, keeping real letters and columns intact."""
    parser = _BareDoclingParser()
    items = [
        # Top Editor's Take
        DoclingParsedItem(
            label="section_header",
            text="E DITOR'S T AKE",
            bbox=(202.0, 221.0, 372.0, 292.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="section_header",
            text="Israel's future hangs on a bare 61-seat majority",
            bbox=(63.0, 307.0, 505.0, 396.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "Even after ten days after Israelis voted, the question who dominates "
                "the 26th Knesset remains unresolved amid coalition brinkmanship."
            ),
            bbox=(54.0, 513.0, 509.0, 989.0),
            page_number=6,
        ),
        # Second Opinion column: kerned "2 ND  OPINION" sits between headline/byline and body
        DoclingParsedItem(
            label="section_header",
            text="The silent ethics of concrete and steel",
            bbox=(831.0, 1770.0, 1738.0, 1816.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text="SIDDHARTH ROY",
            bbox=(895.0, 1956.0, 1042.0, 2002.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="section_header",
            text="2 ND  OPINION",
            bbox=(664.0, 2034.0, 918.0, 2096.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "We rarely look at a concrete flyover and see a moral argument about "
                "urban justice. When a city builds massive elevated corridors, commuters "
                "inside cars save minutes while pedestrians below inherit dust and risk."
            ),
            bbox=(615.0, 2106.0, 1047.0, 2376.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "A truly fair city requires designing streets for daily human dignity "
                "rather than raw vehicle throughput across neighbourhood intersections."
            ),
            bbox=(1522.0, 2125.0, 1954.0, 2317.0),
            page_number=6,
        ),
        # Bottom band: kerned LETTERS TO THE EDITOR + 3 letters (with side-by-side headers as emitted by Docling)
        DoclingParsedItem(
            label="section_header",
            text="L ETTERS TO THE  E DITOR",
            bbox=(988.0, 2457.0, 1580.0, 2509.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="section_header",
            text="Fighting Naxalism requires more than force",
            bbox=(614.0, 2539.0, 1023.0, 2561.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="section_header",
            text="IAF scales new heights in Ladakh",
            bbox=(1072.0, 2539.0, 1385.0, 2561.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "The Government's campaign against armed Naxalism cannot succeed merely by "
                "eliminating insurgents unless Parliament and democratic institutions address grassroots grievances."
            ),
            bbox=(614.0, 2581.0, 1039.0, 2940.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "The ability to operate heavy military transport aircraft at high-altitude Ladakh "
                "airfields significantly strengthens strategic airlift readiness across the northern border."
            ),
            bbox=(1072.0, 2581.0, 1497.0, 2940.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="section_header",
            text="Israel: A change without a break from the past?",
            bbox=(1530.0, 2539.0, 1955.0, 2561.0),
            page_number=6,
        ),
        DoclingParsedItem(
            label="text",
            text=(
                "Israeli President Isaac Herzog asked former military chief Gadi Eisenkot to form "
                "a minority government amid deep Knesset divisions over Gaza security policy."
            ),
            bbox=(1530.0, 2576.0, 1955.0, 2940.0),
            page_number=6,
        ),
    ]

    segs = parser.assemble_articles(
        page_number=6,
        items=items,
        width_px=1972,
        height_px=3083,
    )

    headlines = [s.headline for s in segs]
    for h in headlines:
        hl_up = normalize_kerned_text(h).upper()
        assert "2ND OPINION" not in hl_up
        assert "LETTERS TO THE EDITOR" not in hl_up
        assert "EDITOR'S TAKE" not in hl_up

    by_hl = {s.headline: s for s in segs}
    expected_headlines = [
        "Israel's future hangs on a bare 61-seat majority",
        "The silent ethics of concrete and steel",
        "Fighting Naxalism requires more than force",
        "IAF scales new heights in Ladakh",
        "Israel: A change without a break from the past?",
    ]
    for exp_hl in expected_headlines:
        assert exp_hl in by_hl, f"Missing {exp_hl!r} in {headlines!r}"

    # The silent ethics must retain its body instead of losing it to 2ND OPINION
    ethics = by_hl["The silent ethics of concrete and steel"]
    assert "concrete flyover" in ethics.body_text
    assert "fair city" in ethics.body_text

    # Each letter retains its own matching body text
    assert "armed Naxalism" in by_hl["Fighting Naxalism requires more than force"].body_text
    assert "transport aircraft" in by_hl["IAF scales new heights in Ladakh"].body_text
    assert "Gadi Eisenkot" in by_hl["Israel: A change without a break from the past?"].body_text

    clf = ArticleClassifier()
    for exp_hl in expected_headlines:
        s = by_hl[exp_hl]
        aa = AssembledArticle(
            headline=s.headline,
            subheadline=s.subheadline,
            byline_author=s.byline_author,
            full_text=s.body_text,
            primary_page_number=6,
            word_count=s.word_count,
            pages_mapping=[PageBBoxMapping(page_number=6, bbox_list=s.bbox_list)],
            section=s.section,
            printed_section=s.printed_section,
        )
        res = clf.classify_and_score(aa, total_issue_pages=12, printed_section=s.printed_section)
        assert res.category == "Opinion/Editorial", (
            f"{exp_hl!r} got category={res.category!r} (printed_section={s.printed_section!r})"
        )
        assert res.article_type == "editorial"


def test_segmenter_propagates_kerned_section_banner_context() -> None:
    """Protects REQ-C3, REQ-C5 [Stage 1.2]: ArticleSegmenter ignores kerned section labels as articles and propagates Opinion & Editorial section context."""
    seg = ArticleSegmenter()
    blocks = [
        OrderedReadingBlock(
            reading_order_index=0,
            element_id=1,
            block_type=BlockType.HEADLINE,
            text="L ETTERS TO THE  E DITOR",
            bbox=(100.0, 200.0, 600.0, 240.0),
        ),
        OrderedReadingBlock(
            reading_order_index=1,
            element_id=2,
            block_type=BlockType.HEADLINE,
            text="Fighting Naxalism requires more than force",
            bbox=(100.0, 260.0, 480.0, 290.0),
        ),
        OrderedReadingBlock(
            reading_order_index=2,
            element_id=3,
            block_type=BlockType.BODY_TEXT,
            text="The Government campaign must pair policing with welfare reforms and democratic dialogue.",
            bbox=(100.0, 300.0, 480.0, 420.0),
        ),
    ]
    arts = seg.segment_page(page_number=6, ordered_blocks=blocks)
    assert len(arts) == 1
    assert arts[0].headline == "Fighting Naxalism requires more than force"
    assert arts[0].printed_section == "Opinion & Editorial"

    clf = ArticleClassifier()
    aa = AssembledArticle(
        headline=arts[0].headline,
        full_text=arts[0].body_text,
        primary_page_number=6,
        word_count=arts[0].word_count,
        pages_mapping=[PageBBoxMapping(page_number=6, bbox_list=arts[0].bbox_list)],
        printed_section=arts[0].printed_section,
    )
    res = clf.classify_and_score(aa, total_issue_pages=12, printed_section=aa.printed_section)
    assert res.category == "Opinion/Editorial"
