"""Tests for FolioDetector, ORM printed_page_number schema alignment, and dual citations.

Protects: REQ-A4, REQ-D2, REQ-F3, REQ-J1
Eliminates ORM-to-Alembic schema drift for Page/ArticlePage and validates dual citation resolution.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import String

from app.agent.citation_resolver import (
    make_citation,
    resolve_authoritative_citations,
)
from app.agent.state import AgentCitation
from app.ingestion.folio_detector import FolioDetector, strip_dates_and_metadata
from app.models.article import Article, ArticlePage
from app.models.newspaper import Issue, Newspaper, Page


class TestFolioDetector:
    """Verifies printed newspaper page number (folio) detection logic."""

    def test_strip_dates_and_metadata(self) -> None:
        raw = "NEW DELHI | 10 NOVEMBER 2024 | SUNDAY | VOL. 160 NO. 312 | RS. 5.00"
        stripped = strip_dates_and_metadata(raw)
        assert "NOVEMBER" not in stripped
        assert "2024" not in stripped
        assert "SUNDAY" not in stripped
        assert "VOL" not in stripped

    def test_explicit_page_prefix_in_header(self) -> None:
        detector = FolioDetector()
        blocks = [
            {"bbox": [100.0, 20.0, 900.0, 50.0], "text": "THE PIONEER | NEW DELHI | PAGE 7"},
        ]
        folio = detector.extract_printed_page_number(
            page_number=1,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "7"

    def test_section_folio_in_header(self) -> None:
        detector = FolioDetector()
        blocks = [
            {"bbox": [800.0, 30.0, 950.0, 60.0], "text": "PAGE B-4"},
        ]
        folio = detector.extract_printed_page_number(
            page_number=4,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "B-4"

    def test_trailing_digit_after_date_stripping(self) -> None:
        detector = FolioDetector()
        blocks = [
            {
                "bbox": [50.0, 25.0, 950.0, 55.0],
                "text": "THE HINDU | NEW DELHI | 12 MARCH 2024 | 14",
            },
        ]
        folio = detector.extract_printed_page_number(
            page_number=14,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "14"

    def test_footer_zone_detection(self) -> None:
        detector = FolioDetector()
        blocks = [
            {"bbox": [50.0, 1350.0, 200.0, 1380.0], "text": "Page 11"},
        ]
        folio = detector.extract_printed_page_number(
            page_number=11,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "11"

    def test_reject_middle_of_page_text(self) -> None:
        detector = FolioDetector()
        # Text at y=500 is in the middle of the page (not top 8% or bottom 5%)
        blocks = [
            {"bbox": [100.0, 500.0, 300.0, 530.0], "text": "Page 99"},
        ]
        folio = detector.extract_printed_page_number(
            page_number=1,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "Unnumbered (PDF p.1)"

    def test_reject_full_page_spanning_block(self) -> None:
        detector = FolioDetector()
        # A single giant block spanning from y=10 to y=600 (>15% height)
        blocks = [
            {"bbox": [50.0, 10.0, 950.0, 600.0], "text": "Page 5 full article text..."},
        ]
        folio = detector.extract_printed_page_number(
            page_number=1,
            height_px=1400.0,
            width_px=1000.0,
            blocks=blocks,
        )
        assert folio == "Unnumbered (PDF p.1)"

    def test_ad_page_fallback(self) -> None:
        detector = FolioDetector()
        folio = detector.extract_printed_page_number(
            page_number=1,
            height_px=1400.0,
            width_px=1000.0,
            blocks=[],
            is_advertisement_page=True,
        )
        assert folio == "Cover/Ad Wrap"

    def test_extrapolation_from_known_previous_page(self) -> None:
        detector = FolioDetector()
        # Page 1-4 are ad wraps, Page 5 is printed "1". Page 6 has no header.
        folio = detector.extract_printed_page_number(
            page_number=6,
            height_px=1400.0,
            width_px=1000.0,
            blocks=[],
            last_known_folio_num=1,
            last_known_pdf_page=5,
        )
        assert folio == "2"


class TestSchemaDrift:
    """Verifies that SQLAlchemy ORM models declare columns added by Alembic migrations."""

    def test_page_model_has_printed_page_number(self) -> None:
        col = Page.__table__.columns.get("printed_page_number")
        assert col is not None, "Page model must have printed_page_number column"
        assert isinstance(col.type, String)
        assert col.type.length == 50
        assert col.nullable is True

    def test_article_page_model_has_printed_page_number(self) -> None:
        col = ArticlePage.__table__.columns.get("printed_page_number")
        assert col is not None, "ArticlePage model must have printed_page_number column"
        assert isinstance(col.type, String)
        assert col.type.length == 50
        assert col.nullable is True


class TestDualCitations:
    """Verifies dual citation formatting and authoritative resolution."""

    def test_make_citation_with_different_printed_folio(self) -> None:
        # Promotional jacket: PDF Page 5 is printed broadsheet Page 1
        item = {
            "newspaper_name": "The Pioneer",
            "issue_date": "2024-11-10",
            "page_number": 5,
            "printed_page_number": "1",
            "headline": "Lead Story",
            "snippet": "Story excerpt",
        }
        citation = make_citation(item)
        assert citation["page_number"] == 5
        assert citation["printed_page_number"] == "1"
        assert citation["dual_citation"] == "Page 5 (Printed: 1)"

    def test_make_citation_with_ad_wrap(self) -> None:
        item = {
            "newspaper_name": "The Pioneer",
            "issue_date": "2024-11-10",
            "page_number": 1,
            "printed_page_number": "Cover/Ad Wrap",
            "headline": "Full Page Ad",
            "snippet": "Ad copy",
        }
        citation = make_citation(item)
        assert citation["page_number"] == 1
        assert citation["printed_page_number"] == "Cover/Ad Wrap"
        assert citation["dual_citation"] == "Page 1 (Cover/Ad Wrap)"

    def test_make_citation_matching_page_number(self) -> None:
        item = {
            "newspaper_name": "The Pioneer",
            "issue_date": "2024-11-10",
            "page_number": 3,
            "printed_page_number": "3",
            "headline": "City Briefs",
        }
        citation = make_citation(item)
        assert citation["page_number"] == 3
        assert citation["dual_citation"] == "Page 3"

    @pytest.mark.asyncio
    async def test_resolve_authoritative_citations_dual_display(self) -> None:
        mock_np = MagicMock(spec=Newspaper)
        mock_np.name = "The Pioneer"

        mock_issue = MagicMock(spec=Issue)
        mock_issue.id = 101
        mock_issue.issue_date = "2024-11-10"
        mock_issue.newspaper = mock_np

        mock_ap = MagicMock(spec=ArticlePage)
        mock_ap.page_number = 5
        mock_ap.printed_page_number = "1"

        mock_art = MagicMock(spec=Article)
        mock_art.id = 42
        mock_art.issue = mock_issue
        mock_art.article_pages = [mock_ap]

        session = AsyncMock()
        scalars_mock = MagicMock()
        scalars_mock.all.return_value = [mock_art]
        res_mock = MagicMock()
        res_mock.scalars.return_value = scalars_mock
        session.execute.return_value = res_mock

        session_factory = MagicMock()
        session_factory.return_value.__aenter__.return_value = session

        input_citations: list[AgentCitation] = [
            {
                "newspaper_name": "Unknown",
                "issue_date": "",
                "page_number": 1,
                "headline": "Headline",
                "article_id": 42,
                "snippet": "Text",
                "issue_id": 0,
                "bboxes": [],
                "url": None,
                "source_type": "newspaper",
                "is_web": False,
            }
        ]

        resolved = await resolve_authoritative_citations(
            input_citations,
            session_factory=session_factory,
        )
        assert len(resolved) == 1
        assert resolved[0]["page_number"] == 5
        assert resolved[0]["newspaper_name"] == "The Pioneer"
        assert resolved[0]["printed_page_number"] == "1"
        assert resolved[0]["dual_citation"] == "Page 5 (Printed: 1)"
