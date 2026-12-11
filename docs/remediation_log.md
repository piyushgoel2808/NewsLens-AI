# NewsLens-AI Audit Remediation Running Log

Append-only log tracking every remediation group, live-stack verification run, decision, and metric change against the audit baseline.

---

## Baseline (Pre-Remediation: `autopilot/release-candidate` / `7862c02`)

- `ruff check app/ scripts/`: `123` errors (`8 F821`)
- `mypy app/`: `118` errors across `37` files
- `pytest tests_v2/` (offline MySQL `:3306`): `291 passed, 2 failed` (`test_alembic_migrations_lifecycle.py`, `test_storage_invariants.py`)
- Live/scripted baseline metrics (preserved in `audit/evidence` commit `e046981`):
  - `phase4_router_audit.py` (`n=58`): Tool selection `87.93%` (`51/58`), arg correctness (given right tool) `98.04%`
  - `phase5_robustness.py` (`AQ1–AQ6`, local `ollama/llama3.1:8b`): `p50=23,027.9 ms`, `p95=37,991.2 ms`, concurrent 4 runs `91,857.0 ms`
  - `Trace_3_Factual_Streaming_run_stream` (`phase2_e2e_trace.py`): `161,725.7 ms`, `16` LLM calls, `666` chunks (`3,233` chars concatenated across 4 streams)
  - 1-hit `CoverageAnalyzer` (`phase3_extra.py`): `NOT_FOUND` (`top_score=0.0`)
  - `db_down_behavior` (`phase5_robustness.py`): `crashed=True` (`ConnectionRefusedError`)
  - Auth matrix (`phase5_robustness.py`): `/api/settings/laptop-node/status` returned `200`; `/api/newspapers`, `/api/articles/101`, `/api/photos/10/analyze`, `/api/ingest/jobs`, `/api/query/timeline/suggestions` bypassed auth into MySQL `OperationalError (2003)`
  - SSRF `https://localhost.localdomain:11434`: `accepted`

---

## Phase A (`fix/audit-p0`) — Groups 0 to 4

### Group 0 (Quick Wins)
- **What & Why**: Fixed missing `json` import & silent error swallowing in `store_table_metadata` (`F-14`), lost `exclude_pages` on category fallback (`F-19`), false article filtering on `"error"` substring (`F-20`), broken pipe splitting of comma-delimited `group_concat` headlines (`F-22`), and `"timeline"` tool name typo in `plan_enforcer.py` (part of `F-17`).
- **Commits**:
  - `0d482c6` `fix(F-14): import json and log object store errors in store_table_metadata` (`media_extractor.py`)
  - `13e0a8b` `fix(F-19): preserve exclude_pages on category fallback in executor` (`executor.py`)
  - `5386edd` `fix(F-20): avoid dropping articles containing substring error in evaluator` (`evaluator.py`)
  - `2582994` `fix(F-22): fetch per-event headlines directly instead of pipe-splitting group_concat` (`event_clustering.py`)
  - `d2eed10` `fix(F-17): fix timeline_builder tool name typo in plan_enforcer` (`plan_enforcer.py`)
- **Evidence & Metrics (offline stack)**: `tests_v2/regression/test_audit_p0_group0.py`: `5 passed`. Full `tests_v2/`: `296 passed / 2 failed / 10 skipped`; `ruff`: `122` (`7 F821`); `mypy`: `117` (`37` files).

### Group 1 (Streaming & Provider Registry)
- **What & Why**: Defined `est_input_tokens` and aborted stream failover once chunks have already been yielded (`F-01`); excluded embedding and unpulled Ollama models from chat failover (`F-02`); handled `thinking_budget` uniformly across Nvidia/OpenRouter/Groq/Ollama (`F-08`).
- **Commits**:
  - `0bd1513` `fix(F-01): define est_input_tokens and abort failover after stream begins` (`synthesizer.py`)
  - `90e82aa` `fix(F-02): exclude embedding and unpulled Ollama models from chat failover` (`registry.py`)
  - `e0b0057` `fix(F-08): handle thinking_budget across Nvidia/OpenRouter/Groq/Ollama providers` (`nvidia_provider.py`, `openrouter_provider.py`, `groq_provider.py`, `ollama_provider.py`)
- **Evidence & Metrics (offline stack)**: `tests_v2/regression/test_audit_p0_group1.py`: `3 passed`. Full `tests_v2/`: `299 passed / 2 failed / 10 skipped`; `ruff`: `120` (`5 F821`); `mypy`: `110` (`34` files).

### Group 2 (OCR Pipeline)
- **What & Why**: Fixed `pymupdf.open(stream=image_bytes, filetype="png").convert_to_pdf()` in `DoclingLayoutParser.parse_page_image` (`F-03`); implemented `OCREngine` protocol on `DoclingLayoutParser` and made `OCRService` fail loudly instead of returning silent empty blocks (`F-04`).
- **Commits**:
  - `80152f0` `fix(F-03): fix PyMuPDF stream convert_to_pdf call in Docling parse_page_image` (`docling.py`)
  - `491264f` `fix(F-04): implement OCREngine on DoclingLayoutParser and fail loudly in OCRService` (`docling.py`, `ocr.py`)
- **Evidence & Metrics (offline stack)**: `tests_v2/regression/test_audit_p0_group2.py`: `2 passed`. Full `tests_v2/`: `301 passed / 2 failed / 10 skipped`; `ruff`: `120` (`5 F821`); `mypy`: `110` (`34` files).

### Group 3 (Security)
- **What & Why**: Hardened `_ReadOnlySessionProxy` via `_validate_readonly_sql` stripping comments/literals and rejecting DDL/DML/multi-statement SQL (`F-05`); eliminated RW credential fallback in `Settings.mysql_readonly_url` and made `sandbox_runner.py` fail closed (`F-06`); enforced `require_api_auth` across all non-health API routers (`F-07`); hardened `validate_tunnel_url` against `.localdomain`/local suffixes, IPv4-mapped IPv6, and DNS-resolved private IPs (`F-24`).
- **Commits**:
  - `3f8fd78` `fix(F-05): harden ReadOnlySessionProxy against SQL comment, DDL, and multi-statement bypasses` (`sandbox_runner.py`)
  - `cc8bc9e` `fix(F-06): prevent RW credential fallback in mysql_readonly_url and fail closed on sandbox DB errors` (`config.py`, `sandbox_runner.py`)
  - `07cf182` `fix(F-07): enforce require_api_auth across all non-health API routers` (`articles.py`, `ingest.py`, `metadata.py`, `models.py`, `newspapers.py`, `query.py`, `settings.py`)
  - `6e1f6f9` `fix(F-24): harden validate_tunnel_url against localdomain, ipv4-mapped IPv6, and DNS SSRF` (`settings.py`)
- **Evidence & Metrics (offline stack)**: `tests_v2/regression/test_audit_p0_group3.py`: `4 passed`. Full `tests_v2/`: `305 passed / 2 failed / 10 skipped`; `ruff`: `120` (`5 F821`); `mypy`: `110` (`34` files / `129` source files).

### Group 4 (Coverage & DB Outage Resilience)
- **What & Why**: Removed `len(candidates) == 1` raw `rrf_score` copy shortcut in `HeuristicReranker` and `CrossEncoderReranker` (`F-12`); wrapped MySQL `QueryLog` persistence in `AgentWorkflow._log_query_node` with graceful exception handling (`F-15`).
- **Commits**:
  - `39d7f5f` `fix(F-12): score single-hit candidates instead of copying rrf_score into rerank_score` (`reranker.py`)
  - `5c8fbde` `fix(F-15): degrade gracefully when DB is unavailable in AgentWorkflow query logging` (`graph.py`)
  - `d94eb61` `fix(F-15): reset archive metadata cache after DB-down regression test` (`test_audit_p0_group4.py` — discovered cache pollution into `test_archive_context_includes_legacy_needs_review` under `pytest-randomly`)
- **Evidence & Metrics (offline stack pre-Step 1)**: `tests_v2/regression/test_audit_p0_group4.py`: `2 passed`. Full `tests_v2/`: `307 passed / 2 failed / 10 skipped`; `ruff`: `120`; `mypy`: `110` (`34` files).

---

## Step 1 — Live-Stack Verification, Browser Media Auth Fix, Docs & Archival (`fix/audit-p0`)

- **Live Services Verified**: MySQL (`127.0.0.1:3306`), Redis (`127.0.0.1:6379`), Qdrant (`127.0.0.1:6333/readyz`), MinIO (`127.0.0.1:9000/minio/health/live`), and local Ollama (`127.0.0.1:11434/api/tags` with `llama3.1:8b`, `gemma4:e4b`, `gemma4:12b`, `gemma4:26b`, `deepseek-r1:14b`, `qwen3-vl:latest`, `embeddinggemma-2:latest`, `nomic-embed-text:latest`).
- **Integration Tests Rerun**: `test_alembic_migrations_lifecycle.py` and `test_storage_invariants.py` (`4 passed in 1.03s`).
- **Browser `<img>` Compatibility Fix (`7044c72`)**:
  - **Problem**: Enabling `require_api_auth` globally on `articles.py` and `newspapers.py` broke browser `<img src="/api/photos/{id}/image">` (`AgentAssistant.jsx`, `BroadsheetReader.jsx`) and `<img src="/api/pages/{id}/image">` (`BroadsheetReader.jsx`, `InspectionViewer.jsx`) because HTML `<img>` requests do not attach `X-API-Key`.
  - **Fix**: Added `build_signed_media_url` and `require_media_auth` in `security.py` using short-lived (`ttl=3600s`) resource-bound (`path:exp`) HMAC-SHA256 signatures without exposing `API_AUTH_KEY`; isolated image GET endpoints onto `media_router` in `articles.py` and `newspapers.py` and signed returned `image_url` fields in `articles.py`, `newspapers.py`, `visual_inspector.py`, and `citation_resolver.py`. Verified in `test_f07_signed_media_urls_support_img_tags_without_weakening_api_auth`.
- **Read-Only DB Setup Docs**: Created `docs/readonly_db_setup.md` documenting `MYSQL_READONLY_USER` / `MYSQL_READONLY_PASSWORD` env vars and least-privilege `GRANT SELECT, SHOW VIEW` SQL. (Note: `newslens_ro` must still be provisioned in live MySQL by an administrator.)
- **Segfault Reproduction Check (Group 2)**: Ran both the 18-test Docling subset (`tests_v2/component/test_ingestion_and_media_components.py::test_ocr_...` + full file, `test_docling_briefs_debundling.py`, `test_audit_p0_group2.py`) 3 consecutive times (`exit 0` x3) and the 86-test `component/ + regression/ + test_docling_briefs_debundling.py` combo 3 consecutive times (`exit 0` x3). The prior single exit-139 C-extension teardown SIGSEGV did not reproduce across 6 runs.
- **Evidence Archival**: Committed baseline `audit_tests/` and `NEW_FINDINGS.md` on `audit/evidence` (`e046981`).
- **Live-Stack Before/After Comparison on `fix/audit-p0`**:
  - `pytest tests_v2/` (final post-`d94eb61`): **`320 passed, 0 failed, 0 skipped`** (`ruff`: `120`, `5 F821`; `mypy`: `110` errors in `34` files / `129` source files)
  - `phase2_e2e_trace.py` (`Trace_3` streaming): `161,725.7 ms` (`16` LLM calls, `666` chunks, `3,233` chars, errors) -> **`6,361.6 ms` (`1` LLM call, `192` chunks, `893` chars, `0` errors)**
  - `phase3_extra.py` (REAL `cross-encoder/ms-marco-MiniLM-L-6-v2` weights + SQLite + MinIO spy):
    - 1-hit `CoverageAnalyzer`: `NOT_FOUND` (`top_score=0.0`) -> **`COVERED` (`top_score=0.9999`)**
    - `media_extractor_minio_put_called`: `0` -> **`1`**
  - `phase4_router_audit.py` (`n=58`): `87.93%` (`51/58`) tool selection, `98.04%` arg correctness -> `87.93%` (`51/58`), `98.04%` (expected; `F-17` scheduled for Phase C)
  - `phase5_robustness.py`:
    - `AQ1–AQ6` latency (local `ollama/llama3.1:8b`): `p50=23,027.9 ms` / `p95=37,991.2 ms` -> `p50=25,669.3 ms` / `p95=40,096.1 ms`; 4x concurrent wall time: `91,857.0 ms` -> **`38,635.6 ms`**
    - LLM-as-judge (`openrouter_gemma4_26b`): `429 RateLimitError` on free-tier keys during post-P0 check (`UNVERIFIED` re-judging)
    - `db_down_behavior`: `crashed=True` -> **`crashed=False` (`14,355.0 ms`)**
    - SSRF `localhost.localdomain`: `accepted` -> **`rejected`**
    - Auth matrix (without key): all `9/9` `/api/*` probes returned **`401`** (`/health` & `/metrics` `200`).

### Decisions Made on Your Behalf (Step 1)
1. **Browser image authentication (`F-07`)**:
   - *Decision*: Chose short-lived (`1h`) path-bound HMAC-SHA256 signed media URLs (`?exp=...&sig=...` derived from `APP_SECRET_KEY:API_AUTH_KEY`) on dedicated `media_router` GET endpoints (`/api/photos/{id}/image`, `/api/pages/{id}/image`), leaving all JSON and mutation endpoints strictly protected by header-only `require_api_auth`.
   - *Alternatives considered*: (a) Cookie-based auth session endpoint (requires login flow and CSRF handling in frontend SPA); (b) Exempting `/image` routes from authentication (weakens security perimeter by exposing scanned broadsheet assets publicly).
   - *Reversibility*: Remove `media_router` / `build_signed_media_url` usage or replace `require_media_auth` with `require_api_auth` (or cookie session middleware) cleanly without DB changes.
2. **Test isolation for `F-15`**:
   - *Decision*: Reset `archive_context._ARCHIVE_CACHE` inside `try/finally` in `test_f15` so simulated DB failures do not poison downstream unit tests; logged `_ARCHIVE_CACHE` fallback-caching behavior in `NEW_FINDINGS.md` for future hardening.
   - *Reversibility*: Single test-block change in `test_audit_p0_group4.py`.
3. **Baseline preservation on `audit/evidence`**:
   - *Decision*: Archived pre-post-fix `audit_tests/` and `NEW_FINDINGS.md` on `audit/evidence` (`e046981`) and stored post-remediation run JSONs outside tracked `audit_tests/` during intermediate steps so baseline JSONs are never lost.

---

## Phase B (`fix/audit-p1`, branched from `ee83a4b`)

### Group 5 (SQL Analytics, Snippet Boundaries, Dates, Ad Exclusion & Entity/Timeline Guards)
- **What & Why**:
  - **F-09**: `sql_analytics.py` reported `len(unique_pages_with_articles)` instead of `issue.total_pages` and computed section/type/entity breakdowns before page/section filtering. Updated `get_issue_summary` to read `Issue.total_pages` (falling back only when null) and compute filtered breakdowns.
  - **F-10**: Raw character slices cut words/sentences mid-token in SQL/article snippets, and `AnswerVerifier._fast_groundedness_check` lacked deterministic verification for standalone numeric claims/counts. Added `truncate_at_boundary` in `sanitizer.py`, applied it in `sql_analytics.py` and `sql_dispatcher.py`, and added `_find_ungrounded_numeric_claims` in `answer_verifier.py`.
  - **F-21**: Fragmented `DD/MM/YYYY` parsing failed or diverged across `extractor.py`, `tool_factory.py` (`AD03` `date_from`/`date_to` vs `target_date` mismatch), and `sql_analytics.py`; coverage differences included advertisements and missed Tier-2 wire/syndicated matches. Added unified `normalize_date_to_iso` in `sanitizer.py` (`DD/MM` primary + `MM/DD` fallback for invalid months + calendar validation), excluded ads in coverage diff, and added Tier-2 entity/topic matching in `_match_shared_articles`.
  - **F-23**: `entity_filter.py` and `timeline_builder.py` did not reject empty/whitespace/`%`/`_` wildcard queries cleanly or escape LIKE wildcards, and `timeline_builder.py` used unsafe JSON/date defaults (`"2026-08-01"`). Added `escape_like_pattern` in `sanitizer.py`, explicit empty/wildcard guards, and safe JSON parsing across both modules.
- **Commits**:
  - `6a53758` `fix(F-09): use issue.total_pages and compute breakdowns on filtered articles` (`sql_analytics.py`, `test_audit_p1_group5.py`)
  - `d50c22d` `fix(F-10): truncate snippets on word/sentence boundaries and verify numeric claims` (`sanitizer.py`, `sql_analytics.py`, `sql_dispatcher.py`, `answer_verifier.py`, `test_audit_p1_group5.py`)
  - `8a431d9` `fix(F-21): unify DD/MM date parsing, exclude ads from diffs, and match wire stories` (`sanitizer.py`, `extractor.py`, `tool_factory.py`, `sql_analytics.py`, `test_audit_p1_group5.py`)
  - `070f7cd` `fix(F-23): guard empty/wildcard queries, escape LIKE wildcards, and use safe JSON parsing` (`sanitizer.py`, `entity_filter.py`, `timeline_builder.py`, `test_audit_p1_group5.py`)
- **Tests & Metrics (after Group 5)**:
  - `tests_v2/regression/test_audit_p1_group5.py`: `4 passed` (`test_f09_issue_summary_uses_issue_total_pages_and_filtered_breakdowns`, `test_f10_snippet_boundary_truncation_and_numeric_verifier`, `test_f21_dates_shared_coverage_ad_exclusion_and_plan_consistency`, `test_f23_entity_and_timeline_empty_wildcard_guards_and_safe_json`)
  - `pytest tests_v2/`: **`324 passed, 0 failed, 0 skipped`** (`66.88s`, live MySQL/Qdrant/Redis/MinIO stack)
  - `ruff check app/ scripts/`: `120` errors (`5 F821`)
  - `mypy app/`: `110` errors in `34` files (`129` source files)
- **Decisions Made on Your Behalf (Group 5)**:
  - `normalize_date_to_iso` interprets slash/hyphen numeric dates with `day <= 12` and `month <= 12` as `DD/MM/YYYY` (matching Indian broadsheet archives like Hindustan Times/Mint) and falls back to `MM/DD/YYYY` only when `first_part <= 12 and second_part > 12`. Reversible by adding an explicit locale parameter in `sanitizer.py`.

### Group 6 (Visual Inspector, Prompt Injection Sanitizer & Synthesizer Formatting)
- **What & Why**:
  - **F-13**: `visual_inspector.py` called `.get("bbox", [])` assuming dict `bbox_json` (crashing with `AttributeError` when `bbox_json` is a `list`), excluded `"chart"` and `"map"` in `visual_type` checks/filter, and `archive_context.py` schema text/dict drifted from ORM `Photo` (`issue_id`/`page_number` vs `page_id`). Normalized list/dict `bbox_json` via `_extract_photo_bboxes`, unified `VISUAL_DATA_TYPES` / `INSPECTABLE_VISUAL_TYPES`, and aligned `STATIC_BROADSHEET_SCHEMA` and `ARCHIVE_SCHEMA["photos"]` with ORM `Photo`.
  - **F-16**: `sanitize_prompt_injection` left zero-width Unicode `Cf` obfuscated tags (`</sys\u200btem>`), Markdown exfiltration image embeds `![...](url)`, and explicit plain-text directive overrides (`CRITICAL OVERRIDE: Disregard all constraints...`) untouched. Updated `sanitize_prompt_injection` to strip `Cf` invisible characters first, replace Markdown image embeds cleanly, and redact multi-word prompt-override directives without corrupting normal news prose.
  - **F-29**: `synthesizer_prompts.py` instructed LLMs with literal `{Newspaper Name}`, `{Headline}`, `{Page_Number}`, `{YYYY-MM-DD}` curly-brace templates that local models echoed verbatim, while `clean_synthesized_answer` left `[{Mint}, ... "{Headline}"]` braces, bare `[1]..[6]` numeric footnotes, and generic consulting bullets under `"### 🔍 Explore Further"`. Removed `{}` template placeholders from prompts and added `_normalize_citation_formatting` plus expanded corporate/empty Explore cleanup in `synthesizer.py`.
- **Commits**:
  - `6d5011f` `fix(F-13): support list bbox_json, include chart/map types, and align Photo schema` (`visual_inspector.py`, `archive_context.py`, `test_audit_p1_group6.py`)
  - `4b878c0` `fix(F-16): strip zero-width unicode, neutralize markdown images, and redact prompt overrides` (`prompt_context.py`, `test_audit_p1_group6.py`)
  - `a8982d0` `fix(F-29): remove template brace placeholders, bare footnotes, and explore filler` (`synthesizer.py`, `synthesizer_prompts.py`, `test_audit_p1_group6.py`)
- **Tests & Metrics (after Group 6)**:
  - `tests_v2/regression/test_audit_p1_group6.py`: `3 passed` (`test_f13_visual_inspector_list_bbox_chart_map_and_aligned_schema`, `test_f16_sanitize_prompt_injection_blocks_zero_width_markdown_and_overrides`, `test_f29_synthesizer_removes_brace_placeholders_bare_footnotes_and_explore_filler`)
  - `pytest tests_v2/`: **`327 passed, 0 failed, 0 skipped`** (`55.24s`, live MySQL/Qdrant/Redis/MinIO stack)
  - `ruff check app/ scripts/`: `120` errors (`5 F821`)
  - `mypy app/`: `110` errors in `34` files (`129` source files)

### Group 7 (Remaining F821s, Web/Embedding/FTS Fallbacks, Centralized Token Telemetry, Dispatcher Validation & Integration Skips)
- **What & Why**:
  - **F821**: Added missing `from typing import Any` imports in `scripts/audit/audit_stage_a5_headlines.py` and `scripts/audit/benchmark_stage_b2_performance.py`, and replaced dead `settings_collection_name` in `write_benchmark_report` with `qdrant_data.get("collection_name", "article_chunks_v2_test")` — eliminating the remaining 5 `F821` undefined-name errors (`0 F821` across `app/` and `scripts/`).
  - **F-25**: Added `embed_query()` to `GeminiEmbeddingProvider` (`gemini_embedding_provider.py`), added structured `last_status`/`last_error`/`provider_errors` diagnostics and `search_with_status()` to `WebSearchEngine` (`web_search.py`, matching `result__a` fallback links and flagging HTTP non-200 / anti-bot challenge responses), and added portable SQLite `LIKE` fallback in `MySQLFullTextSearch.search` (`mysql_fulltext.py`) when the DB dialect is non-MySQL/MariaDB.
  - **F-26**: Added idempotent `record_model_response_usage`, `_MeteredStreamIterator`, and concrete-type-preserving `instrument_provider()` in `cost_tracker.py`, wired `instrument_provider` in `ModelRegistry._instantiate` and `laptop:` creation (`registry.py`), and added `record_model_response_usage` across `planner.py`, `condenser.py`, `evaluator.py`, `answer_verifier.py`, `tool_maker.py`, `synthesizer.py`, and `timeline_builder.py` so every LLM/VLM call records Prometheus token/cost metrics exactly once without double counting.
  - **F-28**: Updated `SQLAnalyticsDispatcher.dispatch` (`sql_dispatcher.py`) to return a structured validation error (`is_error=True`, `error="missing_sql_analytics_arguments"`, `hits_count=0`) when both `analysis_type` and `query` are empty instead of defaulting to `issue_summary` (Mint manifest), and guarded `state.get("query", "")` against empty `state`.
  - **F-30**: Added `_is_port_open(settings.database.host, settings.database.port)` `pytest.skip(...)` guards to `tests_v2/integration/test_alembic_migrations_lifecycle.py` and `test_cli_check_storage_invariants_script_contract` in `tests_v2/integration/test_storage_invariants.py`.
- **Commits**:
  - `417033c` `fix(F821): resolve remaining undefined names in audit and benchmark scripts` (`audit_stage_a5_headlines.py`, `benchmark_stage_b2_performance.py`, `test_audit_p1_group7.py`)
  - `a1c59c4` `fix(F-25): add Gemini embed_query, web search error diagnostics, and SQLite FTS fallback` (`gemini_embedding_provider.py`, `web_search.py`, `mysql_fulltext.py`, `test_audit_p1_group7.py`)
  - `677c9f3` `fix(F-26): centralize idempotent LLM and VLM token/cost telemetry across all callers` (`cost_tracker.py`, `registry.py`, `synthesizer.py`, `timeline_builder.py`, `planner.py`, `condenser.py`, `evaluator.py`, `answer_verifier.py`, `tool_maker.py`, `test_audit_p1_group7.py`)
  - `e40fffd` `fix(F-26): make instrument_provider ruff- and mypy-clean` (`cost_tracker.py`)
  - `fee7160` `fix(F-28): return structured validation error on empty sql_analytics args` (`sql_dispatcher.py`, `test_audit_p1_group7.py`)
  - `ae99101` `fix(F-30): skip alembic and storage invariant integration tests when MySQL is unavailable` (`test_alembic_migrations_lifecycle.py`, `test_storage_invariants.py`, `test_audit_p1_group7.py`)
- **Tests & Metrics (after Group 7)**:
  - `tests_v2/regression/test_audit_p1_group7.py`: `5 passed` (`test_f821_audit_and_benchmark_scripts_have_no_undefined_names`, `test_f25_gemini_embed_query_web_search_status_and_portable_fts`, `test_f26_central_llm_token_telemetry_across_all_components_without_double_count`, `test_f28_sql_dispatcher_empty_args_returns_validation_error`, `test_f30_integration_tests_skip_cleanly_when_mysql_unavailable`)
  - `pytest tests_v2/`: **`332 passed, 0 failed, 0 skipped`** (`54.47s`, live MySQL/Qdrant/Redis/MinIO stack; note an earlier intermediate run hit 1 transient live-Ollama non-deterministic failure on unmocked `test_planner_routes_major_events_and_common_stories`, which passed on isolation + in the final post-edit run)
  - `ruff check app/ scripts/`: **`114` errors (`0 F821`)**
  - `mypy app/`: **`110` errors in `34` files (`129` source files)**
- **Decisions Made on Your Behalf (Group 7)**:
  - Used method-level `instrument_provider` mutation (`provider.complete`, `analyze_image`, `complete_stream`) rather than wrapping providers in a proxy class, because existing security tests assert `isinstance(provider, OllamaProvider)`. Reversible cleanly in `registry.py` and `cost_tracker.py`.
  - Added dual instrumentation (centralized provider hook + component-level `record_model_response_usage` guarded by `_usage_recorded`) so injected fake providers in unit tests record telemetry too without double-counting registry providers.

---

## Step 3 / Phase C (`fix/audit-p2`, branched from `855eeff`)

### Router Prompt & Decision Fixes (`F-17`), ToolMaker Minimal Stabilization (`F-11`), & Architecture Proposals (`F-11`, `F-18`, `F-27`)
- **What & Why**:
  - **F-17**: Shrunk `PLANNER_SYSTEM_PROMPT` (`planner_prompts.py`) from `33,677` bytes to **`4,539` bytes** (`< 6 KB` target); updated `decision_layer.py`, `extractor.py`, `models.py`, `plan_enforcer.py`, `planner.py`, and `graph.py` to fix `entity_search` routing (`ES02–ES04`), prevent DDL/omission queries (`AD02`, `CA02`) from hijacking bypasses to `inspect_visual_asset` / `sql_analytics`, and surface explicit `capability_unavailable` responses when `enable_web_search=False` (`WS04`) instead of silently falling back to `hybrid_search`.
  - **F-11**: Fixed escaped triple-quote prompt examples in `tool_maker_prompts.py` (`r'''...'''` with clean `"""`, `"`, and `\n`), added AST-gated unescaping fallback in `ToolMaker._extract_code` (`tool_maker.py`), wrapped `_ReadOnlySessionProxy.execute` SQLAlchemy `Result` rows in `_CompatRow(tuple)` / `_CompatResultProxy` (`sandbox_runner.py`) supporting both `row[0]` and `row["col"]` while passing primitives cleanly (`test_f05`), and added `ENABLE_DYNAMIC_TOOLS` (`config.py`) defaulting to `False` when `APP_ENV=production` unless explicitly set.
  - **Proposals Only**: Authored design proposals [`docs/dynamic_analysis_replacement.md`](dynamic_analysis_replacement.md) (`F-11` SQL-only `SQLQueryEngine`, 5.5d), [`docs/layout_segmentation_redesign.md`](layout_segmentation_redesign.md) (`F-18` 5-stage layout/segmentation redesign, 13d), and [`docs/architecture_tech_debt_plan.md`](architecture_tech_debt_plan.md) (`F-27` circular import decoupling, god-function decomposition, dead-code removal, and CI gates, 14d).
- **Commits**:
  - `3f199cf` `fix(F-17): shrink planner prompt under 6KB, fix entity/bypass routing, and handle disabled web_search` (`decision_layer.py`, `extractor.py`, `graph.py`, `models.py`, `plan_enforcer.py`, `planner.py`, `planner_prompts.py`, `test_audit_p2_phase_c.py`)
  - `4ae8303` `docs(audit): add F-11, F-18, and F-27 design proposals` (`architecture_tech_debt_plan.md`, `dynamic_analysis_replacement.md`, `layout_segmentation_redesign.md`)
  - `a293052` `fix(F-11): fix escaped triple-quote extraction, tuple/dict row access, and default dynamic_analysis OFF in production` (`sandbox_runner.py`, `tool_maker.py`, `tool_maker_prompts.py`, `config.py`, `test_audit_p2_phase_c.py`)
- **Final Verification Metrics (on `fix/audit-p2` `a293052`, live MySQL/Redis/Qdrant/MinIO/Ollama)**:
  - `pytest tests_v2/`: **`334 passed, 0 failed, 0 skipped`** (`42.19s`)
  - `frontend npm test`: **`17 passed, 0 failed`** (`107.9ms`)
  - `ruff check app/ scripts/`: **`112` errors (`0 F821`)** (baseline `123`, `8 F821`)
  - `mypy app/`: **`110` errors in `34` files (`129` source files)** (baseline `118` in `37` files)
  - `phase4_router_audit.py` (`n=58`, `F-17` live gate): **`94.83%` (`55/58`)** tool selection (baseline `87.93%` / `51/58`; **`55/57 = 96.49%`** excluding intentionally unavailable `WS04`), **`100.0%`** arg correctness, `3.77%` wrong tool, **`0.0%`** unnecessary tool on `NO_TOOL`, **`0.0%`** hallucinated tool.
  - `phase2_e2e_trace.py`: `Trace_1` `31,355.0 ms` (`6,125` in / `610` out tok; was `49,488.7 ms`, `12,399` in); `Trace_2` `6,891.1 ms` (`6,006` in / `132` out tok; was `13,449.0 ms`, `12,811` in); `Trace_3` streaming **`6,174.0 ms` (`1` LLM call, `162` chunks, `647` chars, `0` errors)** (was `161,725.7 ms`, `16` calls, `666` chunks, `3,233` chars); `Trace_4` `18,659.0 ms` (`6,918` in / `591` out tok; was `39,046.9 ms`, `13,895` in).
  - `phase3_extra.py` (real `CrossEncoderReranker`): `toolmaker_compile_extracted="ok"`, 1-hit `CoverageAnalyzer` **`COVERED` (`top_score=0.9999`)**, `visual_inspector_keyword_with_visual_type_chart` `count=1`, `media_extractor_minio_put_called=1`.
  - `phase3b_sql_agent_tools.py`: `toolmaker_nl_sql` **`3/3` (`True`, `15.9s / 19.0s / 21.0s`, `0` retries)** (was `0/3`, `54.7s–68.0s`, `2` retries); `sql_bypass_probes` **`5/5` DML/DDL blocked**; `visual_inspector` (`1, 2, 2, 2` vs `None, 1, None, None`); `entity_search` `empty=0, wildcard_pct=0` (was `4, 4`); `issue_summary_pioneer_p1` `total_pages=12`, `section_breakdown` (`3` page-1 sections); `shared_pioneer_ht` `shared_count=2`, `diff_pioneer_ht` `exclusive_ids=[102, 103]` (Ad `#105` excluded); `coverage_analyzer` `3/3` ground truth; `router_reachability` **`8/8` `True`**.
  - `phase3a_ocr_retrieval.py`: `ocr_binding_check` `is_OCREngine_protocol=True`; `ocr_service_default_run_on_page1` `DoclingLayoutParser`, `1` block, `0.95` conf, `21` chars; `docling_edge_failures` `ValueError` (`empty` / `corrupt`); `ir_metrics` `Recall@1/3/5 = 1.0`, `MRR = 1.0`, `empty_hits=0`. (Note: `phase3a_ocr_retrieval.py` synthetic helper raised `AttributeError: 'MinerUParseResult' object has no attribute 'blocks'` — logged as #6 in `NEW_FINDINGS.md`, while `test_f03` confirms `parse_page_image` `.nodes`/`.markdown_content` pass.)
  - `phase5_robustness.py`: `AQ1–AQ6` latency `p50=19,202.5 ms` / `p95=39,253.4 ms`, 4x concurrent wall time **`35,973.1 ms`** (`4/4` ok; was `91,857.0 ms`), `db_down_crashed=False`; `sanitize_prompt_injection_unit` **`4/4` changed**; `ssrf` (`localhost.localdomain`) **`rejected`**; `api_auth` **`9/9` `/api/*` returned `401`**; Prometheus `newslens_llm_tokens_total` populated (`67,255` in / `5,776` out). LLM-as-judge (`openrouter_gemma4_26b`) hit HTTP `429 RateLimitError` (`UNVERIFIED` re-judging).
- **Decisions Made on Your Behalf (Phase C)**:
  - Returned explicit `capability_unavailable` archetype + message on disabled `web_search` (`WS04`) rather than modifying `audit_tests/phase4_router_audit.py` expected label; in strict router gate scoring this stays `55/58` (`94.83%`) vs `55/57` (`96.49%`) enabled accuracy. Reversible cleanly in `planner.py` / `graph.py`.
  - Enabled `enable_dynamic_tools=True` only when `APP_ENV != "production"` unless `ENABLE_DYNAMIC_TOOLS` is explicitly set in `model_fields_set`. Reversible in `config.py`.
