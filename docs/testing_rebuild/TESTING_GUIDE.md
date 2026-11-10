# NewsLens-AI Testing Guide (`TESTING_GUIDE.md`)

**Active Suite:** `backend/tests_v2/` + `frontend/src/__tests__/frontend_contracts.test.mjs`  
**Archived Legacy Suite:** `backend/tests_legacy_archive/` (preserved for historical reference)  
**Branch:** `tests/rebuild-from-scratch`

---

## 1. Test Commands Overview

Run from the repository root (`/Users/piyushgoel/Downloads/Projects/NewsLens-AI`):

| Command | Target Suite | Live Services Required? | Typical Runtime | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `make test` / `make test-fast` | `backend/tests_v2/{unit,component,regression}` (70 items) | **No** (100% deterministic in-process & Qdrant `:memory:`) | **~9.3s** | Default pre-commit and CI gate covering requirements `REQ-A` through `REQ-I`. |
| `make test-security` | `backend/tests_v2/security` (7 items) | **No** | **~1.8s** | API auth, PIN brute-force lockout, SSRF guard, read-only SQL proxy, AST safety scanner, sandbox execution & timeout, ZIP/413 upload bounds. |
| `make test-integration` | `backend/tests_v2/integration` (6 items) | **Optional** (`:3306`, `:6333`, `:9000` live tests auto-skip with diagnostic reason if offline) | **~1.5s** | End-to-end chunk-to-Qdrant pipeline, ASGI inspect-preview contract, and live `newslens_test` MySQL/Qdrant/MinIO socket integration. |
| `make test-frontend` | `frontend/src/__tests__/frontend_contracts.test.mjs` (12 items) | **No** (Node built-in `node:test`) | **~0.13s** | Frontend API deduplicator, citation/markdown sanitizer, bounding-box scaling, SSE parser, and source verification contracts (`BUG-4`, `BUG-5`). |
| `make test-all` | All of `tests_v2` (83 items) + `frontend` (12 items) | **Optional** | **~11.8s** | Complete 95-test backend + frontend verification run. |
| `make test-cov` | `backend/tests_v2/` with `--cov=app` | **Optional** | **~13.5s** | Generates terminal + HTML line coverage report for `backend/app/`. |
| `make test-legacy` | `backend/tests_legacy_archive/` (668 items) | **Optional** | **~45–90s+** | Runs the archived pre-rebuild 77-file test suite. |

---

## 2. Direct CLI Commands (Without `make`)

### Fast Deterministic Backend Suite
```bash
cd /Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend && \
unset PYTHONPATH && \
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" \
.venv/bin/pytest tests_v2/unit tests_v2/component tests_v2/regression -v --tb=short
```

### Security Boundary Suite
```bash
cd /Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend && \
unset PYTHONPATH && \
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" \
.venv/bin/pytest tests_v2/security -v --tb=short
```

### Integration Suite (With Live Local Docker Services)
```bash
cd /Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend && \
unset PYTHONPATH && \
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" \
.venv/bin/pytest tests_v2/integration -v --tb=short
```

### Frontend Contract Suite
```bash
cd /Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend && \
npm test
# Or directly:
node --test src/__tests__/frontend_contracts.test.mjs
```

---

## 3. Environment Safety Guardrails (`REQ-J7`)

`backend/tests_v2/conftest.py` enforces a hard `pytest_configure` safety check before any test is collected or executed:

1. **`MYSQL_DB`** (`settings.database.db`) **must** end with `_test` (default: `newslens_test`).
2. **Qdrant Collections** (`settings.qdrant.collection_name` and `settings.qdrant.collection_name_v2`) **must** end with `_test` (`article_chunks_test`, `article_chunks_v2_test`).
3. **MinIO Buckets** (`settings.minio.bucket_pages` and `settings.minio.bucket_originals`) **must** contain `test` (`newslens-test-pages`, `newslens-test-originals`).

If any of these conditions is violated, `pytest` aborts immediately at startup before touching any datastore.

---

## 4. Test Suite Architecture (`backend/tests_v2/`)

```text
backend/tests_v2/
├── REQUIREMENTS.md                                # Stable requirements REQ-A1..REQ-J7 & test budget
├── conftest.py                                    # *_test safety guards + shared fixtures
├── factories/
│   └── __init__.py                                # Synthetic broadsheet PDF, ZIP, layout, & search factories
├── fakes/
│   └── __init__.py                                # FakeChatProvider, FakeEmbeddingProvider, FakeOCREngine,
│                                                  # InMemoryObjectStore, StatefulFakeSession
├── unit/                                          # 50 fast isolated test items (4 files)
│   ├── test_intake_and_detection.py               # REQ-A1, REQ-A2, REQ-B1..REQ-B6 (18 items)
│   ├── test_layout_and_ingestion_logic.py         # REQ-C1..REQ-C6, REQ-D3 (13 items)
│   ├── test_retrieval_and_cache_logic.py          # REQ-E4, REQ-F1..REQ-F3, REQ-G5 (11 items)
│   └── test_agent_and_analytics_logic.py          # REQ-G1..REQ-G4, REQ-H3..REQ-H5 (8 items)
├── component/                                     # 14 component workflow test items (3 files)
│   ├── test_ingestion_and_media_components.py     # REQ-A1, REQ-A4, REQ-B4, REQ-C3, REQ-C7, REQ-D1, REQ-D2 (5 items)
│   ├── test_storage_and_indexing_components.py    # REQ-A3, REQ-E2, REQ-E3, REQ-F2 (4 items)
│   └── test_agent_and_api_components.py           # REQ-G2..REQ-G5, REQ-I1..REQ-I5 (5 items)
├── regression/                                    # 6 verified defect regression test items (1 file)
│   └── test_verified_regressions.py               # Phase 1, Phase 1.5, and Phase 2A regressions (6 items)
├── security/                                      # 7 security boundary test items (1 file + 4 helpers)
│   └── test_security_boundaries.py                # REQ-A5, REQ-A6, REQ-J1..REQ-J7 (7 items)
└── integration/                                   # 6 integration test items (1 file)
    └── test_live_services_integration.py          # REQ-E1..REQ-E3, REQ-F1..REQ-F3, REQ-J7 (6 items)
```

---

## 5. Diagnosing Failures

- **Why did the old test suite hang at ~42% in background tasks?**  
  Two causes:
  1. When `PYTHONPATH` was set in the shell environment to a system Python (3.14/3.15) while executing `.venv/bin/pytest` (Python 3.13), C-extension imports (`pydantic_core`, `numpy`, `PIL._imaging`) clashed or hung. Always run with `unset PYTHONPATH` before invoking `.venv/bin/pytest` (already baked into the `Makefile` targets).
  2. The legacy 77-file suite repeatedly instantiated heavy OCR/Docling/PyTorch models across dozens of overlapping phase files (`test_phase1*` through `test_phase19*`). `tests_v2` isolates pure logic and component boundaries using `FakeOCREngine`, `FakeEmbeddingProvider`, and `AsyncQdrantClient(location=":memory:")`, completing the entire 83-item backend suite in **~11.8 seconds**.
- **Where are newly discovered application bugs tracked?**  
  See [FOUND_BUGS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/FOUND_BUGS.md) for `BUG-1` through `BUG-5` (orphan photo binding threshold fallback, shallow `%PDF-` header check, timeline sort order, frontend `UploadTrigger.jsx` masking HTTP 4xx/5xx errors as `completed`, and missing frontend `X-API-Key` headers).
