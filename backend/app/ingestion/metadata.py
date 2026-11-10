"""Consolidated Newspaper Metadata, Masthead & Folio Extraction Subsystem.

Unifies header band parsing across printed broadsheets:
1. Configurable canonical newspaper & alias resolution via `newspaper_aliases.yaml`.
2. Brand detection priority hierarchy (filename, Page 1 masthead/URL, multi-page running folios, Page 1 top-crop OCR).
3. Multi-format date extraction (compact YYYYMMDD/DDMMYYYY, underscore/hyphen/dot/slash dates, text months) with 1-call cached Page 1 top-crop OCR fallback for scanned PDFs.
4. Automatic `needs_review` flagging on brand conflict or low confidence without blocking ingestion.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from collections import Counter
from datetime import date
from typing import Any

import pymupdf

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# =============================================================================
# Shared Date & Month Parsing Engine
# =============================================================================

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_MONTH_PATTERN: str = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)"
)
_MONTHS_PATTERN = _MONTH_PATTERN  # Alias for backward compatibility

_DAYS_OF_WEEK_PATTERN: str = (
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|wed|thu|fri|sat|sun)"
)

# Boundary assertions that treat '_' as a separator (unlike \b where '_' is a word char)
_LB = r"(?:^|(?<=[^0-9A-Za-z]))"
_RB = r"(?:$|(?=[^0-9A-Za-z]))"

# Non-date identifier/version tokens in filenames (e.g. "issue_20240131_v2", "scan_12345678", "tel_9120261110")
_NON_DATE_ID_TOKEN_RE: re.Pattern[str] = re.compile(
    r"(?i)(?:^|(?<=[^0-9A-Za-z]))(?:issue|scan|id|doc|tel|contact|phone|ver|rev)[_\-]+\d{6,12}(?:[_\-]+v\d+)?(?:$|(?=[^0-9A-Za-z]))"
    r"|(?:^|(?<=[^0-9A-Za-z]))\d{8}[_\-]+v\d+(?:$|(?=[^0-9A-Za-z]))"
)

# Syndicated attribution / prose citation clauses that must never count as masthead/folio brand votes
_SYNDICATED_ATTRIBUTION_RE: re.Pattern[str] = re.compile(
    r"(?i)\b(?:by\s+arrangement\s+with|according\s+to|reported\s+by|quoted\s+by|courtesy\s+of|source\s*:|told)\s+[^\n,\.]+"
)

# Date extraction regex patterns (matching diverse broadsheet dateline & filename variations)
_DATE_PATTERNS: list[re.Pattern[str]] = [
    # Day Month Year (e.g. "30 JULY 2026", "30th July, 2026", "27-Aug-2026", "10_Nov_2026", "10Nov2026")
    re.compile(
        rf"(?i){_LB}(\d{{1,2}})(?:st|nd|rd|th)?[\s\.\,\-\/_]*({_MONTH_PATTERN})[\s\.\,\-\/_]*(\d{{4}}){_RB}"
    ),
    # Month Day Year (e.g. "JULY 30, 2026", "NOVEMBER 10, 2026", "Nov_10_2026")
    re.compile(
        rf"(?i){_LB}({_MONTH_PATTERN})[\s\.\,\-\/_]+(\d{{1,2}})(?:st|nd|rd|th)?[\s\.\,\-\/_]+(\d{{4}}){_RB}"
    ),
    # ISO / delimited YYYY-MM-DD or YYYY_MM_DD: 2026-11-10, 2026_11_10, 2026/11/10
    re.compile(rf"{_LB}(20[23]\d)[\s\.\,\-\/_]+(\d{{1,2}})[\s\.\,\-\/_]+(\d{{1,2}}){_RB}"),
    # Delimited DD-MM-YYYY or DD_MM_YYYY: 10-11-2026, 27/08/2026
    re.compile(rf"{_LB}(\d{{1,2}})[\s\.\,\-\/_]+(\d{{1,2}})[\s\.\,\-\/_]+(20[23]\d){_RB}"),
    # Compact YYYYMMDD: 20261110 (e.g. "Hindustan Times_Delhi_20261110.pdf")
    re.compile(rf"{_LB}(20[23]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01]){_RB}"),
    # Compact DDMMYYYY: 10112026 / 27082026
    re.compile(rf"{_LB}(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(20[23]\d){_RB}"),
]

# Supplementary stripping patterns for folio isolation
_METADATA_STRIP_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        rf"(?i)\b\d{{1,2}}(?:st|nd|rd|th)?[\s\.\,\-\/]+{_MONTHS_PATTERN}\b(?:\s*[\.\,\-\/]*\s*\d{{2,4}})?"
    ),
    re.compile(
        rf"(?i)\b{_MONTHS_PATTERN}[\s\.\,\-\/]+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*[\.\,\-\/]*\s*\d{{2,4}})?\b"
    ),
    re.compile(rf"(?i)\b{_DAYS_OF_WEEK_PATTERN}[\s\.\,\-\/]+\d{{1,2}}\b"),
    re.compile(r"\b(?:19|20)\d{2}\b"),
    re.compile(rf"(?i)\b{_DAYS_OF_WEEK_PATTERN}\b"),
    re.compile(rf"(?i)\b{_MONTHS_PATTERN}\b"),
    re.compile(r"(?i)\b(?:VOL(?:UME)?\.?|NO\.?|ISSUE|EDITION)\s*[\w\d,\.-]+"),
    re.compile(r"(?i)\b(?:RS\.?|INR|₹)\s*\d+(?:\.\d{2})?"),
]


def _parse_extracted_date(groups: tuple[str, ...]) -> date | None:
    """Validate and convert regex match groups into a Python date."""
    try:
        if len(groups) == 3:
            g1, g2, g3 = groups
            # Case 1: Day Month Year (e.g. ("10", "november", "2026"))
            if g1.isdigit() and g2.lower() in _MONTH_MAP and g3.isdigit():
                day = int(g1)
                mon = _MONTH_MAP[g2.lower()]
                yr = int(g3)
            # Case 2: Month Day Year (e.g. ("november", "10", "2026"))
            elif g1.lower() in _MONTH_MAP and g2.isdigit() and g3.isdigit():
                mon = _MONTH_MAP[g1.lower()]
                day = int(g2)
                yr = int(g3)
            # Case 3: ISO YYYY-MM-DD or compact YYYYMMDD (e.g. ("2026", "11", "10"))
            elif g1.isdigit() and len(g1) == 4 and int(g1) >= 2020 and g2.isdigit() and g3.isdigit():
                yr = int(g1)
                mon = int(g2)
                day = int(g3)
            # Case 4: DD-MM-YYYY or compact DDMMYYYY
            elif g1.isdigit() and g2.isdigit() and g3.isdigit() and len(g3) == 4:
                day = int(g1)
                mon = int(g2)
                yr = int(g3)
            else:
                return None

            if 1 <= day <= 31 and 1 <= mon <= 12 and 2020 <= yr <= 2035:
                return date(yr, mon, day)
    except Exception:
        pass
    return None


_parse_date_groups = _parse_extracted_date  # Backward-compatibility alias


def strip_dates_and_metadata(text: str) -> str:
    """Remove date expressions, years, days of week, and volume metadata."""
    cleaned = text
    for pat in _DATE_PATTERNS + _METADATA_STRIP_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


# =============================================================================
# Sequential Page Number Normalizer
# =============================================================================


class FolioDetector:
    """Standardizes strictly on sequential integer page numbers."""

    def extract_folio(
        self,
        *args: Any,
        page_number: int = 1,
        **kwargs: Any,
    ) -> str:
        return str(page_number)

    def extract_printed_page_number(
        self,
        page_number: int = 1,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        return str(page_number)


# =============================================================================
# Configurable Newspaper Alias Table & Page 1 Top-Crop OCR Cache
# =============================================================================

_KNOWN_MASTHEADS: list[tuple[str, str]] = [
    ("THE PIONEER", "The Pioneer"),
    ("PIONEER NEWS SERVICE", "The Pioneer"),
    ("THEDAILYPIONEER", "The Pioneer"),
    ("DAILYPIONEER.COM", "The Pioneer"),
    ("PIONEER ENGLISH", "The Pioneer"),
    ("THE NEW YORK TIMES", "The New York Times"),
    ("NEW YORK TIMES", "The New York Times"),
    ("INTERNATIONAL NEW YORK TIMES", "The New York Times"),
    ("THE WALL STREET JOURNAL", "The Wall Street Journal"),
    ("WALL STREET JOURNAL", "The Wall Street Journal"),
    ("THE WASHINGTON POST", "The Washington Post"),
    ("WASHINGTON POST", "The Washington Post"),
    ("THE GUARDIAN", "The Guardian"),
    ("FINANCIAL TIMES", "Financial Times"),
    ("USA TODAY", "USA Today"),
    ("LOS ANGELES TIMES", "Los Angeles Times"),
    ("THE ECONOMIC TIMES", "The Economic Times"),
    ("ECONOMIC TIMES", "The Economic Times"),
    ("WWW.ECONOMICTIMES.COM", "The Economic Times"),
    ("THE TIMES OF INDIA", "The Times of India"),
    ("TIMES OF INDIA", "The Times of India"),
    ("BUSINESS STANDARD", "Business Standard"),
    ("THE INDIAN EXPRESS", "The Indian Express"),
    ("INDIAN EXPRESS", "The Indian Express"),
    ("FINANCIAL EXPRESS", "Financial Express"),
    ("THE HINDU", "The Hindu"),
    ("HINDUSTAN TIMES", "Hindustan Times"),
    ("THE TRIBUNE", "The Tribune"),
    ("DAILY TRIBUNE", "The Tribune"),
    ("THE TELEGRAPH", "The Telegraph"),
    ("DECCAN HERALD", "Deccan Herald"),
    ("DAINIK JAGRAN", "Dainik Jagran"),
    ("MINT", "Mint"),
    ("LIVEMINT", "Mint"),
    ("THE GOAN", "The Goan"),
    ("THE GOAN EVERYDAY", "The Goan"),
    ("GOAN EVERYDAY", "The Goan"),
    ("THE DAILY CHRONICLE", "The Daily Chronicle"),
    ("DAILY BROADSHEET", "Daily Broadsheet"),
    ("DAINIK BHASKAR", "Dainik Bhaskar"),
    ("AMAR UJALA", "Amar Ujala"),
    ("HINDUSTAN", "Hindustan"),
    ("NAVBHARAT TIMES", "Navbharat Times"),
]


def _get_compiled_alias_rules(
    existing_newspaper_names: list[str] | None = None,
) -> list[tuple[str, str, re.Pattern[str]]]:
    """Load canonical brands & aliases from Settings (newspaper_aliases.yaml) and compile boundary regexes."""
    aliases_map = get_settings().load_newspaper_aliases()
    pair_map: dict[str, str] = {}
    for canonical, alias_list in aliases_map.items():
        pair_map[canonical.upper()] = canonical
        for al in alias_list:
            al_up = str(al).strip().upper()
            if al_up:
                pair_map[al_up] = canonical

    if existing_newspaper_names:
        for ex_name in existing_newspaper_names:
            if ex_name and ex_name.strip().upper() not in pair_map:
                pair_map[ex_name.strip().upper()] = ex_name.strip()

    # Sort longest alias first so "HINDUSTAN TIMES" is checked before "HINDUSTAN" or "HT"
    sorted_items = sorted(pair_map.items(), key=lambda x: len(x[0]), reverse=True)
    compiled: list[tuple[str, str, re.Pattern[str]]] = []
    for alias_upper, canonical in sorted_items:
        # Allow spaces, underscores, or hyphens between words in multi-word aliases
        tokens = [re.escape(tok) for tok in re.split(r"[\s_\-]+", alias_upper) if tok]
        if not tokens:
            continue
        sep = r"[\s_\-]+"
        pat = re.compile(rf"(?i){_LB}{sep.join(tokens)}{_RB}")
        compiled.append((alias_upper, canonical, pat))
    return compiled


# Backward-compatible export for tests importing _MASTHEAD_RULES
_MASTHEAD_RULES: list[tuple[re.Pattern[str], str]] = [
    (pat, canonical) for _alias_up, canonical, pat in _get_compiled_alias_rules()
]


# Cache of Page 1 top-crop OCR results keyed by SHA-256 of PDF header/first 128KB
_PAGE1_TOP_OCR_CACHE: dict[str, tuple[list[str], list[float]]] = {}


def clear_page1_top_ocr_cache() -> None:
    """Clear the Page 1 top-crop OCR cache (used in tests)."""
    _PAGE1_TOP_OCR_CACHE.clear()


def _run_page1_top_crop_ocr_lines(
    image_bytes: bytes,
    filename: str | None = None,
) -> tuple[list[str], list[float]]:
    """Run OCR on the cropped top region of Page 1 (RapidOCR local first, then configured OCR provider)."""
    # 1. Try local RapidOCR if available
    try:
        from rapidocr import RapidOCR

        ocr = RapidOCR()
        ocr_out = ocr(image_bytes)
        txts = list(getattr(ocr_out, "txts", None) or ())
        scores = [float(s) for s in (getattr(ocr_out, "scores", None) or ())]
        if txts:
            return txts, scores
    except Exception:
        pass

    # 2. Fallback to configured OCR provider (e.g. GoogleCloudVisionOCR) at most once
    try:
        from app.providers.google_vision_provider import GoogleCloudVisionOCR

        settings = get_settings()
        gcv = GoogleCloudVisionOCR(
            service_account_info=settings.gcp_service_account_json or settings.gcp_service_account_key,
            api_key=settings.google_api_key or settings.gemini_api_key,
        )
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                ocr_res = pool.submit(lambda: asyncio.run(gcv.ocr(image_bytes=image_bytes))).result(timeout=15)
        else:
            ocr_res = asyncio.run(gcv.ocr(image_bytes=image_bytes))

        if ocr_res and ocr_res.blocks:
            lines = [b.text for b in ocr_res.blocks if getattr(b, "text", "").strip()]
            confs = [float(getattr(b, "confidence", 0.95) or 0.95) for b in ocr_res.blocks if getattr(b, "text", "").strip()]
            return lines, confs
    except Exception as exc:
        logger.debug("Page 1 top-crop OCR fallback skipped: %s", exc)

    return [], []


class MastheadVerifier:
    """Fast, visual OCR-based masthead and publication date verifier for broadsheets."""

    def verify_from_pdf_bytes(
        self,
        pdf_bytes: bytes,
        filename: str | None = None,
    ) -> tuple[str | None, date | None, float, dict[str, Any]]:
        """Verify masthead brand and publication date from the cropped top 22% of PDF Page 1 (cached)."""
        if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
            return None, None, 0.0, {"error": "Invalid PDF bytes"}

        cache_key = hashlib.sha256(pdf_bytes[:131072]).hexdigest()
        cache_hit = cache_key in _PAGE1_TOP_OCR_CACHE

        doc: pymupdf.Document | None = None
        try:
            if cache_hit:
                all_lines, scores = _PAGE1_TOP_OCR_CACHE[cache_key]
            else:
                doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                if len(doc) == 0:
                    return None, None, 0.0, {"error": "Empty PDF document"}

                page1 = doc[0]
                rect = page1.rect
                # Crop top 22% of Page 1 only (masthead + dateline band)
                masthead_rect = pymupdf.Rect(0, 0, rect.width, rect.height * 0.22)
                pix = page1.get_pixmap(clip=masthead_rect, dpi=200)
                crop_png_bytes = pix.tobytes("png")
                all_lines, scores = _run_page1_top_crop_ocr_lines(crop_png_bytes, filename=filename)
                if all_lines:
                    _PAGE1_TOP_OCR_CACHE[cache_key] = (all_lines, scores)

            return self._parse_lines_and_filename(
                all_lines=all_lines,
                scores=scores,
                filename=filename,
                cache_hit=cache_hit,
            )
        except Exception as e:
            logger.warning("Masthead verification encountered error", extra={"error": str(e)})
            return None, None, 0.0, {"error": str(e)}
        finally:
            if doc is not None:
                doc.close()

    def verify_from_image_bytes(
        self,
        image_bytes: bytes,
        filename: str | None = None,
    ) -> tuple[str | None, date | None, float, dict[str, Any]]:
        """Verify masthead brand and publication date from masthead crop image."""
        all_lines, scores = _run_page1_top_crop_ocr_lines(image_bytes, filename=filename)
        return self._parse_lines_and_filename(all_lines=all_lines, scores=scores, filename=filename, cache_hit=False)

    def _parse_lines_and_filename(
        self,
        all_lines: list[str],
        scores: list[float],
        filename: str | None = None,
        cache_hit: bool = False,
    ) -> tuple[str | None, date | None, float, dict[str, Any]]:
        rules = _get_compiled_alias_rules()
        full_masthead_text = " ".join(all_lines)

        detected_brand: str | None = None
        brand_confidence: float = 0.0
        detected_date: date | None = None
        date_confidence: float = 0.0

        # 1. Match Brand from OCR text lines
        for _alias_up, brand_name, pat in rules:
            for idx, line in enumerate(all_lines):
                if pat.search(line):
                    detected_brand = brand_name
                    score = float(scores[idx]) if idx < len(scores) else 0.95
                    brand_confidence = max(brand_confidence, score)
                    break
            if detected_brand:
                break

        if not detected_brand and full_masthead_text:
            for _alias_up, brand_name, pat in rules:
                if pat.search(full_masthead_text):
                    detected_brand = brand_name
                    brand_confidence = 0.90
                    break

        # 2. Match Publication Date from OCR text lines
        for idx, line in enumerate(all_lines):
            norm_line = unicodedata.normalize("NFKD", line)
            for pat in _DATE_PATTERNS:
                for match in pat.finditer(norm_line):
                    d = _parse_extracted_date(match.groups())
                    if d:
                        detected_date = d
                        score = float(scores[idx]) if idx < len(scores) else 0.95
                        date_confidence = max(date_confidence, score)
                        break
                if detected_date:
                    break
            if detected_date:
                break

        # 3. Filename supplementary hints
        if filename:
            norm_fn = unicodedata.normalize("NFKD", filename)
            stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", norm_fn)
            clean_date_stem = _NON_DATE_ID_TOKEN_RE.sub(" ", stem)
            if not detected_brand:
                for _alias_up, brand_name, pat in rules:
                    if pat.search(stem):
                        detected_brand = brand_name
                        brand_confidence = 0.88
                        break
            if not detected_date:
                for pat in _DATE_PATTERNS:
                    for match in pat.finditer(clean_date_stem):
                        d = _parse_extracted_date(match.groups())
                        if d:
                            detected_date = d
                            date_confidence = 0.88
                            break
                    if detected_date:
                        break

        overall_conf = round(
            (brand_confidence + date_confidence) / 2.0
            if (detected_brand and detected_date)
            else (brand_confidence or date_confidence),
            3,
        )

        telemetry = {
            "detected_brand": detected_brand,
            "detected_date": str(detected_date) if detected_date else None,
            "brand_confidence": brand_confidence,
            "date_confidence": date_confidence,
            "overall_confidence": overall_conf,
            "ocr_cache_hit": cache_hit,
            "ocr_lines_sample": all_lines[:10],
        }
        return detected_brand, detected_date, overall_conf, telemetry

    async def verify_async(
        self,
        pdf_bytes: bytes,
        filename: str | None = None,
    ) -> tuple[str | None, date | None, float, dict[str, Any]]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            self.verify_from_pdf_bytes,
            pdf_bytes,
            filename,
        )


# =============================================================================
# Multi-Page Consensus Extraction Subsystem
# =============================================================================


def extract_newspaper_and_date_consensus(
    pdf_bytes: bytes,
    max_pages: int = 15,
    existing_newspaper_names: list[str] | None = None,
    filename: str | None = None,
) -> tuple[str | None, date | None, dict[str, Any]]:
    """Scan filename, Page 1 masthead/folios, and multi-page headers to extract brand and issue date."""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
        return None, None, {"status": "invalid_pdf", "needs_review": True, "needs_review_reasons": ["invalid_pdf"]}

    date_counter: Counter[date] = Counter()
    doc_brand_counter: Counter[str] = Counter()
    filename_brand_counter: Counter[str] = Counter()
    page_reports: list[dict[str, Any]] = []

    compiled_rules = _get_compiled_alias_rules(existing_newspaper_names)
    # Long/specific aliases (>= 4 chars) are safe to match inside page text; 2-3 char acronyms (HT, IE, BS, ET, DH)
    # are only matched in filenames or explicit masthead lines to prevent false positives in article prose.
    doc_safe_rules = [r for r in compiled_rules if len(r[0]) >= 4]

    doc: pymupdf.Document | None = None
    total_digital_chars = 0
    total_pages = 0
    pages_to_check = 0
    try:
        try:
            doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            total_pages = len(doc)
            pages_to_check = min(total_pages, max_pages)
        except Exception:
            doc = None
            total_pages = 0
            pages_to_check = 0

        for page_idx in range(pages_to_check):
            assert doc is not None
            page = doc[page_idx]
            rect = page.rect
            page_h = rect.height

            # Page 1 has a deeper masthead band (top 18%); inside pages only have a narrow running folio band (top 6.5%)
            header_ratio = 0.18 if page_idx == 0 else 0.065
            header_rect = pymupdf.Rect(0, 0, rect.width, page_h * header_ratio)
            footer_rect = pymupdf.Rect(0, page_h * 0.90, rect.width, page_h)

            header_text = page.get_text("text", clip=header_rect)
            footer_text = page.get_text("text", clip=footer_rect)
            full_text = page.get_text("text")
            total_digital_chars += len(full_text.strip())

            # Strip printing-press contractor clauses (e.g. "printed at The Indian Express Ltd.")
            # and syndicated wire attribution clauses (e.g. "By Arrangement with The Wall Street Journal")
            def _strip_non_masthead_clauses(raw: str) -> str:
                cleaned = re.sub(
                    r"(?i)printed\s+(?:and\s+published\s+)?[^.\n]*?\bprinted\s+at\s+[^\n\.]+",
                    " ",
                    raw,
                )
                cleaned = re.sub(r"(?i)\bprinted\s+at\s+[^\n,\.]+", " ", cleaned)
                cleaned = _SYNDICATED_ATTRIBUTION_RE.sub(" ", cleaned)
                return cleaned

            clean_header_text = _strip_non_masthead_clauses(header_text)
            clean_full_text = _strip_non_masthead_clauses(full_text)

            # Restrict header brand matching to short folio/masthead lines (<= 110 chars),
            # never body prose paragraphs or syndicated credits.
            folio_header_lines = "\n".join(
                ln.strip()
                for ln in clean_header_text.splitlines()
                if ln.strip() and len(ln.strip()) <= 110 and not _SYNDICATED_ATTRIBUTION_RE.search(ln)
            )

            page_dates: list[date] = []
            page_brands: list[str] = []

            # 1. Brand matching strictly in top masthead / running folio strip or explicit wire/domain tags
            # (Never count bottom-of-page footer text or article body prose as brand votes)
            for _alias_up, brand_label, pat in doc_safe_rules:
                if pat.search(folio_header_lines):
                    weight = 8 if page_idx == 0 else 3
                    doc_brand_counter[brand_label] += weight
                    page_brands.append(brand_label)
                    break
                elif pat.search(clean_full_text) and _alias_up in ("PIONEER NEWS SERVICE", "DAILYPIONEER.COM", "THEDAILYPIONEER"):
                    doc_brand_counter[brand_label] += 3
                    page_brands.append(brand_label)
                    break

            # 2. Date extraction: weight header zone 5x, footer zone 2x, full page 1x
            for pat in _DATE_PATTERNS:
                for match in pat.finditer(header_text):
                    d = _parse_extracted_date(match.groups())
                    if d:
                        date_counter[d] += 5
                        page_dates.append(d)

                for match in pat.finditer(footer_text):
                    d = _parse_extracted_date(match.groups())
                    if d:
                        date_counter[d] += 2
                        page_dates.append(d)

                for match in pat.finditer(full_text):
                    d = _parse_extracted_date(match.groups())
                    if d and d not in page_dates:
                        date_counter[d] += 1
                        page_dates.append(d)

            page_reports.append({
                "page_number": page_idx + 1,
                "detected_brands": page_brands,
                "detected_dates": [str(d) for d in set(page_dates)],
            })

        # 3. Inspect Filename for primary brand and date clues
        filename_brand: str | None = None
        filename_date: date | None = None
        if filename:
            norm_fn = unicodedata.normalize("NFKD", filename)
            stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", norm_fn)
            clean_date_stem = _NON_DATE_ID_TOKEN_RE.sub(" ", stem)

            for _alias_up, brand_label, pat in compiled_rules:
                if pat.search(stem):
                    filename_brand = brand_label
                    filename_brand_counter[brand_label] += 15
                    break

            for pat in _DATE_PATTERNS:
                for match in pat.finditer(clean_date_stem):
                    d = _parse_extracted_date(match.groups())
                    if d:
                        filename_date = d
                        date_counter[d] += 10
                        break
                if filename_date:
                    break

        # 4. Page 1 Top-Crop OCR (MastheadVerifier): run when digital text is sparse (< 300 chars)
        # or when either brand or date is still missing
        vlm_verifier_used = False
        ocr_cache_hit = False
        has_any_brand = bool(doc_brand_counter or filename_brand_counter)
        has_any_date = bool(date_counter)

        if not has_any_brand or not has_any_date or total_digital_chars < 300:
            try:
                verifier = MastheadVerifier()
                v_brand, v_date, _v_conf, v_telem = verifier.verify_from_pdf_bytes(
                    pdf_bytes=pdf_bytes,
                    filename=filename,
                )
                vlm_verifier_used = True
                ocr_cache_hit = bool(v_telem.get("ocr_cache_hit", False))
                if v_brand and v_brand != filename_brand:
                    doc_brand_counter[v_brand] += 8
                elif v_brand:
                    doc_brand_counter[v_brand] += 5
                if v_date:
                    date_counter[v_date] += 8
            except Exception as verifier_err:
                logger.warning("MastheadVerifier execution failed", extra={"error": str(verifier_err)})

        # Combine brand votes and check for conflict between filename and multi-page document consensus
        combined_brand_counter: Counter[str] = Counter()
        combined_brand_counter.update(doc_brand_counter)
        combined_brand_counter.update(filename_brand_counter)

        doc_top_brand: str | None = doc_brand_counter.most_common(1)[0][0] if doc_brand_counter else None
        doc_top_votes: int = doc_brand_counter.most_common(1)[0][1] if doc_brand_counter else 0

        consensus_brand: str | None = (
            combined_brand_counter.most_common(1)[0][0] if combined_brand_counter else None
        )
        consensus_date: date | None = date_counter.most_common(1)[0][0] if date_counter else None

        needs_review = False
        needs_review_reasons: list[str] = []

        if filename_brand and doc_top_brand and filename_brand != doc_top_brand and doc_top_votes >= 3:
            needs_review = True
            needs_review_reasons.append(
                f"brand_conflict: filename={filename_brand!r} vs document={doc_top_brand!r} (doc_votes={doc_top_votes})"
            )
            # Prefer strong multi-page document consensus when >= 10 votes, but keep needs_review=True
            if doc_top_votes >= 10:
                consensus_brand = doc_top_brand

        total_brand_votes = sum(combined_brand_counter.values())
        top_brand_votes = combined_brand_counter.most_common(1)[0][1] if combined_brand_counter else 0
        if not consensus_brand or top_brand_votes < 3:
            needs_review = True
            needs_review_reasons.append("low_or_missing_brand_confidence")

        if not consensus_date:
            needs_review = True
            needs_review_reasons.append("missing_publication_date")

        telemetry = {
            "status": "success",
            "pages_inspected": pages_to_check,
            "total_pages": total_pages,
            "total_digital_chars": total_digital_chars,
            "vlm_verifier_used": vlm_verifier_used,
            "page1_top_ocr_cache_hit": ocr_cache_hit,
            "date_votes": {str(k): v for k, v in date_counter.most_common(5)},
            "brand_votes": dict(combined_brand_counter.most_common(5)),
            "document_brand_votes": dict(doc_brand_counter.most_common(5)),
            "filename_brand": filename_brand,
            "filename_date": str(filename_date) if filename_date else None,
            "consensus_date": str(consensus_date) if consensus_date else None,
            "consensus_brand": consensus_brand,
            "brand_confidence": round(top_brand_votes / max(1, total_brand_votes), 3) if total_brand_votes else 0.0,
            "needs_review": needs_review,
            "needs_review_reasons": needs_review_reasons,
            "page_details": page_reports[:5],
        }

        return consensus_brand, consensus_date, telemetry

    except Exception as exc:
        logger.warning(
            "Consensus extraction encountered an error",
            extra={"error": str(exc)},
        )
        return None, None, {
            "status": "error",
            "error": str(exc),
            "needs_review": True,
            "needs_review_reasons": [f"exception: {exc}"],
        }
    finally:
        if doc is not None:
            doc.close()


class ConsensusExtractor:
    """Class wrapper for multi-page consensus extraction."""

    def __init__(self, max_pages: int = 15) -> None:
        self.max_pages = max_pages

    def extract_consensus(
        self,
        pdf_bytes: bytes,
        filename: str | None = None,
        existing_newspaper_names: list[str] | None = None,
    ) -> tuple[str | None, date | None, dict[str, Any]]:
        return extract_newspaper_and_date_consensus(
            pdf_bytes=pdf_bytes,
            max_pages=self.max_pages,
            existing_newspaper_names=existing_newspaper_names,
            filename=filename,
        )


__all__ = [
    "ConsensusExtractor",
    "FolioDetector",
    "MastheadVerifier",
    "clear_page1_top_ocr_cache",
    "extract_newspaper_and_date_consensus",
    "strip_dates_and_metadata",
]
