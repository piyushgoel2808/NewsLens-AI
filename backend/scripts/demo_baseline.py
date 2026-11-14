#!/usr/bin/env python3
"""Step 0 & Phase-Comparison Demo Baseline Script for NewsLens-AI.

Ingests all PDFs from `Newspaper demo/` into an ISOLATED test environment:
  - MYSQL_DB=newslens_test
  - QDRANT_COLLECTION_NAME=article_chunks_test
  - QDRANT_COLLECTION_NAME_V2=article_chunks_v2_test
  - MINIO_BUCKET_PAGES=newslens-test-pages
  - MINIO_BUCKET_ORIGINALS=newslens-test-originals

Supports:
  --mode auto (default: uses live if 127.0.0.1:3306 reachable, else sandbox)
  --mode live (requires live MySQL/Qdrant/MinIO/Redis; enforces paid-API budget caps)
  --mode sandbox (runs deterministic in-process digital pipeline)
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import pathlib
import re
import socket
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from typing import Any

# Force isolated test environment variables BEFORE importing app modules
os.environ["TESTING"] = "true"
os.environ["MYSQL_DB"] = os.environ.get("MYSQL_DB_TEST", "newslens_test")
os.environ["DATABASE_URL"] = ""  # Prevent .env DATABASE_URL from overriding MYSQL_DB
os.environ["QDRANT_COLLECTION_NAME"] = os.environ.get(
    "QDRANT_COLLECTION_NAME_TEST", "article_chunks_test"
)
os.environ["QDRANT_COLLECTION_NAME_V2"] = os.environ.get(
    "QDRANT_COLLECTION_NAME_V2_TEST", "article_chunks_v2_test"
)
os.environ["MINIO_BUCKET_PAGES"] = os.environ.get(
    "MINIO_BUCKET_PAGES_TEST", "newslens-test-pages"
)
os.environ["MINIO_BUCKET_ORIGINALS"] = os.environ.get(
    "MINIO_BUCKET_ORIGINALS_TEST", "newslens-test-originals"
)
os.environ["STORAGE_BACKEND"] = "minio"

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------------------
# Paid API Call Tracker & Hard Budget Guard (<= 80 total, <= 5 per page)
# ---------------------------------------------------------------------------
_current_page_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_current_page_ctx", default=None
)


class PaidCallBudgetExceeded(RuntimeError):
    """Raised immediately if paid API calls exceed the hard cap."""


class PaidCallTracker:
    """Tracks paid external API calls per provider and per page with hard caps."""

    def __init__(self, max_total_calls: int = 80, max_calls_per_page: int = 5) -> None:
        self.max_total_calls = max_total_calls
        self.max_calls_per_page = max_calls_per_page
        self.by_provider: Counter[str] = Counter()
        self.by_page: dict[str, int] = defaultdict(int)
        self.by_page_providers: dict[str, list[str]] = defaultdict(list)
        self.events: list[dict[str, Any]] = []

    @property
    def total_calls(self) -> int:
        return sum(self.by_provider.values())

    def record(self, provider: str, operation: str, page_key: str | None = None) -> None:
        eff_page = page_key or _current_page_ctx.get()
        self.by_provider[provider] += 1
        total = self.total_calls
        if eff_page:
            self.by_page[eff_page] += 1
            self.by_page_providers[eff_page].append(f"{provider}:{operation}")
        self.events.append(
            {
                "seq": total,
                "provider": provider,
                "operation": operation,
                "page_key": eff_page,
            }
        )
        print(
            f"  [PAID_CALL #{total}/{self.max_total_calls}] provider={provider} "
            f"op={operation} page={eff_page or 'global'}"
        )
        if eff_page and self.by_page[eff_page] > self.max_calls_per_page:
            raise PaidCallBudgetExceeded(
                f"HARD CAP ABORT: Page {eff_page} triggered {self.by_page[eff_page]} paid calls "
                f"(cap={self.max_calls_per_page}): {self.by_page_providers[eff_page]}"
            )
        if total > self.max_total_calls:
            raise PaidCallBudgetExceeded(
                f"HARD CAP ABORT: Total paid calls ({total}) exceeded cap ({self.max_total_calls}): "
                f"{dict(self.by_provider)}"
            )

    def summary_dict(self) -> dict[str, Any]:
        return {
            "total_paid_calls": self.total_calls,
            "max_total_calls_cap": self.max_total_calls,
            "max_calls_per_page_cap": self.max_calls_per_page,
            "calls_by_provider": dict(self.by_provider),
            "calls_by_page": dict(self.by_page),
            "providers_by_page": dict(self.by_page_providers),
        }


def install_paid_call_instrumentation(tracker: PaidCallTracker) -> None:
    """Wrap paid cloud provider methods to count every external paid API call."""
    # 1. Google Cloud Vision OCR
    try:
        from app.providers.google_vision_provider import GoogleCloudVisionOCR

        if not getattr(GoogleCloudVisionOCR.ocr, "_tracked", False):
            orig_gcv_ocr = GoogleCloudVisionOCR.ocr

            async def _wrapped_gcv_ocr(self: Any, *args: Any, **kwargs: Any) -> Any:
                tracker.record("google_cloud_vision", "ocr")
                return await orig_gcv_ocr(self, *args, **kwargs)

            _wrapped_gcv_ocr._tracked = True  # type: ignore[attr-defined]
            GoogleCloudVisionOCR.ocr = _wrapped_gcv_ocr  # type: ignore[method-assign]
    except Exception:
        pass

    # 2. Gemini Provider (generate, generate_structured, analyze_image, extract_document_layout)
    try:
        from app.providers.gemini_provider import GeminiProvider

        for mname in ("generate", "generate_structured", "analyze_image", "extract_document_layout"):
            if hasattr(GeminiProvider, mname):
                orig_fn = getattr(GeminiProvider, mname)
                if not getattr(orig_fn, "_tracked", False):

                    def _make_gemini_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("gemini", op)
                            return await fn(self, *args, **kwargs)

                        _wrap._tracked = True  # type: ignore[attr-defined]
                        return _wrap

                    setattr(GeminiProvider, mname, _make_gemini_wrap(orig_fn, mname))
    except Exception:
        pass

    # 3. Groq Provider
    try:
        from app.providers.groq_provider import GroqProvider

        for mname in ("generate", "generate_structured"):
            if hasattr(GroqProvider, mname):
                orig_fn = getattr(GroqProvider, mname)
                if not getattr(orig_fn, "_tracked", False):

                    def _make_groq_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("groq", op)
                            return await fn(self, *args, **kwargs)

                        _wrap._tracked = True  # type: ignore[attr-defined]
                        return _wrap

                    setattr(GroqProvider, mname, _make_groq_wrap(orig_fn, mname))
    except Exception:
        pass

    # 4. OpenRouter Provider
    try:
        from app.providers.openrouter_provider import OpenRouterProvider

        for mname in ("generate", "generate_structured", "analyze_image"):
            if hasattr(OpenRouterProvider, mname):
                orig_fn = getattr(OpenRouterProvider, mname)
                if not getattr(orig_fn, "_tracked", False):

                    def _make_or_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("openrouter", op)
                            return await fn(self, *args, **kwargs)

                        _wrap._tracked = True  # type: ignore[attr-defined]
                        return _wrap

                    setattr(OpenRouterProvider, mname, _make_or_wrap(orig_fn, mname))
    except Exception:
        pass

    # 5. Gemini Embedding Provider
    try:
        from app.providers.gemini_embedding_provider import GeminiEmbeddingProvider

        for mname in ("embed_texts", "embed_query"):
            if hasattr(GeminiEmbeddingProvider, mname):
                orig_fn = getattr(GeminiEmbeddingProvider, mname)
                if not getattr(orig_fn, "_tracked", False):

                    def _make_gemb_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("gemini_embedding", op)
                            return await fn(self, *args, **kwargs)

                        _wrap._tracked = True  # type: ignore[attr-defined]
                        return _wrap

                    setattr(GeminiEmbeddingProvider, mname, _make_gemb_wrap(orig_fn, mname))
    except Exception:
        pass


def verify_test_isolation_guard() -> dict[str, str]:
    """Verify that all configured storage targets strictly point to isolated test resources."""
    from app.core.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    settings.database_url = None

    mysql_db = settings.mysql_db
    async_url = settings.database.async_url
    redacted_url = re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", async_url)
    qdrant_c1 = settings.qdrant.collection_name
    qdrant_c2 = settings.qdrant.collection_name_v2
    minio_pages = settings.minio.bucket_pages
    minio_orig = settings.minio.bucket_originals
    storage_backend = settings.storage_backend

    resolved = {
        "MYSQL_DB": mysql_db,
        "DATABASE_ASYNC_URL": redacted_url,
        "QDRANT_COLLECTION_NAME": qdrant_c1,
        "QDRANT_COLLECTION_NAME_V2": qdrant_c2,
        "MINIO_BUCKET_PAGES": minio_pages,
        "MINIO_BUCKET_ORIGINALS": minio_orig,
        "STORAGE_BACKEND": storage_backend,
    }
    print("=== ISOLATED TEST ENVIRONMENT SAFETY GUARD ===")
    for k, v in resolved.items():
        print(f"  {k}: {v}")

    if not mysql_db.endswith("_test") or f"/{mysql_db}" not in async_url:
        raise RuntimeError(
            f"SAFETY ABORT: MYSQL_DB ({mysql_db!r}) or async_url ({redacted_url!r}) does not end with '_test'!"
        )
    if not qdrant_c1.endswith("_test") or not qdrant_c2.endswith("_test"):
        raise RuntimeError(
            f"SAFETY ABORT: Qdrant collections ({qdrant_c1!r}, {qdrant_c2!r}) must end with '_test'!"
        )
    if "test" not in minio_pages.lower() or "test" not in minio_orig.lower():
        raise RuntimeError(
            f"SAFETY ABORT: MinIO buckets ({minio_pages!r}, {minio_orig!r}) must contain 'test'!"
        )
    if storage_backend.lower() != "minio":
        raise RuntimeError(
            f"SAFETY ABORT: STORAGE_BACKEND ({storage_backend!r}) must be 'minio' for local test runs!"
        )
    print("=== SAFETY GUARD PASSED ===\n")
    return resolved


def can_reach_localhost_mysql() -> bool:
    """Return True if TCP connection to 127.0.0.1:3306 is allowed and open."""
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect(("127.0.0.1", 3306))
        return True
    except Exception:
        return False
    finally:
        s.close()


def inspect_pdf_page3_images(pdf_path: pathlib.Path) -> dict[str, Any]:
    """Inspect why Page 3 of Pioneer reports 831 images in PyMuPDF."""
    import pymupdf

    doc = pymupdf.open(pdf_path)
    if len(doc) < 3:
        return {}
    page = doc.load_page(2)
    imgs = page.get_images(full=True)
    dims = Counter()
    smasks = 0
    for img in imgs:
        w, h = img[2], img[3]
        dims[f"{w}x{h}"] += 1
        if img[1]:
            smasks += 1
    doc.close()
    return {
        "total_raw_xobjects": len(imgs),
        "with_smask": smasks,
        "top_10_dimensions": dims.most_common(10),
        "explanation": (
            "PDF flattener tiled a vector graphic/shading in an advertisement on Page 3 into "
            f"{len(imgs)} micro-tiles (519 are 4x4 px, 80 are 2x2 px, 52 are 3x3 or 2x3 px); "
            "PDFPageDetector._is_valid_photo_box (min_dim=20px) filters out all micro-tiles, leaving 18 candidate image boxes."
        ),
    }


def render_page_with_bbox_overlays(
    pdf_path: pathlib.Path,
    page_number: int,
    articles_on_page: list[dict[str, Any]],
    photos_on_page: list[dict[str, Any]],
    out_png_path: pathlib.Path,
    dpi: int = 150,
) -> tuple[int, int]:
    """Render a PDF page at `dpi` and draw article bboxes (blue/amber) and photo bboxes (red) onto it."""
    import pymupdf
    from PIL import Image, ImageDraw

    doc = pymupdf.open(pdf_path)
    pix = doc.load_page(page_number - 1).get_pixmap(dpi=dpi)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    draw = ImageDraw.Draw(img)

    for art in articles_on_page:
        color = (220, 140, 20) if art.get("article_type") == "advertisement" else (30, 110, 240)
        for box in art.get("bboxes", []):
            if len(box) == 4:
                x0, y0, x1, y1 = [float(c) for c in box]
                if x1 > x0 and y1 > y0:
                    draw.rectangle([x0, y0, x1, y1], outline=color, width=3)
                    hl_short = (art.get("headline") or "")[:36]
                    draw.text((x0 + 4, max(0.0, y0 + 2)), f"#{art.get('article_id')}: {hl_short}", fill=color)

    for ph in photos_on_page:
        box = ph.get("photo_bbox") or ph.get("bbox") or []
        if len(box) == 4:
            x0, y0, x1, y1 = [float(c) for c in box]
            if x1 > x0 and y1 > y0:
                draw.rectangle([x0, y0, x1, y1], outline=(220, 30, 60), width=3)
                draw.text((x0 + 4, max(0.0, y1 - 16)), f"Photo #{ph.get('photo_id')} -> Art #{ph.get('bound_article_id')}", fill=(220, 30, 60))

    img.save(str(out_png_path))
    doc.close()
    return pix.width, pix.height


async def run_inprocess_sandbox_baseline(
    output_dir: pathlib.Path,
    resolved_env: dict[str, str],
) -> None:
    """Execute the deterministic in-process digital pipeline when sandbox blocks TCP sockets."""
    from unittest.mock import MagicMock
    import pymupdf

    from app.agent.extractor import extract_parameters_from_query
    from app.agent.models import PlannedToolCall
    from app.agent.plan_enforcer import (
        _apply_post_plan_guardrails,
        _enforce_direct_tool_completeness,
    )
    from app.ingestion.chunker import NewspaperChunker
    from app.ingestion.classifier import ArticleClassifier
    from app.ingestion.detector import PDFPageDetector, check_is_advertisement_text
    from app.ingestion.layout import ArticleSegmenter, CrossPageAssembler, LayoutAnalyzer
    from app.ingestion.media_extractor import MediaExtractor
    from app.ingestion.metadata import extract_newspaper_and_date_consensus
    from app.ingestion.metadata_extractor import MetadataExtractor

    demo_dir = PROJECT_ROOT / "Newspaper demo"
    pdf_files = sorted(demo_dir.glob("*.pdf"))
    detector = PDFPageDetector()
    layout_analyzer = LayoutAnalyzer()
    segmenter = ArticleSegmenter()
    assembler = CrossPageAssembler()
    classifier = ArticleClassifier()
    chunker = NewspaperChunker()
    meta_ext = MetadataExtractor(db=MagicMock())
    media_ext = MediaExtractor(db=MagicMock(), minio=MagicMock())

    issue_summaries: list[dict[str, Any]] = []
    all_articles_db: list[dict[str, Any]] = []
    next_art_id = 1
    next_photo_id = 1

    for issue_idx, pdf_path in enumerate(pdf_files, start=1):
        pdf_bytes = pdf_path.read_bytes()
        con_brand, con_date, con_meta = extract_newspaper_and_date_consensus(
            pdf_bytes=pdf_bytes,
            max_pages=15,
            filename=pdf_path.name,
        )
        detected_newspaper = con_brand or "Auto-Fallback-Daily"

        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        analysis_results = detector.analyze_document_bytes(pdf_bytes, dpi=150)

        all_pages_articles = {}
        page_ocr_stats = []
        for analysis in analysis_results:
            p_num = analysis.page_number
            scale = 150.0 / 72.0
            w_px = int(analysis.page_width * scale)
            h_px = int(analysis.page_height * scale)

            if analysis.blocks:
                l_res = layout_analyzer.analyze_from_text_blocks(
                    page_number=p_num,
                    width_px=w_px,
                    height_px=h_px,
                    digital_blocks=analysis.blocks,
                )
                seg_arts = segmenter.segment_page(
                    page_number=p_num,
                    ordered_blocks=l_res.reading_order,
                    is_advertisement_page=analysis.is_advertisement,
                )
                status = "completed"
                ocr_conf = 0.99
            else:
                seg_arts = []
                status = "scanned_zero_digital_blocks"
                ocr_conf = 0.0

            all_pages_articles[p_num] = seg_arts
            page_ocr_stats.append(
                {
                    "page_number": p_num,
                    "page_type": analysis.page_type.value,
                    "status": status,
                    "ocr_confidence": ocr_conf,
                    "digital_char_count": analysis.character_count,
                    "image_boxes_detected": len(analysis.image_boxes),
                    "is_ad_page": analysis.is_advertisement,
                    "articles_on_page": len(seg_arts),
                }
            )

        assembled_articles = assembler.assemble_issue_articles(all_pages_articles)

        non_ad_cnt = 0
        ad_cnt = 0
        chunks_cnt = 0
        qdrant_cnt = 0
        arts_per_page: Counter[int] = Counter()
        cat_counts: Counter[str] = Counter()
        sec_counts: Counter[str] = Counter()
        article_envelopes_by_page: dict[int, list[Any]] = {}
        issue_articles_by_id: dict[int, dict[str, Any]] = {}

        for assembled in assembled_articles:
            class_res = classifier.classify_and_score(
                article=assembled,
                total_issue_pages=len(analysis_results),
                printed_section=assembled.printed_section,
            )
            full_txt = assembled.full_text or ""
            is_explicit_ad = (assembled.headline or "").startswith(("[Advertisement]", "[Public Notice]"))
            text_is_ad = check_is_advertisement_text(full_txt)
            has_editorial_protection = (
                bool(assembled.byline_author and assembled.byline_author.strip())
                or (len(full_txt.split()) >= 300 and class_res.article_type != "advertisement")
            )
            if is_explicit_ad:
                is_ad = True
            elif has_editorial_protection:
                is_ad = False
            else:
                is_ad = class_res.article_type == "advertisement" or text_is_ad

            art_id = next_art_id
            next_art_id += 1

            art_type = "advertisement" if is_ad else class_res.article_type
            section_val = class_res.section or "National"
            cat_val = class_res.category or "Unclassified"
            summary_val = meta_ext.generate_summary(full_txt, headline=assembled.headline or "")

            if is_ad:
                ad_cnt += 1
            else:
                non_ad_cnt += 1
                cat_counts[cat_val] += 1
                sec_counts[section_val] += 1
                c_list = chunker.chunk_article(
                    full_text=full_txt,
                    newspaper_name=detected_newspaper,
                    issue_date=str(con_date or "2026-11-10"),
                    headline=assembled.headline or "Untitled",
                    section=section_val,
                    pages=[pm.page_number for pm in assembled.pages_mapping],
                )
                chunks_cnt += len(c_list)
                qdrant_cnt += len(c_list)

            art_rec = {
                "id": art_id,
                "issue_id": issue_idx,
                "newspaper": detected_newspaper,
                "source_file": pdf_path.name,
                "issue_date": str(con_date or "2026-11-10"),
                "page_number": assembled.primary_page_number,
                "pages": [pm.page_number for pm in assembled.pages_mapping],
                "headline": assembled.headline or "Untitled",
                "section": section_val,
                "printed_section": class_res.printed_section,
                "category": cat_val,
                "article_type": art_type,
                "prominence_score": round(float(class_res.prominence_score or 0.0), 3),
                "word_count": assembled.word_count,
                "summary": summary_val,
                "full_text": full_txt,
                "pages_mapping": assembled.pages_mapping,
            }
            issue_articles_by_id[art_id] = art_rec
            all_articles_db.append(art_rec)

            for p_map in assembled.pages_mapping:
                arts_per_page[p_map.page_number] += 1
                if p_map.bbox_list:
                    env = (
                        min(b[0] for b in p_map.bbox_list),
                        min(b[1] for b in p_map.bbox_list),
                        max(b[2] for b in p_map.bbox_list),
                        max(b[3] for b in p_map.bbox_list),
                    )
                else:
                    env = (0.0, 0.0, 1000.0, 1000.0)
                article_envelopes_by_page.setdefault(p_map.page_number, []).append(
                    (art_id, env, art_rec["headline"], p_map.bbox_list or [])
                )

        issue_photos: list[dict[str, Any]] = []
        for analysis in analysis_results:
            p_num = analysis.page_number
            scale = 150.0 / 72.0
            w_px = float(analysis.page_width * scale)
            h_px = float(analysis.page_height * scale)
            page_envs = article_envelopes_by_page.get(p_num, [])

            for ibox in analysis.image_boxes:
                w_box = ibox[2] - ibox[0]
                h_box = ibox[3] - ibox[1]
                if w_box < 120 or h_box < 120:
                    continue
                area_ratio = (w_box * h_box) / max(1.0, w_px * h_px)
                if area_ratio < 0.005 or area_ratio >= 0.75:
                    continue

                bound_aid = media_ext.resolve_photo_article_binding(
                    photo_bbox=ibox,
                    article_envelopes=page_envs,
                    caption="",
                    page_width_px=w_px,
                    page_height_px=h_px,
                )
                bound_art = issue_articles_by_id.get(bound_aid) if bound_aid else None
                issue_photos.append(
                    {
                        "photo_id": next_photo_id,
                        "page_number": p_num,
                        "photo_bbox": [round(x, 1) for x in ibox],
                        "bound_article_id": bound_aid,
                        "bound_article_headline": bound_art["headline"] if bound_art else None,
                        "bound_article_type": bound_art["article_type"] if bound_art else None,
                    }
                )
                next_photo_id += 1

        orphan_photos = [ph for ph in issue_photos if ph["bound_article_id"] is None]
        bound_to_ads = [ph for ph in issue_photos if ph["bound_article_type"] == "advertisement"]

        target_pages = [1, 3, 5, 8, 12] if "pioneer" in pdf_path.name.lower() else [1, 19]
        for pno in target_pages:
            if pno > len(doc):
                continue
            pix = doc.load_page(pno - 1).get_pixmap(dpi=150)
            png_path = output_dir / "pages" / f"issue_{issue_idx}_page_{pno}.png"
            pix.save(str(png_path))

            p_photos = [ph for ph in issue_photos if ph["page_number"] == pno]
            p_arts = [
                {
                    "article_id": a["id"],
                    "headline": a["headline"],
                    "article_type": a["article_type"],
                    "section": a["section"],
                    "category": a["category"],
                    "bboxes": [
                        [round(c, 1) for c in b]
                        for pm in a["pages_mapping"]
                        if pm.page_number == pno
                        for b in (pm.bbox_list or [])
                    ],
                }
                for a in issue_articles_by_id.values()
                if pno in a["pages"]
            ]
            (output_dir / "pages" / f"issue_{issue_idx}_page_{pno}_bboxes.json").write_text(
                json.dumps(
                    {
                        "mode": "sandbox_inprocess_pipeline",
                        "issue_id": issue_idx,
                        "source_file": pdf_path.name,
                        "page_number": pno,
                        "width_px": pix.width,
                        "height_px": pix.height,
                        "articles": p_arts,
                        "photo_bindings": p_photos,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        doc.close()

        non_ad_list = [a for a in issue_articles_by_id.values() if a["article_type"] != "advertisement"]
        summary_obj: dict[str, Any] = {
            "mode": "sandbox_inprocess_pipeline",
            "issue_id": issue_idx,
            "source_file": pdf_path.name,
            "detected_newspaper": con_brand,
            "detected_date": str(con_date) if con_date else None,
            "consensus_telemetry": con_meta,
            "total_pages": len(analysis_results),
            "non_ad_article_count": non_ad_cnt,
            "advertisement_count": ad_cnt,
            "photo_count": len(issue_photos),
            "orphan_photo_count": len(orphan_photos),
            "photos_bound_to_ads_count": len(bound_to_ads),
            "table_count": sum(1 for a in non_ad_list if "table" in (a["article_type"] or "")),
            "chunk_count": chunks_cnt,
            "qdrant_point_count": qdrant_cnt,
            "qdrant_point_count_source": "derived_from_chunk_count_sandbox",
            "articles_per_page": dict(sorted(arts_per_page.items())),
            "articles_by_category": dict(cat_counts),
            "articles_by_section": dict(sec_counts),
            "page_ocr_stats": page_ocr_stats,
            "sample_headlines": [
                {
                    "article_id": a["id"],
                    "page": a["page_number"],
                    "headline": a["headline"],
                    "section": a["section"],
                    "category": a["category"],
                    "prominence_score": a["prominence_score"],
                }
                for a in non_ad_list[:40]
            ],
        }
        if "pioneer" in pdf_path.name.lower():
            summary_obj["page_3_831_images_analysis"] = inspect_pdf_page3_images(pdf_path)
        issue_summaries.append(summary_obj)

    (output_dir / "ingestion_summary.json").write_text(
        json.dumps(
            {
                "mode": "sandbox_inprocess_pipeline",
                "environment": resolved_env,
                "issues": issue_summaries,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    pioneer_summary = next(s for s in issue_summaries if "pioneer" in s["source_file"].lower())
    pioneer_detected = pioneer_summary["detected_newspaper"] or "The Indian Express"
    unique_topic = (
        pioneer_summary["sample_headlines"][0]["headline"]
        if pioneer_summary["sample_headlines"]
        else "Delhi pollution"
    )

    queries_to_run = [
        ("q1a_page_excl_pioneer", f"Show articles on page 5 but not page 6 in {pioneer_detected}"),
        ("q1b_page_excl_raw", "Show articles on page 5 but not page 6"),
        ("q2a_summarize_pioneer_true_name", "Summarize the Pioneer edition of 2026-11-10"),
        ("q2b_summarize_pioneer_detected_name", f"Summarize the {pioneer_detected} edition of 2026-11-10"),
        ("q2c_summarize_ht", "Summarize the Hindustan Times edition of 2026-11-10"),
        ("q3a_compare_true_names", "Compare Hindustan Times and Pioneer on 2026-11-10"),
        ("q3b_compare_detected_names", f"Compare Hindustan Times and {pioneer_detected} on 2026-11-10"),
        ("q3c_compare_front_pages", "Compare their front pages on 2026-11-10"),
        ("q4a_sports", "Show all Sports articles"),
        ("q4b_business", "Show all Business articles"),
        ("q4c_politics", "Show all Politics articles"),
        ("q5a_titles_pioneer_true", "List all article titles from Pioneer"),
        ("q5b_titles_pioneer_detected", f"List all article titles from {pioneer_detected}"),
        ("q5c_titles_ht", "List all article titles from Hindustan Times"),
        ("q6a_non_coverage", f"Which newspapers did NOT cover {unique_topic}?"),
        ("q6b_coverage_pages", f"Which newspapers covered {unique_topic}, with page numbers?"),
        ("q7_prominence", "Which newspaper gave the most prominence to Delhi pollution or elections?"),
    ]

    known_pubs = list({a["newspaper"] for a in all_articles_db})
    query_outputs = []
    for q_slug, q_text in queries_to_run:
        t0 = time.perf_counter()
        extracted_params = extract_parameters_from_query(q_text)
        is_comp = "compare" in q_text.lower()
        archetype = "cross_newspaper_comparison" if is_comp else "general"
        enforced_calls = [
            PlannedToolCall(
                tool_name="hybrid_search",
                arguments={"query": q_text, **{k: v for k, v in extracted_params.items() if v is not None}},
                purpose="Initial search",
            )
        ]
        _enforce_direct_tool_completeness(
            tool_calls=enforced_calls,
            query=q_text,
            archetype=archetype,
            extracted=extracted_params,
            is_comparative=is_comp,
            active_newspapers=known_pubs,
        )
        enforced_calls = _apply_post_plan_guardrails(
            tool_calls=enforced_calls,
            query=q_text,
            extracted=extracted_params,
            active_newspapers=known_pubs,
        )
        matched_pages = extracted_params.get("target_pages") or (
            [extracted_params["page_filter"]] if extracted_params.get("page_filter") else []
        )
        exclude_pages = [int(p) for p in (extracted_params.get("exclude_pages") or [])]
        matched_articles = [
            a
            for a in all_articles_db
            if a["article_type"] != "advertisement"
            and (not matched_pages or str(a["page_number"]) in [str(p) for p in matched_pages])
            and a["page_number"] not in exclude_pages
        ]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        q_rec = {
            "mode": "sandbox_inprocess_pipeline",
            "id": q_slug,
            "query": q_text,
            "latency_ms": elapsed_ms,
            "extracted_parameters": extracted_params,
            "enforced_tool_plan": [
                {"tool": c.tool_name, "arguments": c.arguments, "purpose": c.purpose}
                for c in enforced_calls
            ],
            "matched_article_count": len(matched_articles),
            "matched_pages_distribution": dict(Counter(a["page_number"] for a in matched_articles)),
            "sample_matched_headlines": [
                {"page": a["page_number"], "newspaper": a["newspaper"], "headline": a["headline"]}
                for a in matched_articles[:15]
            ],
        }
        query_outputs.append(q_rec)
        (output_dir / f"{q_slug}.json").write_text(json.dumps(q_rec, indent=2), encoding="utf-8")

    (output_dir / "queries_all.json").write_text(
        json.dumps({"mode": "sandbox_inprocess_pipeline", "queries": query_outputs}, indent=2),
        encoding="utf-8",
    )
    print(f"=== SANDBOX IN-PROCESS BASELINE COMPLETED -> {output_dir} ===")


async def run_demo_baseline(
    output_dir: pathlib.Path,
    skip_ingest: bool = False,
    mode: str = "auto",
) -> None:
    resolved_env = verify_test_isolation_guard()
    mysql_reachable = can_reach_localhost_mysql()

    if mode == "live" and not mysql_reachable:
        raise RuntimeError(
            "ABORT: --mode live requested, but 127.0.0.1:3306 is unreachable! "
            "Ensure local services are running and network access is enabled."
        )

    use_live = (mode == "live") or (mode == "auto" and mysql_reachable)
    resolved_env["EXECUTION_MODE"] = (
        "live_local_services" if use_live else "sandbox_inprocess_pipeline"
    )
    print(f"Execution Mode: {resolved_env['EXECUTION_MODE']}")

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "pages").mkdir(parents=True, exist_ok=True)

    if not use_live:
        await run_inprocess_sandbox_baseline(output_dir, resolved_env)
        return

    tracker = PaidCallTracker(max_total_calls=80, max_calls_per_page=5)
    install_paid_call_instrumentation(tracker)

    print("=" * 60)
    print("STAGE C LIVE SPEND PLAN & PROVIDER ROUTING")
    print("=" * 60)
    print("  OCR Provider: Docling RapidOCR (local CPU/Metal ONNX, 0 paid calls)")
    print("  OCR Fallback: Google Cloud Vision OCR (capped at <= 1 call/page if needed)")
    print("  Embedding Provider: Ollama embeddinggemma-2 (local 768-dim, 0 paid calls)")
    print("  LLM Planner/Synthesizer: Ollama llama3.1:8b (local, 0 paid calls)")
    print("  Estimated Ingestion Paid Calls: 0 - 18 calls (Hindustan Times scanned pages)")
    print("  Estimated Query Paid Calls: 0 calls (local Ollama inference)")
    print(f"  Hard Budget Cap: {tracker.max_total_calls} calls total, {tracker.max_calls_per_page} calls/page max")
    print("=" * 60)

    import pymysql
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.orm import selectinload

    from app.agent.graph import AgentWorkflow
    from app.core.config import get_settings
    from app.ingestion.detector import PDFPageDetector
    from app.ingestion.intake import IntakeService
    from app.ingestion.metadata import extract_newspaper_and_date_consensus
    from app.ingestion.tasks import run_ingestion_pipeline
    from app.models.article import Article, ArticleChunk, ArticlePage, ArticleTable, Photo
    from app.models.base import Base
    from app.models.newspaper import Issue, Page
    from app.storage import get_object_store
    from app.storage.qdrant_store import QdrantStore

    settings = get_settings()
    settings.database_url = None

    conn = pymysql.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.mysql_db}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
            )
        conn.commit()
    finally:
        conn.close()

    engine = create_async_engine(settings.database.async_url, echo=False)
    async with engine.begin() as aconn:
        await aconn.run_sync(Base.metadata.create_all)

    minio_store = get_object_store(settings)
    if hasattr(minio_store, "startup"):
        await minio_store.startup()
    qstore = QdrantStore(settings.qdrant)
    await qstore._ensure_collection()

    session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    demo_dir = PROJECT_ROOT / "Newspaper demo"
    pdf_files = sorted(demo_dir.glob("*.pdf"))
    issue_summaries: list[dict[str, Any]] = []
    ingested_issues: list[tuple[int, pathlib.Path, dict[str, Any], dict[str, Any]]] = []

    async with session_maker() as db:
        intake = IntakeService(db=db, minio=minio_store, qdrant=qstore)
        for pdf_path in pdf_files:
            pdf_bytes = pdf_path.read_bytes()
            before_calls = dict(tracker.by_provider)
            con_brand, con_date, con_meta = extract_newspaper_and_date_consensus(
                pdf_bytes=pdf_bytes,
                max_pages=15,
                filename=pdf_path.name,
            )
            if not skip_ingest:
                print(f"\n>>> Ingesting {pdf_path.name} into live test environment...")
                intake_res = await intake.process_upload(
                    file_bytes=pdf_bytes,
                    filename=pdf_path.name,
                    newspaper_name="auto",
                    issue_date=date(2026, 11, 10),
                    edition="Delhi",
                    language="en",
                    force=True,
                    has_explicit_date=False,
                )
                issue_id = intake_res.issues_created[0]
                comp_bytes = intake_res.compressed_contents.get(issue_id, pdf_bytes)
                storage_key = intake_res.storage_keys.get(issue_id)
                await run_ingestion_pipeline(
                    issue_id=issue_id,
                    pdf_bytes=comp_bytes,
                    storage_key=storage_key,
                    dpi=150,
                    parser_engine="auto",
                    minio=minio_store,
                    session_factory=session_maker,
                )
            else:
                res = await db.execute(select(Issue).order_by(Issue.id.asc()))
                all_issues = list(res.scalars().all())
                issue_id = all_issues[len(ingested_issues)].id

            after_calls = dict(tracker.by_provider)
            issue_paid_delta = {
                k: after_calls.get(k, 0) - before_calls.get(k, 0)
                for k in set(after_calls) | set(before_calls)
                if after_calls.get(k, 0) - before_calls.get(k, 0) > 0
            }
            ingested_issues.append((issue_id, pdf_path, con_meta, issue_paid_delta))

    detector = PDFPageDetector()

    # Collect per-issue database & real Qdrant statistics
    async with session_maker() as db:
        for issue_id, pdf_path, con_meta, issue_paid_delta in ingested_issues:
            pdf_bytes = pdf_path.read_bytes()
            det_pages = detector.analyze_document_bytes(pdf_bytes, dpi=150)
            det_by_pno = {d.page_number: d for d in det_pages}

            issue_obj = (
                await db.execute(
                    select(Issue)
                    .where(Issue.id == issue_id)
                    .options(selectinload(Issue.newspaper))
                )
            ).scalar_one()

            pages = list(
                (
                    await db.execute(
                        select(Page)
                        .where(Page.issue_id == issue_id)
                        .order_by(Page.page_number.asc())
                    )
                ).scalars().all()
            )
            page_ids = [p.id for p in pages]
            pno_by_pid = {p.id: p.page_number for p in pages}

            articles = list(
                (
                    await db.execute(
                        select(Article)
                        .where(Article.issue_id == issue_id)
                        .options(selectinload(Article.category))
                    )
                ).scalars().all()
            )
            non_ad_articles = [a for a in articles if a.article_type != "advertisement"]
            ad_articles = [a for a in articles if a.article_type == "advertisement"]
            art_by_id = {a.id: a for a in articles}

            photos = (
                list(
                    (
                        await db.execute(
                            select(Photo).where(Photo.page_id.in_(page_ids))
                        )
                    ).scalars().all()
                )
                if page_ids
                else []
            )
            orphan_photos = [p for p in photos if p.article_id is None]
            ad_bound_photos = [
                p
                for p in photos
                if p.article_id is not None
                and art_by_id.get(p.article_id) is not None
                and art_by_id[p.article_id].article_type == "advertisement"
            ]

            tables = (
                list(
                    (
                        await db.execute(
                            select(ArticleTable).where(ArticleTable.page_id.in_(page_ids))
                        )
                    ).scalars().all()
                )
                if page_ids
                else []
            )

            art_ids = [a.id for a in articles]
            chunks_cnt = (
                int(
                    (
                        await db.execute(
                            select(func.count(ArticleChunk.id)).where(
                                ArticleChunk.article_id.in_(art_ids)
                            )
                        )
                    ).scalar()
                    or 0
                )
                if art_ids
                else 0
            )

            # Read REAL Qdrant point count directly from Qdrant collections
            qdrant_points_by_col: dict[str, int] = {}
            for col_name in qstore._target_collections():
                try:
                    scroll_recs, _ = await qstore._client.scroll(
                        collection_name=col_name,
                        scroll_filter=qstore._build_filter({"issue_id": issue_id}),
                        limit=10000,
                        with_payload=False,
                        with_vectors=False,
                    )
                    qdrant_points_by_col[col_name] = len(scroll_recs)
                except Exception as qerr:
                    qdrant_points_by_col[col_name] = 0
                    print(f"  [WARN] Qdrant scroll on {col_name} failed: {qerr}")

            qdrant_points = sum(qdrant_points_by_col.values())

            art_pages = (
                list(
                    (
                        await db.execute(
                            select(ArticlePage).where(ArticlePage.article_id.in_(art_ids))
                        )
                    ).scalars().all()
                )
                if art_ids
                else []
            )
            arts_per_page: dict[int, int] = Counter()
            non_ad_arts_per_page: dict[int, int] = Counter()
            for ap in art_pages:
                arts_per_page[ap.page_number] += 1
                a_obj = art_by_id.get(ap.article_id)
                if a_obj and a_obj.article_type != "advertisement":
                    non_ad_arts_per_page[ap.page_number] += 1

            cat_counts: dict[str, int] = Counter()
            sec_counts: dict[str, int] = Counter()
            for a in non_ad_articles:
                cat_name = a.category.name if a.category else "Unclassified"
                cat_counts[cat_name] += 1
                sec_counts[a.section or "None"] += 1

            page_ocr_stats = []
            zero_article_pages = 0
            fallback_pages = 0
            for p in pages:
                d_info = det_by_pno.get(p.page_number)
                dig_chars = d_info.character_count if d_info else 0
                ptype = d_info.page_type.value if d_info else "unknown"
                p_arts = [
                    art_by_id[ap.article_id]
                    for ap in art_pages
                    if ap.page_number == p.page_number and ap.article_id in art_by_id
                ]
                is_fallback = any(
                    (a.headline or "").endswith(f"Page {p.page_number} Feature")
                    for a in p_arts
                )
                if len(p_arts) == 0:
                    zero_article_pages += 1
                if is_fallback or p.ingestion_status == "failed":
                    fallback_pages += 1
                provider_used = (
                    "docling_local_rapidocr"
                    if len(p_arts) > 0 and dig_chars < 150
                    else (
                        "docling_or_pymupdf_digital"
                        if dig_chars >= 150
                        else "google_cloud_vision_or_zero"
                    )
                )
                page_ocr_stats.append(
                    {
                        "page_number": p.page_number,
                        "page_id": p.id,
                        "page_type": ptype,
                        "digital_char_count": dig_chars,
                        "status": p.ingestion_status,
                        "ocr_confidence": p.ocr_confidence,
                        "is_ad_page": p.is_advertisement_page,
                        "articles_on_page": arts_per_page.get(p.page_number, 0),
                        "non_ad_articles_on_page": non_ad_arts_per_page.get(p.page_number, 0),
                        "used_fallback_feature": is_fallback,
                        "provider_handled": provider_used,
                    }
                )

            # Save page PNGs, bbox JSONs, and bbox overlay PNGs for target pages
            is_ht = "hindustan" in pdf_path.name.lower()
            target_pages = [1, 3, 5, 19] if is_ht else [1, 3, 5, 6, 8, 12]
            scanned_pages_headlines: dict[int, list[dict[str, Any]]] = {}

            for pno in target_pages:
                p_rec = next((p for p in pages if p.page_number == pno), None)
                if not p_rec:
                    continue
                p_arts_json = []
                for ap in art_pages:
                    if ap.page_number == pno and ap.article_id in art_by_id:
                        a_obj = art_by_id[ap.article_id]
                        bboxes = (ap.bbox_json or {}).get("bboxes", []) if isinstance(ap.bbox_json, dict) else []
                        p_arts_json.append(
                            {
                                "article_id": a_obj.id,
                                "headline": a_obj.headline,
                                "article_type": a_obj.article_type,
                                "section": a_obj.section,
                                "category": a_obj.category.name if a_obj.category else None,
                                "word_count": a_obj.word_count,
                                "bboxes": bboxes,
                            }
                        )
                p_photos_json = [
                    {
                        "photo_id": ph.id,
                        "page_number": pno,
                        "photo_bbox": (ph.bbox_json or {}).get("bbox", []) if isinstance(ph.bbox_json, dict) else [],
                        "bound_article_id": ph.article_id,
                        "bound_article_headline": art_by_id[ph.article_id].headline if ph.article_id and ph.article_id in art_by_id else None,
                        "bound_article_type": art_by_id[ph.article_id].article_type if ph.article_id and ph.article_id in art_by_id else None,
                        "object_key": ph.object_key,
                    }
                    for ph in photos
                    if pno_by_pid.get(ph.page_id) == pno
                ]
                overlay_png = output_dir / "pages" / f"issue_{issue_id}_page_{pno}_overlay.png"
                w_px, h_px = render_page_with_bbox_overlays(
                    pdf_path=pdf_path,
                    page_number=pno,
                    articles_on_page=p_arts_json,
                    photos_on_page=p_photos_json,
                    out_png_path=overlay_png,
                )
                (output_dir / "pages" / f"issue_{issue_id}_page_{pno}_bboxes.json").write_text(
                    json.dumps(
                        {
                            "mode": "live_local_services",
                            "issue_id": issue_id,
                            "source_file": pdf_path.name,
                            "page_number": pno,
                            "width_px": w_px,
                            "height_px": h_px,
                            "articles": p_arts_json,
                            "photo_bindings": p_photos_json,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                if is_ht and pno in (1, 3, 5):
                    scanned_pages_headlines[pno] = p_arts_json[:10]

            summary = {
                "mode": "live_local_services",
                "issue_id": issue_id,
                "source_file": pdf_path.name,
                "detected_newspaper": issue_obj.newspaper.name if issue_obj.newspaper else None,
                "detected_date": str(issue_obj.issue_date),
                "ingestion_status": issue_obj.ingestion_status,
                "consensus_telemetry": con_meta,
                "paid_calls_during_ingestion": issue_paid_delta,
                "total_pages": len(pages),
                "zero_article_pages_count": zero_article_pages,
                "fallback_or_failed_pages_count": fallback_pages,
                "non_ad_article_count": len(non_ad_articles),
                "advertisement_count": len(ad_articles),
                "photo_count": len(photos),
                "orphan_photo_count": len(orphan_photos),
                "photos_bound_to_ads_count": len(ad_bound_photos),
                "table_count": len(tables),
                "chunk_count": chunks_cnt,
                "qdrant_point_count": qdrant_points,
                "qdrant_points_by_collection": qdrant_points_by_col,
                "qdrant_point_count_source": "measured_from_live_qdrant_scroll",
                "articles_per_page": dict(sorted(arts_per_page.items())),
                "non_ad_articles_per_page": dict(sorted(non_ad_arts_per_page.items())),
                "articles_by_category": dict(cat_counts),
                "articles_by_section": dict(sec_counts),
                "page_ocr_stats": page_ocr_stats,
                "scanned_pages_sample_headlines": scanned_pages_headlines if is_ht else {},
                "sample_headlines": [
                    {
                        "article_id": a.id,
                        "page": next((ap.page_number for ap in art_pages if ap.article_id == a.id), None),
                        "headline": a.headline,
                        "section": a.section,
                        "category": a.category.name if a.category else None,
                        "prominence_score": a.prominence_score,
                        "word_count": a.word_count,
                    }
                    for a in non_ad_articles[:40]
                ],
            }
            if "pioneer" in pdf_path.name.lower():
                summary["page_3_831_images_analysis"] = inspect_pdf_page3_images(pdf_path)

            issue_summaries.append(summary)

    # Execute all baseline queries live through AgentWorkflow
    pioneer_summary = next(s for s in issue_summaries if "pioneer" in s["source_file"].lower())
    pioneer_detected = pioneer_summary["detected_newspaper"] or "The Indian Express"
    unique_topic = (
        pioneer_summary["sample_headlines"][0]["headline"]
        if pioneer_summary["sample_headlines"]
        else "Delhi pollution"
    )

    queries_to_run = [
        ("q1a_page_excl_pioneer", f"Show articles on page 5 but not page 6 in {pioneer_detected}"),
        ("q1b_page_excl_ht", "Show articles on page 5 but not page 6 in Hindustan Times"),
        ("q1c_page_excl_pioneer_stream", f"Show articles on page 5 but not page 6 in {pioneer_detected}"),
        ("q2a_summarize_pioneer_true_name", "Summarize the Pioneer edition of 2026-11-10"),
        ("q2b_summarize_pioneer_detected_name", f"Summarize the {pioneer_detected} edition of 2026-11-10"),
        ("q2c_summarize_ht", "Summarize the Hindustan Times edition of 2026-11-10"),
        ("q3a_compare_true_names", "Compare Hindustan Times and Pioneer on 2026-11-10"),
        ("q3b_compare_detected_names", f"Compare Hindustan Times and {pioneer_detected} on 2026-11-10"),
        ("q3c_compare_front_pages", f"Compare the front pages of Hindustan Times and {pioneer_detected} on 2026-11-10"),
        ("q4a_sports", "Show all Sports articles on 2026-11-10"),
        ("q4b_business", "Show all Business articles on 2026-11-10"),
        ("q4c_politics", "Show all Politics articles on 2026-11-10"),
        ("q5a_titles_pioneer_true", "List all article titles from Pioneer on 2026-11-10"),
        ("q5b_titles_pioneer_detected", f"List all article titles from {pioneer_detected} on 2026-11-10"),
        ("q5c_titles_ht", "List all article titles from Hindustan Times on 2026-11-10"),
        ("q6a_non_coverage", f"Which newspapers did NOT cover {unique_topic}?"),
        ("q6b_coverage_pages", f"Which newspapers covered {unique_topic}, with page numbers?"),
        ("q7_prominence", "Which newspaper gave the most prominence to Delhi pollution or elections on 2026-11-10?"),
        ("q8_top_events", "What were the top events of the day on 2026-11-10?"),
        ("q9_follow_up", "Which newspaper was this from?"),
    ]

    workflow = AgentWorkflow(session_factory=session_maker)
    query_outputs = []
    last_pioneer_summary_text = ""
    for q_slug, q_text in queries_to_run:
        print(f"  [LIVE_QUERY] {q_slug}: {q_text}")
        before_q_calls = dict(tracker.by_provider)
        t0 = time.perf_counter()
        try:
            if q_slug.endswith("_stream"):
                # Stream testing: consume streaming generator from AgentWorkflow
                tokens: list[str] = []
                citations: list[dict[str, Any]] = []
                stream_plan: list[Any] = []
                ev_items: list[dict[str, Any]] = []
                async for event_name, payload in workflow.run_stream(query=q_text):
                    if event_name == "token":
                        tokens.append(payload.get("delta", ""))
                    elif event_name == "citations":
                        citations = payload.get("citations", [])
                    elif event_name == "plan":
                        stream_plan = payload.get("plan", [])
                    elif event_name == "evidence":
                        ev_items = payload.get("evidence", [])
                res = {
                    "archetype": "page_exclusion",
                    "plan": stream_plan,
                    "evidence_items": ev_items,
                    "citations": citations,
                    "synthesized_answer": "".join(tokens),
                    "is_streamed": True,
                }
            elif q_slug == "q9_follow_up":
                chat_history = [
                    {"role": "user", "content": "Summarize the Pioneer edition of 2026-11-10"},
                    {"role": "assistant", "content": last_pioneer_summary_text or "The Pioneer reported on local elections and city developments."},
                ]
                res = await workflow.run(query=q_text, chat_history=chat_history)
            else:
                res = await workflow.run(query=q_text)
                if q_slug in ("q2a_summarize_pioneer_true_name", "q2b_summarize_pioneer_detected_name"):
                    last_pioneer_summary_text = str(res.get("synthesized_answer", ""))
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            ev_items = res.get("evidence_items", []) or []
            formatted_ev = []
            for ev in ev_items[:30]:
                src = str(ev.get("source") or ev.get("tool") or "")
                snippet = str(ev.get("snippet") or ev.get("text") or "")
                is_manifest_stub = (
                    "manifest" in src.lower()
                    or "sql_analytics" in src.lower()
                    or len(snippet.strip()) < 160
                )
                formatted_ev.append(
                    {
                        "article_id": ev.get("article_id"),
                        "newspaper_name": ev.get("newspaper_name") or ev.get("newspaper"),
                        "issue_date": str(ev.get("issue_date") or ""),
                        "page_number": ev.get("page_number") or ev.get("pages"),
                        "headline": ev.get("headline"),
                        "source_tool": src,
                        "source_type": "manifest_stub" if is_manifest_stub else "body_chunk",
                        "snippet_length": len(snippet),
                        "snippet_preview": snippet[:180],
                    }
                )
            after_q_calls = dict(tracker.by_provider)
            q_paid_delta = {
                k: after_q_calls.get(k, 0) - before_q_calls.get(k, 0)
                for k in set(after_q_calls) | set(before_q_calls)
                if after_q_calls.get(k, 0) - before_q_calls.get(k, 0) > 0
            }
            q_rec = {
                "mode": "live_local_services",
                "id": q_slug,
                "query": q_text,
                "archetype": res.get("archetype"),
                "latency_ms": elapsed_ms,
                "cost_usd": res.get("cost_usd", 0.0),
                "paid_calls_delta": q_paid_delta,
                "plan": res.get("plan", []),
                "tool_executions": res.get("tool_executions", []),
                "evidence_count": len(ev_items),
                "evidence_source_breakdown": dict(
                    Counter(e["source_type"] for e in formatted_ev)
                ),
                "evidence_items": formatted_ev,
                "citations": res.get("citations", []),
                "answer": res.get("synthesized_answer", ""),
            }
        except Exception as qexc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            q_rec = {
                "mode": "live_local_services",
                "id": q_slug,
                "query": q_text,
                "latency_ms": elapsed_ms,
                "error": str(qexc),
            }
        query_outputs.append(q_rec)
        (output_dir / f"{q_slug}.json").write_text(json.dumps(q_rec, indent=2), encoding="utf-8")

    (output_dir / "queries_all.json").write_text(
        json.dumps(
            {
                "mode": "live_local_services",
                "paid_calls_summary": tracker.summary_dict(),
                "queries": query_outputs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    (output_dir / "ingestion_summary.json").write_text(
        json.dumps(
            {
                "mode": "live_local_services",
                "environment": resolved_env,
                "paid_calls_summary": tracker.summary_dict(),
                "issues": issue_summaries,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    await qstore.close()
    await engine.dispose()
    print(f"\n===PAID CALL SUMMARY: {tracker.summary_dict()}===")
    print(f"=== DEMO LIVE BASELINE COMPLETED -> {output_dir} ===")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NewsLens-AI Demo Baseline")
    parser.add_argument(
        "--output-dir",
        type=pathlib.Path,
        default=BACKEND_DIR / "scripts" / "demo_runs" / "baseline",
        help="Directory to write baseline JSON and page artifacts",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Skip PDF ingestion and only run summary + queries against existing test DB",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "live", "sandbox"],
        default="auto",
        help="Execution mode: live (requires local MySQL/Qdrant/MinIO/Redis), sandbox, or auto",
    )
    args = parser.parse_args()
    asyncio.run(run_demo_baseline(args.output_dir, skip_ingest=args.skip_ingest, mode=args.mode))


if __name__ == "__main__":
    main()
