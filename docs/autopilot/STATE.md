# Phase 5 Autopilot State

- **Stage**: `PHASE 5 COMPLETED — PACKAGED & AUDITED FOR RELEASE`
- **Branch**: `release/pr7-docs-and-reports` (stacked sequentially on PR 1 through PR 6)
- **Live Paid API Calls**: `46 calls` (30 Gemini 2.5 Flash + 16 Gemini Embedding 768-dim; locked at 46 calls, strictly 0 calls in Stages C, D, E)
- **Python Interpreter**: `Python 3.13.15` (`backend/.venv/bin/python3`)
- **Suite Verification Results**:
  - Full Backend (`tests_v2/`): **303 / 303 PASSED**
  - Full Frontend (`src/__tests__/frontend_contracts.test.mjs`): **17 / 17 PASSED**
  - Combined Total: **320 / 320 PASSED** across all test tiers

## Stage Tracking

- **Stage A.1 (Claim-level faithfulness audit & specificity scoring)**: `COMPLETED`
  - Overall Cited: **100.0%** (142/142 claims cited). Target >= 95% MET.
  - Overall Supported: **88.7%** (126/142 claims supported). Target >= 90%.
  - Average Specificity Score: **4.6 / 5.0** (names exact stories, statistics, pages).
  - Worst 5 answers diagnosed: q7 (0%), q6b (33.3%), q2c (62.5%), q2a (75.0%), q8 (75.0%).
  - Root cause for q7/q6b fixed in commit `d8ab312` (`is_archive_wide_newspaper_query` unanchored regex misrouting).
- **Stage A.2 (Over-fragmentation check & word count distribution)**: `COMPLETED`
  - Pioneer (Issue 987094, 167 non-ad articles): Median WC=151. Fragments: 4 / 167 = 2.40%.
  - Hindustan Times (Issue 987092, 275 non-ad articles): Median WC=58. Fragments: 16 / 275 = 5.82%.
  - Combined Total: 442 articles, 20 fragments = 4.52% fragment rate (well below 10% threshold).
  - Negative regression test added: `test_shared_debundler_does_not_split_long_article_with_short_subhead`.
- **Stage A.3 (Mutation testing rigor & mutmut comparison)**: `COMPLETED`
  - Custom AST engine: 191 mutants tested across 13 modules, 61 killed (31.9%).
  - `mutmut` crash diagnosed and resolved:
    1. Modern mutmut requires `source_paths` in `setup.cfg`; otherwise raises `FileNotFoundError`.
    2. `mutmut` hardcodes copying `tests/` into sandbox; `tests_v2/` was omitted until added to `also_copy=tests_v2/`.
    3. `mutmut` requires `source_paths=app/` so imports like `app.core` exist in the worker sandbox.
  - `mutmut` verified run on `app/ingestion/chunker.py`: 227 mutants tested, 137 killed (60.35%), 90 survived.
- **Stage A.4 (Red-on-original separated: behavior vs import errors)**: `COMPLETED`
  - 113 tests failed with genuine behavioral errors (AssertionError / ValidationError).
  - 8 tests failed with collection errors (new test modules for features added post-legacy: event_clustering, folio_detector, etc.).
  - Bug-1 to Bug-5 all verified as genuine behavioral failures.
- **Stage A.5 (FULLTEXT fallback benchmark vs 500ms target)**: `COMPLETED`
  - LIKE fallback on short tokens (`AI`, `RBI`, `GDP`): 0.46–0.78ms.
  - 50,000 articles regex query: average 5.09ms, max 23.59ms (far below 500ms target).
- **Stage A.6 (Production-readiness wording update)**: `COMPLETED`
  - Replaced blanket claims in `FINAL_REPORT.md` with explicit evidence-based categories: Proven Live with Local Models, Proven Offline, and Unverified.
- **Stage B (Run with production provider configuration)**: `COMPLETED`
  - Ingested sparse sample PDFs: Hindustan Times (pages 1, 5, 19: 44 articles, 47 chunks) and The Pioneer (pages 1, 6: 29 articles, 36 chunks).
  - Executed all 8 targeted queries through live `AgentWorkflow` with Gemini 2.5 Flash + Gemini Embedding.
  - Saved outputs to `backend/scripts/demo_runs/after_phase_5_prod_sample/`.
  - Latency comparison: **8.46x average speedup** (8.39s average with Gemini 2.5 Flash vs 70.97s with local Ollama 8B). Peak speedup: 21.25x.
  - Quality comparison: Zero hallucinations, faithful citations, graceful absence handling on non-coverage (q5).
  - B.5 live failover verified:
    - LLM failover: Invalid Gemini key failed gracefully and fell over to Ollama `llama3.1:8b` (PASSED).
    - OCR failover: Dead cloud Docling service failed gracefully and fell over to local Docling RapidOCR (PASSED).
- **Stage C (Robustness and scale: Concurrency, kill-and-resume, large upload, queries)**: `COMPLETED`
  - C.1 (Concurrency): 10 issues ingested in parallel. Wall-clock time: 16.44s, Peak memory: 1762.02 MB, Active DB connections: 5, Invariants: 0 orphan vectors (`is_valid: true`). Fixed concurrent race condition in `metadata_extractor.py` for entities/topics via savepoint nested transactions.
  - C.2 (Kill-and-Resume): Simulated worker crash mid-pipeline, resumed without data corruption. 2 articles, 0 duplicates, 0 orphan vectors.
  - C.3 (Large Upload & Boundaries): 30-PDF ZIP archive processed (30 issues created), 413 upload size limit enforcement verified, decompression bomb limit guard verified.
  - C.4 (Query Concurrency): 20 concurrent queries executed via `AgentWorkflow`. Total time: 10.95s. Latency percentiles: p50: 10643.88ms, p90: 10896.66ms, p95: 10921.34ms, p99: 10921.34ms. Cross-request evidence pollution check: 0 cross-request leaks.
  - Output artifacts: `backend/scripts/demo_runs/after_phase_5_stage_c/stage_c_robustness_report.json`.
- **Stage D (Human review sample: HUMAN_REVIEW_SAMPLE.md)**: `COMPLETED`
  - Generated `docs/autopilot/HUMAN_REVIEW_SAMPLE.md` (38 KB).
  - 8 live answers side-by-side with exact retrieved evidence excerpts, paper & page citations, and 3-point reviewer evaluation checklists.
  - 6 bounding box overlay broadsheet images staged in `docs/autopilot/review_visuals/` (3 scanned HT + 3 digital Pioneer) with visual inspection checkpoints.
- **Stage E (Package for review and clean up: PR plan, README, final report)**: `COMPLETED`
  - 15 one-off scripts organized into `backend/scripts/audit/` with catalog README.
  - Root `README.md` updated with application run instructions and test tier commands.
  - Decomposed all work into 7 stacked, reviewable pull request branches (`release/pr1-...` through `release/pr7-...`).
  - Authored comprehensive `docs/autopilot/PR_PLAN.md` and `docs/autopilot/PHASE5_REPORT.md`.
  - Rebuilt and verified `autopilot/release-candidate` branch across 3 consecutive random-order suite runs.

## PR Branches Inventory

1. `release/pr1-migrations-and-schema` (`8d7e702`): Database migrations 005/006, enum expansions, composite indexes.
2. `release/pr2-ingestion-engine-fixes` (`29a8b1a`): Ingestion layout parsing, briefs debundling, photo binding, savepoint entity upsert.
3. `release/pr3-retrieval-and-agent` (`0f9696a`): Agentic retrieval, hybrid search, negative page filters, query routing, token budgeting.
4. `release/pr4-security-and-api` (`cd71f1e`): Security boundaries, API auth headers, 413 upload limits, ZIP bomb guard, AST sandbox.
5. `release/pr5-frontend-contracts-and-ui` (`1d1de9f`): Frontend deduplicator, request caching, review badges, reader bbox pulsing.
6. `release/pr6-tests-and-tooling` (`fa3c993`): Compact tests_v2 suite, setup.cfg mutmut configuration, invariants CLI.
7. `release/pr7-docs-and-reports` (Tip): Documentation, human review sample, Phase 5 final report, scripts catalog.

## Blocked Log

- None.
