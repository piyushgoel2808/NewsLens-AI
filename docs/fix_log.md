# NewsLens-AI Audit Fix Log

Append-only record of test-first fixes, regression tests, and demo baseline comparisons.

---

## 2026-11-10 — Step 0: Environment Verification, Test Isolation & Demo Baseline (`fix/audit-phase-0`)

### Commits
- `5f29451` — `test(google-vision): isolate tests from local service-account.json`
  - **Files**: `backend/tests/test_google_vision_ocr.py`
  - **Tests**: `test_google_cloud_vision_ocr_parsing`, `test_google_cloud_vision_analyze_image`
  - **Before**: `647 passed, 2 failed` (local `service-account.json` auto-detected on disk caused live Google OAuth token refresh in unit tests).
  - **After**: `649 passed, 0 failed`.
- `5b6bf98` — `chore(baseline): add isolated demo_baseline.py runner for Step 0`
  - **Files**: `backend/scripts/demo_baseline.py`
  - **Safety Guard**: Refuses to run unless `MYSQL_DB` ends with `_test`, `QDRANT_COLLECTION_NAME` and `QDRANT_COLLECTION_NAME_V2` end with `_test`, `MINIO_BUCKET_PAGES` and `MINIO_BUCKET_ORIGINALS` contain `test`, and `DATABASE_URL` is cleared.

### Demo Baseline Numbers (`backend/scripts/demo_runs/baseline/ingestion_summary.json` — `mode: "sandbox_inprocess_pipeline"`)
- **Issue 1 (`Hindustan Times_Delhi_20261110.pdf`, 19 pages, 35.28 MB)**:
  - Detected Newspaper: `Hindustan Times` (`{"Hindustan Times": 7, "Hindustan": 3}`)
  - Detected Date: `None` (compact `20261110` filename date missed; Pages 1–18 are scanned images with `0` digital chars)
  - Pages 1–18: `scanned` (`0` digital chars, `0` articles in digital path — not OCR'd in sandbox mode)
  - Page 19: `hybrid` (`2,004` digital chars, promotional flyer) -> `14` articles, `0` ads, `2` photos (`0` orphans), `0` tables, `14` chunks, `14` derived Qdrant points
- **Issue 2 (`Pioneer English Delhi 10-11.pdf`, 12 pages, 5.79 MB)**:
  - Detected Newspaper: `The Indian Express` (misclassified from Page 2 footer press-contractor imprint `printed at The Indian Express Ltd.`; `"The Pioneer"` missing from `KNOWN_NEWSPAPERS`)
  - Detected Date: `2026-11-10` (`60` votes)
  - Pages 1–12: `hybrid` (`231,278` total digital chars) -> `36` non-ad articles, `1` advertisement, `103` photos (`5` bound to advertisement, `0` orphans), `0` tables, `129` chunks, `129` derived Qdrant points
  - Page 3 raw image count (`831`): `519` are `4x4` px, `80` are `2x2` px, `52` are `3x3`/`2x3` px flattened vector shading micro-tiles filtered out by `PDFPageDetector._is_valid_photo_box` (`min_dim=20px`), leaving `18` candidate image boxes.

---

## 2026-11-10 — Phase 1: Security & Data-Corruption Fixes (`fix/audit-phase-1`)

### Fix 1.1 — Re-ingestion duplicates `Photo` / `ArticleTable` rows (`[audit #7]`)
- **Commit**: `571ee2b` — `fix(ingestion): delete Photo and ArticleTable rows on issue re-ingestion [audit #7]`
- **Files**: `backend/app/ingestion/tasks.py`, `backend/tests/test_phase1_reingest_photos_tables.py`
- **Tests**: `test_reingest_pioneer_issue_twice_does_not_duplicate_photos_or_tables`
- **Demo / Test Before -> After**:
  - Re-ingesting `Pioneer English Delhi 10-11.pdf`:
    - **Before**: `Photo` count doubled (`6 -> 12`, with `6` orphaned photos having `article_id=NULL` after `ON DELETE SET NULL`), `ArticleTable` count doubled (`2 -> 4`).
    - **After**: `Photo` count stays `6` (`0` orphaned), `ArticleTable` count stays `2`.

### Fix 1.2 — Re-ingest page indexes advertisements (`[audit #6]`)
- **Commit**: `c42d035` — `fix(ingestion): skip chunking and embedding advertisements during page re-ingestion [audit #6]`
- **Files**: `backend/app/ingestion/page_reingestion.py`, `backend/tests/test_page_reingestion.py`
- **Tests**: `test_reingest_page_does_not_chunk_or_embed_advertisements`
- **Demo / Test Before -> After**:
  - Re-ingesting a page from `Pioneer English Delhi 10-11.pdf` containing 1 news article and 1 advertisement:
    - **Before**: Advertisement article was chunked and upserted into Qdrant (`2` chunks embedded, including `article_id=504` with `article_type="advertisement"`).
    - **After**: Advertisement is stored in SQL (`articles` table) with `0` chunks and `0` Qdrant points (`1` news chunk embedded).

### Fix 1.3 — Sandbox leaks secrets (`[audit #8]`)
- **Commit**: `9e8a23a` — `fix(sandbox): scrub subprocess environment and block str.format AST traversal [audit #8]`
- **Files**: `backend/app/agent/sandbox.py`, `backend/tests/test_sandbox.py`
- **Tests**: `test_ast_scanner_blocks_format_and_format_map`, `test_sandbox_subprocess_scrubs_secret_env_vars`, `test_sandbox_allows_fstrings_while_blocking_str_format`
- **Before -> After**:
  - **Before**: `"{0.__class__}".format(x)` and `"{x}".format_map(...)` passed AST validation; child subprocess inherited parent `os.environ` (`GEMINI_API_KEY`, `MYSQL_PASSWORD`, `OPENAI_API_KEY`).
  - **After**: `.format()` and `.format_map()` are blocked by AST scanner while f-strings (`ast.JoinedStr` / `ast.FormattedValue`) execute normally; subprocess receives only scrubbed `PATH`, `PYTHONIOENCODING`, and `PYTHONPATH`.

### Fix 1.4 — Laptop-bridge SSRF / default PIN (`[audit #8]`)
- **Commit**: `fbf2ba1` — `fix(security): validate laptop-bridge tunnel_url against SSRF and reject default PIN in production [audit #8]`
- **Files**: `backend/app/core/config.py`, `backend/app/api/routers/settings.py`, `backend/tests/test_laptop_node_and_dual_store.py`
- **Tests**: `test_laptop_node_toggle_rejects_local_and_private_targets_unless_allowed`, `test_laptop_node_status_validates_tunnel_url_before_sending_secret`, `test_production_env_rejects_default_or_empty_pin_and_missing_api_auth_key`
- **Before -> After**:
  - **Before**: `toggle_laptop_node` only checked `http://` or `https://` prefix, allowing loopback (`127.0.0.1:6333`), RFC1918 (`10.0.0.1`), and link-local cloud metadata (`169.254.169.254`); `get_laptop_node_status` sent `X-Laptop-Bridge-Secret` to unvalidated `tunnel_url`; `APP_ENV=production` allowed default `LAPTOP_ADMIN_PIN="1234"` and empty `API_AUTH_KEY`.
  - **After**: `validate_tunnel_url` blocks loopback/RFC1918 unless `ALLOW_LOCAL_TUNNEL_URL=true` and always blocks link-local/metadata in both `toggle_laptop_node` and `get_laptop_node_status`; `Settings` fails startup validation when `APP_ENV=production` if `API_AUTH_KEY` is missing or `LAPTOP_ADMIN_PIN` is `"1234"`/empty.

### Fix 1.5 — Upload limits & ZIP bomb/traversal checks (`[audit #8]`)
- **Commit**: `08b60ab` — `fix(ingest): enforce configurable upload size, ZIP decompression caps, and path traversal checks [audit #8]`
- **Files**: `backend/app/core/config.py`, `backend/app/api/routers/ingest.py`, `backend/app/ingestion/intake.py`, `backend/tests/test_intake.py`
- **Tests**: `test_upload_rejects_oversized_payload_with_413_and_allows_35mb_demo_ht_pdf`, `test_zip_with_path_traversal_entry_is_rejected`, `test_zip_exceeding_uncompressed_size_or_file_count_limit_is_rejected`
- **Before -> After**:
  - **Before**: `await file.read()` buffered unbounded uploads in RAM; `IntakeService` did not check `ZipInfo.file_size`, cumulative uncompressed bytes, file count, or `../` path traversal before `z.read()`.
  - **After**: Streamed chunk reader enforces `MAX_UPLOAD_SIZE_MB` (default `100` MB, returning HTTP `413` on oversized uploads while passing the real `35.28 MB` `Hindustan Times_Delhi_20261110.pdf`); ZIP intake rejects `../` traversal and enforces `MAX_ZIP_UNCOMPRESSED_MB` (`500` MB) and `MAX_ZIP_FILES` (`50`).

### Fix 1.6 — Unauthenticated endpoints & path disclosure (`[audit #8]`)
- **Commit**: `771d063` — `fix(api): require auth on history, model-bindings, and debug-artifacts and redact server paths [audit #8]`
- **Files**: `backend/app/api/routers/query.py`, `backend/app/api/routers/settings.py`, `backend/app/api/routers/ingest.py`, `backend/tests/test_security_and_hardening.py`
- **Tests**: `test_phase1_endpoint_auth_and_debug_artifacts_path_redaction`
- **Before -> After**:
  - **Before**: `/api/query/history`, `/api/settings/model-bindings`, and `/api/ingest/issues/{id}/debug-artifacts` were unauthenticated even when `API_AUTH_KEY` was configured; `debug-artifacts` leaked `str(file_path.resolve())` and `str(issue_dir.resolve())`.
  - **After**: All four endpoints enforce `Depends(require_api_auth)` (returning `401` without a valid key when `API_AUTH_KEY` is set) and `debug-artifacts` returns relative filenames/directory names only.

### Fix 1.7 — MinIO orphans on force re-ingestion (`[audit #7]`)
- **Commit**: `9977700` — `fix(ingestion): purge MinIO photo and original orphans on force re-ingestion [audit #7]`
- **Files**: `backend/app/ingestion/intake.py`, `backend/app/ingestion/tasks.py`, `backend/scripts/find_minio_orphans.py`, `backend/tests/test_phase1_reingest_photos_tables.py`, `backend/tests/test_sandbox.py`
- **Tests**: `test_force_reingest_purges_minio_photo_and_original_orphans`, `test_live_minio_force_reingest_purges_photo_and_original_orphans`, `test_sandbox_allows_fstrings_while_blocking_str_format`
- **Before -> After**:
  - **Before**: Force re-ingestion deleted old `Page` rows and created new `Page` IDs, leaving `photos/{old_page_id}/photo_*.png`, `tables/{old_page_id}/`, and `originals/{old_job_id}/...` orphaned in MinIO (`4 -> 8` photo objects after 2 runs).
  - **After**: `IntakeService.process_upload(force=True)` and `_execute_ingestion_pipeline` purge `photos/{old_page_id}/` and `tables/{old_page_id}/` before deleting `Page` rows, and delete superseded `originals/{old_job_id}/` only after the new upload succeeds (`4 -> 4` photo objects, `1 -> 1` original PDF object; preserves old original if the new upload fails).

---

## 2026-11-10 — Phase 1.5: Newspaper Brand & Publication Date Detection Fixes (`fix/audit-phase-1-5`)

### Fix 1.5.1 — Externalize `newspaper_aliases.yaml`, brand priority, filename/Page-1 OCR dates & `needs_review` (`[audit #5]`)
- **Files**: `newspaper_aliases.yaml`, `backend/app/core/config.py`, `backend/app/ingestion/metadata.py`, `backend/app/ingestion/intake.py`, `backend/app/ingestion/tasks.py`, `backend/app/agent/extractor.py`, `backend/tests/test_phase1_5_detection.py`
- **Tests**:
  - `test_newspaper_aliases_yaml_loads_and_every_entry_resolves_from_realistic_filename`
  - `test_pioneer_demo_pdf_resolves_to_the_pioneer_not_indian_express`
  - `test_ht_demo_pdf_date_from_filename_and_cached_page1_top_crop_ocr`
  - `test_needs_review_flagged_on_conflict_or_low_confidence_without_blocking_ingestion`
  - `test_query_extractor_resolves_pioneer_and_hindustan_times_from_aliases`
- **Demo Before -> After (`demo_runs/baseline` vs `demo_runs/after_phase_1_5`)**:
  - **`Hindustan Times_Delhi_20261110.pdf`**:
    - **Before**: `detected_newspaper="Hindustan Times"`, `detected_date=None` (compact `_20261110` failed `\b` word boundary after `_`).
    - **After**: `detected_newspaper="Hindustan Times"`, `detected_date="2026-11-10"`, `needs_review=False` (and Page 1 top-crop OCR cached by SHA-256 digest at `<= 1` call per PDF).
  - **`Pioneer English Delhi 10-11.pdf`**:
    - **Before**: `detected_newspaper="The Indian Express"` (false match on Page 2 footer press-contractor imprint `printed at The Indian Express Ltd.`; `"The Pioneer"` missing from hardcoded list), `detected_date="2026-11-10"`.
    - **After**: `detected_newspaper="The Pioneer"` (`36` votes from filename + Page 1 `@TheDailyPioneer`/`dailypioneer.com` + `PIONEER NEWS SERVICE` across pages; press contractor imprint stripped), `detected_date="2026-11-10"`, `needs_review=False`.
  - **Baseline Queries (`q1a..q7`)**:
    - Queries referencing `"Pioneer"` (`q2a`, `q3a`, `q5a`) and auto-detected Pioneer (`q1a`, `q2b`, `q3b`, `q5b`) now all resolve to `"The Pioneer"` and `"Hindustan Times"` (`target_newspapers=["Hindustan Times", "The Pioneer"]`).

### Full Test Suite Summary (End of Phase 1.5)
- **Baseline (`fix/audit-phase-0`)**: `647 passed, 2 failed` -> `649 passed, 0 failed` (after test isolation fix `5f29451`).
- **After Phase 1 (`fix/audit-phase-1`)**: `662 passed, 1 skipped, 0 failed` under Python 3.14.7.
- **After Phase 1.5 (`fix/audit-phase-1-5`)**: `671 passed, 1 skipped, 0 failed` under Python 3.14.7 (`+23` new regression tests across Phases 1 and 1.5, including `d1df059` preserving `Issue.ingestion_status="completed"` on `needs_review`, 4 negative detection tests, and `backend/scripts/compare_runs.py`).

---

## 2026-11-10 — Phase 2A: Summary/Comparison Evidence Starvation & End-to-End Page Exclusion (`fix/audit-phase-2a`)

### Fix 2.1 — Feed article body chunks and summaries into issue summary and comparison prompts (`[audit #1]`)
- **Commit**: `b22043e` — `fix(agent): feed article body chunks and summaries into issue summary and comparison prompts [audit #1]`
- **Files**: `backend/app/core/config.py`, `backend/app/retrieval/sql_analytics.py`, `backend/app/agent/sql_dispatcher.py`, `backend/app/retrieval/formatters.py`, `backend/app/agent/prompt_context.py`, `backend/tests/test_phase2a_summaries_and_evidence.py`
- **Tests**:
  - `test_list_issue_articles_includes_summary_and_sql_substr_snippet_ordered_by_prominence`
  - `test_build_evidence_context_prioritizes_body_chunks_over_manifest_stubs_for_single_and_comparative_queries`
  - `test_match_shared_articles_matches_rewritten_headlines_via_summary_and_entity_overlap`
- **Before -> After**:
  - **Before**: `list_issue_articles` ordered by `Article.primary_page_id` first and returned only headline/page/section/word_count without `summary` or `snippet`; `_exec_sql_issue_summary` emitted up to 30 `sql_analytics_manifest` 1-line stubs before `hybrid_search` results, causing `build_evidence_context` to fill its 16-per-newspaper / 30-item cap with headline-only stubs and drop real article body chunks (`0` body chunks in context when 20+ stubs preceded them); `_match_shared_articles` only compared headline tokens (`0` shared stories when headlines were rewritten).
  - **After**: `list_issue_articles` orders by `desc(Article.prominence_score), Article.primary_page_id` and populates `summary` and a bounded `snippet` (`manifest_snippet_max_chars=350`); `build_evidence_context` prioritizes non-stub body chunks (`source_tool != "sql_analytics_manifest"`) before `sql_analytics_manifest` stubs per publication and per page, deduplicating stubs whose `article_id`/headline already has a body chunk and capping stubs at `evidence_max_stub_items=8`; `_match_shared_articles` combines headline + summary/snippet substantive tokens and numeric anchors (`1` verified shared match on rewritten RBI repo rate stories).

### Fix 2.2 — Support and enforce negative page filters end-to-end (`[audit #2]`)
- **Files**: `backend/app/agent/extractor.py`, `backend/app/agent/models.py`, `backend/app/agent/tool_factory.py`, `backend/app/agent/plan_enforcer.py`, `backend/app/agent/planner.py`, `backend/app/agent/executor.py`, `backend/app/retrieval/hybrid_search.py`, `backend/app/storage/qdrant_store.py`, `backend/app/storage/mysql_fulltext.py`, `backend/app/agent/prompt_context.py`, `backend/app/agent/fallback_presenter.py`, `backend/tests/test_phase2a_page_exclusion.py`
- **Tests**:
  - `test_extractor_parses_include_and_exclude_pages_across_phrasings`
  - `test_planner_and_reconciler_propagate_exclude_pages_without_positive_call_for_excluded_page`
  - `test_qdrant_in_memory_excludes_single_and_multipage_articles_on_excluded_page`
  - `test_mysql_fulltext_and_evidence_context_enforce_page_exclusion_and_note`
- **Demo / Test Before -> After (`demo_runs/baseline` vs `demo_runs/after_phase_2a` — `sandbox`)**:
  - **`q1a_page_excl_pioneer` (`"Show articles on page 5 but not page 6 in The Pioneer"`) & `q1b_page_excl_raw`**:
    - **Before**: `extract_parameters_from_query` extracted `target_pages=["5", "6"]` and `_enforce_direct_tool_completeness` scheduled a positive `sql_analytics(page_filter="6")` call, returning `6` articles across pages `[5, 6]` (`4` on page 5, `2` leaked from excluded page 6).
    - **After**: `extract_parameters_from_query` extracts `include_pages=[5]`, `exclude_pages=[6]`, `target_pages=["5"]`; planner and reconciler propagate `exclude_pages=[6]` (`exclude_page_filter="6"`) without scheduling a positive call for page 6; `QdrantStore._build_filter` adds a `must_not` `FieldCondition(key="page_numbers", match=MatchAny(any=[6]))` (verified on `AsyncQdrantClient(location=":memory:")` to exclude both `[6]` and multi-page `[5, 6]`); `MySQLFullTextSearch` adds `NOT EXISTS (SELECT 1 FROM article_pages ap_ex WHERE ap_ex.article_id = a.id AND ap_ex.page_number IN (:excl_page_0))`; `build_evidence_context` enforces a post-retrieval safety net (`0` leaked page-6 articles; `matched_pages_distribution={"5": 4}`) and `build_synthesizer_user_prompt` / `generate_deterministic_summary` state `"Showing articles from page 5 (excluding page 6)"`.

### Full Test Suite Summary (End of Phase 2A)
- **After Phase 2A (`fix/audit-phase-2a`)**: `678 passed, 1 skipped, 0 failed` under Python 3.14.7 (`+7` new regression tests in Phase 2A, `+30` total new tests since baseline).

---

## 2026-11-11 — Phase 2B: Photo Filtering, Orphan Binding, Section/Category Classification & `FOUND_BUGS.md` Fixes (`fix/audit-phase-2b`)

### Fix 2.3 — Filter masthead/duplicate photo boxes and return `None` for orphan photos (`[audit #3]` & `BUG-1`)
- **Commit**: `74e3c30` — `fix(ingestion): filter masthead/duplicate photo boxes and return None for orphan photos [audit #3]`
- **Files**: `backend/app/ingestion/detector.py`, `backend/app/ingestion/media_extractor.py`, `backend/tests_v2/regression/test_verified_regressions.py`
- **Tests**: `test_reg_photo_filtering_and_orphan_article_binding`
- **Demo / Test Before -> After (`demo_runs/after_phase_2a` vs `demo_runs/after_phase_2b`)**:
  - **Before**:
    - `PDFPageDetector.analyze_page` extracted top-of-page masthead banner graphics (`y0=29.2, y1=114.2`, `180x85` px across all 12 pages of Pioneer and Page 19 of HT) and duplicate overlapping XObject/SMask frames (`IoU > 0.50` or identical width/height within `<15px` offset) as editorial photos (`103` photos in Pioneer, `2` in HT).
    - `MediaExtractor.resolve_photo_article_binding` returned `top_art_id` even when `top_score < 0.20` (`BUG-1`), resulting in `0` orphan photos and `5` editorial photos outside an `[Advertisement]` block being misbound to the advertisement.
  - **After**:
    - `PDFPageDetector.analyze_page` filters masthead banner strips (`y0 <= page_h * 0.05 and y1 <= page_h * 0.14`) and deduplicates overlapping SMask/frame boxes (`103 -> 88` photos in Pioneer, `2 -> 1` photo in HT).
    - `MediaExtractor.resolve_photo_article_binding` returns `None` when `top_score < 0.20` or when no candidate envelopes exist (`0 -> 36` orphan photos in Pioneer properly left with `bound_article_id=None`), and skips `[Advertisement]` envelopes unless the photo lies physically inside the ad (`5 -> 0` photos bound to ads).

### Fix 2.4 — Printed section kickers, editorial detection & geopolitical category classification (`[audit #4]`)
- **Commit**: `4da702f` — `fix(ingestion): improve editorial, section-kicker, and geopolitical category classification [audit #4]`
- **Files**: `backend/app/ingestion/classifier.py`, `backend/tests_v2/regression/test_verified_regressions.py`
- **Tests**: `test_reg_printed_section_and_category_classification`
- **Demo / Test Before -> After (`demo_runs/after_phase_2a` vs `demo_runs/after_phase_2b`)**:
  - **Before**:
    - `"SPORTS Atiqa Mir finishes sixth on FIA World"` (Page 1) classified as `Politics` because `"world"` / body keywords overrode the printed `"SPORTS"` kicker.
    - `"PAGE 8 GLOBAL Union Minister Rijiju attends Hajj Conference in Saudi"` (Page 1) classified as `Politics` because `"union minister"` outweighed `"global"`.
    - `"2 ND OPINION"` and `"L ETTERS TO THE E DITOR"` (Page 6) had kerning spaces from PDF extraction and were classified as `news_report` (`Politics` / `World/International`) instead of `editorial` (`Opinion/Editorial`).
    - `"Tens of thousands march in Amsterdam, pressing Dutch Govt on Gaza and Israel"` (Page 8) classified as `Health` (`0` World keywords matched `"gaza"`, `"israel"`, `"amsterdam"`, `"dutch"`).
  - **After**:
    - Section kickers (`SPORTS ...`, `PAGE 8 GLOBAL ...`, `PAGE 5 NATION ...`) and geopolitical anchors (`gaza`, `israel`, `amsterdam`, `dutch`, `saudi`, `hajj`, `iran`, `netanyahu`, `ukraine`) map to their canonical categories (`Sports`, `World/International`, `Politics`), and kerning-spaced opinion headers (`2 ND OPINION`, `L ETTERS TO THE E DITOR`) classify as `article_type="editorial"`, `canonical_category="Opinion/Editorial"`.

### Fix 2.5 — Genuine Defects from `FOUND_BUGS.md` (`BUG-2`, `BUG-3`, `BUG-4`, `BUG-5`)
- **Commits**:
  - `5e85b56` — `fix(backend): validate PDF structure in is_valid_pdf and sort timeline date_groups chronologically [BUG-2, BUG-3]`
  - `fix(frontend): attach X-API-Key header and surface upload errors in UploadTrigger [BUG-4, BUG-5]`
- **Files**:
  - `backend/app/ingestion/intake.py` (`BUG-2`: `is_valid_pdf` verifies `pymupdf.open(stream=data, filetype="pdf")` succeeds with `len(doc) >= 1`)
  - `backend/app/retrieval/timeline_builder.py` (`BUG-3`: `TimelineBuilder.build_timeline` sorts `date_groups` ascending by `g.date`)
  - `frontend/src/components/UploadTrigger.jsx` (`BUG-4`: non-2xx HTTP responses and network failures set `status: 'failed'` instead of fake `Simulated Ingestion Complete · Issue #101`)
  - `frontend/src/utils/apiDeduplicator.js`, `frontend/src/components/AgentAssistant.jsx`, `frontend/src/components/UploadTrigger.jsx` (`BUG-5`: `getAuthHeaders()` attaches `X-API-Key` when configured)
- **Full Rebuilt Test Suite Summary (`fix/audit-phase-2b`)**:
  - **Backend (`tests_v2`)**: `86` tests (`83 passed, 3 skipped` offline; `86 passed` with live Docker)
  - **Frontend (`frontend_contracts.test.mjs`)**: `14 passed, 0 failed`

---

## 2026-11-11 — Phase 3 Stage 1: Section Kickers, Kerned Headers & Photo Threshold Calibration (`autopilot/p3-stage1`)

### Fix S1.1 — Strip section/page kickers from headlines into `printed_section` and category signal
- **Commit**: `06d726f` — `fix(ingestion): strip section kickers from headlines into printed_section [Stage 1.1]`
- **Files**: `backend/app/ingestion/layout/slugs.py`, `backend/app/ingestion/layout/__init__.py`, `backend/app/ingestion/parsers/docling.py`, `backend/app/ingestion/layout/segmenter.py`, `backend/app/ingestion/classifier.py`, `backend/app/core/category_aliases.yaml`, `backend/app/ingestion/tasks.py`, `backend/app/ingestion/page_reingestion.py`, `backend/tests_v2/unit/test_headline_kickers.py`
- **Tests**: `tests_v2/unit/test_headline_kickers.py` (`16` cases: `12 failed, 4 passed` Red -> `16 passed` Green; `make test-fast` `90 passed` offline)
- **Before -> After**:
  - **Before**: `KICKER_REGEX` missed `SPORTS`, `NATION`, `TECHAIDE`, `LAW&JUSTICE`, and `PAGE <N>` prefixes while falsely stripping `Global` / `GLOBAL` from `"Global warming..."` and `"GLOBAL MARKETS RALLY ON RATE CUT EXPECTATIONS"`. `is_valid_headline_candidate("PAGE 8")` returned `True`, causing local Docling split teaser items (`"PAGE 8"` + `"GLOBAL Union Minister..."`) to become broken articles with `headline="PAGE 8"`, and `DoclingLayoutParser`/`ArticleSegmenter` discarded the stripped kicker instead of populating `printed_section`.
  - **After**: `_split_kicker_prefix` strips `PAGE/PG <N>` prefixes, delimited section kickers, and ALL-CAPS section labels before mixed-case headlines while preserving lowercase/all-caps non-kicker headlines; `STANDALONE_PAGE_BADGE_RE` rejects `"PAGE 8"` as a headline and merges spatially adjacent split teaser badges in `DoclingLayoutParser` and `ArticleSegmenter`; `extract_section_from_kicker` populates `printed_section`; `category_aliases.yaml` and `ArticleClassifier.map_section_to_category` map `nation`/`national` -> `Politics`, `techaide` -> `Technology`, `law & justice` -> `Crime & Law`. Verified `offline` via local Docling on `Pioneer English Delhi 10-11.pdf` Page 1: all 5 Front-Page teasers (`Gaurav Bhatia...`, `Union Minister Rijiju...`, `Public servant in custody...`, `Cotton, cables and code...`, `Atiqa Mir...`) strip their kickers and classify to `Politics`, `World/International`, `Crime & Law`, `Technology`, and `Sports`.

### Fix S1.2 — Treat kerned section labels (`2 ND OPINION`, `L ETTERS TO THE E DITOR`) as section banners, not fake articles
- **Commit**: `28d6dff` — `fix(ingestion): treat kerned section banners as section context, not articles [Stage 1.2]`
- **Files**: `backend/app/ingestion/layout/slugs.py`, `backend/app/ingestion/layout/__init__.py`, `backend/app/core/category_aliases.yaml`, `backend/app/ingestion/classifier.py`, `backend/app/ingestion/parsers/docling.py`, `backend/app/ingestion/layout/segmenter.py`, `backend/tests_v2/unit/test_kerned_section_headers.py`
- **Tests**: `tests_v2/unit/test_kerned_section_headers.py` (`16 / 16` passed in `0.06s`, `offline`; `make test-fast` `106 / 106` passed in `11.54s`, `offline`)
- **Before -> After**:
  - **Before**: Wide-tracked/kerned Page-6 labels (`"2 ND  OPINION"`, `"L ETTERS TO THE  E DITOR"`, `"E DITOR'S T AKE"`) bypassed `SECTION_HEADER_BLACKLIST` and `is_valid_headline_candidate`, were misclassified as agency/byline slugs or standalone fake articles, stole body paragraphs from neighboring columns (e.g. `"The silent ethics of concrete and steel"`), or failed to propagate `Opinion & Editorial` context to letters beneath them.
  - **After**: Added `normalize_kerned_text` (excluding standalone `"A"`/`"I"` words from single-letter collapse so prose like `"A NEW ECONOMIC POLICY"` is preserved) and `extract_section_banner`; checked section banners *before* wire/agency and ad checks in `DoclingLayoutParser` and `ArticleSegmenter`; demultiplexed side-by-side column headers (`open_column_slots`) while keeping incomplete bodyless headlines intact across mid-page banners; added opinion aliases to `category_aliases.yaml` and set `article_type="editorial"` on `Opinion/Editorial` in `ArticleClassifier`. Verified `offline` via local Docling on real `Pioneer English Delhi 10-11.pdf` Page 6: `7 / 7` real articles (`wc=535, 274, 965, 441, 209, 255, 102`), `0` banner articles, `7 / 7` classified as `category='Opinion/Editorial'` and `article_type='editorial'`.

### Fix S1.3 — Calibrate photo binding geometry, DPI alignment, ambiguity gate, and masthead filtering
- **Commit**: `4b3d505` — `fix(ingestion): calibrate photo binding geometry, DPI scaling, ambiguity gate, and config thresholds [Stage 1.3]`
- **Files**: `backend/app/core/config.py`, `backend/app/ingestion/detector.py`, `backend/app/ingestion/media_extractor.py`, `backend/app/ingestion/parsers/docling.py`, `backend/app/ingestion/tasks.py`, `backend/app/ingestion/page_reingestion.py`, `backend/tests_v2/unit/test_photo_binding_geometry.py`
- **Tests**: `tests_v2/unit/test_photo_binding_geometry.py` (`10 / 10` passed in `1.89s`, `offline`), `make test-fast` (`116 / 116` passed in `16.55s`, `offline`), `make test-integration` (`7 / 7` passed in `1.37s`, `live`)
- **Visual Audit & Calibration Before -> After (`Pioneer English Delhi 10-11.pdf`)**:
  - **Root cause found visually**: Rendered 6 Pioneer pages (`1, 2, 3, 5, 7, 8`) and inspected 16 orphan crops (`orphan_p01_03..p09_02`, `p10_05`, `p11_06`, `p11_top_strip`). `PDFPageDetector.analyze_page` scaled `image_boxes` to `150 DPI` (`2.0833x`) while leaving `DigitalTextBlock`/`DigitalTextSpan` bboxes at `72 DPI`, causing `36 / 88 (40.9%)` heuristic photos (including real adjacent news photos like Gaurav Bhatia, Kiren Rijiju, Rekha Gupta, cooling towers, Himanta Biswa Sarma) to fall out of proximity/overlap range and misalign footer/masthead checks. Meanwhile asymmetric `h_overlap` ignored vertical adjacency, caption matching short-circuited spatial logic on `best_sig_count >= 2`, and `DoclingLayoutParser.extract_page_media_items` lacked the top masthead strip filter (`y0 <= 0.05h and y1 <= 0.14h`).
  - **After**: Scaled `DigitalTextBlock` & `DigitalTextSpan` bboxes to DPI pixel coordinates after `reattach_drop_caps`; moved all 12 photo binding weights/thresholds/masthead bounds into `Settings`; replaced asymmetric `h_overlap` with proximity-gated `max(h_ov, v_ov) * proximity`, strict `score >= 0.40` cutoff, `10%` ambiguity gate requiring caption disambiguation on close ties, `_is_ad_photo_caption` rejection, giant-envelope (>40% page) constituent block gating, and Docling masthead strip filtering while proving large lead photos at `y0 ≈ 0.06h` survive. Heuristic Pioneer orphan rate dropped from **`36 / 88 (40.9%)` to `18 / 88 (20.5%)`**, with `70 / 88` bound and all Page 2 ad/tender images (`4/4`), Page 3 Haldiram banner graphics (`3/3`), and standalone Page 6 `PIC TALK` safely orphaned.

---

## 2026-11-11 — Phase 3 Stage 2: Original Audit Fixes (`autopilot/p3-stage2`)

### Fix S2.1 (#4) — Debundle short briefs and dateline capsules on the Docling path
- **Commit**: `97f366a` — `fix(ingestion): debundle short briefs and dateline capsules on the Docling path [Stage 2.1, #4]`
- **Files**: `backend/app/ingestion/layout/__init__.py`, `backend/app/ingestion/layout/segmenter.py`, `backend/app/ingestion/layout/slugs.py`, `backend/app/ingestion/parsers/docling.py`, `backend/tests_v2/unit/test_docling_briefs_debundling.py`
- **Tests**: `tests_v2/unit/test_docling_briefs_debundling.py` (`11 / 11` passed, `offline`), `make test-fast` (`127 / 127` passed in `15.40s`, `offline`), `make test-integration` (`7 / 7` passed in `0.63s`, `live`)
- **Before -> After**:
  - **Before**: `DoclingLayoutParser.assemble_articles` never invoked `debundle_shorts_article` (`SegmentedArticle.raw_blocks` was typed strictly as `list[OrderedReadingBlock]`, failing on `DoclingParsedItem`); 1–4w mixed-case brief heads before datelines were swallowed into `current_byline`, 2–3w Title-Case internal subheads (`Grid Storage Economics`) were hijacked by bare `_AUTHOR_NAME_PATTERN`, brief bodies ending in `.` were swallowed into `current_subheadline`, and `is_garbled_ocr_noise` joined words before checking consecutive consonants (`"ISRO tests thruster"` -> `"teststhruster"`). On a synthetic 4-brief PDF (`SHORTS` + 4 items), local Docling emitted **`1` bundled article** (`[News Brief]`).
  - **After**: Generalized `SegmentedArticle.raw_blocks` to `list[Any]` and extracted shared `debundle_shorts_article`; tracked `in_brief_section` and horizontal `brief_col_bounds` (`>=50%` containment) so narrow brief sidebars never fracture adjacent long features; prevented mixed-case decks/bylines/subhead misclassifications; fixed per-word `is_garbled_ocr_noise`; and kept long articles with both generic (`STRONG FOUNDATION`) and non-generic (`Grid Storage Economics`) internal subheads intact as 1 article. On the synthetic 4-brief PDF, local Docling now outputs **`4` isolated briefs** (`Before=1 -> After=4`). Note: `Pioneer English Delhi 10-11.pdf` (12p) was scanned for dedicated `SHORTS`/`IN BRIEF`/`DIGEST` banners (`0` banner columns present in Pioneer).

### Fix S2.2 (#5) — Canonical newsroom category end-to-end, Qdrant payload indexes, and `reindex-qdrant` CLI
- **Commit**: `3c0867f` — `fix(retrieval,ingestion): preserve canonical category end-to-end with Qdrant payload indexes and reindex-qdrant CLI [Stage 2.2, #5]`
- **Files**: `backend/app/cli.py`, `backend/pyproject.toml`, `backend/app/core/metrics.py`, `backend/app/ingestion/classifier.py`, `backend/app/models/article.py`, `backend/app/storage/qdrant_store.py`, `backend/app/ingestion/embedder.py`, `backend/app/ingestion/metadata_extractor.py`, `backend/app/ingestion/tasks.py`, `backend/app/ingestion/page_reingestion.py`, `scripts/reindex_embeddings.py`, `backend/app/storage/mysql_fulltext.py`, `backend/app/retrieval/hybrid_search.py`, `backend/app/retrieval/sql_analytics.py`, `backend/app/agent/sql_formatters.py`, `backend/app/api/routers/articles.py`, `backend/app/agent/extractor.py`, `backend/app/agent/decision_layer.py`, `backend/app/agent/planner.py`, `backend/tests_v2/unit/test_canonical_category_pipeline.py`, `backend/tests_v2/integration/test_reindex_qdrant_backfill.py`, `backend/tests_v2/integration/test_canonical_category_e2e.py`
- **Tests**: `tests_v2/unit/test_canonical_category_pipeline.py` (`5 / 5`, `offline`), `tests_v2/integration/test_reindex_qdrant_backfill.py` (`1 / 1`, `live`), `tests_v2/integration/test_canonical_category_e2e.py` (`1 / 1`, `live`), full backend suite **`149 / 149 PASSED`** (`60.48s`), frontend **`14 / 14 PASSED`** (`111.59ms`).
- **Before -> After**:
  - **Before**: `ArticleClassifier` overwrote `section` with `"Front Page"` on Page 1; `QdrantStore` and `ArticleEmbedder` omitted `category`, `author`, `location`, `newspaper_id`, and `is_front_page` payloads and payload indexes; `MySQLFullTextSearch` and `HybridSearchEngine` could not filter by canonical `category`; `SQLAnalyticsEngine` lacked `category_filter` on `count_articles` and joined no `ArticleCategory` on `get_topic_distribution`; `QueryExtractor` hardcoded `_SECTION_PATTERNS`; `"sort by sports section"` failed to route to SQL catalog filtering; and no zero-reembedding `reindex-qdrant` CLI existed.
  - **After**: Removed `"Front Page"` section overwrites in favor of `is_front_page` + disagreement/low-confidence Prometheus metrics and warnings; added `Article.is_front_page`, Qdrant `KEYWORD`/`INTEGER`/`BOOL` payload indexes and full metadata payloads in ingestion & `scripts/reindex_embeddings.py`; implemented `backfill_qdrant_payloads` and `reindex-qdrant` CLI (production run queued in `docs/LIVE_VERIFICATION.md`); wired canonical category filtering across `MySQLFullTextSearch`, `HybridSearchEngine`, `SQLAnalyticsEngine`, `QueryExtractor` (`category_aliases.yaml`), and `QueryPlanner` (`"sort by sports section"` -> `article_catalog` + `category_filter="Sports"`).

### Fix S2.3 (#3) — Photo and chart binding spatial priority, ad exclusion, 1-to-1 caption lock, and printed caption hints
- **Commit**: `208a159` — `fix(ingestion): restrict photo lexical binding to close spatial candidates and lock 1-to-1 captions [Stage 2.3, #3]`
- **Files**: `backend/app/ingestion/detector.py`, `backend/app/ingestion/layout/segmenter.py`, `backend/app/ingestion/layout/slugs.py`, `backend/app/ingestion/media_extractor.py`, `backend/app/ingestion/page_reingestion.py`, `backend/app/ingestion/parsers/docling.py`, `backend/app/ingestion/tasks.py`, `backend/tests_v2/unit/test_stage2_binding_details.py`
- **Tests**: `tests_v2/unit/test_stage2_binding_details.py` (`7 / 7` passed, `offline`), `tests_v2/regression/test_verified_regressions.py` (`9 / 9` passed, `offline`), full suite **`156 / 156 PASSED`** (`34.09s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: In `MediaExtractor.resolve_photo_article_binding`, caption lexical tokens directly boosted distant candidates across the page (`+0.60`), allowing a story 500px away with 3 shared words to steal photo bindings from adjacent articles; in `DoclingLayoutParser.extract_page_media_items`, a naive greedy per-photo caption loop without tracking assigned captions allowed a single caption to bind to multiple pictures; `tasks.py` and `page_reingestion.py` populated `article_envelopes` with advertisement containers; inline advertisements in Docling set `active_page_section = "Advertisement"`, corrupting section labels for subsequent articles; `extract_and_store_all_photos_single_pass` prioritized verbose VLM descriptions over printed caption hints; and short mixed editorial/ad pages were falsely classified as whole-page ads.
  - **After**: Restricted caption lexical matching in `resolve_photo_article_binding` strictly as a tie-breaker among close spatial candidates (`close_margin` / `min_dist <= 100px`), preventing distant candidates from stealing adjacent photo bindings; implemented 1-to-1 bipartite greedy caption assignment in Docling; excluded advertisement containers from `article_envelopes` in both initial and page re-ingestion pipelines; prevented inline ads from mutating `active_page_section`; prioritized printed caption hints for binding resolution; and required `ad_score >= 5.0` on pages containing editorial markers before declaring an entire page an advertisement.

### Fix S2.4 — Scope non-coverage to completed issues only, track `no_issue_uploaded`, and format explicitly
- **Commit**: `406410d` — `fix(retrieval): scope non-coverage to completed issues and track no_issue_uploaded [Stage 2.4]`
- **Files**: `backend/app/retrieval/coverage_analyzer.py`, `backend/app/retrieval/formatters.py`, `backend/tests_v2/unit/test_stage2_coverage_scoping.py`
- **Tests**: `tests_v2/unit/test_stage2_coverage_scoping.py` (`4 / 4` passed, `offline`), full suite **`160 / 160 PASSED`** (`33.87s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `CoverageAnalyzer.analyze_newspaper_coverage` returned `status=CoverageStatus.PROCESSING_ERROR` with `"No newspaper issue or edition found in archive for targeted date window."` whenever no issues existed in the window; `generate_coverage_matrix` inner-joined `Issue` on the date filter, dropping any newspaper without an issue from the audit entirely; and `format_coverage_matrix_snippet` lacked separate formatting for newspapers with no issue uploaded.
  - **After**: Added `CoverageStatus.NO_ISSUE` (with `CoverageStatus.NO_ISSUE_UPLOADED` alias); when no issues exist in the targeted window, `analyze_newspaper_coverage` returns `status=CoverageStatus.NO_ISSUE`, `confidence=0.0`, and `audit_notes="No newspaper issue uploaded in this date window."`; `CoverageStatus.NOT_FOUND` (confirmed omission) is strictly scoped to newspapers with `completed` issues; `generate_coverage_matrix` selects all audited newspapers (or matching `newspaper_name`), incrementing `matrix.no_issue_count` and populating `matrix.no_issue_uploaded`; and `format_coverage_matrix_snippet` formats `• Newspapers with no issue uploaded in this window: <newspapers>` alongside `• <pub>: [NO_ISSUE]` in the report.

### Fix S2.5 — Extract Docling continuation and teaser jump metadata and rank multi-page assembly candidates
- **Commit**: `6173dd2` — `fix(ingestion): extract jump and teaser metadata in Docling and rank continuation candidates [Stage 2.5]`
- **Files**: `backend/app/ingestion/layout/__init__.py`, `backend/app/ingestion/layout/segmenter.py`, `backend/app/ingestion/parsers/docling.py`, `backend/tests_v2/unit/test_stage2_docling_continuation_stitching.py`
- **Tests**: `tests_v2/unit/test_stage2_docling_continuation_stitching.py` (`4 / 4` passed, `offline`), full suite **`164 / 164 PASSED`** (`28.22s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `DoclingLayoutParser.assemble_articles` never scanned for jump links, leaving `jump_to_page`, `jump_from_page`, and `is_teaser` as `None` on all parsed `SegmentedArticle` objects; `CrossPageAssembler` was unable to perform explicit page linking or teaser stitching for Docling-parsed articles and blindly evaluated candidates on the continuation page in physical encounter order; and `is_top_banner` in Docling treated any headline containing words like `"national"` at `y < 0.18h` as a page section banner, discarding the article headline.
  - **After**: Wired `JUMP_OUT_REGEX`, `JUMP_IN_REGEX`, and `TEASER_REGEX` into `DoclingLayoutParser.assemble_articles` (`_flush_current_article`); guarded `is_top_banner` with `HEADLINE_ACTION_VERBS` and exact token/length checks to prevent real article headlines from being hijacked as section banners; added candidate ranking in `CrossPageAssembler.assemble_issue_articles` prioritizing explicit page links (`cand.jump_from_page == current_source_page`) and physical continuation markers over unlinked candidates; and verified end-to-end multi-page article stitching and negative false-merge protection.

### Fix S2.6 — Invalidate query cache on non-date issue edits and synchronize Qdrant payloads
- **Commit**: `8601da3` — `fix(api): invalidate query cache on non-date issue edits and sync Qdrant payload [Stage 2.6]`
- **Files**: `backend/app/api/routers/newspapers.py`, `backend/tests_v2/fakes/__init__.py`, `backend/tests_v2/integration/test_live_services_integration.py`, `backend/tests_v2/unit/test_stage2_query_cache_invalidation.py`
- **Tests**: `tests_v2/unit/test_stage2_query_cache_invalidation.py` (`3 / 3` passed, `offline`), `tests_v2/integration/test_live_services_integration.py` (`1 / 1` live Redis probe passed, `live`), full suite **`167 / 167 PASSED`** (`29.29s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `patch_issue` in `newspapers.py` only evicted the Redis cache when `date_changed and new_date_obj` was True. Editing an issue's `edition`, `language`, or `newspaper_id` skipped cache eviction entirely, leaving stale timelines and search responses cached; furthermore, reassigning `newspaper_id` failed to update the `newspaper_id` payload field in Qdrant points for that issue.
  - **After**: Tracked `metadata_changed` across all updated fields (`issue_date`, `edition`, `language`, `newspaper_id`); updated Qdrant payload with `newspaper_id` whenever reassigned; and evicted the entire query cache via `cache.clear_all()` on any metadata change, verified with both isolated unit mocks and a live Redis integration probe.

### Fix S2.7 — Fallback MySQL FULLTEXT short acronym tokens across headline and body with word boundaries
- **Commit**: `d5d9566` — `fix(storage): fallback FULLTEXT short tokens across headline and body with word boundaries [Stage 2.7]`
- **Files**: `backend/app/storage/mysql_fulltext.py`, `backend/tests_v2/integration/test_mysql_fulltext_short_tokens.py`
- **Tests**: `tests_v2/integration/test_mysql_fulltext_short_tokens.py` (`1 / 1` passed in `0.16s`, `live`), full suite **`168 / 168 PASSED`** (`31.70s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: MySQL InnoDB FULLTEXT by default ignores tokens with length <= 3 (or <= 2 depending on `innodb_ft_min_token_size`) such as `AI`, `UN`, `RBI`, `SBI`, `TCS`, `G20`, returning 0 hits. The prior fallback only searched `a.headline LIKE :like_pat`, completely failing when short tokens appeared only in `a.full_text` (e.g. `MUMBAI: The RBI decided...`). Furthermore, naive `LIKE '%AI%'` or `LIKE '%UN%'` in case-insensitive collation matches common English words (`train`, `said`, `against`, `claim`, `under`, `rain`), creating catastrophic false positives.
  - **After**: Implemented word-bounded fallback using `REGEXP '(?i)\\bTOKEN\\b'` for short tokens (`len <= 3`) and parameterized LIKE for multi-character phrases across BOTH `a.headline` AND `a.full_text`. Added scoring bonuses (`CASE ... THEN 3.0/2.0 ELSE 1.0 END`) prioritizing headline matches. Verified on live MySQL with real acronym queries (`RBI`, `SBI`, `TCS`, `G20`, `AI`, `UN`) where tokens exist strictly in article bodies, and verified negative isolation preventing false-positive matches on words like `train`, `said`, or `under`.

### Fix S2.8 — Enable AsyncQdrantClient injection and verify non-blocking concurrency under parallel load
- **Commit**: `e4ee22a` — `fix(storage): enable client injection and verify AsyncQdrantClient non-blocking concurrency [Stage 2.8]`
- **Files**: `backend/app/storage/qdrant_store.py`, `backend/tests_v2/unit/test_stage2_async_qdrant_concurrency.py`
- **Tests**: `tests_v2/unit/test_stage2_async_qdrant_concurrency.py` (`4 / 4` passed, `offline` & `live`), full suite **`172 / 172 PASSED`** (`33.05s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `QdrantStore.__init__` lacked an explicit `client` injection parameter (forcing tests to monkeypatch `store._client`), and the test suite lacked automated verification that parallel `search` / `upsert` coroutines yield cooperatively to the asyncio event loop without starvation.
  - **After**: Added optional `client: AsyncQdrantClient | None = None` to `QdrantStore.__init__` for clean dependency injection; implemented cooperative event-loop ticker benchmarks proving that 20 concurrent Qdrant searches do not starve event-loop heartbeats; verified deadlock-free concurrent interleaving of upsert and search workers; and verified non-blocking execution against live server Qdrant with real network I/O.

### Fix S2.9 — Rebudget prompt context dynamically per provider in failover cascade and sanitize injection delimiters
- **Commit**: `beb9e53` — `fix(agent): rebudget prompt context dynamically per provider and sanitize injection delimiters [Stage 2.9]`
- **Files**: `backend/app/agent/prompt_context.py`, `backend/app/agent/synthesizer.py`, `backend/tests_v2/unit/test_stage2_failover_budgeting_and_prompt_injection.py`
- **Tests**: `tests_v2/unit/test_stage2_failover_budgeting_and_prompt_injection.py` (`3 / 3` passed, `offline`), full suite **`175 / 175 PASSED`** (`24.93s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `synthesizer.py` pre-compiled `messages = self._prepare_messages(...)` once outside the provider candidate loop using static defaults. When a large-context primary provider failed and the system fell back to a smaller-context provider (e.g. 8k context Ollama or edge models), the candidate received an oversized prompt causing context overflow errors. Furthermore, `prompt_context.py` interpolated raw article headlines, snippets, captions, and texts without neutralizing fake excerpt boundaries (`--- ARCHIVE EVIDENCE EXCERPT [N] ---`), closing XML tags (`</evidence>`, `<system>`), or chat template tokens (`[INST]`, `<|im_start|>`).
  - **After**: Implemented `sanitize_prompt_injection` in `prompt_context.py`, neutralizing excerpt boundary spoofing, XML/HTML control tags, special chat control tokens, and triple-backtick markdown escapes across all untrusted evidence fields; added `max_context_tokens` budgeting to `build_evidence_context` and `_prepare_messages`; dynamically recalculated `evidence_token_budget` inside the `synthesizer.py` provider cascade loop for each candidate provider (`ctx_window - effective_max_tokens - overhead`), ensuring fallback providers receive properly sized prompts; verified via unit tests with adversarial injected payloads and multi-provider failover context re-budgeting.

### Fix S2.10 — Restore FolioDetector, eliminate ORM schema drift with migration 002, and support dual citations
- **Commit**: `8eff3e0` — `fix(ingestion,models): restore FolioDetector, add printed_page_number ORM columns, and support dual citations [Stage 2.10]`
- **Files**: `backend/app/agent/citation_resolver.py`, `backend/app/agent/state.py`, `backend/app/ingestion/folio_detector.py`, `backend/app/ingestion/metadata.py`, `backend/app/ingestion/page_reingestion.py`, `backend/app/ingestion/tasks.py`, `backend/app/models/article.py`, `backend/app/models/newspaper.py`, `backend/tests_v2/unit/test_stage2_folio_and_schema_drift.py`
- **Tests**: `tests_v2/unit/test_stage2_folio_and_schema_drift.py` (`15 / 15` passed in `0.28s`, `offline`), full suite **`193 / 193 PASSED`** (`26.81s` backend; `14 / 14` frontend).
- **Before -> After**:
  - **Before**: `FolioDetector` was a stub returning dummy `str(page_number)`. Alembic migration `002_add_printed_page_and_ad_flags.py` had added `printed_page_number` to `pages` and `article_pages` tables, but the SQLAlchemy ORM models `Page` and `ArticlePage` omitted the field, causing silent schema drift. Furthermore, `AgentCitation` lacked `printed_page_number` and `dual_citation` attributes, preventing the agent and UI from resolving dual citations when physical broadsheet printed pages differed from PDF indices (such as promotional wrap jackets where PDF Page 5 is printed broadsheet Page 1).
  - **After**: Restored complete spatial `FolioDetector` using relative Y-axis coordinate zone filtering (top 8% header strip, bottom 5% footer strip), date/metadata/price stripping, section folio parsing (`B-4`), DPI coordinate auto-scale detection, "Cover/Ad Wrap" fallback, and sequential extrapolation; declared `printed_page_number: Mapped[str | None] = mapped_column(String(50), nullable=True)` on both `Page` and `ArticlePage` ORM models; updated `tasks.py` and `page_reingestion.py` to extract and persist `printed_page_number`; added `printed_page_number` and `dual_citation` to `AgentCitation`; updated `make_citation` and `resolve_authoritative_citations` to format dual citations (`Page 5 (Printed: 1)`, `Page 1 (Cover/Ad Wrap)`) when printed folios differ from PDF pages while preserving single-integer citations when identical; verified via 15 unit tests covering spatial extraction, date stripping, extrapolation, schema drift elimination, and dual citation resolution.

### Fix S2.11 — Dedicated `needs_review` boolean column, Alembic migration 005, and consumer unification
- **Commit**: `329ce4b` — `fix(models,api,ui): add dedicated needs_review boolean column, migration 005, and consumers [Stage 2.11]`
- **Files**: `backend/alembic/versions/005_add_needs_review_boolean_to_issues.py`, `backend/app/agent/archive_context.py`, `backend/app/api/routers/newspapers.py`, `backend/app/ingestion/intake.py`, `backend/app/ingestion/tasks.py`, `backend/app/models/newspaper.py`, `backend/app/retrieval/coverage_analyzer.py`, `backend/app/retrieval/sql_analytics.py`, `backend/tests_v2/unit/test_stage2_needs_review_column.py`, `docs/LIVE_VERIFICATION.md`, `frontend/src/__tests__/frontend_contracts.test.mjs`, `frontend/src/components/ArchiveExplorer.jsx`, `frontend/src/components/UploadTrigger.jsx`
- **Tests**: `tests_v2/unit/test_stage2_needs_review_column.py` (`6 / 6` passed, `offline`), `frontend_contracts.test.mjs` (`16 / 16` passed in `114ms`), full suite **`196 / 196 PASSED`** (`28.83s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: `Issue` model had no dedicated `needs_review` column. Intake and ingestion tasks set `issue.needs_review` with `# type: ignore[attr-defined]`. Ingestion completed issues needing review had their `ingestion_status` either set to `"needs_review"` (breaking consumers that checked `ingestion_status.in_(("completed", "indexed", "ready"))` like `ArchiveContext`, `CoverageAnalyzer`, and `SQLAnalyticsEngine`) or left untracked. In the frontend, `ArchiveExplorer` could not filter by review status, and `UploadTrigger` did not flag review items.
  - **After**: Added `needs_review: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"), nullable=False)` to `Issue` ORM; created Alembic migration `005_add_needs_review_boolean_to_issues.py` (executed on `newslens_test`, queued for production); preserved `ingestion_status="completed"` while tracking `needs_review=True`; updated `ArchiveContext`, `CoverageAnalyzer`, and `SQLAnalyticsEngine` to support legacy `needs_review` rows; exposed `needs_review` across all `newspapers.py` endpoints including `patch_issue`; added `NEEDS_REVIEW` filter and review warning badges in `ArchiveExplorer.jsx`; updated `UploadTrigger.jsx` to display review status; verified test-first via backend unit tests and frontend contract tests.

### Fix S2.12 — Preserve short topics in comparative rewrites, route empty topics by prominence, and preserve relevant later chunks in RRF
- **Commit**: `6ca82e5` — `fix(retrieval,agent): preserve short topics in comparative rewrites and prioritize relevant later chunks [Stage 2.12]`
- **Files**: `backend/app/agent/plan_enforcer.py`, `backend/app/retrieval/hybrid_search.py`, `backend/app/retrieval/reranker.py`, `backend/tests_v2/unit/test_stage2_comparison_rewrite_and_rrf_chunks.py`
- **Tests**: `tests_v2/unit/test_stage2_comparison_rewrite_and_rrf_chunks.py` (`6 / 6` passed, `offline`), full suite **`202 / 202 PASSED`** (`27.44s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: `plan_enforcer.py` used a brittle regex for comparative query rewriting that required literal words like `newspapers|broadsheets` immediately after `compare`, causing named publication comparisons like `"Compare coverage between The Pioneer and Hindustan Times on AI"` to fail topic extraction or drop short topics like `AI`, `G20`, `5G`, `UN`, or `RBI`. When a comparative query had no topic (e.g. `"Compare The Pioneer and Hindustan Times"`), the query was rewritten to `"top lead stories front page headlines news"` but cross-encoder and heuristic rerankers scored candidates on keyword overlap with the synthetic phrase rather than newspaper hierarchy / prominence. Additionally, in `hybrid_search.py`, chunk snippets for multi-chunk articles were chosen from `score_info["chunks"][:2]` in arbitrary retrieval order without scoring, discarding highly relevant later chunks (e.g., chunk 2 or 3) of long articles in favor of arbitrary introductory chunks.
  - **After**: Refactored `plan_enforcer.py` topic extraction to strip comparative verbs, named publications, and conjunctions while explicitly preserving short acronyms and tokens (`AI`, `G20`, `5G`, `UN`, `RBI`); flagged empty-topic comparisons with `is_empty_topic=True` and assigned `order_by="prominence_score"`; updated `reranker.py` (`HeuristicReranker` and `CrossEncoderReranker`) to detect empty-topic / generic lead queries and route them to `prominence_score` weighted ranking; updated `hybrid_search.py` to attach `_relevance_score` to vector search hits and sort chunks in `exact_match_snippet` by relevance score descending so highly relevant later chunks of long articles are guaranteed preservation; verified via 6 comprehensive unit tests.

### Fix S2.13 — Unify answerer, synthesizer, and query_condenser task bindings and deduplicate prod config
- **Commit**: `e9daef7` — `fix(config,providers): unify answerer/synthesizer/query_condenser task bindings and deduplicate prod config [Stage 2.13]`
- **Files**: `backend/app/agent/answer_verifier.py`, `backend/app/core/config.py`, `backend/app/providers/registry.py`, `model_config.yaml`, `backend/tests_v2/unit/test_stage2_task_bindings_and_config.py`
- **Tests**: `tests_v2/unit/test_stage2_task_bindings_and_config.py` (`9 / 9` passed, `offline`), full suite **`211 / 211 PASSED`** (`27.03s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: `config.py:DEFAULT_TASK_BINDINGS` defined `"answerer"` only, omitting `"synthesizer"` and `"query_condenser"`. When components requested `"synthesizer"` (such as `answer_verifier.py:119` fallback keys or `synthesizer.py`), `ModelConfig.get_provider_for_task` raised `ValueError("No task binding found for task: 'synthesizer'")`. If `model_config.prod.yaml` bound `"synthesizer"`, `registry.py:get_chat_provider(None)` failed because it requested `"answerer"`. In addition, `model_config.prod.yaml` existed at both the repository root and `backend/model_config.prod.yaml`, creating potential drift across Docker builds (`context: ./backend`) and local execution.
  - **After**: Added `get_binding_for_task` to `ModelConfig` providing bidirectional aliasing between `"answerer"` and `"synthesizer"`, plus fallback resolution for `"query_condenser"` (`query_planner` -> `synthesizer`/`answerer`); included `"synthesizer"` and `"query_condenser"` in `DEFAULT_TASK_BINDINGS` and `model_config.yaml`; updated `ModelRegistry` constructor to accept optional `model_config` injection and handle aliased bindings transparently in both standard and `scoped_task_bindings` contexts; updated `AnswerVerifier` fallback keys to `("query_planner", "synthesizer", "answerer")`; updated `Settings.load_model_config` candidate paths to check `root / "backend" / "model_config.prod.yaml"` and `Path.cwd() / "backend" / "model_config.prod.yaml"`; verified via 9 unit tests that root and backend prod YAMLs remain identical and all task bindings resolve interchangeably.

### Fix S2.14 — Extract `AgentWorkflow.run_stream` SSE generator and shared single-page ingestion helpers
- **Commit**: `7bd3050` — `refactor(api,ingestion): extract AgentWorkflow.run_stream and shared single-page pipeline [Stage 2.14]`
- **Files**: `backend/app/agent/graph.py`, `backend/app/api/routers/query.py`, `backend/app/ingestion/single_page_pipeline.py`, `backend/app/ingestion/page_reingestion.py`, `backend/app/ingestion/tasks.py`, `backend/tests_v2/unit/test_stage2_streaming_and_single_page_pipeline.py`
- **Tests**: `tests_v2/unit/test_stage2_streaming_and_single_page_pipeline.py` (`6 / 6` passed, `offline`), full suite **`217 / 217 PASSED`** (`23.02s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: `query.py:stream_query` contained over 500 lines of complex streaming orchestration logic duplicated from `AgentWorkflow.run()`, manually iterating stages, LLM token streaming chunks, Redis caching, answer verification, and metric reporting within the HTTP handler instead of encapsulating it within `AgentWorkflow`. In parallel, single-page chunking, visual markup, and storage invariant validation were duplicated across `tasks.py:run_ingestion_pipeline` and `page_reingestion.py:reingest_page` without a shared verification check to ensure relational consistency (such as zero chunks on ad articles and non-empty headlines on editorial items).
  - **After**: Extracted `AgentWorkflow.run_stream()` as a first-class async generator yielding standard `(event_name, event_data)` tuples across ambiguity handling, Redis cache hits, real-time stage progression, token deltas, verified citations, and execution completion; reduced `query.py:stream_query` to a clean, thin SSE wrapper serializing events to `text/event-stream`; created `app/ingestion/single_page_pipeline.py` consolidating `annotate_article_visual_text`, `build_page_chunks_and_visuals`, and `verify_page_storage_invariants`; wired shared chunking and invariant verification into `tasks.py` and `page_reingestion.py`; verified contract compatibility with 6 new unit tests and all existing component/regression tests.

---

## 2026-11-13 — Phase 3 Stage 3: Contracted New Capabilities (`autopilot/p3-stage3`)

### Feature S3.1 — Chunk-quality gate and `/api/analytics/chunk-quality` endpoint
- **Commit**: `8d429ef` — `feat(evaluation,api): add chunk-quality gate and /api/analytics/chunk-quality endpoint [Stage 3.1]`
- **Files**: `backend/app/core/config.py`, `backend/app/evaluation/chunk_quality.py`, `backend/app/api/routers/analytics.py`, `backend/app/api/main.py`, `backend/app/ingestion/tasks.py`, `backend/app/ingestion/page_reingestion.py`, `backend/tests_v2/unit/test_chunk_quality_gate.py`
- **Tests**: `tests_v2/unit/test_chunk_quality_gate.py` (`6 / 6` passed, `offline`), full suite **`223 / 223 PASSED`** (`26.06s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: Ingestion chunked text into paragraph slices without quality or boundary diagnostics. Garbage OCR tokens, stubs (<20 words), oversized blocks (>800 words), near-duplicate content from broken column layouts, and sentences sheared mid-clause were indexed into Qdrant and MySQL without inspection, polluting retrieval rankings and LLM context windows. No API endpoint existed to audit chunk health or flag poor-quality broadsheet issues.
  - **After**: Implemented `ChunkQualityGate` (`app/evaluation/chunk_quality.py`) evaluating min/max word counts, sentence start/end boundary integrity, pairwise Jaccard duplicate detection (>0.85), OCR noise scoring (unprintable/replacement Unicode, consonant runs, digit-letter interleaving), and composite quality scores (`pass`/`warn`/`reject`); integrated the quality gate into full issue ingestion (`tasks.py`) and single-page reingestion (`page_reingestion.py`) to trigger `issue.needs_review=True` and log structured warnings whenever average issue quality drops below `CHUNK_QUALITY_REVIEW_THRESHOLD` (`0.60`); created `GET /api/analytics/chunk-quality?issue_id=...` in `analytics.py` returning aggregate and per-chunk metrics; verified via 6 comprehensive unit and contract tests.

### Feature S3.2 — Minimal events clustering, analytics API endpoints, and planner routing
- **Commit**: `15e212e` — `feat(analytics,agent): add minimal events clustering and planner routing [Stage 3.2]`
- **Files**: `backend/app/analytics/__init__.py`, `backend/app/analytics/event_clustering.py`, `backend/app/api/routers/analytics.py`, `backend/app/agent/decision_layer.py`, `backend/app/agent/plan_enforcer.py`, `backend/app/agent/planner.py`, `backend/tests_v2/unit/test_events_clustering.py`
- **Tests**: `tests_v2/unit/test_events_clustering.py` (`6 / 6` passed, `offline`), full suite **`229 / 229 PASSED`** (`33.02s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: NewsLens-AI had relational schemas for `Event` and `ArticleEvent` in `app/models/entity.py`, but lacked an offline clustering service to group cross-newspaper reporting on the same real-world events. Multi-newspaper queries asking about "major events" or "common stories across newspapers" either fell back to generic issue summaries or failed to route to cross-newspaper comparative analysis. No REST API endpoints existed to query clustered events or identify stories covered across multiple broadsheet publications.
  - **After**: Built `app/analytics/event_clustering.py` implementing entity- and topic-overlap clustering within a strict 2-day temporal window, ranking top events by newspaper diversity and article count, and querying common events published across 2 or more distinct newspapers; exposed `GET /api/analytics/events/top`, `GET /api/analytics/events/common`, and `POST /api/analytics/events/cluster` in `app/api/routers/analytics.py`; updated `ToolDecisionPolicy` (`decision_layer.py`) to identify shared event queries and assign `intent="shared_coverage"`, `archetype="cross_newspaper_comparison"`; updated `plan_enforcer.py` and `planner.py` to route shared stories queries to `sql_analytics` with `analysis_type="shared_coverage"` and prevent overriding comparative analysis types; verified via 6 comprehensive unit and contract tests.

---

## 2026-11-13 — Phase 3 Stage 4: Hardening & Comprehensive Verification (`autopilot/p3-stage4`)

### Feature S4.1 — Shared storage invariants checker and CLI
- **Commit**: `8199cb8` — `feat(storage,ingestion): add shared storage invariants checker and CLI [Stage 4.1]`
- **Files**: `backend/app/storage/invariants.py`, `backend/app/storage/qdrant_store.py`, `backend/app/ingestion/tasks.py`, `backend/app/ingestion/page_reingestion.py`, `backend/scripts/check_storage_invariants.py`, `backend/tests_v2/integration/test_storage_invariants.py`
- **Tests**: `tests_v2/integration/test_storage_invariants.py` (`3 / 3` passed, `live` MySQL/Qdrant/MinIO), full suite **`232 / 232 PASSED`** (`44.77s` backend; `16 / 16` frontend).
- **Before -> After**:
  - **Before**: Invariants across the three primary storage tiers (MySQL, Qdrant, MinIO) were only verified piecemeal on the single-page SQL level. No shared cross-tier invariant checker existed to verify that every non-ad article has chunks and vector points, ads have zero chunks/points, all photo/table records have reachable objects in MinIO with valid bounding boxes, and no orphan vector points exist referencing non-existent articles or mismatched issues.
  - **After**: Implemented `verify_storage_invariants(db, qdrant, minio, issue_id)` in `app/storage/invariants.py` producing a structured `InvariantReport` checking non-ad and ad chunk/vector parity, photo/table MinIO reachability and bbox geometry, and Qdrant orphan points; hooked invariant verification into full issue ingestion (`tasks.py`) and single-page reingestion (`page_reingestion.py`); added `QdrantStore.scroll()` for filtered point enumeration; built standalone CLI tool `scripts/check_storage_invariants.py` supporting `--issue-id N` and `--all`; verified against live isolated `_test` stores with 3 integration tests covering compliance, violation detection, and CLI execution.










