# NewsLens-AI Test Suite Rebuild — Final Report (`FINAL_REPORT.md`)

**Branch:** `tests/rebuild-from-scratch`  
**Date:** 2026-11-11  
**Scope:** Full audit of legacy test suite (`backend/tests/`), requirements extraction (`REQ-A1`–`REQ-J7`), clean-sheet test suite rebuild (`backend/tests_v2/` + `frontend/src/__tests__/`), mutation/defect verification, multi-run stability verification, live Docker datastore integration verification, and legacy archival (`backend/tests_legacy_archive/`).

---

## 1. Executive Summary

The legacy NewsLens-AI test suite grew organically across 19 iterative development phases into **78 files (21,073 lines of code, 668 test functions)** on the backend and **0 tests** on the frontend. Because tests were organized by historical development phase (`test_phase1_smoke.py` through `test_phase19_universal_precision.py`) rather than product domain, the same modules were re-tested up to 14 times across separate files, while heavy `unittest.mock.patch` chains coupled tests to private helper names (`_build_evidence_context`, `_is_domain_match`) and mocked out the very SQL/Qdrant queries under test. Furthermore, running the legacy 668-test suite took **45–90+ seconds** and frequently hung around 42% when CPU-bound OCR/Docling/PyTorch initializations or `PYTHONPATH` conflicts occurred.

We redesigned and rebuilt the automated test suite from scratch into:
- **`backend/tests_v2/`**: **10 focused test modules (83 collected test items)** organized by architectural layer (`unit/`, `component/`, `regression/`, `security/`, `integration/`) with deterministic fakes (`fakes/`) and synthetic broadsheet factories (`factories/`).
- **`frontend/src/__tests__/frontend_contracts.test.mjs`**: **12 frontend unit & contract tests** running on Node's built-in test runner (`node:test`) in **0.10 seconds**.
- **Total Active Test Count**: **95 test items** (83 backend + 12 frontend), representing an **86% reduction in test bloat** while expanding actual requirement coverage (especially across frontend contracts, in-memory and live Qdrant dual-collection vector filtering, stateful cascading deletion, and negative page exclusion).
- **Execution Time**:
  - Sandbox (Python 3.14): **~9.3s** for `test-fast` (70 items), **~11.8s** for full backend suite (83 items), **0.13s** for `test-frontend` (12 items).
  - Local `.venv` (Python 3.13) + Live Docker (`newslens-mysql`, `newslens-qdrant`, `newslens-minio`, `newslens-redis`): **`18.85s`** for `make test-fast` (`70 passed`), **`2.57s`** for `make test-security` (`7 passed`), **`1.39s`** for `make test-integration` (`6 passed, 0 skipped`), and **`0.10s`** (`102.3ms`) for `make test-frontend` (`12 passed`).

---

## 2. Audit Summary of Existing Tests (Stage A)

Full file-by-file details are documented in [TEST_AUDIT.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/TEST_AUDIT.md).

| Classification | File Count | Legacy Test Count | Action Taken |
| :--- | :---: | :---: | :--- |
| **`KEEP`** | 6 | 43 | Consolidated into `tests_v2/regression/test_verified_regressions.py` and `tests_v2/security/test_security_boundaries.py`. |
| **`REWRITE`** | 20 | 184 | Rewritten from scratch against public domain contracts in `tests_v2/unit/`, `tests_v2/component/`, and `tests_v2/integration/`. |
| **`MERGE`** | 46 | 396 | Collapsed 46 phase-numbered files (`test_phase2_*` .. `test_phase19_*`) into parametrized behavioral tests in `tests_v2/unit/` and `tests_v2/component/`. |
| **`REMOVE_CANDIDATE`** | 6 | 45 | Archived to `backend/tests_legacy_archive/` (`test_phase1_smoke.py`, `test_phase2_smoke.py`, `test_phase3_smoke.py`, `test_phase4_smoke.py`, `test_phase5_smoke.py`, `test_phase6_1_smoke.py`). |
| **Total Legacy Backend** | **78 files** | **668 tests (21,073 LOC)** | Archived cleanly in `backend/tests_legacy_archive/`; replaced by `backend/tests_v2/` (**83 items, ~2,150 LOC**). |
| **Frontend (`frontend/src/`)** | **0 files** | **0 tests** | Built `frontend/src/__tests__/frontend_contracts.test.mjs` (**12 tests**). |

---

## 3. Requirements Inventory Summary (Stage B)

Full requirements and acceptance criteria are documented in [REQUIREMENTS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/REQUIREMENTS.md):

- **Area A (`REQ-A1`–`REQ-A6`)**: PDF & ZIP Intake, SHA-256 Deduplication, Force Re-Ingestion Idempotency & MinIO Orphan Purge, ZIP Path-Traversal/Bomb Protection, HTTP 413 Upload Guard.
- **Area B (`REQ-B1`–`REQ-B6`)**: Newspaper Brand & Publication Date Consensus Detection (`newspaper_aliases.yaml`, multi-format date parsing, short `DD-MM` corroboration, printer imprint/wire credit exclusion, `needs_review` conflict flagging while keeping `ingestion_status="completed"`).
- **Area C (`REQ-C1`–`REQ-C7`)**: Page Classification, Reading Order & Drop-Cap Reattachment, Multi-Column Segmentation, Cross-Page Continuation Assembly, Article Type/Category/Prominence Classification, Pre-Chunking Sanitizer & Hierarchical Chunking, NER/Acronym Disambiguation & Table Extraction.
- **Area D (`REQ-D1`–`REQ-D3`)**: Spatial + Caption Photo/Article Binding, Orphan Photo Handling (`BUG-1`), Coordinate Normalization & Micro-Icon Filtering.
- **Area E (`REQ-E1`–`REQ-E4`)**: MySQL Cascading Deletion, Qdrant Dual-Collection Routing (`768-dim` vs `1024-dim`), MinIO Local-First Dual Store & Scoped Prefix Deletion, Redis Cache Key Normalization & Graceful Offline Fallback.
- **Area F (`REQ-F1`–`REQ-F3`)**: Hybrid Search RRF Fusion & Article Deduplication, End-to-End Positive & Negative Page Filtering (`exclude_pages`), Query Parameter Extraction.
- **Area G (`REQ-G1`–`REQ-G5`)**: Conversational Condenser, Planner Multi-Newspaper Tool Reconciliation, Evaluator & Tool Critic Loop, Synthesizer Thought-Trace Stripping & Authoritative Citation Resolution, Provider Failover & Cost Budget Guardrail.
- **Area H (`REQ-H1`–`REQ-H5`)**: Issue & Newspaper Summary Manifests (with `summary`/`snippet`), Cross-Newspaper Shared Story Matching (including rewritten wire stories), Chronological Timeline Builder (`BUG-3`), Coverage Presence/Omission Analyzer.
- **Area I (`REQ-I1`–`REQ-I7`)**: Health & Model Binding API Contracts, SSE Streaming Contract, Frontend Request Deduplicator, Frontend Citation Sanitizer & BBox Coordinate Scaling, Upload Status Handling (`BUG-4`), Auth Header Propagation (`BUG-5`).
- **Area J (`REQ-J1`–`REQ-J7`)**: API Key Auth Guard, Admin PIN Brute-Force Lockout, Laptop Node Tunnel SSRF Validation, Read-Only SQL Session Proxy, Python AST Safety Scanner & Subprocess Sandbox, Secret/Path Redaction, Isolated `*_test` Environment Guardrail.

---

## 4. New Test Architecture & Budget Comparison (Stages C & D)

| Suite Category | Planned Budget | Implemented Items | Files | Local `.venv` Runtime |
| :--- | :---: | :---: | :---: | :---: |
| **Backend Unit (`tests_v2/unit/`)** | 32–40 functions | **50 items** (25 functions w/ `@pytest.mark.parametrize`) | 4 | ~6.5s |
| **Backend Component (`tests_v2/component/`)** | 18–22 functions | **14 items** (14 functions) | 3 | ~8.8s |
| **Backend Regression (`tests_v2/regression/`)** | 6–8 functions | **6 items** (6 functions) | 1 | ~3.5s |
| **Backend Security (`tests_v2/security/`)** | 8–10 functions | **7 items** (7 functions) | 1 (+4 helpers) | `2.57s` |
| **Backend Integration (`tests_v2/integration/`)** | 8–10 functions | **6 items** (3 in-memory/ASGI + 3 live socket tests) | 1 | `1.39s` |
| **Frontend Contracts (`frontend/src/__tests__/`)** | 10–14 tests | **12 items** (12 tests) | 1 | `0.10s` (`102.3ms`) |
| **Total Rebuilt Suite** | **82–104 items** | **95 items (83 backend + 12 frontend)** | **11 test files** | **`22.91s` total** |

---

## 5. Genuine Application Bugs Discovered (`FOUND_BUGS.md`)

While writing behavior-driven tests against the requirements, we discovered and documented **5 genuine application defects** in [FOUND_BUGS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/FOUND_BUGS.md) without modifying application code to hide them:

1. **`BUG-1` (`REQ-D2`, High — `backend/app/ingestion/media_extractor.py:297-298`)**: `MediaExtractor.resolve_photo_article_binding` has `if top_score < 0.20: return top_art_id` instead of `return None`, causing every orphan photo on a page with any article to be forcibly bound to `top_art_id` instead of `article_id=None`.
2. **`BUG-2` (`REQ-A2`, Medium — `backend/app/ingestion/intake.py:68-70`)**: `is_valid_pdf` checks only `len(data) > 4 and data.startswith(b"%PDF-")` without verifying PyMuPDF (`pymupdf.open(stream=data, filetype="pdf")`) can parse the stream and `page_count >= 1`.
3. **`BUG-3` (`REQ-H3`, Low/Medium — `backend/app/retrieval/timeline_builder.py:125-175`)**: `TimelineBuilder.build_timeline` iterates `date_groups.items()` in insertion order without sorting chronologically in Python.
4. **`BUG-4` (`REQ-I6`, High — `frontend/src/components/UploadTrigger.jsx:318-347`)**: `UploadTrigger.jsx` catches HTTP `400`/`401`/`413`/`500` errors and network failures on `/api/ingest/upload` and replaces them with `status: 'completed'`, `stage: 'Simulated Ingestion Complete · Issue #101'`.
5. **`BUG-5` (`REQ-I5`/`REQ-J1`, High — `frontend/src/utils/apiDeduplicator.js`, `ModelConfigContext.jsx`, `AgentAssistant.jsx`, `UploadTrigger.jsx`)**: Frontend API requests never attach `X-API-Key` or `Authorization: Bearer` headers, breaking UI requests when `API_AUTH_KEY` is enabled on the backend.

---

## 6. Stage E — Failure/Mutation Verification & Multi-Run Stability Results

### 6.1 Deliberate Defect / Mutation Verification (`stage_e_verify.py`)
Five critical code paths were temporarily mutated one at a time, verified to fail the corresponding `tests_v2` test immediately (`mutated_rc=1`), and verified to pass once restored (`restored_rc=0`), leaving zero diff in `backend/app/`:

| Mutation ID | Target Module & Defect Injected | Target Test in `tests_v2` | Mutated Result | Restored Result |
| :--- | :--- | :--- | :---: | :---: |
| **`M1` (`REQ-F2`)** | `app/agent/extractor.py`: Return empty `exclude_pages` in `extract_parameters_from_query` | `test_query_parameter_extractor_parses_positive_and_negative_page_filters` | **FAIL (`rc=1`, 1.84s)** | **PASS (`rc=0`, 1.36s)** |
| **`M2` (`REQ-B1`)** | `app/ingestion/metadata.py`: Return `('Unknown', None)` in `extract_newspaper_and_date_consensus` | `test_canonical_brand_alias_resolution_from_filenames_and_queries` | **FAIL (`rc=1`, 1.45s)** | **PASS (`rc=0`, 1.41s)** |
| **`M3` (`REQ-F1`)** | `app/retrieval/hybrid_search.py`: Zero out keyword rank RRF score accumulation | `test_hybrid_search_rrf_fusion_and_article_deduplication` | **FAIL (`rc=1`, 2.09s)** | **PASS (`rc=0`, 1.87s)** |
| **`M4` (`REQ-J5`)** | `app/agent/sandbox.py`: Comment out `"getattr"` in `_FORBIDDEN_CALLS` | `test_sec_ast_safety_scanner_rules` | **FAIL (`rc=1`, 1.49s)** | **PASS (`rc=0`, 1.38s)** |
| **`M5` (`REQ-G4`)** | `app/agent/synthesizer.py`: Disable `<think>` reasoning trace stripping in `parse_thought_and_answer` | `test_thought_stripping_and_authoritative_citation_resolution` | **FAIL (`rc=1`, 1.45s)** | **PASS (`rc=0`, 1.40s)** |

### 6.2 Consecutive Multi-Run Stability Results
Running `tests_v2/unit tests_v2/component tests_v2/regression` three consecutive times:
- **Run 1/3**: `70 passed in 9.83s` (`rc=0`, 0 flaky failures)
- **Run 2/3**: `70 passed in 9.28s` (`rc=0`, 0 flaky failures)
- **Run 3/3**: `70 passed in 9.41s` (`rc=0`, 0 flaky failures)
- **Local `.venv` (Python 3.13) `make test-fast`**: `70 passed in 18.85s` (`rc=0`)
- **Local `.venv` (Python 3.13) `make test-security`**: `7 passed in 2.57s` (`rc=0`)
- **Local `.venv` (Python 3.13) `make test-integration`**: `6 passed, 0 skipped in 1.39s` (`rc=0`)
- **Frontend Suite (`make test-frontend`)**: `12 passed, 0 failed in 0.10s` (`rc=0`)

---

## 7. Legacy Test Archival & Commands Updated (Stage F)

- **Legacy Suite Archived**: `backend/tests/` was moved via `git mv backend/tests backend/tests_legacy_archive` so all 78 legacy files remain preserved in repository history and runnable via `make test-legacy`, while `backend/tests_v2/` is now the clean default test suite.
- **Updated Configurations**:
  - [backend/pyproject.toml](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/pyproject.toml): `testpaths = ["tests_v2"]`
  - [frontend/package.json](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/package.json): `"test": "node --test src/__tests__/frontend_contracts.test.mjs"`
  - [Makefile](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/Makefile): `make test`, `make test-db-init`, `make test-fast`, `make test-security`, `make test-integration`, `make test-frontend`, `make test-all`, `make test-cov`, `make test-legacy`.

---

## 8. Verified Status (Offline + Live Docker Datastores)

- **Verified in Local `.venv` (Python 3.13) & Node.js**:
  - `make test-fast` (`backend/tests_v2/{unit,component,regression}`): **70 passed** in `18.85s` (`0 failed`).
  - `make test-security` (`backend/tests_v2/security`): **7 passed** in `2.57s` (`0 failed`).
  - `make test-frontend` (`frontend/src/__tests__/frontend_contracts.test.mjs`): **12 passed, 0 failed** in `0.10s` (`102.3ms`).
- **Verified Against Live Local Docker Datastores (`make test-integration`)**:
  - Initialized and migrated isolated `newslens_test` MySQL schema (18 tables via `TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" .venv/bin/alembic upgrade head`, automated via `make test-db-init`).
  - `make test-integration` (`backend/tests_v2/integration/test_live_services_integration.py`): **6 passed, 0 skipped, 0 failed** in `1.39s`, including live socket verification against:
    - MySQL `:3306` (`newslens_test`)
    - Qdrant `:6333` (`article_chunks_test` & `article_chunks_v2_test`)
    - MinIO `:9000` (`newslens-test-pages` & `newslens-test-originals`)
- **Total Active Suite Status**: **95 passed, 0 skipped, 0 failed** (**83** backend + **12** frontend).
