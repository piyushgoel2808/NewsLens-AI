"""Docling-based Neural Document Layout & Article Parser for NewsLens-AI.

Replaces heuristic 1D reading-order segmenter with Docling's deep layout vision
model (DocLayNet + RapidOCR/PaddleOCR). Operates directly on broadsheet pages,
preserving column boundaries and generating isolated, cleanly segmented articles.
"""

from __future__ import annotations

import asyncio
import io
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter

import pymupdf

from app.core.config import get_settings
from app.core.logging import get_logger
from app.ingestion.detector import is_text_gibberish, is_title_case_or_uppercase
from app.ingestion.layout import (
    DATELINE_CITIES,
    HEADLINE_ACTION_VERBS,
    JUMP_IN_REGEX,
    JUMP_OUT_REGEX,
    SECTION_HEADER_BLACKLIST,
    STANDALONE_PAGE_BADGE_RE,
    STANDALONE_SECTION_LABEL_RE,
    TEASER_REGEX,
    WIRE_AGENCIES,
    SegmentedArticle,
    clean_ocr_text_artifacts,
    debundle_shorts_article,
    extract_kicker_and_clean_headline,
    extract_section_banner,
    extract_section_from_kicker,
    is_brief_section_header,
    is_syndication_or_agency_slug,
    is_valid_brief_headline_candidate,
    is_valid_headline_candidate,
    normalize_kerned_text,
    starts_with_dateline,
)
from app.providers.base import (
    DocumentLayoutProvider,
    ExtractedDocumentNode,
    ExtractedPhotoData,
    ExtractedTableData,
    MinerUParseResult,
    OCRBlock,
    OCREngine,
    OCRResult,
    ProviderCapability,
)

logger = get_logger(__name__)


class CorruptedPdfTextLayerError(Exception):
    """Raised when Docling output contains corrupted font CMaps or replacement characters (\ufffd)."""
    pass

# Boilerplate tokens to reject as article headlines
_PAGE_HEADER_KEYWORDS = {
    "PAGE", "VOL", "NO", "EDITION", "NEW DELHI", "MUMBAI", "BENGALURU",
    "THE ECONOMIC TIMES", "ECONOMIC TIMES", "THE TRIBUNE", "MINT",
    "THE HINDU", "THE TIMES OF INDIA", "BUSINESS STANDARD",
}

# Regex matching author names (e.g. "Manu Pubby", "Dipanjan Roy Chaudhury", "Anubhuti Vishnoi")
_AUTHOR_NAME_PATTERN = re.compile(
    r"^(?:By\s+)?[A-Z][a-z]+(?:\s+[A-Z]\.?)*(?:\s+[A-Z][a-z]+){1,2}$"
)

# Standard Indian newspaper dateline prefixes (e.g. "New Delhi:", "Mumbai:", "Bengaluru:")
_DATELINE_PATTERN = re.compile(
    r"^(?:New Delhi|Mumbai|Bengaluru|Kolkata|Chennai|Hyderabad|Ahmedabad|Pune|Jaipur|Lucknow|"
    r"Chandigarh|Patna|Bhopal|Srinagar|Jammu|Washington|London|Beijing|Moscow|Tokyo)\s*:",
    re.IGNORECASE,
)
_STRONG_AD_KEYWORDS = {
    "bauma", "conexpo", "call to register", "scan to register", "ready to welcome",
    "toll free", "advertorial", "commercial feature",
    "promotional feature", "public notice", "tender notice", "limited period offer",
    "construction & mining machinery", "participants from 100+ countries",
    "admissions open", "book now", "festive offer",
}

_WEAK_AD_KEYWORDS = {
    "exhibition", "discount", "special offer", "mega show", "viksit bharat", "rera",
}

_COMMERCIAL_CTA_PATTERNS = re.compile(
    r"(?i)\b(?:call\s+(?:now|us)|visit\s+us|toll[-\s]?free|\b(?:1800|1860)[-\s]?\d{3}|flat\s+\d+%\s*off|book\s+now|register\s+now|limited\s+period|t&c\s*apply|www\.|\.com\b|contact\s*:)"
)

VERTICAL_JUMP_FRAC = 0.12  # 12% of page height = column-break vertical jump threshold
AD_ALIGN_TOL_FRAC = 0.03   # 3% of page width = ad container alignment tolerance
TEASER_HORIZ_TOL_FRAC = 0.15  # 15% of page width = teaser horizontal jump tolerance


def _is_ad_content(text: str) -> bool:
    if not text:
        return False
    t = text.lower()
    if any(k in t for k in _STRONG_AD_KEYWORDS):
        return True
    if any(k in t for k in _WEAK_AD_KEYWORDS):
        word_count = len(text.split())
        has_cta = bool(_COMMERCIAL_CTA_PATTERNS.search(t))
        if has_cta:
            return True
        if word_count <= 25 and any(k in t for k in ("discount", "special offer", "mega show", "bauma", "conexpo")):
            return True
    return False


_SENTENCE_END_CHARS = (".", "!", "?", '."', ".”", ".'", ".)", "?”", "!”")


def _has_personal_byline(byline: str | None) -> bool:
    if not byline or not byline.strip():
        return False
    up = re.sub(r"[^\w\s]", "", byline).strip().upper()
    return up not in WIRE_AGENCIES and not is_syndication_or_agency_slug(byline)


def _is_complete_short_item(
    current_headline: str,
    current_body_parts: list[str],
    current_byline: str | None,
    max_words: int = 90,
) -> bool:
    if not current_body_parts:
        return False
    if max_words <= 90 and _has_personal_byline(current_byline):
        return False
    body_str = " ".join(current_body_parts).strip()
    if not body_str:
        return False
    total_words = len((current_headline or "").split()) + len(body_str.split())
    if total_words > max_words:
        return False
    return body_str.rstrip().endswith(_SENTENCE_END_CHARS)


def _is_at_column_start(
    bbox: tuple[float, float, float, float],
    current_bboxes: list[tuple[float, float, float, float]],
    page_w: int,
) -> bool:
    if not current_bboxes:
        return True
    last_b = current_bboxes[-1]
    left_tol = max(page_w * 0.04, 18.0)
    return bool(
        abs(bbox[0] - last_b[0]) <= left_tol
        or bbox[0] >= last_b[2] - 8.0
        or bbox[1] < last_b[1] - 5.0
    )


def _build_brief_fallback_headline(body_str: str) -> str:
    has_dl, city = starts_with_dateline(body_str)
    if has_dl and city:
        m = re.match(r"^[^:–—\-]{2,35}(?:\([^)]+\))?\s*[:–—\-]\s*(.+)$", body_str.strip(), re.DOTALL)
        if m:
            lead = " ".join(m.group(1).strip().split(".")[0].split()[:7]).strip(",;:")
            if lead:
                return f"[Shorts] {city}: {lead}"[:95]
        return f"[Shorts] {city}"
    first_sent = body_str.strip().split(".")[0][:85].strip()
    return f"[Shorts] {first_sent}" if first_sent else "[Shorts] News Brief"


def _is_large_ad_box(bbox: tuple[float, float, float, float], page_w: int, page_h: int) -> bool:
    w = max(0.0, bbox[2] - bbox[0])
    h = max(0.0, bbox[3] - bbox[1])
    area = w * h
    page_area = max(1.0, float(page_w * page_h))
    return (area / page_area >= 0.15) or (w >= page_w * 0.35 and h >= page_h * 0.35)



@dataclass
class DoclingParsedItem:
    """Intermediate parsed item from Docling document."""

    label: str  # 'title', 'section_header', 'text', 'table', 'picture', 'caption', 'list_item'
    text: str
    bbox: tuple[float, float, float, float]  # (x0, y0, x1, y1) in top-left pixel space
    page_number: int = 1
    level: int = 1
    table_data: ExtractedTableData | None = None
    photo_data: ExtractedPhotoData | None = None


class DoclingLayoutParser(DocumentLayoutProvider, OCREngine):
    """Deep Layout Parser powered by Docling for broadsheet newspaper pages.

    Supports:
    - Local DocumentConverter (DocLayNet + RapidOCR/PaddleOCR on CPU/GPU)
    - IBM Docling Cloud SaaS API (DoclingServiceClient via API key and service URL)
    """

    def __init__(
        self,
        do_ocr: bool = True,
        do_table_structure: bool = True,
        is_cloud: bool | None = None,
        service_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self._do_ocr = do_ocr
        self._do_table_structure = do_table_structure
        self._options: PdfPipelineOptions | None = None
        self._converter: DocumentConverter | None = None
        self._client: Any = None

        settings = get_settings()
        self._service_url = service_url or settings.docling_service_url
        self._api_key = api_key or settings.docling_api_key

        if is_cloud is None:
            try:
                model_cfg = settings.load_model_config()
                binding = model_cfg.task_bindings.get("document_parser", "")
            except Exception:
                binding = ""
            self._is_cloud = (binding == "docling_cloud_parser") or bool(
                self._api_key and "cloud" in binding
            )
        else:
            self._is_cloud = is_cloud

        if self._is_cloud:
            if not self._api_key:
                logger.warning(
                    "DoclingLayoutParser requested cloud mode, but no DOCLING_API_KEY is available. "
                    "Falling back to local Docling converter."
                )
                self._is_cloud = False
                self._init_local()
            else:
                try:
                    from docling.service_client import DoclingServiceClient

                    self._client = DoclingServiceClient(
                        url=self._service_url,
                        api_key=self._api_key,
                    )
                    logger.info(
                        "DoclingLayoutParser initialized in Cloud mode (IBM Cloud Docling API)",
                        extra={"service_url": self._service_url},
                    )
                except Exception as ex:
                    logger.warning(
                        "Failed to initialize DoclingServiceClient; falling back to local: %s",
                        ex,
                    )
                    self._is_cloud = False
                    self._init_local()
        else:
            self._init_local()

    def _init_local(self) -> None:
        """Lazily initialize the local DocumentConverter pipeline."""
        if self._converter is None:
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter

            self._options = PdfPipelineOptions()
            self._options.do_ocr = self._do_ocr
            self._options.do_table_structure = self._do_table_structure
            self._converter = DocumentConverter()

    @property
    def is_cloud(self) -> bool:
        return self._is_cloud

    @property
    def capability(self) -> ProviderCapability:
        return ProviderCapability(
            supports_vision=True,
            supports_tool_use=False,
            supports_streaming=False,
            supports_structured_output=True,
            context_window=32768,
        )

    @property
    def provider_name(self) -> str:
        return "docling_cloud" if self._is_cloud else "docling"

    def _convert_bbox_to_pixels(
        self,
        bbox: Any,
        page_w_pts: float,
        page_h_pts: float,
        width_px: int,
        height_px: int,
    ) -> tuple[float, float, float, float]:
        """Convert a Docling BoundingBox to top-left pixel space (x0, y0, x1, y1)."""
        if not bbox:
            return (0.0, 0.0, float(width_px), float(height_px))

        try:
            from docling_core.types.doc import CoordOrigin
            orig = getattr(bbox, "coord_origin", CoordOrigin.BOTTOMLEFT)
            is_bottom_left = (orig == CoordOrigin.BOTTOMLEFT)
        except Exception:
            is_bottom_left = getattr(bbox, "coord_origin", "BOTTOMLEFT") in ("BOTTOMLEFT", 1, None)

        box_l, box_t, box_r, box_b = bbox.l, bbox.t, bbox.r, bbox.b

        if is_bottom_left:
            y0_pts = page_h_pts - box_t
            y1_pts = page_h_pts - box_b
            x0_pts = box_l
            x1_pts = box_r
        else:
            x0_pts = box_l
            y0_pts = box_t
            x1_pts = box_r
            y1_pts = box_b

        scale_x = width_px / page_w_pts if page_w_pts > 0 else 1.0
        scale_y = height_px / page_h_pts if page_h_pts > 0 else 1.0

        x0 = max(0.0, min(float(width_px), x0_pts * scale_x))
        y0 = max(0.0, min(float(height_px), y0_pts * scale_y))
        x1 = max(0.0, min(float(width_px), x1_pts * scale_x))
        y1 = max(0.0, min(float(height_px), y1_pts * scale_y))

        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def _is_header_or_footer_noise(
        self,
        text: str,
        bbox: tuple[float, float, float, float],
        height_px: int,
    ) -> bool:
        """Check if an element is running header/masthead or footer folio noise."""
        y0, y1 = bbox[1], bbox[3]
        clean = text.strip().upper()

        if y1 <= height_px * 0.07 and (any(kw in clean for kw in _PAGE_HEADER_KEYWORDS) or len(clean.split()) <= 6):
            return True

        # Enhanced masthead banner detection on front/wrap pages up to 20% page height
        if y1 <= height_px * 0.20:
            has_masthead_brand = any(kw in clean for kw in _PAGE_HEADER_KEYWORDS)
            has_epaper_or_url = any(u in clean for u in ("LIVEMINT", "EPAPER", ".COM", "WWW."))
            has_date_marker = bool(
                re.search(r"\b(?:MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY|SATURDAY|SUNDAY)\b", clean)
                and re.search(r"\b(?:JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER|\d{4})\b", clean)
            )
            is_printer_mark = clean in ("SIHT", "CMYK", "A ND-NDE")
            if (has_masthead_brand and (has_epaper_or_url or has_date_marker)) or is_printer_mark:
                return True
            if clean in _PAGE_HEADER_KEYWORDS:
                return True

        return bool(
            y0 >= height_px * 0.95
            and (re.search(r"\b(?:PAGE\s*\d+|\d+\s*\|\s*[A-Z]+)\b", clean) or len(clean.split()) <= 4)
        )


    def parse_docling_document(
        self,
        pdf_bytes: bytes,
        page_number: int,
        width_px: int,
        height_px: int,
    ) -> list[DoclingParsedItem]:
        """Convert a single-page PDF slice using Docling and extract parsed items."""
        from docling.datamodel.base_models import DocumentStream

        stream = DocumentStream(name=f"page_{page_number}.pdf", stream=io.BytesIO(pdf_bytes))
        docling_doc = None

        if self._is_cloud and self._client:
            try:
                res = self._client.convert(source=stream)
                docling_doc = res.document
            except Exception as cloud_err:
                logger.warning(
                    "Cloud Docling conversion failed on page %d; falling back to local: %s",
                    page_number,
                    cloud_err,
                )
                self._init_local()
                assert self._converter is not None
                stream_fallback = DocumentStream(
                    name=f"page_{page_number}.pdf", stream=io.BytesIO(pdf_bytes)
                )
                conv_res = self._converter.convert(stream_fallback)
                docling_doc = conv_res.document
        else:
            self._init_local()
            assert self._converter is not None
            conv_res = self._converter.convert(stream)
            docling_doc = conv_res.document

        try:
            pdf_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            p_rect = pdf_doc[0].rect
            page_w_pts = float(p_rect.width)
            page_h_pts = float(p_rect.height)
            pdf_doc.close()
        except Exception:
            page_w_pts = 595.0
            page_h_pts = 842.0

        items: list[DoclingParsedItem] = []
        visited_text_ids: set[int] = set()

        def _process_text_item(t_item: Any, lvl: int) -> DoclingParsedItem | None:
            t_id = id(t_item)
            if t_id in visited_text_ids:
                return None
            visited_text_ids.add(t_id)

            t_text = clean_ocr_text_artifacts(getattr(t_item, "text", "") or "")
            if not t_text:
                return None

            t_bbox_obj = t_item.prov[0].bbox if getattr(t_item, "prov", None) and len(t_item.prov) > 0 else None
            t_bbox_px = self._convert_bbox_to_pixels(
                bbox=t_bbox_obj,
                page_w_pts=page_w_pts,
                page_h_pts=page_h_pts,
                width_px=width_px,
                height_px=height_px,
            )

            if self._is_header_or_footer_noise(t_text, t_bbox_px, height_px):
                return None

            t_label = t_item.label.value if hasattr(t_item.label, "value") else str(t_item.label)
            return DoclingParsedItem(
                label=t_label,
                text=t_text,
                bbox=t_bbox_px,
                page_number=page_number,
                level=lvl,
            )

        for item, level in docling_doc.iterate_items():
            item_label = getattr(item, "label", None)
            raw_label = str(getattr(item_label, "value", item_label or ""))
            text = clean_ocr_text_artifacts(getattr(item, "text", "") or "")


            item_prov = getattr(item, "prov", None)
            bbox_obj = item_prov[0].bbox if item_prov and len(item_prov) > 0 else None
            bbox_px = self._convert_bbox_to_pixels(
                bbox=bbox_obj,
                page_w_pts=page_w_pts,
                page_h_pts=page_h_pts,
                width_px=width_px,
                height_px=height_px,
            )


            if self._is_header_or_footer_noise(text, bbox_px, height_px):
                continue

            # If this is a picture, include the picture node and resolve any nested child texts
            if raw_label == "picture":
                items.append(
                    DoclingParsedItem(
                        label=raw_label,
                        text="",
                        bbox=bbox_px,
                        page_number=page_number,
                        level=level,
                    )
                )
                for child_ref in getattr(item, "children", []):
                    try:
                        cref_str = getattr(child_ref, "cref", "")
                        if cref_str.startswith("#/texts/") and hasattr(docling_doc, "texts"):
                            idx = int(cref_str.split("/")[-1])
                            child_text_item = docling_doc.texts[idx]
                            parsed_child = _process_text_item(child_text_item, lvl=level + 1)
                            if parsed_child:
                                items.append(parsed_child)
                    except Exception:
                        pass
                continue

            if not text and raw_label != "table":
                continue

            visited_text_ids.add(id(item))

            tbl_data: ExtractedTableData | None = None
            if raw_label == "table":
                tbl_text = getattr(item, "text", "") or ""
                tbl_data = ExtractedTableData(
                    bbox=bbox_px,
                    headers=[],
                    rows=[],
                    raw_markdown=tbl_text,
                )

            items.append(
                DoclingParsedItem(
                    label=raw_label,
                    text=text,
                    bbox=bbox_px,
                    page_number=page_number,
                    level=level,
                    table_data=tbl_data,
                )
            )

        # Secondary safety net: check if any texts in docling_doc.texts were unvisited
        for t_item in getattr(docling_doc, "texts", []):
            parsed_t = _process_text_item(t_item, lvl=1)
            if parsed_t:
                items.append(parsed_t)

        # Integrity Validation: Detect corrupted embedded font CMaps / \ufffd dominance
        all_text = " ".join(it.text for it in items if it.text)
        if all_text.strip():
            num_replacement = sum(1 for c in all_text if c in ("\ufffd", "\ufeff"))
            replacement_ratio = num_replacement / max(len(all_text.replace(" ", "")), 1)
            if replacement_ratio >= 0.03 or is_text_gibberish(all_text):
                logger.warning(
                    "Docling parsed text contains corrupted font artifacts / replacement characters",
                    extra={
                        "page_number": page_number,
                        "replacement_chars": num_replacement,
                        "replacement_ratio": round(replacement_ratio, 4),
                    },
                )
                raise CorruptedPdfTextLayerError(
                    f"Page {page_number} text layer is corrupted with {num_replacement} replacement characters "
                    f"({replacement_ratio:.1%}). Requires pure Image OCR fallback."
                )

        return items

    def assemble_articles(
        self,
        page_number: int,
        items: list[DoclingParsedItem],
        width_px: int,
        height_px: int,
        is_advertisement_page: bool = False,
    ) -> list[SegmentedArticle]:
        """Assemble Docling parsed items into isolated, non-jumbled SegmentedArticle units."""
        if not items:
            return []

        if is_advertisement_page:
            all_text = "\n\n".join(it.text for it in items if it.text)
            return [
                SegmentedArticle(
                    article_temp_id=f"p{page_number}_ad_full",
                    headline="[Advertisement] Full Page Notice",
                    body_text=all_text,
                    word_count=len(all_text.split()),
                    bbox_list=[(0.0, 0.0, float(width_px), float(height_px))],
                )
            ]

        articles: list[SegmentedArticle] = []
        active_page_section: str | None = None
        in_brief_section: bool = False
        brief_col_bounds: tuple[float, float] | None = None
        current_headline: str = ""
        current_subheadline: str | None = None
        current_kicker: str | None = None
        current_byline: str | None = None
        current_body_parts: list[str] = []
        current_bboxes: list[tuple[float, float, float, float]] = []
        current_items: list[DoclingParsedItem] = []
        pending_teaser_badge: str | None = None
        pending_teaser_bbox: tuple[float, float, float, float] | None = None
        open_column_slots: list[dict[str, Any]] = []
        art_counter = 0

        def _item_in_brief_context(bbox: tuple[float, float, float, float]) -> bool:
            if not in_brief_section:
                return False
            if brief_col_bounds is None:
                return True
            ov = min(bbox[2], brief_col_bounds[1]) - max(bbox[0], brief_col_bounds[0])
            bw = max(bbox[2] - bbox[0], 1.0)
            return ov / bw >= 0.50

        def _lookahead_segment_words(start_idx: int) -> int:
            words_total = 0
            for f_item in items[start_idx + 1:]:
                f_lbl = f_item.label
                f_txt = f_item.text.strip()
                if f_lbl in ("section_header", "title"):
                    break
                if f_lbl == "picture":
                    if _is_large_ad_box(f_item.bbox, width_px, height_px):
                        break
                    continue
                if f_lbl in ("text", "paragraph", "list_item") and f_txt:
                    if words_total > 0 and (
                        starts_with_dateline(f_txt)[0]
                        or extract_section_banner(normalize_kerned_text(f_txt))
                    ):
                        break
                    words_total += len(f_txt.split())
                    if words_total >= 120:
                        break
            return words_total

        def _flush_current_article() -> None:
            nonlocal current_headline, current_subheadline, current_kicker, current_byline
            nonlocal current_body_parts, current_bboxes, current_items, art_counter, active_page_section

            if not current_headline and not current_body_parts:
                return

            body_str = "\n\n".join(current_body_parts).strip()
            if current_subheadline:
                body_str = f"{current_subheadline}\n\n{body_str}".strip() if body_str else current_subheadline

            h_text = current_headline
            if not h_text and body_str:
                sentences = [s.strip() for s in body_str.split("\n") if s.strip()]
                if sentences:
                    # If first line is a very short brand/kicker and second line is a substantive headline
                    if (
                        len(sentences[0].split()) <= 2
                        and len(sentences) > 1
                        and len(sentences[1].split()) >= 3
                        and is_valid_headline_candidate(sentences[1])
                    ):
                        h_text = sentences[1]
                        remaining = [sentences[0]] + sentences[2:]
                        body_str = "\n".join(remaining).strip()
                    elif is_valid_headline_candidate(sentences[0]):
                        h_text = sentences[0]
                        body_str = "\n".join(sentences[1:]).strip()
                    elif len(body_str.split()) >= 8 and (
                        active_page_section == "News Briefs" or starts_with_dateline(body_str)[0]
                    ):
                        h_text = _build_brief_fallback_headline(body_str)
                    elif len(body_str.split()) >= 15:
                        h_text = f"[{active_page_section or 'News'} Brief]"

            if not h_text:
                current_headline = ""
                current_subheadline = None
                current_kicker = None
                current_byline = None
                current_body_parts = []
                current_bboxes = []
                current_items = []
                return

            clean_h, inline_kicker = extract_kicker_and_clean_headline(h_text)
            final_h = clean_h or h_text
            effective_kicker = inline_kicker or current_kicker
            if effective_kicker:
                if not current_subheadline:
                    current_subheadline = effective_kicker
                elif effective_kicker not in current_subheadline:
                    current_subheadline = f"{effective_kicker} | {current_subheadline}"

            # Discard headlines that are predominantly replacement characters (\ufffd) or gibberish
            if "\ufffd" in final_h or is_text_gibberish(final_h):
                current_headline = ""
                current_subheadline = None
                current_kicker = None
                current_byline = None
                current_body_parts = []
                current_bboxes = []
                current_items = []
                return

            full_text = f"{final_h}\n\n{body_str}".strip() if final_h != body_str else body_str
            w_count = len(full_text.split())

            kicker_section = extract_section_from_kicker(effective_kicker)
            effective_section = kicker_section or active_page_section
            is_ad_article = final_h.startswith("[Advertisement]") or active_page_section == "Advertisement"
            is_valid_hl = is_valid_headline_candidate(final_h) or (
                active_page_section == "News Briefs" and is_valid_brief_headline_candidate(final_h)
            )
            if (
                (is_valid_hl and w_count >= 5)
                or w_count >= 10
                or (is_ad_article and w_count >= 3)
                or (final_h.startswith("[Shorts]") and w_count >= 8)
            ):
                art_counter += 1

                # Continuation / jump detection
                jump_to: int | None = None
                jump_from: int | None = None
                is_teaser_art: bool = False

                tail_sample = body_str[-300:] if len(body_str) > 300 else body_str
                j_out_m = JUMP_OUT_REGEX.search(tail_sample)
                if not j_out_m and (page_number in (1, 2) or w_count < 60):
                    j_out_m = JUMP_OUT_REGEX.search(full_text) or TEASER_REGEX.search(full_text)

                if j_out_m:
                    pages = [p for p in j_out_m.groups() if p is not None and p.isdigit()]
                    if pages:
                        target_p = int(pages[0])
                        if target_p != page_number:
                            jump_to = target_p

                head_sample = f"{final_h}\n{current_subheadline or ''}\n{body_str[:300]}"
                j_in_m = JUMP_IN_REGEX.search(head_sample)
                if not j_in_m:
                    j_in_m = JUMP_IN_REGEX.search(tail_sample)
                if j_in_m:
                    pages = [p for p in j_in_m.groups() if p is not None and p.isdigit()]
                    if pages:
                        source_p = int(pages[0])
                        if source_p != page_number:
                            jump_from = source_p

                if (
                    page_number in (1, 2)
                    and w_count < 45
                    and jump_from is None
                    and (jump_to is not None or TEASER_REGEX.search(full_text))
                ):
                    is_teaser_art = True
                    if jump_to is None:
                        t_match = TEASER_REGEX.search(full_text)
                        if t_match:
                            t_pages = [p for p in t_match.groups() if p is not None and p.isdigit()]
                            if t_pages and int(t_pages[0]) != page_number:
                                jump_to = int(t_pages[0])

                articles.append(
                    SegmentedArticle(
                        article_temp_id=f"page_{page_number}_art_{art_counter}",
                        headline=final_h,
                        subheadline=current_subheadline,
                        byline_author=current_byline,
                        body_text=body_str or final_h,
                        word_count=w_count,
                        bbox_list=list(current_bboxes),
                        raw_blocks=list(current_items),
                        section="Advertisement" if is_ad_article else effective_section,
                        printed_section="Advertisement" if is_ad_article else effective_section,
                        jump_to_page=jump_to,
                        jump_from_page=jump_from,
                        is_teaser=is_teaser_art,
                    )
                )

            current_headline = ""
            current_subheadline = None
            current_kicker = None
            current_byline = None
            current_body_parts = []
            current_bboxes = []
            current_items = []

        def _save_current_to_slot() -> dict[str, Any]:
            return {
                "headline": current_headline,
                "subheadline": current_subheadline,
                "kicker": current_kicker,
                "byline": current_byline,
                "body_parts": list(current_body_parts),
                "bboxes": list(current_bboxes),
                "items": list(current_items),
            }

        def _load_slot(slot: dict[str, Any]) -> None:
            nonlocal current_headline, current_subheadline, current_kicker, current_byline
            nonlocal current_body_parts, current_bboxes, current_items
            current_headline = slot["headline"]
            current_subheadline = slot["subheadline"]
            current_kicker = slot["kicker"]
            current_byline = slot["byline"]
            current_body_parts = list(slot["body_parts"])
            current_bboxes = list(slot["bboxes"])
            current_items = list(slot.get("items", []))

        def _clear_current() -> None:
            nonlocal current_headline, current_subheadline, current_kicker, current_byline
            nonlocal current_body_parts, current_bboxes, current_items
            current_headline = ""
            current_subheadline = None
            current_kicker = None
            current_byline = None
            current_body_parts = []
            current_bboxes = []
            current_items = []

        def _slot_h_overlap(bboxes_list: list[tuple[float, float, float, float]], b: tuple[float, float, float, float]) -> float:
            if not bboxes_list:
                return 0.0
            sx0 = min(x[0] for x in bboxes_list)
            sx1 = max(x[2] for x in bboxes_list)
            return max(0.0, min(sx1, b[2]) - max(sx0, b[0]))

        def _flush_all_slots() -> None:
            nonlocal open_column_slots
            if not open_column_slots:
                _flush_current_article()
                return
            all_slots = list(open_column_slots)
            if current_headline or current_body_parts:
                all_slots.append(_save_current_to_slot())
            open_column_slots = []
            _clear_current()
            # Flush in top-to-bottom, left-to-right column order
            all_slots.sort(
                key=lambda s: (
                    round((min(b[1] for b in s["bboxes"]) if s["bboxes"] else 0.0) / max(height_px * 0.04, 1.0)),
                    min(b[0] for b in s["bboxes"]) if s["bboxes"] else 0.0,
                )
            )
            for s in all_slots:
                _load_slot(s)
                _flush_current_article()

        def _route_to_matching_column_slot(bbox: tuple[float, float, float, float]) -> None:
            """When side-by-side column headers exist, activate the slot horizontally aligned with bbox."""
            nonlocal open_column_slots
            if not open_column_slots:
                return
            curr_overlap = _slot_h_overlap(current_bboxes, bbox)
            if curr_overlap > 0.0:
                return
            best_idx: int | None = None
            best_overlap = 0.0
            for i, s in enumerate(open_column_slots):
                sbboxes = s["bboxes"]
                if not sbboxes:
                    continue
                if min(b[1] for b in sbboxes) > bbox[1] + height_px * 0.02:
                    continue
                ov = _slot_h_overlap(sbboxes, bbox)
                if ov > best_overlap:
                    best_overlap = ov
                    best_idx = i
            if best_idx is not None:
                matched_slot = open_column_slots.pop(best_idx)
                if current_headline or current_body_parts:
                    open_column_slots.append(_save_current_to_slot())
                _load_slot(matched_slot)

        total_items = len(items)

        for idx, item in enumerate(items):
            lbl = item.label
            txt = item.text.strip()
            bbox = item.bbox

            # Pictures are media assets; do NOT append their bboxes to text articles.
            # If a picture is a large display ad, flush the current article.
            if lbl == "picture":
                if _is_large_ad_box(bbox, width_px, height_px):
                    _flush_current_article()
                continue

            if not txt and lbl != "table":
                continue

            # Split Front-Page / teaser badge handling (e.g. "PAGE 8" + "GLOBAL Union Minister...")
            if pending_teaser_badge and pending_teaser_bbox:
                px0, py0, px1, py1 = pending_teaser_bbox
                bx0, by0, bx1, by1 = bbox
                h_overlap = min(px1, bx1) - max(px0, bx0) > 0
                center_close = abs(((px0 + px1) / 2.0) - ((bx0 + bx1) / 2.0)) <= width_px * 0.18
                vert_near = (-height_px * 0.02 <= (by0 - py1) <= height_px * 0.08) or (
                    abs(by0 - py0) <= height_px * 0.03 and -10.0 <= (bx0 - px1) <= width_px * 0.12
                )
                if (h_overlap or center_close) and vert_near:
                    if STANDALONE_SECTION_LABEL_RE.match(txt) and lbl in ("section_header", "title", "text"):
                        pending_teaser_badge = f"{pending_teaser_badge} {txt}"
                        pending_teaser_bbox = (
                            min(px0, bx0),
                            min(py0, by0),
                            max(px1, bx1),
                            max(py1, by1),
                        )
                        continue
                    combined_teaser = f"{pending_teaser_badge} {txt}"
                    t_clean_hl, t_kicker = extract_kicker_and_clean_headline(combined_teaser)
                    if t_kicker and is_valid_headline_candidate(t_clean_hl):
                        p_bbox = pending_teaser_bbox
                        pending_teaser_badge = None
                        pending_teaser_bbox = None
                        if current_headline or current_body_parts:
                            _flush_current_article()
                        current_headline = t_clean_hl
                        current_kicker = t_kicker
                        current_bboxes.extend([p_bbox, bbox])
                        continue
                pending_teaser_badge = None
                pending_teaser_bbox = None

            if STANDALONE_PAGE_BADGE_RE.match(txt) and lbl in ("section_header", "title", "text"):
                if current_headline or current_body_parts:
                    _flush_current_article()
                pending_teaser_badge = txt
                pending_teaser_bbox = bbox
                continue

            # Section Banner Handling (including kerned labels like "2 ND  OPINION", "L ETTERS TO THE  E DITOR")
            norm_txt = normalize_kerned_text(txt)
            banner_section = extract_section_banner(norm_txt)
            clean_words = [w.strip(".,;:!?\"'()[]") for w in norm_txt.lower().split() if w.strip(".,;:!?\"'()[]")]
            has_action_verb = any(w in HEADLINE_ACTION_VERBS for w in clean_words)
            is_top_banner = bool(
                lbl in ("section_header", "title")
                and not has_action_verb
                and (
                    norm_txt.lower().strip(" .:;,/–—-|") in SECTION_HEADER_BLACKLIST
                    or norm_txt.upper() in _PAGE_HEADER_KEYWORDS
                    or (
                        bbox[1] < height_px * 0.18
                        and len(clean_words) <= 3
                        and any(
                            s == norm_txt.lower().strip(" .:;,/–—-|")
                            for s in (
                                "sport",
                                "sports",
                                "play",
                                "market",
                                "markets",
                                "corporate",
                                "economy",
                                "opinion",
                                "nation",
                                "national",
                                "world",
                                "editorial",
                                "science",
                                "tech",
                                "entertainment",
                                "life",
                            )
                        )
                    )
                )
            )
            if banner_section or is_top_banner:
                resolved_banner = banner_section or (
                    norm_txt.title()
                    if norm_txt.upper() not in _PAGE_HEADER_KEYWORDS and len(norm_txt.split()) <= 6
                    else None
                )
                if open_column_slots or current_body_parts:
                    _flush_all_slots()
                if resolved_banner:
                    active_page_section = resolved_banner
                if is_brief_section_header(norm_txt):
                    in_brief_section = True
                    bw = bbox[2] - bbox[0]
                    if bw < width_px * 0.40:
                        col_margin = width_px * 0.05
                        brief_col_bounds = (
                            max(0.0, bbox[0] - col_margin),
                            min(float(width_px), max(bbox[2] + col_margin, bbox[0] + width_px * 0.36)),
                        )
                    else:
                        brief_col_bounds = None
                else:
                    in_brief_section = False
                    brief_col_bounds = None
                continue

            # Advertisement detection: if text contains prominent ad keywords
            if _is_ad_content(txt):
                if current_headline and not current_headline.startswith("[Advertisement]"):
                    _flush_current_article()
                if not current_headline:
                    first_line = txt.split("\n")[0].strip()
                    current_headline = f"[Advertisement] {first_line[:80]}"
                    current_bboxes.append(bbox)
                    continue
                else:
                    current_body_parts.append(txt)
                    current_bboxes.append(bbox)
                    continue

            # Active Advertisement Container: if current article is an advertisement,
            # consume subordinate items until an explicit spatial jump or non-ad headline occurs.
            if current_headline.startswith("[Advertisement]"):
                ad_tol_x = width_px * AD_ALIGN_TOL_FRAC
                if current_bboxes and bbox[0] >= current_bboxes[0][0] - ad_tol_x and bbox[2] <= current_bboxes[0][2] + ad_tol_x:
                    current_body_parts.append(txt)
                    current_bboxes.append(bbox)
                    continue
                else:
                    _flush_current_article()

            # Spatial Discontinuity Guard:
            # If the reading order jumps vertically upward by > VERTICAL_JUMP_FRAC of page height
            # above the top of the current article, this is a new column/section or disconnected advertisement block.
            if current_bboxes and not open_column_slots:
                article_top_y = min(b[1] for b in current_bboxes)
                if bbox[1] < article_top_y - (height_px * VERTICAL_JUMP_FRAC):
                    _flush_current_article()
            elif open_column_slots:
                all_slot_tops = [min(b[1] for b in current_bboxes)] if current_bboxes else []
                for s in open_column_slots:
                    if s["bboxes"]:
                        all_slot_tops.append(min(b[1] for b in s["bboxes"]))
                if all_slot_tops and bbox[1] < min(all_slot_tops) - (height_px * VERTICAL_JUMP_FRAC):
                    _flush_all_slots()

            # Teaser strip / jump continuation guard:
            # If recent items are from a teaser strip (containing page pointers e.g. "P2", "-> P2"),
            # any subsequent item that jumps vertically or horizontally finishes the teaser.
            recent_body = current_body_parts[-2:] if len(current_body_parts) >= 2 else current_body_parts
            if (
                current_bboxes
                and any(re.search(r"(?:▶|►|>|->)?\s*P\d{1,2}\b", p, re.IGNORECASE) for p in recent_body)
                and (
                    (bbox[1] - current_bboxes[-1][3] > height_px * 0.05)
                    or (bbox[1] < min(b[1] for b in current_bboxes) - (height_px * 0.03))
                    or (abs(bbox[0] - current_bboxes[-1][0]) > width_px * TEASER_HORIZ_TOL_FRAC)
                )
            ):
                _flush_current_article()


            next_txt = items[idx + 1].text.strip() if idx + 1 < total_items else ""
            clean_txt_upper = re.sub(r"[^\w\s]", "", txt).strip().upper()

            # Check if this element is an author byline or news agency stamp
            byline_inline_match = re.search(r"(?i)\bBY\s+([A-Z\s\.\-]{3,50})$", txt)
            in_brief_ctx_pre = _item_in_brief_context(bbox)
            is_bare_author_name = bool(
                _AUTHOR_NAME_PATTERN.match(txt)
                and (
                    txt.lower().startswith("by ")
                    or (
                        lbl not in ("section_header", "title")
                        and not current_body_parts
                        and not in_brief_ctx_pre
                    )
                )
            )
            is_wire_or_agency = bool(
                clean_txt_upper in WIRE_AGENCIES
                or is_syndication_or_agency_slug(txt)
                or is_bare_author_name
                or (len(txt.split()) <= 5 and any(b_tag in txt for b_tag in ["Bureau", "Reporter", "Correspondent", "Special", "By", "Network"]))
            )

            # Check if this element starts with or is a standalone dateline city
            has_dateline_prefix, _ = starts_with_dateline(txt)
            is_dateline_city = bool(
                clean_txt_upper in DATELINE_CITIES
                or _DATELINE_PATTERN.match(txt)
                or has_dateline_prefix
                or (len(txt.split()) <= 3 and re.match(r"^[A-Z\s]{2,25}\s*[-–—:]", txt))
            )

            # Check if next element has a dateline (e.g. "New Delhi:", "WASHINGTON -")
            has_following_dateline = bool(
                _DATELINE_PATTERN.match(next_txt)
                or starts_with_dateline(next_txt)[0]
                or re.sub(r"[^\w\s]", "", next_txt).strip().upper() in DATELINE_CITIES
                or re.match(r"^[A-Z\s]{3,20}\s*[-–—:]", next_txt)
            )

            # 1. Direct Author Byline / Agency handling (never swallow short mixed/lower headlines above datelines)
            is_possible_byline_before_dateline = bool(
                has_following_dateline
                and lbl not in ("section_header", "title")
                and not current_body_parts
                and not in_brief_ctx_pre
                and 1 < len(txt.split()) <= 3
                and not txt.isupper()
                and all(w[0].isupper() for w in txt.split() if any(c.isalpha() for c in w))
            )
            if is_wire_or_agency or is_possible_byline_before_dateline:
                _route_to_matching_column_slot(bbox)
                clean_byline = re.sub(r"(?i)^by\s+", "", txt).strip()
                current_byline = clean_byline
                current_bboxes.append(bbox)
                current_items.append(item)
                continue

            # 2. Standalone or dateline-led brief/body paragraph handling
            # Inside brief columns or after a complete short item, a column-start dateline opens a new brief.
            if is_dateline_city:
                in_brief_ctx = _item_in_brief_context(bbox)
                is_brief_dateline_split = bool(
                    (current_body_parts or current_subheadline)
                    and _is_complete_short_item(
                        current_headline=current_headline,
                        current_body_parts=current_body_parts,
                        current_byline=current_byline,
                        max_words=120 if in_brief_ctx else 90,
                    )
                    and (in_brief_ctx or _is_at_column_start(bbox, current_bboxes, width_px))
                )
                if is_brief_dateline_split:
                    _flush_all_slots()
                else:
                    _route_to_matching_column_slot(bbox)
                current_body_parts.append(f"{txt} —" if len(txt.split()) <= 3 else txt)
                current_bboxes.append(bbox)
                current_items.append(item)
                continue

            # 3. Section Header or Title
            if lbl in ("section_header", "title"):
                # If byline is embedded at the end of the text (e.g. "... BY LINDA QIU")
                if byline_inline_match:
                    found_byline = byline_inline_match.group(1).strip().title()
                    current_byline = found_byline
                    txt = txt[:byline_inline_match.start()].strip()

                in_brief_ctx = _item_in_brief_context(bbox)
                is_valid_hl_or_brief = is_valid_headline_candidate(txt) or (
                    in_brief_ctx and is_valid_brief_headline_candidate(txt)
                )
                complete_short_now = _is_complete_short_item(
                    current_headline=current_headline,
                    current_body_parts=current_body_parts,
                    current_byline=current_byline,
                    max_words=80,
                )
                following_words = _lookahead_segment_words(idx) if (complete_short_now and len(txt.split()) <= 4) else 999
                is_short_follow_brief = bool(
                    complete_short_now
                    and len(txt.split()) <= 4
                    and is_valid_brief_headline_candidate(txt)
                    and (has_following_dateline or following_words < 80)
                )

                # Short internal subheads stay inside long single articles,
                # but NEVER merge distinct 1-4 word brief heads under brief banners or after complete short items.
                is_internal_subhead = bool(
                    current_headline
                    and len(current_body_parts) > 0
                    and (txt.isupper() or len(txt.split()) <= 3)
                    and len(txt.split()) <= 4
                    and not has_following_dateline
                    and not (in_brief_ctx and is_valid_hl_or_brief)
                    and not is_short_follow_brief
                )

                if is_internal_subhead:
                    _route_to_matching_column_slot(bbox)
                    current_body_parts.append(f"\n### {txt}\n")
                    current_bboxes.append(bbox)
                    current_items.append(item)
                    continue

                # Side-by-side column header in the same band row (e.g. multi-column Letters to the Editor)
                if current_bboxes and is_valid_hl_or_brief:
                    curr_top_y = min(b[1] for b in current_bboxes)
                    same_band_row = abs(bbox[1] - curr_top_y) <= height_px * 0.05
                    no_curr_h_overlap = _slot_h_overlap(current_bboxes, bbox) <= 0.0
                    if same_band_row and no_curr_h_overlap:
                        if in_brief_section and not _item_in_brief_context(bbox):
                            _flush_all_slots()
                            in_brief_section = False
                            brief_col_bounds = None
                            if active_page_section == "News Briefs":
                                active_page_section = None
                        else:
                            open_column_slots.append(_save_current_to_slot())
                            _clear_current()
                        current_headline = txt
                        current_bboxes.append(bbox)
                        current_items.append(item)
                        continue

                if in_brief_section and not _item_in_brief_context(bbox):
                    _flush_all_slots()
                    in_brief_section = False
                    brief_col_bounds = None
                    if active_page_section == "News Briefs":
                        active_page_section = None
                    is_valid_hl_or_brief = is_valid_headline_candidate(txt)

                # Headline & Subheadline / Deck Coalescence:
                # If current_headline is already active BUT has NO body paragraphs yet:
                if current_headline and not current_body_parts:
                    # Check if this new text is a deck/subheadline (a 1-3 line summary sentence expanding on the headline)
                    # Notice: Broad-sheet subheadlines can be uppercase (e.g. "THE 39-YEAR-OLD SUFFERS...")
                    is_deck = bool(
                        (not current_subheadline and len(txt.split()) >= 4)
                        or (len(txt.split()) > len(current_headline.split()))
                        or byline_inline_match
                    )
                    # Compute horizontal and vertical separation
                    if current_bboxes:
                        _article_x_center = sum(b[0] + b[2] for b in current_bboxes) / (2 * len(current_bboxes))
                        _new_x_center = (bbox[0] + bbox[2]) / 2.0
                        _horiz_far = abs(_new_x_center - _article_x_center) > width_px * 0.18
                        _vert_gap = bbox[1] - current_bboxes[-1][3]
                        # Negative Δy guard: a deck cannot start above the headline
                        _negative_delta = bbox[1] < min(b[1] for b in current_bboxes) - 10.0
                    else:
                        _horiz_far = False
                        _vert_gap = 0.0
                        _negative_delta = False

                    _is_spatially_separate = bool(
                        _horiz_far
                        or _negative_delta
                        or _vert_gap > height_px * 0.12
                    )

                    if is_deck and not (is_valid_hl_or_brief and _is_spatially_separate):
                        current_subheadline = txt
                        current_bboxes.append(bbox)
                        current_items.append(item)
                        continue
                    else:
                        # If previous headline was a very short kicker (1-3 words), swap it
                        if len(current_headline.split()) <= 3 and not _is_spatially_separate:
                            current_subheadline = current_headline
                            current_headline = txt
                            current_bboxes.append(bbox)
                            current_items.append(item)
                            continue
                        elif is_valid_hl_or_brief:
                            # Genuine separate headline on the page
                            _flush_all_slots()
                            current_headline = txt
                            current_bboxes.append(bbox)
                            current_items.append(item)
                            continue
                        else:
                            # Not a valid headline candidate (e.g. label or summary fragment)
                            current_body_parts.append(txt)
                            current_bboxes.append(bbox)
                            current_items.append(item)
                            continue

                # If current_headline already has body paragraphs (or starting under brief header), start a new article!
                if is_valid_hl_or_brief or is_short_follow_brief:
                    _flush_all_slots()
                    current_headline = txt
                    current_bboxes.append(bbox)
                    current_items.append(item)
                    continue
                else:
                    # Subheadline or leading summary sentence
                    if current_headline and not current_subheadline and len(txt.split()) <= 30:
                        current_subheadline = txt
                    else:
                        current_body_parts.append(txt)
                    current_bboxes.append(bbox)
                    current_items.append(item)

            # 4. Body paragraphs & text
            elif lbl in ("text", "paragraph", "list_item"):
                _route_to_matching_column_slot(bbox)
                # Check for byline at start or end of paragraph
                if byline_inline_match:
                    current_byline = byline_inline_match.group(1).strip().title()
                    txt = txt[:byline_inline_match.start()].strip()

                lines = [line_item.strip() for line_item in txt.split("\n") if line_item.strip()]
                if lines and (is_syndication_or_agency_slug(lines[0]) or _AUTHOR_NAME_PATTERN.match(lines[0]) or re.match(r"(?i)^by\s+[A-Z]", lines[0])):
                    current_byline = re.sub(r"(?i)^by\s+", "", lines[0]).strip()
                    lines = lines[1:]
                    txt = "\n".join(lines)

                if txt:
                    clean_p_upper = re.sub(r"[^\w\s]", "", txt).strip().upper()
                    if clean_p_upper in WIRE_AGENCIES:
                        current_byline = txt
                        current_bboxes.append(bbox)
                        continue
                    if clean_p_upper in DATELINE_CITIES:
                        current_body_parts.append(f"{txt} —")
                        current_bboxes.append(bbox)
                        continue

                    # First item in a fresh brief column or headline-shaped text block above body
                    in_brief_ctx = _item_in_brief_context(bbox)
                    if (
                        not current_headline
                        and not current_body_parts
                        and len(txt.split()) <= 10
                        and not txt.rstrip().endswith((".", "!", "?"))
                        and (is_valid_headline_candidate(txt) or (in_brief_ctx and is_valid_brief_headline_candidate(txt)))
                    ):
                        current_headline = txt
                        current_bboxes.append(bbox)
                        current_items.append(item)
                        continue

                    # Bulleted/numbered brief item after a complete item in a brief column opens a new brief
                    if (
                        in_brief_ctx
                        and (current_body_parts or current_subheadline)
                        and re.match(r"^(?:[•▪►■\*]|\d+\.)\s+", txt)
                        and _is_complete_short_item(current_headline, current_body_parts, current_byline, max_words=120)
                    ):
                        _flush_current_article()
                        clean_bullet = re.sub(r"^(?:[•▪►■\*]|\d+\.)\s+", "", txt).strip()
                        current_body_parts.append(clean_bullet or txt)
                        current_bboxes.append(bbox)
                        current_items.append(item)
                        continue

                    # Promotion check: Docling sometimes mislabels headline blocks as "paragraph" or "text".
                    # If an article is active and already has body paragraphs, test if this block is a new article headline.
                    if current_headline and (current_body_parts or current_subheadline):
                        _is_promoted_hl = (
                            (is_valid_headline_candidate(txt) or (in_brief_ctx and is_valid_brief_headline_candidate(txt)))
                            and is_title_case_or_uppercase(txt)
                            and len(txt.split()) <= 20
                        )
                        _has_spatial_jump = False
                        if _is_promoted_hl and current_bboxes:
                            _last_bbox = current_bboxes[-1]
                            _vert_gap = bbox[1] - _last_bbox[3]
                            _horiz_disp = abs(bbox[0] - _last_bbox[0])
                            _negative_delta = bbox[1] < min(b[1] for b in current_bboxes) - 10.0
                            _has_spatial_jump = (
                                _vert_gap > height_px * 0.06
                                or _horiz_disp > width_px * 0.18
                                or _negative_delta
                            )
                        _in_brief_short_prom = bool(
                            in_brief_ctx
                            and _is_promoted_hl
                            and len(txt.split()) <= 6
                            and not txt.rstrip().endswith((".", "!", "?"))
                            and _is_complete_short_item(current_headline, current_body_parts, current_byline, max_words=100)
                        )
                        if _is_promoted_hl and (_has_spatial_jump or _in_brief_short_prom):
                            _flush_current_article()
                            current_headline = txt
                            current_bboxes.append(bbox)
                            current_items.append(item)
                            continue

                    # If we don't have a subheadline yet, have no body yet, and this text block is a short unpunctuated/uppercase deck
                    if (
                        current_headline
                        and not current_subheadline
                        and not current_body_parts
                        and not in_brief_ctx
                        and (txt.isupper() or (not txt.rstrip().endswith((".", "!", "?")) and len(txt.split()) <= 22))
                        and len(txt.split()) <= 30
                        and not _DATELINE_PATTERN.match(txt)
                    ):
                        current_subheadline = txt
                    else:
                        current_body_parts.append(txt)
                    current_bboxes.append(bbox)
                    current_items.append(item)

            # 4. Tables & Charts
            elif lbl in ("table", "chart"):
                if txt:
                    current_body_parts.append(f"[Table / Data]:\n{txt}")
                    current_bboxes.append(bbox)

            # 5. Captions
            elif lbl == "caption":
                if txt and current_headline:
                    # Only attach caption if spatially near current article blocks
                    if current_bboxes:
                        min_d = min(
                            max(0.0, max(b[0] - bbox[2], bbox[0] - b[2])) ** 2
                            + max(0.0, max(b[1] - bbox[3], bbox[1] - b[3])) ** 2
                            for b in current_bboxes
                        ) ** 0.5
                        if min_d <= 300.0:
                            current_body_parts.append(f"[Photo Caption]: {txt}")
                            current_bboxes.append(bbox)
                    else:
                        current_body_parts.append(f"[Photo Caption]: {txt}")
                        current_bboxes.append(bbox)

        _flush_all_slots()

        # Shared debundler pass: split any clustered shorts / bullets / dateline capsules emitted by Docling
        debundled_articles: list[SegmentedArticle] = []
        short_counter = 1
        for art in articles:
            split_arts = debundle_shorts_article(art, page_number, short_counter)
            debundled_articles.extend(split_arts)
            short_counter += len(split_arts)
        return debundled_articles

    def extract_page_media_items(
        self,
        items: list[DoclingParsedItem],
        page_height_px: float = 0.0,
    ) -> list[ExtractedPhotoData]:
        """Extract all pictures and their associated captions from parsed Docling items using 2D spatial matching."""
        from app.core.config import get_settings

        settings = get_settings()
        top_y0_frac = float(settings.photo_masthead_top_y0_frac)
        top_y1_frac = float(settings.photo_masthead_top_y1_frac)

        pictures: list[tuple[float, float, float, float]] = []
        captions: list[tuple[tuple[float, float, float, float], str]] = []

        for item in items:
            lbl = item.label.lower()
            if lbl in ("picture", "figure", "image", "chart", "diagram"):
                if item.bbox and (item.bbox[2] - item.bbox[0] >= 30) and (item.bbox[3] - item.bbox[1] >= 30):
                    if (
                        page_height_px > 0
                        and item.bbox[1] <= page_height_px * top_y0_frac
                        and item.bbox[3] <= page_height_px * top_y1_frac
                    ):
                        continue
                    pictures.append(item.bbox)
            elif lbl == "caption" and item.text.strip():
                captions.append((item.bbox, item.text.strip()))

        photos: list[ExtractedPhotoData] = []
        if not pictures:
            return photos

        # Bipartite greedy assignment ensuring one caption binds to at most one photo
        candidate_matches: list[tuple[float, int, int, str]] = []
        for p_idx, p_box in enumerate(pictures):
            px0, py0, px1, py1 = p_box
            pw = max(px1 - px0, 1.0)
            for c_idx, (c_box, c_text) in enumerate(captions):
                cx0, cy0, cx1, cy1 = c_box
                h_overlap = max(0.0, min(px1, cx1) - max(px0, cx0))
                if cy0 >= py1:
                    v_dist = cy0 - py1
                elif cy1 <= py0:
                    v_dist = py0 - cy1
                else:
                    v_dist = 0.0

                if v_dist <= 600.0:
                    score = v_dist - (h_overlap / pw * 100.0)
                    candidate_matches.append((score, p_idx, c_idx, c_text))

        candidate_matches.sort(key=lambda m: m[0])
        used_photos: set[int] = set()
        used_captions: set[int] = set()
        photo_captions: dict[int, str] = {}

        for _score, p_idx, c_idx, c_text in candidate_matches:
            if p_idx not in used_photos and c_idx not in used_captions:
                photo_captions[p_idx] = c_text
                used_photos.add(p_idx)
                used_captions.add(c_idx)

        for p_idx, p_box in enumerate(pictures):
            photos.append(ExtractedPhotoData(bbox=p_box, caption=photo_captions.get(p_idx, "")))

        return photos

    async def parse_page(
        self,
        pdf_bytes: bytes,
        page_number: int,
        width_px: int,
        height_px: int,
        is_advertisement_page: bool = False,
    ) -> list[SegmentedArticle]:
        """Asynchronously extract and segment articles for a single page."""
        loop = asyncio.get_running_loop()
        parsed_items = await loop.run_in_executor(
            None,
            self.parse_docling_document,
            pdf_bytes,
            page_number,
            width_px,
            height_px,
        )
        return self.assemble_articles(
            page_number=page_number,
            items=parsed_items,
            width_px=width_px,
            height_px=height_px,
            is_advertisement_page=is_advertisement_page,
        )

    async def parse_pdf_document(
        self,
        pdf_bytes: bytes,
        lang: str = "en",
        extract_tables: bool = True,
    ) -> list[MinerUParseResult]:
        """Protocol implementation: Parse complete PDF document."""
        loop = asyncio.get_running_loop()

        def _do_parse() -> list[MinerUParseResult]:
            src_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            results: list[MinerUParseResult] = []

            for p_idx in range(len(src_doc)):
                page = src_doc[p_idx]
                p_rect = page.rect
                single_doc = pymupdf.open()
                single_doc.insert_pdf(src_doc, from_page=p_idx, to_page=p_idx)
                p_bytes = single_doc.tobytes()
                single_doc.close()

                items = self.parse_docling_document(
                    pdf_bytes=p_bytes,
                    page_number=p_idx + 1,
                    width_px=int(p_rect.width),
                    height_px=int(p_rect.height),
                )
                nodes = [
                    ExtractedDocumentNode(
                        node_type=it.label,
                        text=it.text,
                        bbox=it.bbox,
                        reading_order=i + 1,
                        level=it.level,
                        table_data=it.table_data,
                    )
                    for i, it in enumerate(items)
                ]
                results.append(
                    MinerUParseResult(
                        page_number=p_idx + 1,
                        nodes=nodes,
                        markdown_content="\n\n".join(it.text for it in items),
                    )
                )
            src_doc.close()
            return results

        return await loop.run_in_executor(None, _do_parse)

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        lang: str = "en",
    ) -> MinerUParseResult:
        """Protocol implementation: Parse single page image by wrapping into a PDF."""
        if not image_bytes:
            raise ValueError("Empty image_bytes provided to parse_page_image")

        from PIL import Image

        try:
            with Image.open(io.BytesIO(image_bytes)) as pil_img:
                img_fmt = (pil_img.format or "PNG").lower()
        except Exception as img_err:
            raise ValueError(f"Invalid image bytes provided to parse_page_image: {img_err}") from img_err

        img_doc = pymupdf.open(stream=image_bytes, filetype=img_fmt)
        try:
            img_pdf_bytes = img_doc.convert_to_pdf()
        finally:
            img_doc.close()

        pdf_doc = pymupdf.open("pdf", img_pdf_bytes)
        rect = pdf_doc[0].rect
        width_px = int(rect.width)
        height_px = int(rect.height)
        pdf_doc.close()

        items = await asyncio.get_running_loop().run_in_executor(
            None,
            self.parse_docling_document,
            img_pdf_bytes,
            page_number,
            width_px,
            height_px,
        )
        nodes = [
            ExtractedDocumentNode(
                node_type=it.label,
                text=it.text,
                bbox=it.bbox,
                reading_order=i + 1,
                level=it.level,
                table_data=it.table_data,
            )
            for i, it in enumerate(items)
        ]
        return MinerUParseResult(
            page_number=page_number,
            nodes=nodes,
            markdown_content="\n\n".join(it.text for it in items),
        )

    async def ocr(
        self,
        image_bytes: bytes,
        lang_hint: str | None = None,
    ) -> OCRResult:
        """OCREngine protocol implementation using Docling image parsing with RapidOCR fallback."""
        parsed = await self.parse_page_image(
            image_bytes=image_bytes,
            page_number=1,
            lang=lang_hint or "en",
        )
        blocks: list[OCRBlock] = [
            OCRBlock(
                text=n.text.strip(),
                bbox=n.bbox,
                confidence=0.95,
                language=lang_hint,
            )
            for n in parsed.nodes
            if n.text and n.text.strip()
        ]
        if not blocks:
            try:
                import numpy as np
                from PIL import Image
                from rapidocr_onnxruntime import RapidOCR

                with Image.open(io.BytesIO(image_bytes)) as img:
                    arr = np.array(img.convert("RGB"))
                engine = RapidOCR()
                result, _ = await asyncio.get_running_loop().run_in_executor(None, engine, arr)
                for entry in result or []:
                    pts, txt, score = entry[0], str(entry[1] or "").strip(), float(entry[2])
                    if txt:
                        xs = [float(p[0]) for p in pts]
                        ys = [float(p[1]) for p in pts]
                        blocks.append(
                            OCRBlock(
                                text=txt,
                                bbox=(min(xs), min(ys), max(xs), max(ys)),
                                confidence=score,
                                language=lang_hint,
                            )
                        )
            except Exception as ocr_err:
                logger.warning("Local RapidOCR fallback failed inside DoclingLayoutParser.ocr", extra={"error": str(ocr_err)})

        full_text = "\n".join(b.text for b in blocks)
        mean_conf = round(sum(b.confidence for b in blocks) / len(blocks), 4) if blocks else 0.0
        return OCRResult(
            blocks=blocks,
            full_text=full_text,
            mean_confidence=mean_conf,
            language=lang_hint,
        )


__all__ = [
    "CorruptedPdfTextLayerError",
    "DoclingLayoutParser",
    "DoclingParsedItem",
    "ExtractedPhotoData",
]

