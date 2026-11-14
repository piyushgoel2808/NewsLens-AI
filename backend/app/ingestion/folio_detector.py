"""Printed Newspaper Page Number (Folio) Detection and Spatial Zone Extraction."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)

# Primary regex for printed folio in header/footer with explicit keyword prefix
FOLIO_PAGE_REGEX = re.compile(
    r"(?i)\b(?:PAGE|PG|P\.)\s*([A-Z]\s*[-–]\s*\d{1,2}|\d{1,3}|[IVXLCDM]{1,6})\b"
)
FOLIO_HEADER_LINE_REGEX = re.compile(
    r"(?i)(?:DELHI|MUMBAI|KOLKATA|CHENNAI|BANGALORE|BENGALURU|HYDERABAD|AHMEDABAD|PUNE|"
    r"BUSINESS STANDARD|THE HINDU|TIMES|RECORD|CHRONICLE|TRIBUNE|EXPRESS|MINT|LIVE MINT|LIVEMINT)"
    r"\s*[\|•·\-]?\s*.*?\s*[\|•·\-]?\s*(?:PAGE\s*)?([A-Z]\s*[-–]\s*\d{1,2}|\d{1,3}|[IVXLCDM]{1,6})\s*$"
)
FOLIO_CORNER_DIGIT_REGEX = re.compile(r"^\s*(\d{1,3})\s*$")
SECTION_FOLIO_REGEX = re.compile(r"\b([A-Z]\s*[-–]\s*\d{1,2})\b")

_MONTHS_PATTERN = (
    r"(?:JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER|"
    r"JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)"
)
_DAYS_OF_WEEK_PATTERN = (
    r"(?:MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY|"
    r"MON|TUE|WED|THU|FRI|SAT|SUN)"
)

_DATE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(rf"(?i)\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS_PATTERN}\b(?:\s*,?\s*\d{{2,4}})?"),
    re.compile(rf"(?i)\b{_MONTHS_PATTERN}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,?\s*\d{{2,4}})?\b"),
    re.compile(r"\b\d{1,2}[/\.-]\d{1,2}[/\.-]\d{2,4}\b"),
    re.compile(r"\b(?:19|20)\d{2}\b"),
    re.compile(rf"(?i)\b{_DAYS_OF_WEEK_PATTERN}\b"),
    re.compile(r"(?i)\b(?:VOL(?:UME)?\.?|NO\.?|ISSUE|EDITION)\s*[\w\d,\.-]+"),
    re.compile(r"(?i)\b(?:RS\.?|INR|₹)\s*\d+(?:\.\d{2})?"),
]

_TRAILING_FOLIO_REGEX = re.compile(
    r"(?:^|[\s|•·\-,])([A-Z]\s*[-–]\s*\d{1,2}|\d{1,3}|[IVXLCDM]{1,6})\s*$"
)
_LEADING_FOLIO_REGEX = re.compile(
    r"^\s*([A-Z]\s*[-–]\s*\d{1,2}|\d{1,3}|[IVXLCDM]{1,6})(?:[\s|•·\-,]|$)"
)
_ISOLATED_FOLIO_REGEX = re.compile(
    r"(?:^|\s)([A-Z]\s*[-–]\s*\d{1,2}|\d{1,3})(?:\s|$)"
)


def strip_dates_and_metadata(text: str) -> str:
    """Remove date expressions, years, days of week, and volume metadata."""
    cleaned = text
    for pat in _DATE_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


class FolioDetector:
    """Extracts printed newspaper page numbers (folios) using spatial coordinate zone parsing."""

    def _extract_bbox_and_text(
        self, block: Any, height_px: float
    ) -> tuple[tuple[float, float, float, float], str] | None:
        """Extract bounding box (x0, y0, x1, y1) and text from various block shapes."""
        raw_bbox = None
        text = ""

        if isinstance(block, dict):
            raw_bbox = block.get("bbox")
            text = str(block.get("text", ""))
        elif hasattr(block, "bbox") and hasattr(block, "text"):
            raw_bbox = block.bbox
            text = str(block.text)

        if raw_bbox is None or not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) < 4:
            return None

        clean_text = text.strip()
        if not clean_text:
            return None

        try:
            x0, y0, x1, y1 = (
                float(raw_bbox[0]),
                float(raw_bbox[1]),
                float(raw_bbox[2]),
                float(raw_bbox[3]),
            )
            return ((x0, y0, x1, y1), clean_text)
        except (ValueError, TypeError):
            return None

    def _extract_folio_from_text(self, text: str) -> str | None:
        """Scan a candidate text string for an explicit or boundary-positioned folio."""
        # Step 1a: Check for explicit PAGE 7 / PAGE B-2 format
        pg_match = FOLIO_PAGE_REGEX.search(text)
        if pg_match:
            raw_val = pg_match.group(1).replace(" ", "").upper()
            if raw_val.isdigit():
                return str(int(raw_val))
            return raw_val

        # Step 1b: Check for explicit section folio: "B-4"
        sec_match = SECTION_FOLIO_REGEX.search(text)
        if sec_match:
            return sec_match.group(1).replace(" ", "").upper()

        # Step 1c: Check header line with pipes/delimiters
        hl_match = FOLIO_HEADER_LINE_REGEX.search(text)
        if hl_match:
            raw_val = hl_match.group(1).replace(" ", "").upper()
            if raw_val.isdigit():
                return str(int(raw_val))
            return raw_val

        # Step 2: Strip date strings, days of week, 4-digit years, and issue metadata
        cleaned = strip_dates_and_metadata(text)
        if not cleaned:
            return None

        # Step 3: Standalone corner digit
        corner_match = FOLIO_CORNER_DIGIT_REGEX.match(cleaned)
        if corner_match:
            num_val = int(corner_match.group(1))
            if 1 <= num_val <= 200:
                return str(num_val)

        # Step 4: Trailing edge (e.g. "BENGALURU 13" -> "13")
        trail_match = _TRAILING_FOLIO_REGEX.search(cleaned)
        if trail_match:
            raw_val = trail_match.group(1).replace(" ", "").upper()
            if raw_val.isdigit():
                num_val = int(raw_val)
                if 1 <= num_val <= 200:
                    return str(num_val)
            elif re.match(r"^[A-Z]-\d{1,2}$", raw_val):
                return raw_val

        # Step 5: Leading edge (e.g. "13 BENGALURU" -> "13")
        lead_match = _LEADING_FOLIO_REGEX.search(cleaned)
        if lead_match:
            raw_val = lead_match.group(1).replace(" ", "").upper()
            if raw_val.isdigit():
                num_val = int(raw_val)
                if 1 <= num_val <= 200:
                    return str(num_val)
            elif re.match(r"^[A-Z]-\d{1,2}$", raw_val):
                return raw_val

        # Step 6: Isolated number or section code within cleaned string
        isolated_matches = _ISOLATED_FOLIO_REGEX.findall(cleaned)
        if isolated_matches:
            cand_str = str(isolated_matches[-1]).replace(" ", "").upper()
            if cand_str.isdigit():
                num_val = int(cand_str)
                if 1 <= num_val <= 200:
                    return str(num_val)
            elif re.match(r"^[A-Z]-\d{1,2}$", cand_str):
                return str(cand_str)

        return None

    def extract_folio(
        self,
        blocks: Sequence[Any],
        height_px: float,
        width_px: float,
        page_number: int = 1,
        is_advertisement_page: bool = False,
        last_known_folio_num: int | None = None,
        last_known_pdf_page: int | None = None,
    ) -> str:
        """Extract printed folio using relative Y-axis coordinate zone filtering."""
        valid_blocks: list[tuple[tuple[float, float, float, float], str]] = []
        for block in blocks:
            extracted = self._extract_bbox_and_text(block, height_px)
            if extracted:
                valid_blocks.append(extracted)

        # Fallback gracefully if no blocks have valid bounding boxes
        if not valid_blocks:
            if is_advertisement_page:
                return "Cover/Ad Wrap"
            if (
                last_known_folio_num is not None
                and last_known_pdf_page is not None
                and page_number > last_known_pdf_page
            ):
                delta = page_number - last_known_pdf_page
                return str(last_known_folio_num + delta)
            return f"Unnumbered (PDF p.{page_number})"

        # Auto-detect coordinate scale (DPI Sync)
        max_y = max(b[0][3] for b in valid_blocks)
        given_h = max(float(height_px), 1.0)

        if max_y <= 1.05 and given_h > 10.0:
            effective_height = 1.0
        elif given_h >= 2000.0 and max_y <= 1200.0:
            effective_height = given_h / (300.0 / 72.0)
        else:
            effective_height = given_h

        header_blocks: list[tuple[tuple[float, float, float, float], str]] = []
        footer_blocks: list[tuple[tuple[float, float, float, float], str]] = []

        for (x0, y0, x1, y1), text in valid_blocks:
            rel_y0 = y0 / effective_height
            rel_y1 = y1 / effective_height
            height_span = rel_y1 - rel_y0

            # Reject full-page spanning blocks (e.g. height span > 15% of page)
            if height_span > 0.15:
                continue

            # Strict spatial check: Top 8% header strip (relative_y0 < 0.08)
            if rel_y0 < 0.08 and rel_y1 <= 0.12:
                header_blocks.append(((x0, y0, x1, y1), text))
            # Strict spatial check: Bottom 5% footer strip (relative_y0 > 0.95)
            elif rel_y0 > 0.95 or rel_y1 >= 0.95:
                footer_blocks.append(((x0, y0, x1, y1), text))

        header_blocks.sort(key=lambda item: item[0][0])
        footer_blocks.sort(key=lambda item: item[0][0])

        # Step 1: Scan isolated header zone
        if header_blocks:
            for _, h_text in header_blocks:
                folio = self._extract_folio_from_text(h_text)
                if folio is not None:
                    return folio
            combined_header = " | ".join(t for _, t in header_blocks)
            folio = self._extract_folio_from_text(combined_header)
            if folio is not None:
                return folio

        # Step 2: Scan isolated footer zone
        if footer_blocks:
            for _, f_text in footer_blocks:
                folio = self._extract_folio_from_text(f_text)
                if folio is not None:
                    return folio
            combined_footer = " | ".join(t for _, t in footer_blocks)
            folio = self._extract_folio_from_text(combined_footer)
            if folio is not None:
                return folio

        # Step 3: Robust Fallback handling
        if is_advertisement_page:
            return "Cover/Ad Wrap"

        if (
            last_known_folio_num is not None
            and last_known_pdf_page is not None
            and page_number > last_known_pdf_page
        ):
            delta = page_number - last_known_pdf_page
            return str(last_known_folio_num + delta)

        return f"Unnumbered (PDF p.{page_number})"

    def extract_printed_page_number(
        self,
        page_number: int,
        height_px: float = 1400.0,
        width_px: float = 1000.0,
        digital_blocks: Sequence[Any] | None = None,
        ocr_blocks: Sequence[Any] | None = None,
        is_advertisement_page: bool = False,
        last_known_folio_num: int | None = None,
        last_known_pdf_page: int | None = None,
        blocks: Sequence[Any] | None = None,
    ) -> str:
        """Determine the printed folio string for a page with spatial coordinate filtering."""
        all_blocks: list[Any] = []
        if blocks is not None:
            all_blocks.extend(blocks)
        if digital_blocks is not None:
            all_blocks.extend(digital_blocks)
        if ocr_blocks is not None:
            all_blocks.extend(ocr_blocks)

        return self.extract_folio(
            blocks=all_blocks,
            height_px=height_px,
            width_px=width_px,
            page_number=page_number,
            is_advertisement_page=is_advertisement_page,
            last_known_folio_num=last_known_folio_num,
            last_known_pdf_page=last_known_pdf_page,
        )


__all__ = ["FolioDetector", "strip_dates_and_metadata"]
