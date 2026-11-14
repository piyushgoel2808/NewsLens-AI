# NewsLens-AI Testing Guide

## 1. Overview & Architecture

The NewsLens-AI automated test suite replaced 78 legacy phase-numbered test files (21,073 LOC) with a clean, behavioral, domain-driven test architecture split across two lightweight layers:

1. **Backend (`backend/tests_v2/`)** — **266 collected test items** written against public domain contracts, organized by architectural layer:
   - **`unit/` (17 modules, 198 tests)**: Fast deterministic business logic tests using mock/fake boundaries (`FakeChatProvider`, `FakeEmbeddingProvider`, `FakeOCREngine`, `StatefulFakeSession`).
   - **`component/` (3 modules, 14 tests)**: Ingestion, media extraction, storage, and API routing interactions.
   - **`regression/` (3 modules, 43 tests)**:
     - `test_17_archetypes_golden.py`: Comprehensive 17-archetype query suite covering planning, tool argument completeness, context assembly, and authoritative citation contracts without hallucinations.
     - `test_verified_regressions.py`: Verified historical defect regression tests (BUG-1 through BUG-5, Audit #1–#5).
     - `test_page_reingestion_regression.py`: Single-page re-ingestion idempotency and ad skipping.
   - **`security/` (1 module, 9 tests)**: Hardening guards (API key auth, Admin PIN brute-force lockout, SSRF tunnel validation, read-only SQL session proxy, AST code scanner, rate limiting, and secret scrubbing).
   - **`integration/` (5 modules, 13 tests)**: Live integration with local Docker services (`newslens-mysql:3306`, `newslens-qdrant:6333`, `newslens-minio:9000`, `newslens-redis:6379`) targeting strictly isolated `*_test` resources.
2. **Frontend (`frontend/src/__tests__/frontend_contracts.test.mjs`)** — **17 contract & domain tests** running on Node's native test runner (`node:test`) in **~110ms** with zero external npm runtime dependencies.

---

## 2. Safety Guardrails & Isolated `*_test` Stores

All tests touching persistent datastores MUST run against isolated test stores. Never execute tests against production resources.

### Mandatory Environment Variables
```bash
unset PYTHONPATH
export TESTING=true
export MYSQL_DB=newslens_test
export DATABASE_URL=""
export QDRANT_COLLECTION_NAME=article_chunks_test
export QDRANT_COLLECTION_NAME_V2=article_chunks_v2_test
export MINIO_BUCKET_PAGES=newslens-test-pages
export MINIO_BUCKET_ORIGINALS=newslens-test-originals
export STORAGE_BACKEND=minio
```

### Pre-Run Enforcement (`tests_v2/conftest.py`)
`pytest_configure` asserts that:
- `MYSQL_DB` strictly ends with `_test`.
- `QDRANT_COLLECTION_NAME` and `QDRANT_COLLECTION_NAME_V2` strictly end with `_test`.
- `MINIO_BUCKET_PAGES` and `MINIO_BUCKET_ORIGINALS` contain `test`.

If any variable targets a production store, the test runner immediately aborts with an assertion failure before running any code.

### Connection Pool Isolation (`NullPool`)
When `TESTING=true`, SQLAlchemy initializes database engines with `NullPool` instead of connection pooling (`QueuePool`). This ensures that connections are opened and closed within the active test's `asyncio` event loop, eliminating cross-loop connection leakage and `RuntimeError: Event loop is closed` errors during random-order test execution.

---

## 3. Command Reference

All commands can be run via `make` from the repository root:

```bash
# Run fast offline tests (unit + component + regression; ~35s)
make test-fast

# Run security boundary and hardening tests (~6s)
make test-security

# Run live database & service integration tests (~2s)
make test-integration

# Run frontend contract tests (~0.11s)
make test-frontend

# Run full test suite (backend fast + security + integration + frontend; ~43s)
make test-all

# Initialize or run migrations against the local test database
make test-db-init
```

Alternatively, commands can be invoked directly with pytest:

```bash
cd backend
unset PYTHONPATH && TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" \
QDRANT_COLLECTION_NAME=article_chunks_test \
QDRANT_COLLECTION_NAME_V2=article_chunks_v2_test \
MINIO_BUCKET_PAGES=newslens-test-pages \
MINIO_BUCKET_ORIGINALS=newslens-test-originals \
STORAGE_BACKEND=minio \
.venv/bin/pytest tests_v2/
```

---

## 4. 17-Archetype Golden Query Suite (`test_17_archetypes_golden.py`)

Protects **REQ-G1..REQ-G5** and **REQ-H1..REQ-H3**:
Every broadsheet query archetype is validated for:
1. **Planning & Archetype Selection**: Correct mapping from natural language query to the canonical archetype.
2. **Tool Selection & Argument Completeness**: Expected tools planned with non-empty, valid arguments (no `NaN` or ungrounded values).
3. **Evidence Context Normalization**: Acceptance of both raw dictionaries and `HybridSearchResult` dataclasses without attribute errors.
4. **Authoritative Citation Resolution**: Dual citation formatting (`[📰 Newspaper · p.N]`) with verified newspaper name and page number.
5. **Answer Verifier Audit**: Groundedness verification ensuring absence of hallucinations, speculative fluff, or publication scope mismatch.

---

## 5. Storage Invariants Checker (`scripts/check_storage_invariants.py`)

A production-ready CLI and programmatic verifier (`app/storage/invariants.py`) that checks storage consistency across MySQL, Qdrant, and MinIO:

- **Non-Ad Articles**: Must have $\ge 1$ chunk in MySQL and $\ge 1$ vector point in Qdrant.
- **Ad Articles**: Must have exactly 0 chunks in MySQL and 0 points in Qdrant.
- **Photos**: Must have valid bounding boxes ($0 \le x_0 < x_1 \le 1, 0 \le y_0 < y_1 \le 1$) and reachable image objects in MinIO.
- **Tables**: Must have non-empty `extracted_json` structured data and reachable crop images in MinIO.
- **Qdrant Points**: Must have valid `issue_id` payloads and reference existing MySQL articles (zero orphan points).

```bash
# Verify a single issue
.venv/bin/python3 scripts/check_storage_invariants.py --issue-id 1

# Verify all issues in database
.venv/bin/python3 scripts/check_storage_invariants.py --all
```

---

## 6. Mutation Testing & Defect Injections

The test suite was verified against 6 deliberate defect mutations (BUG-1 to BUG-5 plus storage invariants ad chunks). Each mutation was verified to turn the suite **RED** upon injection and return to **GREEN** when restored:

| Mutation | Injected Defect | Target Test | Mutated Result | Restored Result |
| :--- | :--- | :--- | :---: | :---: |
| **BUG-1** | Remove top-masthead logo banner filter in `detector.py` | `test_reg_photo_filtering_and_orphan_article_binding` | **FAIL (leaked 3 masthead boxes)** | **PASS** |
| **BUG-2** | Accept corrupted `%PDF-` streams without PyMuPDF validation in `intake.py` | `test_reg_found_bugs_pdf_validation_and_timeline_sort` | **FAIL (`assert True is False`)** | **PASS** |
| **BUG-3** | Omit chronological sorting of `date_groups` in `timeline_builder.py` | `test_reg_found_bugs_pdf_validation_and_timeline_sort` | **FAIL (`assert ['2026-11-12', ...] == ['2026-11-09', ...]`)** | **PASS** |
| **BUG-4** | Revert `UploadTrigger.jsx` to mark upload errors as `Simulated Ingestion Complete` | `REQ-I6 [BUG-4]` in `frontend_contracts.test.mjs` | **FAIL (`must transition failed uploads`)** | **PASS** |
| **BUG-5** | Omit `X-API-Key` header injection in `apiDeduplicator.js` | `REQ-I5, REQ-J1 [BUG-5]` in `frontend_contracts.test.mjs` | **FAIL (`undefined !== 'test-secret-key-99'`)** | **PASS** |
| **Ad Invariants** | Bypass ad-article chunk count check in `storage/invariants.py` | `test_verify_storage_invariants_detects_violations` | **FAIL (`expected 0 chunks`)** | **PASS** |
