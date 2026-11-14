# NewsLens-AI Pull Request (PR) Plan & Merge Sequence

This plan defines the sequential, reviewable pull-request branches for merging the audited and hardened NewsLens-AI changes into `main`.

Following the guidelines in `REVIEW_GUIDE.md`, the changes are decomposed into **7 small, modular pull requests** (PR 1 through PR 7). Each PR represents an independent, cohesive subsystem that can be thoroughly reviewed by an engineer in under 45–60 minutes.

---

## PR Summary & Merge Order

| PR # | Branch Name | Subsystem Scope | Estimated Review Time | Risk Level | Target Review Focus |
|---|---|---|---|---|---|
| **PR 1** | `release/pr1-migrations-and-schema` | Database Migrations & SQLAlchemy ORM Models | 30 mins | **HIGH** | `alembic upgrade/downgrade`, enum values, composite indexes |
| **PR 2** | `release/pr2-ingestion-engine-fixes` | Broadsheet Ingestion, Layout & Media Binding | 45 mins | **HIGH** | Docling layout, briefs debundling, photo spatial binding, savepoint entity upsert |
| **PR 3** | `release/pr3-retrieval-and-agent` | LangGraph Agent, Retrieval, Routing & Prompts | 45 mins | **HIGH** | Hybrid RRF, short-token LIKE fallback, negative page filters, prompt budgeting |
| **PR 4** | `release/pr4-security-and-api` | Security Boundaries, Auth & Ingestion Limits | 30 mins | **MEDIUM** | API auth headers, 413 upload cap, ZIP bomb guard, AST sandbox |
| **PR 5** | `release/pr5-frontend-contracts-and-ui` | Frontend UI, Request Deduplication & Navigation | 30 mins | **LOW-MED** | `apiDeduplicator.js`, citation bbox syncing, review badges |
| **PR 6** | `release/pr6-tests-and-tooling` | Rebuilt Test Infrastructure, Mutmut & Invariants | 30 mins | **LOW** | `tests_v2/` architecture, `setup.cfg`, storage invariants CLI |
| **PR 7** | `release/pr7-docs-and-reports` | Documentation, Human Review Sample & Audit Reports | 20 mins | **LOW** | `PHASE5_REPORT.md`, `HUMAN_REVIEW_SAMPLE.md`, `scripts/audit/` |

---

## Detailed PR Breakdown

### PR 1: Database Migrations and Schema Alignment
- **Branch**: `release/pr1-migrations-and-schema` (based on `main`)
- **Key Files**:
  - `backend/alembic/versions/005_add_needs_review_boolean_to_issues.py`
  - `backend/alembic/versions/006_align_article_type_and_indexes.py`
  - `backend/app/models/article.py`
  - `backend/app/models/newspaper.py`
  - `backend/app/models/base.py`
  - `backend/tests_v2/integration/test_alembic_migrations_lifecycle.py`
- **What It Does**:
  1. Adds dedicated boolean flag `needs_review` to `issues` table with `server_default=0`.
  2. Expands `article_type` ENUM to all 16 canonical types, resolving schema drift on `alembic check`.
  3. Establishes critical composite indexes (`ix_articles_prominence`, `ix_article_pages_article_page`, `ix_issues_newspaper_date`) and FULLTEXT search index.
- **Risk & Mitigation**:
  - *Risk*: MySQL table lock or truncation on existing rows during enum expansion.
  - *Mitigation*: Tested with pre-existing data across upgrade/downgrade/upgrade lifecycle in `test_alembic_migrations_lifecycle.py`.
- **What to Read First**:
  - [006_align_article_type_and_indexes.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/alembic/versions/006_align_article_type_and_indexes.py)
  - [test_alembic_migrations_lifecycle.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/integration/test_alembic_migrations_lifecycle.py)
- **Verification Command**:
  ```bash
  make test-integration
  ```

---

### PR 2: Ingestion Engine, Layout Parsing & Media Binding
- **Branch**: `release/pr2-ingestion-engine-fixes` (stacked on `release/pr1-migrations-and-schema`)
- **Key Files**:
  - `backend/app/ingestion/tasks.py`
  - `backend/app/ingestion/intake.py`
  - `backend/app/ingestion/metadata_extractor.py`
  - `backend/app/ingestion/media_extractor.py`
  - `backend/app/ingestion/detector.py`
  - `backend/app/ingestion/classifier.py`
  - `backend/app/ingestion/parsers/docling.py`
  - `backend/app/ingestion/single_page_pipeline.py`
- **What It Does**:
  1. Integrates Docling layout parsing with local RapidOCR fallback, eliminating OCR deadlocks.
  2. Debundles short briefs and datelines under headers like *Quick Reads* and *Shorts* without over-fragmentation (fragment rate 4.52%).
  3. Calibrates photo spatial binding geometry, eliminating orphan photo binds and ad leakage.
  4. Fixes concurrent entity/topic race condition using SQLAlchemy savepoint nested transactions (`begin_nested()`).
- **Risk & Mitigation**:
  - *Risk*: Text bleeding between multi-column stories or lost articles on scanned pages.
  - *Mitigation*: Validated against 3 scanned HT pages and 3 digital Pioneer pages in visual overlay inspection.
- **What to Read First**:
  - [tasks.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/tasks.py#L340-L420)
  - [metadata_extractor.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/metadata_extractor.py#L274-L330)
- **Verification Command**:
  ```bash
  make test-fast
  ```

---

### PR 3: Agentic Retrieval, Planning, Routing & Dynamic Prompting
- **Branch**: `release/pr3-retrieval-and-agent` (stacked on `release/pr2-ingestion-engine-fixes`)
- **Key Files**:
  - `backend/app/agent/graph.py`
  - `backend/app/agent/planner.py`
  - `backend/app/agent/plan_enforcer.py`
  - `backend/app/agent/synthesizer.py`
  - `backend/app/agent/extractor.py`
  - `backend/app/agent/decision_layer.py`
  - `backend/app/agent/prompt_context.py`
  - `backend/app/retrieval/hybrid_search.py`
  - `backend/app/storage/mysql_fulltext.py`
  - `backend/app/storage/qdrant_store.py`
- **What It Does**:
  1. Enforces negative page filters end-to-end (`q1_page_excl`), eliminating excluded page leaks.
  2. Fixes unanchored regex misrouting on topic prominence and coverage queries (`d8ab312`).
  3. Fallback MySQL FULLTEXT search to word-boundary LIKE queries on short tokens (`AI`, `RBI`, `GDP`).
  4. Dynamic token budgeting per provider with `<think>` tag stripping and prompt injection delimiter escaping.
  5. Asynchronous non-blocking Qdrant client integration.
- **Risk & Mitigation**:
  - *Risk*: Slow retrieval queries or planner hallucinations.
  - *Mitigation*: 17-archetype golden query suite (`test_17_archetypes_golden.py`) and live Gemini 2.5 Flash query verification (8.46x speedup).
- **What to Read First**:
  - [graph.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/graph.py#L816-L920)
  - [mysql_fulltext.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/storage/mysql_fulltext.py#L65-L115)
- **Verification Command**:
  ```bash
  make test-fast
  ```

---

### PR 4: Security Boundaries, API Authentication & Upload Guards
- **Branch**: `release/pr4-security-and-api` (stacked on `release/pr3-retrieval-and-agent`)
- **Key Files**:
  - `backend/app/core/security.py`
  - `backend/app/core/config.py`
  - `backend/app/agent/sandbox.py`
  - `backend/app/api/routers/ingest.py`
  - `backend/app/api/routers/query.py`
  - `backend/app/api/routers/admin.py`
- **What It Does**:
  1. Enforces API authentication headers (`X-API-Key`) across protected endpoints with path redaction.
  2. Implements 413 Payload Too Large size limits on raw uploads and ZIP archives.
  3. Hardens decompression bomb protection against excessive uncompressed ratios and zip slip path traversal.
  4. Validates laptop bridge tunnel URLs against SSRF and enforces admin PIN brute-force lockout.
- **Risk & Mitigation**:
  - *Risk*: Blocking legitimate large newspaper PDF uploads.
  - *Mitigation*: Configurable `max_upload_size_mb` (100MB) and verified 30-PDF ZIP test passing.
- **What to Read First**:
  - [security.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/security.py)
  - [ingest.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/ingest.py)
- **Verification Command**:
  ```bash
  make test-security
  ```

---

### PR 5: Frontend Contracts, Deduplication & Reader Sync
- **Branch**: `release/pr5-frontend-contracts-and-ui` (stacked on `release/pr4-security-and-api`)
- **Key Files**:
  - `frontend/src/utils/apiDeduplicator.js`
  - `frontend/src/components/AgentAssistant.jsx`
  - `frontend/src/components/BroadsheetReader.jsx`
  - `frontend/src/components/UploadTrigger.jsx`
  - `frontend/src/components/ArchiveExplorer.jsx`
  - `frontend/src/context/ModelConfigContext.jsx`
  - `frontend/src/__tests__/frontend_contracts.test.mjs`
- **What It Does**:
  1. Request deduplication and client-side TTL caching via `apiDeduplicator.js`.
  2. X-API-Key header attachment and error banner propagation in `UploadTrigger` (`BUG-4`, `BUG-5`).
  3. Interactive broadsheet reader bounding-box pulsing and spatial citation synchronization.
  4. Global keyboard shortcuts Cmd+1..7 for seamless workspace navigation.
- **Risk & Mitigation**:
  - *Risk*: Stale cached responses or unhandled promise rejections.
  - *Mitigation*: 17/17 frontend contract tests executed with Node test runner in 115ms.
- **What to Read First**:
  - [apiDeduplicator.js](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/utils/apiDeduplicator.js)
  - [frontend_contracts.test.mjs](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/__tests__/frontend_contracts.test.mjs)
- **Verification Command**:
  ```bash
  make test-frontend
  ```

---

### PR 6: Rebuilt Test Infrastructure & Mutation Harness
- **Branch**: `release/pr6-tests-and-tooling` (stacked on `release/pr5-frontend-contracts-and-ui`)
- **Key Files**:
  - `Makefile`
  - `backend/setup.cfg`
  - `backend/tests_v2/conftest.py`
  - `backend/tests_v2/factories/`
  - `backend/tests_v2/fakes/`
  - `backend/tests_v2/unit/`
  - `backend/tests_v2/component/`
  - `backend/tests_v2/integration/`
  - `backend/tests_v2/security/`
  - `backend/tests_v2/regression/`
  - `backend/scripts/check_storage_invariants.py`
- **What It Does**:
  1. Replaces 78 legacy hanging test files with compact, deterministic `tests_v2/` suite.
  2. Automates test tiers in `Makefile` (`test-fast`, `test-integration`, `test-security`, `test-frontend`, `test-all`, `test-db-init`).
  3. Configures `mutmut` 3.x runner in `backend/setup.cfg` with `source_paths=app/` and `also_copy=tests_v2/` (60.35% kill rate on chunker).
  4. Provides CLI tool `scripts/check_storage_invariants.py --all` for relational and vector invariant audits.
- **Risk & Mitigation**:
  - *Risk*: Flaky tests or test pollution.
  - *Mitigation*: Zero flaky tests across 3 consecutive randomized runs (`pytest-randomly`).
- **What to Read First**:
  - [conftest.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/conftest.py)
  - [Makefile](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/Makefile)
- **Verification Command**:
  ```bash
  make test-all
  ```

---

### PR 7: Documentation, Verification Reports & Audit Catalog
- **Branch**: `release/pr7-docs-and-reports` (stacked on `release/pr6-tests-and-tooling`)
- **Key Files**:
  - `README.md`
  - `docs/LIVE_VERIFICATION.md`
  - `docs/autopilot/PHASE5_REPORT.md`
  - `docs/autopilot/HUMAN_REVIEW_SAMPLE.md`
  - `docs/autopilot/PR_PLAN.md`
  - `docs/autopilot/REVIEW_GUIDE.md`
  - `docs/autopilot/STATE.md`
  - `backend/scripts/audit/README.md`
  - `backend/scripts/audit/`
- **What It Does**:
  1. Reorganizes one-off scripts into `backend/scripts/audit/` with descriptive catalog README.
  2. Publishes comprehensive Phase 5 final report, human review sample with 8 live queries, and 6 page overlays.
  3. Updates root `README.md` with application startup instructions and test tier references.
  4. Finalizes production deployment runbook and rollback instructions.
- **Risk & Mitigation**:
  - *Risk*: Outdated documentation or stale commands.
  - *Mitigation*: All commands verified directly against live Docker and virtual environment.
- **What to Read First**:
  - [PHASE5_REPORT.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/autopilot/PHASE5_REPORT.md)
  - [HUMAN_REVIEW_SAMPLE.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/autopilot/HUMAN_REVIEW_SAMPLE.md)
- **Verification Command**:
  ```bash
  make test-all
  ```

---

## Merge Procedure into `main`

1. Open PR 1 against `main`, verify CI passes, and merge.
2. Rebase or target PR 2 against `main`, verify CI passes, and merge.
3. Repeat sequentially through PR 7.
4. Following PR 7 merge, run production deployment runbook (`docs/LIVE_VERIFICATION.md`) for any live environments.
