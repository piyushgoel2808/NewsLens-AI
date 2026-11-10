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
- **After Phase 1.5 (`fix/audit-phase-1-5`)**: `667 passed, 1 skipped, 0 failed` under Python 3.14.7 (`+19` new regression tests across Phases 1 and 1.5).
