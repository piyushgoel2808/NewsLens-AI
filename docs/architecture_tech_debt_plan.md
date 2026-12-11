# F-27 Design Proposal: Architecture Decoupling & Technical Debt Remediation Plan

> **Status**: Proposal ONLY (not implemented in Phase C per audit instructions). Covers [F-27](REMEDIATION_REPORT.md) structural debt across `backend/app/`.

## 1. Verified Technical Debt Inventory

Static analysis across `backend/app/` (`129` Python source files) establishes four structural risk categories:

### A. Circular Module Dependencies (3 Bidirectional Pairs)
1. `app.agent.condenser` <-> `app.retrieval.asset_resolver`
2. `app.api.routers.settings` <-> `app.providers.registry`
3. `app.retrieval.hybrid_search` <-> `app.retrieval.sql_analytics`

### B. God Functions (>300 LOC Hotspots)
| LOC | Location | Symbol | Primary Issue |
| :--- | :--- | :--- | :--- |
| 904 | `app/ingestion/tasks.py:113` | `_execute_ingestion_pipeline` | Mixes Celery state, PDF rasterization, layout, DB persistence, Qdrant indexing, MinIO uploads |
| 848 | `app/ingestion/parsers/docling.py:551` | `assemble_articles` | Entangles Docling item normalization, kicker heuristics, brief debundling, column slot state |
| 663 | `app/ingestion/page_reingestion.py:124` | `reingest_page` | Duplicates ~70% of `_execute_ingestion_pipeline` logic with subtle divergence |
| 556 | `app/ingestion/layout/segmenter.py:328` | `segment_page` | Monolithic coordinate clustering + ad enveloping |
| 524 | `app/agent/graph.py:849` | `run_stream` | Re-implements planning/evaluation/synthesis control flow separately from LangGraph `run()` |
| 487 | `app/retrieval/timeline_builder.py:304` | `build_narrative_trajectory` | Combines SQL candidate fetch, lexical grouping, cache access, and LLM JSON milestone generation |
| 428 | `app/retrieval/hybrid_search.py:165` | `search` | Mixes embedding lookup, Qdrant filter build, MySQL FTS, RRF fusion, and CrossEncoder scoring |
| 394 | `app/agent/prompt_context.py:97` | `build_evidence_context` | Combines evidence normalization, sorting/scoring, budgeting, and formatting |
| 393 | `app/retrieval/sql_analytics.py:305` | `list_issue_articles` | Combines SQL filter building, ORM loading, section aggregation, and snippet formatting |
| 379 | `app/ingestion/intake.py:117` | `process_upload` | Mixes ZIP safety validation, PDF page splitting, MinIO storage, and DB seeding |

### C. Dead Modules & Stale Artifacts
- `app/providers/cascade.py` (`CascadeChatProvider`): `0` runtime imports inside `app/` (`ModelRegistry` and `llm_helpers` run failover loops independently).
- `app/evaluation/metrics.py`: `0` imports inside `app/` or `tests_v2/`.
- Stale `.pyc` ghosts on disk (`ocr_service`, `tesseract_ocr` in `__pycache__` directories from removed source modules).

### D. Static Typing & Lint Debt Baseline (Post-Group 7)
- `ruff check app/ scripts/`: `114` remaining pre-existing warnings (`39 F401`, `19 E402`, `16 I001`, `13 F841`, `12 F541`, `4 E701`, `3 SIM114`, `2 B007`, `2 B023`, `1 E401`, `1 SIM102`, `1 SIM103`, `1 SIM105`; **`0 F821`**).
- `mypy app/`: `110` strict typing errors across `34` of `129` source files (`graph.py` `TypedDict` omissions, `ToolExecutionRecord` key mismatches, missing return/arg annotations).

---

## 2. Staged Remediation Roadmap

### Stage 1: Hygiene, Dead Code Deprecation & CI Gates (Effort: 2 days)
1. **Clean stale `.pyc` & archive dead modules**:
   - Move `app/providers/cascade.py` and `app/evaluation/metrics.py` into `app/_deprecated/` (with deprecation warnings) or wire `CascadeChatProvider` intentionally if desired, after verifying zero active callers via AST scan.
   - Purge orphaned `.pyc` bytecode caches (`find backend -name "*.pyc" -delete`).
2. **Mechanical Lint Burn-Down**:
   - Run targeted `ruff check --fix` on `F401`/`I001`/`E401` across untouched files, reducing `114` warnings down to structural warnings (`B023`, `E402`).
3. **CI Enforcement**:
   - Add GitHub Actions / pre-commit checks gating PRs on: `ruff check app/ scripts/ --select F821,F401,B,E7` (0 errors) and non-increasing `mypy app/` error ratchet (`--error-summary` ceiling <= baseline -> 0).

### Stage 2: Break the 3 Circular Import Pairs (Effort: 2 days)
1. **`routers.settings` <-> `providers.registry`**:
   - Extract `get_laptop_node_runtime_state()` / shared runtime state store into `app/core/runtime_state.py`. Both `routers/settings.py` and `providers/registry.py` depend strictly downward on `app/core/runtime_state.py`.
2. **`agent.condenser` <-> `retrieval.asset_resolver`**:
   - Move pure parameter extraction / inline citation regex helpers out of `condenser.py` or `history_context.py` if needed, or inject resolver callback from `AgentWorkflow`; `retrieval/` modules must never import `agent/`.
3. **`retrieval.hybrid_search` <-> `retrieval.sql_analytics`**:
   - Move shared normalization helpers (`normalize_newspaper_name`, `sanitize_headline`, `escape_like_pattern`, `normalize_date_to_iso`) into `app/retrieval/sanitizer.py` so neither search engine imports the other.

### Stage 3: Decompose God Functions & Unify Duplicated Pipelines (Effort: 6 days)
1. **Unify `tasks.py` (`904 LOC`) & `page_reingestion.py` (`663 LOC`)**:
   - Extract shared `PageIngestionCoordinator` (`app/ingestion/page_pipeline.py`) with 4 single-purpose steps: `parse_and_segment_page`, `extract_visual_assets`, `persist_page_articles`, `index_page_vectors`. Both full-issue ingestion and single-page re-ingestion call the same coordinator, eliminating patch drift between full and single-page pipelines.
2. **Merge `graph.py` `run()` and `run_stream()` (`524 LOC`)**:
   - Extract shared pre-planning / execution / verification state-transition hooks (`_prepare_request_context`, `_execute_and_evaluate`, `_verify_and_finalize`) so `run()` and `run_stream()` never diverge on guardrails (such as `capability_unavailable` or citation resolution).
3. **Split Retrieval Engines (`hybrid_search.py` `428 LOC`, `sql_analytics.py` `393 LOC`, `timeline_builder.py` `487 LOC`)**:
   - Separate SQL query builder / filter compiler from result-to-evidence formatting and LLM calls.

### Stage 4: Systematic `mypy app/` Strict Burn-Down (Effort: 4 days)
1. Fix `AgentState` & `ToolExecutionRecord` `TypedDict` definitions (`total=False` for optional node updates, adding `is_recovery` / `extracted_params` / `is_condensed`).
2. Add missing concrete return/parameter annotations in `providers/`, `ingestion/`, and `api/routers/`, targeting `0` mypy errors across all 129 files.

## 3. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| Breaking backwards-compatible re-exports imported by `tests_v2/` when moving helpers out of `condenser.py`/`sql_analytics.py` | High | Medium | Keep explicit re-exports in source modules during transition and grep `tests_v2/` before moving any symbol. |
| Divergence between `run()` and `run_stream()` SSE event contracts during `graph.py` refactor | Medium | High | Snapshot all SSE event types (`stage`, `plan`, `token`, `thought_done`, `tool_results`, `citations`, `done`) via `test_query_stream_sse_contract_emits_stage_tokens_citations_and_done`. |
| Fixing `TypedDict` types alters runtime dict defaults | Low | Medium | Keep runtime dict keys unchanged; narrow typing only via `NotRequired[...]` and explicit `cast` where validated. |

## 4. Effort Summary

- **Total Estimate**: **14 engineering days** (~3 weeks).
- **Recommended Execution Order**: Stage 1 (2d) -> Stage 2 circular imports (2d) -> Stage 4 `TypedDict`/mypy core contracts (4d) -> Stage 3 coordinator/graph decomposition (6d).
