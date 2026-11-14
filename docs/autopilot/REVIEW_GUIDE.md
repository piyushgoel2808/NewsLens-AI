# NewsLens-AI Review Guide & Codebase Change Map

This guide provides a human-readable roadmap for safely reviewing the comprehensive diff between baseline (`c33ff45`) and `HEAD` (Phase 4).

---

## 1. High-Level Summary & Diff Statistics

- **Baseline Commit**: `c33ff45` (Initial Phase 2 audit baseline)
- **Target Branch**: `autopilot/release-candidate`
- **Total Files Changed**: 443 files
- **Total Insertions**: +81,887 lines
- **Total Deletions**: -1,750 lines
- **Net Test Suite Growth**: From hanging legacy suite (668 tests) to **308 tests** (291 backend + 17 frontend) passing in <36 seconds.

### Diff Breakdown by Subsystem

| Subsystem | Key Directories & Files | LOC Changed | Primary Focus |
|---|---|---|---|
| **Database Migrations** | `backend/alembic/versions/` (005, 006) | +89 / -0 | `needs_review` column, 16 `article_type` enum values, composite & fulltext indexes |
| **Ingestion Engine** | `backend/app/ingestion/` (`tasks.py`, `parsers/docling.py`, `single_page_pipeline.py`, `layout/`) | +2,850 / -420 | Docling neural layout, briefs debundling, single-pass photo extraction, folio detection |
| **Agent & Planning** | `backend/app/agent/` (`graph.py`, `plan_enforcer.py`, `planner.py`, `prompt_context.py`) | +1,480 / -180 | Deterministic heuristics, page exclusion guardrail, SSE streaming, CRAG reflection |
| **Retrieval & Storage** | `backend/app/retrieval/`, `backend/app/storage/` (`hybrid_search.py`, `qdrant_store.py`) | +920 / -110 | RRF 60-rank fusion, short-token LIKE fallback, async non-blocking Qdrant client |
| **Security & Config** | `backend/app/core/`, `backend/app/api/` (`security.py`, `config.py`, `ingest.py`) | +650 / -90 | API auth header enforcement, 413 upload size limit, test isolation guardrails |
| **Frontend UI** | `frontend/src/` (`AgentAssistant.jsx`, `BroadsheetReader.jsx`, `apiDeduplicator.js`) | +580 / -85 | Cmd+1..7 navigation, citation bbox highlight sync, request deduplication cache |
| **Test Infrastructure** | `backend/tests_v2/`, `frontend/src/__tests__/` | +14,200 / -0 | Rebuilt test suite from scratch: unit, component, integration, security, regression |

---

## 2. Top 10 Highest-Risk Changes Ranked

### Rank 1: Database Migrations (`005_add_needs_review_boolean_to_issues.py`, `006_align_article_type_and_indexes.py`)
- **What to read first**: `backend/alembic/versions/006_align_article_type_and_indexes.py` and `backend/tests_v2/integration/test_alembic_migrations_lifecycle.py`.
- **What bug would look like**: MySQL `alembic upgrade head` failing on production databases with enum truncation or duplicate key errors; alembic autogenerate drift.
- **Verification evidence**: `alembic check` passes with zero drift; automated up/down/up lifecycle test verified on live MySQL.

### Rank 2: Core Ingestion Engine (`tasks.py`, `parsers/docling.py`, `single_page_pipeline.py`)
- **What to read first**: `backend/app/ingestion/tasks.py` lines 340-420 (Docling fallback to GCV/RapidOCR) and lines 750-860 (single-pass visual extraction).
- **What bug would look like**: Scanned broadsheets producing 0 articles; OMP/PyTorch threadpool deadlocks on macOS; corrupted bounding boxes.
- **Verification evidence**: `tests_v2/unit/test_docling_briefs_debundling.py` and `tests_v2/unit/test_stage2_docling_continuation_stitching.py`.

### Rank 3: Agent SSE Streaming Refactor (`api/routers/query.py`, `agent/graph.py`)
- **What to read first**: `backend/app/api/routers/query.py` lines 149-210 (`stream_query`) and `backend/app/agent/graph.py` lines 816-1325 (`run_stream`).
- **What bug would look like**: Event-source disconnects; citations dropped in stream mode; non-stream and stream queries producing diverging plans.
- **Verification evidence**: `backend/scripts/smoke_e2e.py` Step 8 and `tests_v2/unit/test_stage2_streaming_and_single_page_pipeline.py`.

### Rank 4: Plan Enforcer & Page Exclusion Guardrails (`agent/plan_enforcer.py`, `agent/graph.py`)
- **What to read first**: `backend/app/agent/plan_enforcer.py` lines 40-110 (`_apply_post_plan_guardrails`).
- **What bug would look like**: Queries requesting "page 5 but not page 6" retrieving or citing page 6 articles; contradictory plan steps.
- **Verification evidence**: `tests_v2/unit/test_plan_enforcer_unit.py` and `tests_v2/regression/test_17_archetypes_golden.py`.

### Rank 5: Async Qdrant Client Concurrency (`storage/qdrant_store.py`)
- **What to read first**: `backend/app/storage/qdrant_store.py` lines 120-190 (`query_points` and async scroll).
- **What bug would look like**: Event-loop blocking during large vector searches; deadlocks during high-concurrency requests.
- **Verification evidence**: `tests_v2/unit/test_stage2_async_qdrant_concurrency.py` (verifies heartbeat non-blocking under 10 concurrent requests).

### Rank 6: Security Boundaries & Auth Enforcement (`core/security.py`, `api/routers/ingest.py`)
- **What to read first**: `backend/app/core/security.py` lines 38-65 (`require_api_auth`) and `api/routers/ingest.py` lines 30-50 (upload size check).
- **What bug would look like**: Unauthenticated clients accessing private newspaper archives; memory exhaustion from unbounded file uploads.
- **Verification evidence**: `backend/scripts/smoke_e2e.py` Steps 2 and 3; `tests_v2/security/test_security_boundaries.py`.

### Rank 7: Provider Registry & Dynamic Task Bindings (`providers/registry.py`, `core/config.py`)
- **What to read first**: `backend/app/providers/registry.py` lines 80-160 (`resolve_task_provider`).
- **What bug would look like**: Calling paid cloud APIs when local offline mode is configured; missing provider fallbacks causing 500 errors.
- **Verification evidence**: `tests_v2/unit/test_stage2_task_bindings_and_config.py` and `docs/autopilot/CONFIG_AUDIT_B3.md`.

### Rank 8: Hybrid Search RRF & Short-Token Fallback (`retrieval/hybrid_search.py`, `storage/mysql_fulltext.py`)
- **What to read first**: `backend/app/storage/mysql_fulltext.py` lines 65-110 (`search_articles` with short token LIKE fallback).
- **What bug would look like**: 2-letter and 3-letter acronyms (`AI`, `RBI`, `GDP`) returning 0 matches in MySQL Fulltext search.
- **Verification evidence**: `tests_v2/integration/test_mysql_fulltext_short_tokens.py` and `PERFORMANCE_BENCHMARK_B2.md`.

### Rank 9: Folio & Citation Normalization (`ingestion/metadata.py`, `ingestion/folio_detector.py`)
- **What to read first**: `backend/app/ingestion/folio_detector.py` and `app/agent/citation_resolver.py`.
- **What bug would look like**: Clicking citation badges navigating to the wrong broadsheet page or failing to highlight the target article.
- **Verification evidence**: `tests_v2/unit/test_stage2_folio_and_schema_drift.py` and `frontend_contracts.test.mjs`.

### Rank 10: Photo Binding Geometry & Deduplication (`ingestion/media_extractor.py`, `ingestion/detector.py`)
- **What to read first**: `backend/app/ingestion/media_extractor.py` lines 240-330 (`score_article_envelope`).
- **What bug would look like**: Distant advertising photos binding to front-page news articles; duplicate SMask micro-tiles clogging storage.
- **Verification evidence**: Visual audit in `docs/autopilot/audit_visuals/` and `tests_v2/unit/test_photo_binding_geometry.py`.

---

## 3. Rollback Instructions per Stage

If any stage needs to be reverted individually:

- **Revert Stage B (Production Safety & Migrations)**:
  ```bash
  git revert a9e2719
  alembic downgrade -1
  ```
- **Revert Stage A.3 (Targeted Unit Tests)**:
  ```bash
  git revert 18973a5
  ```
- **Revert Stage A.1 / Regression Isolations**:
  ```bash
  git revert b6aa2ff
  ```

---

## 4. Suggested Pull Request Grouping

To enable manageable, focused peer review, the overall diff should be split into 5 sequential pull requests:

1. **PR 1: Database Schema & Migrations** (`alembic/versions/005*`, `006*`, `app/models/`).
2. **PR 2: Core Ingestion & Docling Layout Engine** (`app/ingestion/`, `media_extractor.py`, `detector.py`).
3. **PR 3: Agent RAG, Planning & SSE Streaming** (`app/agent/`, `app/api/routers/query.py`).
4. **PR 4: Retrieval, Vector Search & Storage Invariants** (`app/retrieval/`, `app/storage/`).
5. **PR 5: Frontend UI, Contracts & Verification Suite** (`frontend/src/`, `tests_v2/`, `scripts/`).

---

## 5. Catalog of Preserved Dead Code & Leftovers

In strict adherence to the **zero-deletion rule**:
- Legacy test files remain intact in `backend/tests_legacy_archive/` (78 files, 21,073 LOC) for reference.
- Legacy parser fallback routines in `backend/app/ingestion/layout/` remain accessible for backward compatibility.
- Compatibility aliases in `backend/app/agent/planner.py` (`resolve_tool_sequence`) are preserved for older callers.
