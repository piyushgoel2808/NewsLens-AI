# F-18 Design Proposal: Broadsheet Layout & Segmentation Redesign

> **Status**: Proposal ONLY (not implemented in Phase C per audit instructions). Covers [F-18](REMEDIATION_REPORT.md) layout segmentation failures across [docling.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/parsers/docling.py), [segmenter.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/layout/segmenter.py), [tasks.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/tasks.py), and [ocr.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/parsers/ocr.py).

## 1. Problem Statement & Observed Failure Evidence

Real-PDF and multi-column tests in `audit_tests/phase3a_ocr_retrieval.py` exposed four systemic failures in the current ingestion segmentation pipeline:
1. **Promotional banners & mastheads misclassified as `news`**: Real broadsheets segmented masthead OCR gibberish (`"ITM FNIB RIN FMIMMI/WS..."` on Hindustan Times p.1, `21` segments) and subscription boxes (`"Scan to Subscribe"`, `#139` in `debug_output/.../articles_manifest.json`) as editorial `news` articles.
2. **Multi-story boundary merges**: Adjacent independent stories are merged into single giant articles (observed articles `#142`, `#152`, `#155`, `#158`), corrupting article word counts, headline citations, and vector chunks.
3. **Headline vs. dateline inversion & fragment stubs**: On synthetic 3-column reading-order tests, Column 3 datelines (`"[Shorts] NEW DELHI: A five-judge..."`) were promoted above the actual headline `"SUPREME COURT RULING"`; on real pages, `7–10` word headline-only stubs (`"Nvidia..."`, `"PIONEER NEWS SERVICE n New Delhi"`) became standalone articles.
4. **Closure bug & heuristic sprawl**: `ruff` flags two `B023` loop-variable late-binding bugs in `stitch_cross_page_continuations` at [segmenter.py:1034,1036](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/layout/segmenter.py#L1034-L1036) (`_cand_rank` binds `current_source_page` and `current` lazily in a nested `def`), while core assembly logic spans monolithic functions (`_execute_ingestion_pipeline` 904 LOC in `tasks.py`, `assemble_articles` 848 LOC in `docling.py`, `reingest_page` 663 LOC in `page_reingestion.py`, `segment_page` 556 LOC in `segmenter.py`).

## 2. Target Pipeline Architecture (Staged Redesign)

Replace the ad-hoc XY clustering and monolithic `assemble_articles` / `segment_page` heuristics with a 5-stage deterministic pipeline with explicit intermediate data contracts (`PageGeometry -> RegionBoxes -> ClassifiedZones -> ReadingColumns -> AssembledArticles`).

### Stage 1: Image Normalization & Deskew Pre-Processor (Effort: 2 days)
- **Inputs**: Raw PDF page raster (`>= 200 DPI` for scanned pages) or uploaded image bytes.
- **Operations**:
  - Estimate page skew angle via Hough transform / projection profile on text line bboxes; rotate image before layout detection when `|angle| > 0.7°` (baseline showed 7.5° skew degraded RapidOCR WER from `0.0526` to `1.0000` and Tesseract WER to `1.1579`).
  - Adaptive Sauvola/CLAHE binarization ONLY for low-contrast / speckled regions while keeping original RGB crops for VLM visual extraction.
- **Output**: Deskewed image + affine transform matrix for coordinate mapping back to folio overlay bboxes.

### Stage 2: Zone Detection & Masthead / Promo / Ad Filtering (Effort: 3 days)
- **Inputs**: Docling layout items + PDF vector boxes/rectangles (`pymupdf.Page.get_drawings()`).
- **Operations**:
  - **Masthead Band Suppressor**: Strip/label top header folio band (`y0 < 0.08 * page_height` on pages `> 1`, or publication banner zone on p.1) before story assembly.
  - **Promo / Micro-box Detector**: Flag QR codes, `"Scan to Subscribe"`, masthead print-line/edition metadata, and `< 25`-word orphan boxes lacking a continuation marker (`contd on p.X`) as `promo` / `masthead` rather than `news`.
  - **Vector Rule Separator Extraction**: Use vertical/horizontal PDF line drawings (`get_drawings()`) and white gutters to detect hard column dividers and story framing boxes instead of guessing XY gaps.
- **Output**: Labeled, non-overlapping `ZoneBox` list (`editorial_text`, `headline`, `advertisement`, `masthead`, `promo`, `picture`, `table`, `caption`).

### Stage 3: Column Tree & Headline-Anchor Ownership (Effort: 4 days)
- **Inputs**: Filtered `ZoneBox` list + font-size/weight metadata (`median_body_font_size`).
- **Operations**:
  - Partition the page into physical broadsheet columns using X-projection valleys plus PDF vertical separator lines.
  - Anchor each headline (`font_size >= 1.35 * median_body_font_size` or bold title spans above body columns) to a rectangular *ownership bounding box* bounded below by the next headline/rule separator and bounded horizontally by its multi-column header span (`multi_col_deck`).
  - Reject dateline promotion (`CITY:` prefix or `[Shorts]` kicker tags) unless font metrics match title tiers.
  - Isolate `assemble_articles` and `segment_page` behind a single shared column-tree builder (eliminating duplicate heuristics between `docling.py` and `segmenter.py`).

### Stage 4: Cross-Page Continuation Stitching & Closure Fixes (Effort: 2 days)
- **Inputs**: Per-page `SegmentedArticle` list with extracted jump markers (`Cont. on Page X`, `From Page Y`).
- **Operations**:
  - Fix `B023` closure capture in `_cand_rank` (`segmenter.py:1033-1037`) via explicit default arguments (`def _cand_rank(c: SegmentedArticle, src_pg: int = current_source_page, cur: SegmentedArticle = current)`).
  - Require explicit continuation marker match OR headline/entity cosine >= threshold (`0.75`) plus font/section continuity; forbid merging two articles on the same page.

### Stage 5: Automated Golden Regression Gate (Effort: 2 days)
- Build an annotated ground-truth dataset from 5–10 real broadsheet pages (Pioneer digital + HT scanned + Mint financial tables), tracking:
  - Article boundary F1 (exact/IoU >= 0.8 match against labeled stories)
  - Promo/ad precision (false-editorial rate < 2%)
  - Reading-order Spearman correlation and OCR CER/WER per column.

## 3. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| Different Indian broadsheets (Mint, HT, Pioneer, Hindu) use varying masthead heights and grid widths | High | Medium | Estimate column grid and body font size per page dynamically via histograms rather than fixed pixel cutoffs (`y < 850` hardcoded rule). |
| Vector line detection unavailable on flat scanned raster PDFs | High | High | Fall back to morphological projection-profile divider detection on binary image strips when `get_drawings()` is empty. |
| Aggressive micro-box filtering drops genuine 30-word news briefs (`[Shorts]`) | Medium | Medium | Require *both* multi-brief column context and lack of promotional keywords/QR boxes before tagging as `promo`. |
| Changing segmentation alters existing Qdrant point / MySQL article IDs on re-ingestion | Low | High | Version pipeline behind `INGESTION_PIPELINE_VERSION=v2` and validate via `test_storage_invariants.py` before switching default. |

## 4. Effort Summary

- **Total Estimate**: **13 engineering days** (~2.5–3 weeks including ground-truth labeling and regression validation).
- **Recommended Execution Sequence**: Stage 1 + Stage 4 (`B023` + deskew, ~4 days) -> Stage 5 golden benchmark harness (~2 days) -> Stage 2 + Stage 3 unified column-tree segmenter (~7 days).
