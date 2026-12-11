"""Photo region cropping and table metadata extractor for newspaper pages."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass
from typing import Any

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.ingestion.single_pass_extractor import (
    SinglePassVisualExtractor,
    VisualRegion,
)
from app.ingestion.visual_extractor import (
    VisualDataExtractor,
    VisualExtractionResult,
    repair_and_parse_json,
)
from app.models.article import ArticleTable, Photo
from app.providers.base import ExtractedPhotoData
from app.storage import get_object_store
from app.storage.base import ObjectStore

logger = get_logger(__name__)


_BINDING_STOPWORDS = {
    "the", "this", "that", "with", "from", "into", "over", "after", "before",
    "about", "above", "under", "where", "there", "their", "which", "would",
    "could", "should", "shall", "will", "what", "when", "more", "most", "some",
    "such", "than", "then", "them", "these", "those", "have", "been", "were",
    "also", "only", "other", "many", "much", "even", "help", "push", "page",
    "editorial", "photo", "photograph", "image", "showing", "shows", "seen"
}

_AD_PHOTO_EXPLICIT_RE = re.compile(
    r"(?i)\b(?:advertisement|advertorial|commercial\s+feature|promotional\s+feature|"
    r"sponsored\s+feature|sponsored\s+content|brand\s+connect|consumer\s+connect|"
    r"public\s+notice|statutory\s+notice|tender\s+notice|"
    r"images\s+are\s+for\s+illustrative\s+purposes\s+only)\b"
)
_AD_PHOTO_CTA_RE = re.compile(
    r"(?i)\b(?:book\s+now|order\s+now|buy\s+now|call\s+toll\s+free|toll\s+free|"
    r"apply\s+now|register\s+now|visit\s+us\s+at)\b"
)
_AD_PHOTO_PROMO_RE = re.compile(
    r"(?i)(?:flat\s+\d+%\s*off|limited\s+period\s+offer|t&c\s*apply|"
    r"\b(?:1800|1860)[-\s]?\d{3}[-\s]?\d{3,4}\b|https?://|www\.)"
)


def _is_ad_photo_caption(caption: str) -> bool:
    """Return True if a photo's caption/label identifies it as commercial advertising."""
    if not caption or not caption.strip():
        return False
    if _AD_PHOTO_EXPLICIT_RE.search(caption):
        return True
    return bool(_AD_PHOTO_CTA_RE.search(caption) and _AD_PHOTO_PROMO_RE.search(caption))


def extract_grounded_boxes_from_thinking(
    thinking_text: str,
    width_px: int,
    height_px: int,
) -> list[tuple[tuple[float, float, float, float], str]]:
    """Parse itemized photo bounding boxes from Qwen-VL reasoning / thinking stream.

    Qwen-VL models natively output reasoning lines like:
      Pills image: [500, 45, 730, 155]
      IndiGo plane image: [750, 70, 970, 135]
      - Wind turbine: [230, 360, 320, 435]
      - The orange car: [230, 820, 610, 945]
    where coordinates are [xmin, ymin, xmax, ymax] scaled to 0-1000.
    """
    if not thinking_text:
        return []

    results: list[tuple[tuple[float, float, float, float], str]] = []
    pattern = re.compile(
        r"(?:^|\n)\s*[-*\d.]*\s*([A-Za-z0-9\s()/,–—?]+?):\s*\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]"
    )
    page_area = float(width_px * height_px)

    for match in pattern.finditer(thinking_text):
        label_raw, c0_s, c1_s, c2_s, c3_s = match.groups()
        label = re.sub(r"\s*\([^)]*\)", "", label_raw).strip()
        if label.lower().startswith("the "):
            label = label[4:].strip()

        # Skip negative matches or headers
        if any(bad in label.lower() for bad in ["masthead", "text column", "advertisement without", "grid"]):
            continue

        try:
            c0, c1, c2, c3 = float(c0_s), float(c1_s), float(c2_s), float(c3_s)
        except (ValueError, TypeError):
            continue

        # In thinking text, Qwen outputs [xmin, ymin, xmax, ymax] scaled to 1000
        xmin = min(c0, c2)
        ymin = min(c1, c3)
        xmax = max(c0, c2)
        ymax = max(c1, c3)

        x0 = (xmin / 1000.0) * width_px
        y0 = (ymin / 1000.0) * height_px
        x1 = (xmax / 1000.0) * width_px
        y1 = (ymax / 1000.0) * height_px

        x0 = max(0.0, min(x0, float(width_px - 1)))
        y0 = max(0.0, min(y0, float(height_px - 1)))
        x1 = max(x0 + 1.0, min(x1, float(width_px)))
        y1 = max(y0 + 1.0, min(y1, float(height_px)))

        box_area = (x1 - x0) * (y1 - y0)
        area_ratio = box_area / max(page_area, 1.0)
        if area_ratio < 0.005 or area_ratio > 0.60:
            continue
        min_dim_px = max(20.0, min(width_px, height_px) * 0.02)
        if (x1 - x0) < min_dim_px or (y1 - y0) < min_dim_px:
            continue

        results.append(((x0, y0, x1, y1), label))

    return results


def parse_grounded_boxes(
    data: Any,
    width_px: int,
    height_px: int,
) -> list[tuple[tuple[float, float, float, float], str]]:
    """Parse and translate normalized 1000x1000 boxes to absolute pixel bounding boxes."""
    results: list[tuple[tuple[float, float, float, float], str]] = []

    raw_boxes: list[Any] = []
    if isinstance(data, dict):
        raw_boxes = data.get("boxes", []) or data.get("photos", []) or data.get("images", []) or []
    elif isinstance(data, list):
        raw_boxes = data

    page_area = float(width_px * height_px)

    for item in raw_boxes:
        coords: Any = None
        label = ""
        if isinstance(item, dict):
            coords = item.get("box_1000") or item.get("bbox") or item.get("coordinates")
            if not coords:
                for k, v in item.items():
                    if ("box" in k or "coord" in k) and isinstance(v, (list, tuple)) and len(v) == 4:
                        coords = v
                        break
            label = str(item.get("label") or item.get("name") or "")
        elif isinstance(item, (list, tuple)) and len(item) == 4:
            coords = item

        if not coords or not isinstance(coords, (list, tuple)) or len(coords) != 4:
            continue

        try:
            c0, c1, c2, c3 = [float(v) for v in coords]
        except (ValueError, TypeError):
            continue

        # Determine coordinate scaling factor (default 1000.0)
        max_c = max(1000.0, c0, c1, c2, c3)
        scale_x = width_px / max_c
        scale_y = height_px / max_c

        # Support both [xmin, ymin, xmax, ymax] and [ymin, xmin, ymax, xmax]:
        # If coordinates are [ymin, xmin, ymax, xmax]: c0 is ymin, c1 is xmin, c2 is ymax, c3 is xmax
        # For header photos: y is near top (c0 <= 200) while x is in mid/right (c1 >= 300)
        if (c0 <= 200 and c1 >= 300) or (c2 <= 200 and c3 >= 300):
            ymin = min(c0, c2)
            xmin = min(c1, c3)
            ymax = max(c0, c2)
            xmax = max(c1, c3)
        elif (c1 <= 200 and c0 >= 300) or (c3 <= 200 and c2 >= 300):
            xmin = min(c0, c2)
            ymin = min(c1, c3)
            xmax = max(c0, c2)
            ymax = max(c1, c3)
        else:
            xmin = min(c0, c2)
            ymin = min(c1, c3)
            xmax = max(c0, c2)
            ymax = max(c1, c3)

        x0 = xmin * scale_x
        y0 = ymin * scale_y
        x1 = xmax * scale_x
        y1 = ymax * scale_y

        # Clamp to page boundaries
        x0 = max(0.0, min(x0, float(width_px - 1)))
        y0 = max(0.0, min(y0, float(height_px - 1)))
        x1 = max(x0 + 1.0, min(x1, float(width_px)))
        y1 = max(y0 + 1.0, min(y1, float(height_px)))

        box_area = (x1 - x0) * (y1 - y0)
        area_ratio = box_area / max(page_area, 1.0)

        # Filters:
        # 1. Skip tiny noise (< 0.5% of page canvas)
        # 2. Skip full-page background (> 60% of page canvas)
        # 3. Minimum width/height relative to page size
        if area_ratio < 0.005 or area_ratio > 0.60:
            continue
        min_dim_px = max(20.0, min(width_px, height_px) * 0.02)
        if (x1 - x0) < min_dim_px or (y1 - y0) < min_dim_px:
            continue

        results.append(((x0, y0, x1, y1), label))

    return results


@dataclass
class ExtractedPhoto:
    """Cropped photo asset metadata."""

    object_key: str
    caption: str
    bbox: tuple[float, float, float, float]
    visual_type: str | None = None
    vlm_description: str | None = None
    extracted_data: VisualExtractionResult | None = None


class MediaExtractor:
    """Extracts photo image crops and structured table assets from newspaper pages."""

    def __init__(
        self,
        db: AsyncSession,
        minio: ObjectStore | None = None,
        visual_extractor: VisualDataExtractor | None = None,
        single_pass_extractor: SinglePassVisualExtractor | None = None,
    ) -> None:
        self._db = db
        self._settings = get_settings()
        self._minio = minio or get_object_store(self._settings)
        self._visual_extractor = visual_extractor or VisualDataExtractor()
        self._single_pass_extractor = single_pass_extractor or SinglePassVisualExtractor(
            fallback_extractor=self._visual_extractor
        )

    def resolve_photo_article_binding(
        self,
        photo_bbox: tuple[float, float, float, float],
        article_envelopes: list[Any],
        caption: str = "",
        page_width_px: float = 0.0,
        page_height_px: float = 0.0,
    ) -> int | None:
        """Resolve which article owns a photo using calibrated spatial geometry, containment, and caption disambiguation.

        article_envelopes: list of (article_id, (ax0, ay0, ax1, ay1), headline[, bboxes])
        """
        if not article_envelopes:
            return None

        # Ad photos must never bind to news articles (nor to advertisement containers)
        if _is_ad_photo_caption(caption):
            return None

        settings = self._settings
        overlap_weight = float(settings.photo_bind_overlap_weight)
        distance_weight = float(settings.photo_bind_distance_weight)
        containment_weight = float(settings.photo_bind_containment_bonus)
        base_dist = float(settings.photo_bind_distance_max_px)
        dist_scale = (
            max(base_dist, float(page_width_px) * float(settings.photo_bind_distance_width_frac))
            if page_width_px > 0
            else base_dist
        )
        giant_area_frac = float(settings.photo_bind_giant_envelope_area_frac)
        score_threshold = float(settings.photo_bind_score_threshold)
        ambiguity_margin = float(settings.photo_bind_ambiguity_margin)
        caption_tok_bonus = float(settings.photo_bind_caption_token_bonus)
        caption_max_bonus = float(settings.photo_bind_caption_max_bonus)

        px0, py0, px1, py1 = photo_bbox
        pw = max(px1 - px0, 1.0)
        ph = max(py1 - py0, 1.0)
        px_center = (px0 + px1) / 2.0
        py_center = (py0 + py1) / 2.0

        caption_words = (
            {w for w in re.findall(r"\w+", caption.lower()) if len(w) >= 4} - _BINDING_STOPWORDS
            if caption
            else set()
        )

        def _block_dist(b: tuple[float, float, float, float]) -> float:
            dx = max(0.0, max(b[0] - px1, px0 - b[2]))
            dy = max(0.0, max(b[1] - py1, py0 - b[3]))
            return (dx * dx + dy * dy) ** 0.5

        candidate_scores: list[tuple[int, float, str]] = []

        for item in article_envelopes:
            art_id = item[0]
            ax0, ay0, ax1, ay1 = item[1]
            headline = item[2] or ""
            bboxes: list[tuple[float, float, float, float]] = (
                item[3] if len(item) > 3 and item[3] else [item[1]]
            )

            # Never bind photos to advertisement or public notice containers
            hl_lower = headline.lower()
            if hl_lower.startswith(("[advertisement", "[public notice")):
                continue

            env_w = max(0.0, ax1 - ax0)
            env_h = max(0.0, ay1 - ay0)
            # Flag giant envelopes (e.g. multi-column spreads covering > giant_area_frac of page)
            if page_width_px > 0 and page_height_px > 0:
                is_giant = ((env_w * env_h) / (page_width_px * page_height_px)) > giant_area_frac
            else:
                is_giant = env_w > 900 and env_h > 900

            in_specific_block = any(
                bx0 <= px_center <= bx1 and by0 <= py_center <= by1
                for bx0, by0, bx1, by1 in bboxes
            )
            in_envelope = ax0 <= px_center <= ax1 and ay0 <= py_center <= ay1

            if is_giant:
                containment_bonus = containment_weight if in_specific_block else 0.0
            else:
                containment_bonus = containment_weight if (in_specific_block or in_envelope) else 0.0

            # Symmetric axis overlap (horizontal or vertical) gated by constituent-block proximity
            best_overlap = 0.0
            min_dist = float("inf")
            for b in bboxes:
                d = _block_dist(b)
                if d < min_dist:
                    min_dist = d
                prox = max(0.0, 1.0 - (d / dist_scale))
                h_ov = max(0.0, min(px1, b[2]) - max(px0, b[0])) / pw
                v_ov = max(0.0, min(py1, b[3]) - max(py0, b[1])) / ph
                best_overlap = max(best_overlap, max(h_ov, v_ov) * prox)

            norm_dist_score = max(0.0, 1.0 - (min_dist / dist_scale))
            spatial_score = (
                (best_overlap * overlap_weight)
                + (norm_dist_score * distance_weight)
                + containment_bonus
            )

            if spatial_score > 0.0:
                candidate_scores.append((art_id, spatial_score, headline, min_dist))

        if not candidate_scores:
            return None

        candidate_scores.sort(key=lambda item: item[1], reverse=True)
        top_art_id, top_score, top_hl, top_dist = candidate_scores[0]

        if top_score < score_threshold:
            return None

        # Check if multiple distinct candidates are within ambiguity margin
        # OR both physically adjacent (min_dist <= 100px) and meeting score threshold
        close_margin = max(ambiguity_margin, 0.20)
        close_candidates = [
            c for c in candidate_scores
            if (
                ((top_score - c[1]) / max(top_score, 0.01) <= close_margin)
                or (c[3] <= 100.0 and c[1] >= score_threshold * 0.85)
            )
        ]

        # If only one candidate is in close spatial proximity, spatial proximity is decisive.
        # Distant candidates across the page must never steal the binding via lexical overlap.
        if len(close_candidates) == 1:
            return top_art_id

        # Ambiguity gate: multiple candidates are in close spatial proximity.
        # Use caption lexical overlap strictly as a tie-breaker among these close candidates.
        if caption_words:
            scored_close: list[tuple[int, int]] = []
            for c_id, _, c_hl, _ in close_candidates:
                c_words = (
                    {w for w in re.findall(r"\w+", c_hl.lower()) if len(w) >= 4}
                    - _BINDING_STOPWORDS
                )
                hits = len(caption_words & c_words)
                scored_close.append((c_id, hits))

            scored_close.sort(key=lambda item: item[1], reverse=True)
            best_c_id, best_hits = scored_close[0]
            second_hits = scored_close[1][1] if len(scored_close) > 1 else 0

            if best_hits > 0 and best_hits > second_hits:
                return best_c_id

        # If caption cannot disambiguate between close candidates, orphan safely
        return None

    async def extract_and_store_photo(
        self,
        page_image_bytes: bytes,
        page_id: int,
        article_id: int | None,
        bbox: tuple[float, float, float, float],
        caption: str = "",
        photo_index: int = 1,
        skip_vlm_analysis: bool = False,
    ) -> Photo | None:
        """Crop photo region from high-resolution page image and persist to MinIO and MySQL."""
        image = Image.open(io.BytesIO(page_image_bytes))
        width, height = image.size

        # Clamp bounding box coordinates
        x0 = max(0, min(int(bbox[0]), width - 1))
        y0 = max(0, min(int(bbox[1]), height - 1))
        x1 = max(x0 + 1, min(int(bbox[2]), width))
        y1 = max(y0 + 1, min(int(bbox[3]), height))

        # Deduplicate full-page background / jacket layout canvas (spans >= 75% of total page canvas)
        box_area = (x1 - x0) * (y1 - y0)
        page_area = width * height
        if page_area > 0 and (box_area / page_area) >= 0.75:
            logger.info(
                "Skipping duplicate full-page background canvas crop",
                extra={"page_id": page_id, "bbox": [x0, y0, x1, y1], "area_ratio": box_area / page_area},
            )
            return None

        cropped = image.crop((x0, y0, x1, y1))
        crop_bytes_io = io.BytesIO()
        cropped.save(crop_bytes_io, format="PNG")
        crop_bytes = crop_bytes_io.getvalue()

        object_key = f"photos/{page_id}/photo_{photo_index}.png"

        # Upload crop to MinIO
        await self._minio.put(
            bucket=self._settings.minio.bucket_pages,
            key=object_key,
            data=crop_bytes,
            content_type="image/png",
        )

        # Execute 3-Stage Visual Intelligence Pipeline
        visual_type: str | None = "photo"
        vlm_desc: str | None = f"Editorial news photograph. {caption}" if caption else None

        if not skip_vlm_analysis:
            try:
                classification, extraction = await self._visual_extractor.process_image_crop(
                    crop_bytes, ocr_text=caption
                )
                visual_type = classification.visual_type
                if extraction:
                    desc_parts = [extraction.summary]
                    if extraction.key_metrics:
                        desc_parts.append("\nKey Metrics:\n• " + "\n• ".join(extraction.key_metrics))
                    if extraction.markdown_table:
                        desc_parts.append("\n" + extraction.markdown_table)
                    vlm_desc = "\n".join(desc_parts)

                    # If classified as table, also create ArticleTable entry
                    if visual_type == "table":
                        await self.store_table_metadata(
                            page_id=page_id,
                            article_id=article_id,
                            bbox=bbox,
                            table_data={
                                "summary": extraction.summary,
                                "markdown": extraction.markdown_table,
                                "metrics": extraction.key_metrics,
                                "confidence": extraction.confidence,
                            },
                            table_index=photo_index,
                        )
            except Exception as vlm_err:
                logger.warning(
                    "Visual intelligence pass skipped or failed on crop",
                    extra={"error": str(vlm_err), "page_id": page_id},
                )

        photo_record = Photo(
            article_id=article_id,
            page_id=page_id,
            bbox_json={"bbox": [x0, y0, x1, y1]},
            caption=caption,
            vlm_description=vlm_desc,
            visual_type=visual_type,
            object_key=object_key,
        )
        self._db.add(photo_record)
        await self._db.flush()

        logger.info(
            "Extracted and stored photo asset with visual intelligence",
            extra={
                "page_id": page_id,
                "object_key": object_key,
                "visual_type": visual_type,
                "has_vlm_desc": bool(vlm_desc),
            },
        )
        return photo_record

    async def store_table_metadata(
        self,
        page_id: int,
        article_id: int | None,
        bbox: tuple[float, float, float, float],
        table_data: dict[str, Any] | None = None,
        table_index: int = 1,
    ) -> ArticleTable:
        """Persist structured table metadata to MySQL."""
        table_key = f"tables/{page_id}/table_{table_index}.json"
        table_record = ArticleTable(
            article_id=article_id,
            page_id=page_id,
            bbox_json={"bbox": list(bbox)},
            extracted_json=table_data or {},
            object_key=table_key,
        )
        self._db.add(table_record)
        await self._db.flush()
        if self._minio and table_data:
            try:
                await self._minio.put(
                    bucket=self._settings.minio.bucket_pages,
                    key=table_key,
                    data=json.dumps(table_data).encode("utf-8"),
                    content_type="application/json",
                )
            except Exception as e:
                logger.warning(
                    "Failed to store table metadata to object store",
                    extra={"table_key": table_key, "page_id": page_id, "error": str(e)},
                )
        return table_record

    async def extract_and_store_all_photos_single_pass(
        self,
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[tuple[int, tuple[float, float, float, float], str]],
        media_items: list[ExtractedPhotoData],
        all_docling_items: list[Any] | None = None,
        page_width_px: int = 0,
        page_height_px: int = 0,
        start_photo_index: int = 1,
    ) -> list[tuple[int | None, Photo]]:
        """Extract and store all visual media items on a page using a single Gemini 3.8 Flash call."""
        if not media_items:
            return []

        # Determine canvas dimensions if not provided
        if not page_width_px or not page_height_px:
            img_temp = Image.open(io.BytesIO(page_image_bytes))
            page_width_px, page_height_px = img_temp.size

        # 1. Build VisualRegion objects with caption hints
        visual_regions: list[VisualRegion] = []
        for idx, m_item in enumerate(media_items):
            r_id = f"media_{idx}"
            cap_hint = (m_item.caption or "").strip()

            # If caption is missing/short, attempt to harvest nearby text from all_docling_items
            if (not cap_hint or len(cap_hint.split()) < 4) and all_docling_items:
                px0, py0, px1, py1 = m_item.bbox
                pw = max(px1 - px0, 1.0)
                best_hint = ""
                best_dist = 120.0  # max 120px proximity

                for d_item in all_docling_items:
                    d_bbox = getattr(d_item, "bbox", None)
                    d_text = (getattr(d_item, "text", "") or "").strip()
                    if not d_bbox or not d_text or len(d_text.split()) > 35:
                        continue
                    dx0, dy0, dx1, dy1 = d_bbox
                    # Check horizontal overlap
                    h_overlap = max(0.0, min(px1, dx1) - max(px0, dx0))
                    if (h_overlap / pw) >= 0.3:
                        # Check vertical distance directly underneath or above
                        v_dist = min(abs(dy0 - py1), abs(py0 - dy1))
                        if v_dist < best_dist:
                            best_dist = v_dist
                            best_hint = " ".join(d_text.split()[:25])
                if best_hint:
                    cap_hint = f"{cap_hint} {best_hint}".strip() if cap_hint else best_hint

            visual_regions.append(
                VisualRegion(
                    region_id=r_id,
                    bbox=m_item.bbox,
                    caption_hint=cap_hint,
                )
            )

        # 2. Execute Single-Pass Visual Extractor (1 API call per page)
        extracted_results = await self._single_pass_extractor.extract_all_regions(
            page_image_bytes=page_image_bytes,
            regions=visual_regions,
            page_width_px=page_width_px,
            page_height_px=page_height_px,
            page_number=page_id,
        )

        results_map = {r.region_id: r for r in extracted_results}

        # 3. Crop, upload to MinIO, and persist Photo / ArticleTable models
        persisted_photos: list[tuple[int | None, Photo]] = []
        image = Image.open(io.BytesIO(page_image_bytes))
        width, height = image.size

        current_photo_idx = start_photo_index

        for reg, m_item in zip(visual_regions, media_items, strict=False):
            res = results_map.get(reg.region_id)
            if not res:
                continue

            # Drop purely decorative or trivial items if empty
            if res.visual_type in {"decorative", "logo"} and not res.description.strip():
                continue

            # Resolve article binding using printed caption hint first (not verbose VLM description)
            binding_caption = reg.caption_hint or (m_item.caption or "")
            if not binding_caption and res.description and not _is_ad_photo_caption(res.description):
                binding_caption = res.description

            if _is_ad_photo_caption(binding_caption) or (res.description and _is_ad_photo_caption(res.description)):
                bound_art_id = None
            else:
                bound_art_id = self.resolve_photo_article_binding(
                    photo_bbox=reg.bbox,
                    article_envelopes=article_envelopes,
                    caption=binding_caption,
                    page_width_px=float(width),
                    page_height_px=float(height),
                )

            # Crop sub-image
            x0 = max(0, min(int(reg.bbox[0]), width - 1))
            y0 = max(0, min(int(reg.bbox[1]), height - 1))
            x1 = max(x0 + 1, min(int(reg.bbox[2]), width))
            y1 = max(y0 + 1, min(int(reg.bbox[3]), height))

            cropped = image.crop((x0, y0, x1, y1))
            crop_bytes_io = io.BytesIO()
            cropped.save(crop_bytes_io, format="PNG")
            crop_bytes = crop_bytes_io.getvalue()

            object_key = f"photos/{page_id}/photo_{current_photo_idx}.png"

            # Upload to MinIO
            await self._minio.put(
                bucket=self._settings.minio.bucket_pages,
                key=object_key,
                data=crop_bytes,
                content_type="image/png",
            )

            # Build comprehensive vlm_description
            vlm_desc = (res.description or "").strip()
            if not vlm_desc:
                if reg.caption_hint:
                    vlm_desc = f"Editorial news photograph. {reg.caption_hint}".strip()
                elif m_item.caption:
                    vlm_desc = f"Editorial news photograph. {m_item.caption}".strip()
                else:
                    vlm_desc = "Editorial news photograph."
            if res.key_metrics and res.visual_type in {"table", "data_chart", "infographic"}:
                vlm_desc = f"{vlm_desc}\n\nKey Metrics:\n• " + "\n• ".join(res.key_metrics)

            photo_record = Photo(
                article_id=bound_art_id,
                page_id=page_id,
                bbox_json={"bbox": [x0, y0, x1, y1]},
                caption=reg.caption_hint or (m_item.caption or ""),
                vlm_description=vlm_desc,
                visual_type=res.visual_type,
                object_key=object_key,
            )
            self._db.add(photo_record)
            await self._db.flush()

            # If table or data chart, also record in ArticleTable
            if res.visual_type in {"table", "data_chart", "infographic"} and ("|" in res.description or res.key_metrics):
                await self.store_table_metadata(
                    page_id=page_id,
                    article_id=bound_art_id,
                    bbox=reg.bbox,
                    table_data={
                        "summary": res.description[:300] if len(res.description) > 300 else res.description,
                        "markdown": res.description,
                        "metrics": res.key_metrics,
                        "confidence": res.confidence,
                    },
                    table_index=current_photo_idx,
                )

            persisted_photos.append((bound_art_id, photo_record))
            current_photo_idx += 1

        logger.info(
            "Persisted single-pass visual intelligence assets",
            extra={
                "page_id": page_id,
                "regions_detected": len(media_items),
                "photos_persisted": len(persisted_photos),
            },
        )
        return persisted_photos

    async def detect_subphotos_via_vlm_grounding(
        self,
        page_image_bytes: bytes,
        width_px: int,
        height_px: int,
    ) -> list[tuple[tuple[float, float, float, float], str]]:
        """Run Qwen-VL grounding prompt to identify sub-photos on a visual page."""
        try:
            image = Image.open(io.BytesIO(page_image_bytes))
            # Downscale copy for VLM payload (max 1280px dimension)
            scale_img = image.copy()
            scale_img.thumbnail((1280, 1280))
            buf = io.BytesIO()
            scale_img.save(buf, format="JPEG", quality=85)
            vlm_bytes = buf.getvalue()

            prompt = (
                "You are an expert newspaper layout vision analyzer. Identify all distinct editorial photographs, "
                "portraits, photo insets, and standalone data charts on this newspaper page.\n"
                "Do NOT include text blocks, text columns, advertisements without photos, or the top newspaper masthead logo.\n"
                "List each photo element with its description and coordinates in [xmin, ymin, xmax, ymax] format (0 to 1000 scale) "
                "where x is horizontal distance from left (0 to 1000) and y is vertical distance from top (0 to 1000).\n"
                'Output format: {"boxes": [{"label": "detailed description", "box_1000": [xmin, ymin, xmax, ymax]}]}'
            )

            if getattr(self._visual_extractor, "is_circuit_open", lambda: False)() is True:
                logger.info("Visual extractor circuit breaker is open; skipping VLM grounding sweep")
                return []

            provider = self._visual_extractor._get_provider()
            if not provider:
                return []

            resp = await provider.analyze_image(
                image_bytes=vlm_bytes,
                prompt=prompt,
                response_schema={"type": "object", "properties": {"boxes": {"type": "array"}}},
                max_tokens=4096,
            )

            raw_txt = resp.text or ""
            thinking_txt = ""
            if resp.raw and hasattr(resp.raw, "message"):
                thinking_txt = getattr(resp.raw.message, "thinking", "") or ""

            candidates: list[tuple[tuple[float, float, float, float], str]] = []

            # 1. Parse from thinking text (Qwen-VL's native visual reasoning trace)
            thinking_boxes = extract_grounded_boxes_from_thinking(
                thinking_text=thinking_txt or raw_txt,
                width_px=width_px,
                height_px=height_px,
            )
            if thinking_boxes:
                candidates.extend(thinking_boxes)

            # 2. Parse from structured JSON response
            parsed_data = repair_and_parse_json(raw_txt)
            if parsed_data:
                json_boxes = parse_grounded_boxes(parsed_data, width_px=width_px, height_px=height_px)
                candidates.extend(json_boxes)

            if not candidates:
                logger.warning(
                    "VLM grounding output yielded no valid sub-photos",
                    extra={"raw_response": raw_txt[:200]},
                )
                return []

            # Deduplicate overlapping candidates using IoU > 0.50
            deduped_boxes: list[tuple[tuple[float, float, float, float], str]] = []
            for bbox, label in candidates:
                bx0, by0, bx1, by1 = bbox
                b_area = (bx1 - bx0) * (by1 - by0)
                is_duplicate = False
                for ex_bbox, _ in deduped_boxes:
                    ex0, ey0, ex1, ey1 = ex_bbox
                    ix0, iy0 = max(bx0, ex0), max(by0, ey0)
                    ix1, iy1 = min(bx1, ex1), min(by1, ey1)
                    if ix1 > ix0 and iy1 > iy0:
                        inter_area = (ix1 - ix0) * (iy1 - iy0)
                        ex_area = (ex1 - ex0) * (ey1 - ey0)
                        iou = inter_area / max(b_area + ex_area - inter_area, 1.0)
                        if iou > 0.50:
                            is_duplicate = True
                            break
                if not is_duplicate:
                    deduped_boxes.append((bbox, label))

            logger.info(
                "VLM Grounding detected discrete sub-photos",
                extra={
                    "detected_count": len(deduped_boxes),
                    "boxes": [b[1] for b in deduped_boxes],
                },
            )
            return deduped_boxes
        except Exception as ex:
            from app.providers.openrouter_provider import RateLimitExhaustedError
            if isinstance(ex, RateLimitExhaustedError):
                wait_s = getattr(ex, "retry_after_seconds", 60.0) or 60.0
                self._visual_extractor.trip_circuit_breaker(wait_s, str(ex))
            logger.warning("VLM Grounding sweep failed", extra={"error": str(ex)})
            return []

    async def extract_subphotos_vlm_fallback(
        self,
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[tuple[int, tuple[float, float, float, float], str]],
        width_px: int,
        height_px: int,
        start_photo_index: int = 1,
    ) -> list[tuple[int | None, Photo]]:
        """Targeted fallback: uses VLM grounding to crop and persist discrete sub-photos.

        Returns a list of (bound_article_id, Photo) tuples.
        """
        grounded_items = await self.detect_subphotos_via_vlm_grounding(
            page_image_bytes=page_image_bytes,
            width_px=width_px,
            height_px=height_px,
        )

        persisted: list[tuple[int | None, Photo]] = []
        curr_idx = start_photo_index

        for bbox, label in grounded_items[:10]:  # Cap at top 10 photos
            bound_art_id = self.resolve_photo_article_binding(
                photo_bbox=bbox,
                article_envelopes=article_envelopes,
                caption=label,
            )
            try:
                photo_rec = await self.extract_and_store_photo(
                    page_image_bytes=page_image_bytes,
                    page_id=page_id,
                    article_id=bound_art_id,
                    bbox=bbox,
                    caption=label,
                    photo_index=curr_idx,
                    skip_vlm_analysis=True,
                )
                if photo_rec:
                    persisted.append((bound_art_id, photo_rec))
                    curr_idx += 1
            except Exception as p_err:
                logger.warning(
                    "Failed to extract grounded sub-photo",
                    extra={"page_id": page_id, "bbox": bbox, "error": str(p_err)},
                )

        return persisted

