# NewsLens-AI Audit Remediation Report

> **Target Branch**: `fix/audit-p2` (built on `autopilot/release-candidate` @ `7862c02` -> `fix/audit-p0` @ `ee83a4b` -> `fix/audit-p1` @ `855eeff` -> `fix/audit-p2` @ `a293052` / `e50b69f` — see [remediation_log.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/remediation_log.md))
> **Verification Status**: Re-verified after the final code commit (`a293052`) across the full backend test suite (`334 passed, 0 failed, 0 skipped`), frontend contract tests (`17 passed, 0 failed`), static analysis (`ruff`, `mypy`), and the live local stack (MySQL, Redis, Qdrant, MinIO, Ollama). Cloud LLM keys and OpenRouter free-tier judging (`429 RateLimitError`) remain unverified on paid tiers.

---

## 1. Executive Summary

- **Before vs. After Picture**: Before remediation, NewsLens-AI crashed on streaming answers (`161.7s` across 16 failover loops), crashed 100% when running OCR directly on page images, allowed SQL mutation bypasses (`4/5` probes executed) and unauthenticated access to cost-bearing API endpoints, reported false negatives on single-hit coverage checks, failed all `3/3` dynamic SQL analytics scripts, and bloated every planner call with a `33.7 KB` system prompt (~`12.4K–13.9K` input tokens per request). After Phases A, B, and C, all **27 actionable bugs and security vulnerabilities fixed in scope** pass deterministic regression tests (`31` new tests in `backend/tests_v2/regression/`), the full test suite passes **`334/334`** cleanly (`42.2s`), router accuracy rose from **`87.93%` (`51/58`)** to **`94.83%` (`55/58`)** (**`96.49%` / `55/57`** on enabled tools), streaming dropped from **`161.7s` to `6.2s`**, planner prompt size dropped by **86.5%** (`33,677` -> `4,539` bytes), cutting E2E input tokens roughly in half (`~6.0K–6.9K` per run), and dynamic NL->SQL compilation improved from **`0/3` to `3/3`** on the local stack.
- **What Is Now Safe**: API endpoints enforce `X-API-Key` authentication (with short-lived signed URLs keeping browser `<img>` tags working); the dynamic code sandbox strips SQL comments/DDL and refuses to fall back to read-write DB credentials; SSRF validation resolves DNS and blocks private/local hostnames; prompt sanitization strips zero-width obfuscation, markdown exfiltration images, and override commands; database outages degrade instead of crashing; all LLM token costs are metered into Prometheus; and dynamic Python execution defaults OFF in production.
- **What Is Still Risky**: Production MySQL still needs a manually created read-only DB user (`newslens_ro`); broadsheet PDF layout segmentation still misclassifies some mastheads/ads and merges adjacent stories (`F-18`, design proposal only); `112` non-critical `ruff` style warnings and `110` `mypy` typing errors remain (`F-27`, design proposal only); and external paid API providers (OpenRouter judge hit HTTP `429`; paid Gemini/Serper/Tavily keys were not run live).
- **Go / No-Go Update**: **CONDITIONAL GO FOR STAGING / CONTROLLED PRODUCTION** (upgraded from **NO-GO**). Safe to deploy for digital/query workloads **only after** creating the MySQL `newslens_ro` user (see [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md)), configuring `APP_ENV=production`, `API_AUTH_KEY`, and a non-default `LAPTOP_ADMIN_PIN` (keeping `ENABLE_DYNAMIC_TOOLS=false` default), and understanding that noisy/multi-column broadsheet ingestion (`F-18`) requires human review (`NEEDS_REVIEW`) until the Phase C layout redesign is built.

---

## 2. What Was Done (`F-01` to `F-30` + `F821`)

| ID | Status | Commit Hash(es) | Files Changed |
| :--- | :--- | :--- | :--- |
| **F-01** | `DONE` | `0bd1513` | [synthesizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/synthesizer.py), [test_audit_p0_group1.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group1.py) |
| **F-02** | `DONE` | `90e82aa` | [registry.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/registry.py), [test_audit_p0_group1.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group1.py) |
| **F-03** | `DONE` | `80152f0` | [docling.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/parsers/docling.py), [test_audit_p0_group2.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group2.py) |
| **F-04** | `DONE` | `491264f` | [docling.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/parsers/docling.py), [ocr.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/parsers/ocr.py), [test_audit_p0_group2.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group2.py) |
| **F-05** | `DONE` | `3f8fd78`, `a293052` | [sandbox_runner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py), [test_audit_p0_group3.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group3.py) |
| **F-06** | `PARTIAL` | `cc8bc9e`, `ee83a4b` | [config.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py), [sandbox_runner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py), [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md), [test_audit_p0_group3.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group3.py) |
| **F-07** | `DONE` | `07cf182`, `7044c72` | [security.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/security.py), [main.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/main.py), [articles.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/articles.py), [ingest.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/ingest.py), [metadata.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/metadata.py), [models.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/models.py), [newspapers.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/newspapers.py), [query.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/query.py), [settings.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/settings.py), [visual_inspector.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/visual_inspector.py), [citation_resolver.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/citation_resolver.py), [test_audit_p0_group3.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group3.py) |
| **F-08** | `DONE` | `e0b0057` | [groq_provider.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/groq_provider.py), [nvidia_provider.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/nvidia_provider.py), [ollama_provider.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/ollama_provider.py), [openrouter_provider.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/openrouter_provider.py), [test_audit_p0_group1.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group1.py) |
| **F-09** | `DONE` | `6a53758` | [sql_analytics.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sql_analytics.py), [test_audit_p1_group5.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group5.py) |
| **F-10** | `DONE` | `d50c22d` | [sanitizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sanitizer.py), [sql_analytics.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sql_analytics.py), [sql_dispatcher.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sql_dispatcher.py), [answer_verifier.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/answer_verifier.py), [test_audit_p1_group5.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group5.py) |
| **F-11** | `PARTIAL` | `a293052`, `4ae8303` | [config.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py), [tool_maker_prompts.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/tool_maker_prompts.py), [tool_maker.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/tool_maker.py), [sandbox_runner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sandbox_runner.py), [dynamic_analysis_replacement.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/dynamic_analysis_replacement.md), [test_audit_p2_phase_c.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p2_phase_c.py) |
| **F-12** | `DONE` | `39d7f5f` | [reranker.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/reranker.py), [test_audit_p0_group4.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group4.py) |
| **F-13** | `DONE` | `6d5011f` | [visual_inspector.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/visual_inspector.py), [archive_context.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/archive_context.py), [test_audit_p1_group6.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group6.py) |
| **F-14** | `DONE` | `0d482c6` | [media_extractor.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/media_extractor.py), [test_audit_p0_group0.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group0.py) |
| **F-15** | `DONE` | `5c8fbde`, `d94eb61` | [graph.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/graph.py), [test_audit_p0_group4.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group4.py) |
| **F-16** | `DONE` | `4b878c0` | [prompt_context.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/prompt_context.py), [test_audit_p1_group6.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group6.py) |
| **F-17** | `DONE` | `d2eed10`, `3f199cf` | [plan_enforcer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/plan_enforcer.py), [planner_prompts.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/planner_prompts.py), [planner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/planner.py), [decision_layer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/decision_layer.py), [extractor.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/extractor.py), [models.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/models.py), [graph.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/graph.py), [test_audit_p0_group0.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group0.py), [test_audit_p2_phase_c.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p2_phase_c.py) |
| **F-18** | `NOT DONE` | `4ae8303` (design doc) | [layout_segmentation_redesign.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/layout_segmentation_redesign.md) |
| **F-19** | `DONE` | `13e0a8b` | [executor.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/executor.py), [test_audit_p0_group0.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group0.py) |
| **F-20** | `DONE` | `5386edd` | [evaluator.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/evaluator.py), [test_audit_p0_group0.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group0.py) |
| **F-21** | `DONE` | `8a431d9` | [sanitizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sanitizer.py), [extractor.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/extractor.py), [tool_factory.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/tool_factory.py), [sql_analytics.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sql_analytics.py), [test_audit_p1_group5.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group5.py) |
| **F-22** | `DONE` | `2582994` | [event_clustering.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/analytics/event_clustering.py), [test_audit_p0_group0.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group0.py) |
| **F-23** | `DONE` | `070f7cd` | [sanitizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sanitizer.py), [entity_filter.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/entity_filter.py), [timeline_builder.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/timeline_builder.py), [test_audit_p1_group5.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group5.py) |
| **F-24** | `DONE` | `6e1f6f9` | [settings.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/settings.py), [test_audit_p0_group3.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p0_group3.py) |
| **F-25** | `DONE` | `a1c59c4` | [gemini_embedding_provider.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/gemini_embedding_provider.py), [web_search.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/web_search.py), [mysql_fulltext.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/storage/mysql_fulltext.py), [test_audit_p1_group7.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group7.py) |
| **F-26** | `DONE` | `677c9f3`, `e40fffd`, `417033c` | [cost_tracker.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/cost_tracker.py), [registry.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/registry.py), [planner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/planner.py), [condenser.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/condenser.py), [evaluator.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/evaluator.py), [answer_verifier.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/answer_verifier.py), [tool_maker.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/tool_maker.py), [synthesizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/synthesizer.py), [timeline_builder.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/timeline_builder.py), [audit_stage_a5_headlines.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/scripts/audit/audit_stage_a5_headlines.py), [benchmark_stage_b2_performance.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/scripts/audit/benchmark_stage_b2_performance.py), [test_audit_p1_group7.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group7.py) |
| **F-27** | `NOT DONE` | `4ae8303` (design doc) | [architecture_tech_debt_plan.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/architecture_tech_debt_plan.md) |
| **F-28** | `DONE` | `fee7160` | [sql_dispatcher.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/sql_dispatcher.py), [test_audit_p1_group7.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group7.py) |
| **F-29** | `DONE` | `a8982d0` | [synthesizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/synthesizer.py), [synthesizer_prompts.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/synthesizer_prompts.py), [test_audit_p1_group6.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group6.py) |
| **F-30** | `DONE` | `ae99101` | [test_alembic_migrations_lifecycle.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/integration/test_alembic_migrations_lifecycle.py), [test_storage_invariants.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/integration/test_storage_invariants.py), [test_audit_p1_group7.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/regression/test_audit_p1_group7.py) |

*(Note: `8 F821` undefined-name errors in baseline `ruff` were resolved across commits `0d482c6`, `0bd1513`, `90e82aa`, and `417033c`.)*

---

## 3. Why and How, Per Finding

### F-01 (`DONE`): Streaming Answer Crash & 16x Failover Concatenation
- **Problem**: `synthesize_stream` referenced an undefined variable `est_input_tokens` after already yielding text chunks, triggering `NameError` and causing the failover loop to retry 16 backup models (`161.7s` total, `3,233` stitched characters in `Trace_3`).
- **Why it mattered**: Users saw four repetitive answers concatenated into one response with zero clickable citations and extreme latency.
- **How it was fixed**: Defined `est_input_tokens` from message contents and halted failover immediately once `streamed_any` is `True`. Proved by `test_f01_synthesize_stream_does_not_failover_after_yielding_chunks`; `Trace_3` dropped from `161,725.7 ms` (`16` calls, `666` chunks) to **`6,174.0 ms` (`1` call, `162` chunks, `0` errors)**.

### F-02 (`DONE`): Embedding Models & Missing Ollama Tags in Chat Failover
- **Problem**: The provider failover list included vector-embedding models (`nomic-embed-text`, `text-embedding-3-large`) and unpulled local Ollama tags (`nemotron-3.5-lightning:latest`, `qwen2.5vl:7b`), causing HTTP `400` / `404` cascade failures.
- **Why it mattered**: Whenever a primary LLM failed or errored, requests burned seconds failing against non-chat or missing models.
- **How it was fixed**: Filtered failover candidates strictly to chat-capable models and probed local Ollama tags before selecting candidates. Proved by `test_f02_registry_excludes_embeddings_and_unpulled_ollama_from_chat_failover` and `Trace_3` zero-failover execution.

### F-03 (`DONE`): Direct Image OCR Crash in `DoclingLayoutParser.parse_page_image`
- **Problem**: Calling `img_doc.convert_to_pdf(image_bytes)` on an empty PyMuPDF `Document` failed 100% of the time with `TypeError: '<' not supported between instances of 'bytes' and 'int'` (`CER=1.0`, `WER=1.0`).
- **Why it mattered**: Scanning uploaded images or individual broadsheet page images crashed before any OCR could run.
- **How it was fixed**: Opened `image_bytes` directly with `pymupdf.open(stream=image_bytes, filetype="png").convert_to_pdf()` and added explicit validation for empty or corrupt bytes. Proved by `test_f03_docling_parse_page_image_extracts_text_and_rejects_invalid_bytes` (`REPO`/`CENTRAL BANK` extracted cleanly, `ValueError` on bad bytes) and Phase 3A `docling_edge_failures` raising clean `ValueError`s. *(See New Finding #6 for an attribute mismatch in the `phase3a_ocr_retrieval.py` helper script.)*

### F-04 (`DONE`): `OCRService` Protocol Mismatch & Silent Empty Results
- **Problem**: `DoclingLayoutParser` did not satisfy the `OCREngine` protocol (`is_OCREngine_protocol=False`), forcing `OCRService` to fall back to disabled/failing cloud `GeminiProvider` calls (`403`) or return empty `0`-block results silently.
- **Why it mattered**: OCR jobs appeared to run without raising errors while saving zero extracted text for downstream search.
- **How it was fixed**: Implemented the `OCREngine` protocol on `DoclingLayoutParser` and made `OCRService` raise explicit errors on missing engines or empty image payloads. Proved by `test_f04_docling_implements_ocr_engine_and_ocr_service_fails_loudly` and live Phase 3A `ocr_binding_check: True` / `ocr_service_default_run_on_page1: DoclingLayoutParser, 1 block, 0.95 confidence`.

### F-05 (`DONE`): SQL Comment/Newline/DDL Bypasses in Sandbox Read-Only Proxy
- **Problem**: `_ReadOnlySessionProxy` checked raw substring prefixes, letting `DELETE/**/FROM`, `DELETE\nFROM`, `CREATE TABLE`, and `REPLACE INTO` execute (`4/5` mutations succeeded in Phase 3B).
- **Why it mattered**: Any LLM-generated Python tool could delete or corrupt database tables despite claiming to be read-only.
- **How it was fixed**: Added `_validate_readonly_sql` to strip SQL comments and literals, ban stacked `;` statements, block write/admin SQL keywords, require single `SELECT`/`WITH` statements, and preserve non-Result mock returns safely. Proved by `test_f05_readonly_session_proxy_blocks_sql_bypass_vectors` and live Phase 3B `readonly_proxy_sql_bypass_probes`: **`5/5` mutations blocked** while `SELECT COUNT(*)` succeeded.

### F-06 (`PARTIAL`): Sandbox Fallback to Read-Write Database User
- **Problem**: When `MYSQL_READONLY_USER` was unset, `Settings.mysql_readonly_url` silently returned the read-write application DSN (`newslens`), and `sandbox_runner.py` suppressed errors when setting `SET SESSION TRANSACTION READ ONLY`.
- **Why it mattered**: Generated sandbox scripts ran with full DB write privileges in default configurations.
- **How it was fixed**: Stopped falling back to the RW user in `mysql_readonly_url` (returning `""` when unset or equal to `mysql_user`), enforced fail-closed read-only initialization in `sandbox_runner.py`, and documented DBA setup in [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md). Proved by `test_f06_readonly_db_url_refuses_rw_fallback_and_runner_fails_closed` and live Phase 3B `sandbox_dead_mysql_behavior` (`PermissionError`). Marked `PARTIAL` because provisioning the actual `newslens_ro` MySQL user requires administrator execution.

### F-07 (`DONE`): Unauthenticated API Endpoints + Browser `<img>` Auth Support
- **Problem**: `21/47` API endpoints lacked `require_api_auth`, allowing unauthenticated callers into database queries and costly VLM analysis (`POST /api/photos/{photo_id}/analyze`).
- **Why it mattered**: Anyone reaching the API could trigger expensive VLM calls or enumerate internal article/ingest metadata without an API key.
- **How it was fixed**: Applied `require_api_auth` globally across all non-health API routers, and added short-lived (`1h`) path-bound HMAC signed URLs (`build_signed_media_url` / `require_media_auth`) for dedicated image routes (`/api/photos/{id}/image`, `/api/pages/{id}/image`) so native HTML `<img>` tags continue rendering. Proved by `test_f07_all_non_health_api_routes_enforce_api_auth`, `test_f07_signed_media_urls_support_img_tags_without_weakening_api_auth`, and Phase 5 (`9/9` protected `/api/*` probes returned **`401`** vs `3/9` before).

### F-08 (`DONE`): Inconsistent `thinking_budget` Handling & Empty Local JSON Responses
- **Problem**: `NvidiaProvider.complete_stream` crashed on `thinking_budget`, while `OllamaProvider` ignored `thinking_budget=0`, starving local `gemma4:12b` into empty output strings (`4/6` empty JSON failures).
- **Why it mattered**: Reasoning models consumed their output token budget on internal thoughts and failed structured JSON tasks.
- **How it was fixed**: Standardized `thinking_budget` signatures across Nvidia, OpenRouter, Groq, and Ollama providers, mapping `<= 0` to `think=False` in Ollama. Proved by `test_f08_providers_accept_thinking_budget_and_ollama_disables_thinking`.

### F-09 (`DONE`): Wrong Issue Page Counts & Unfiltered Section Breakdowns
- **Problem**: `get_issue_summary` counted only ingested ORM page rows (`3` instead of `12` in `Trace_2`) and calculated section/type counts *before* applying `page_filter`.
- **Why it mattered**: Users asking about a single page or total pages in an edition got wrong counts and articles from unrelated pages mixed into the summary.
- **How it was fixed**: Used `Issue.total_pages` when present and computed breakdowns exclusively on the filtered article set. Proved by `test_f09_issue_summary_uses_issue_total_pages_and_filtered_breakdowns`; live Phase 3B `issue_summary_pioneer_p1` changed `total_pages` from `3` -> **`12`** and restricted `section_breakdown` to only the `3` Page-1 sections.

### F-10 (`DONE`): Mid-Number Snippet Cuts & Permissive Hallucination Checker
- **Problem**: Truncating snippets at `160` raw characters cut numbers in half (`"...36 of 5"` instead of `59`), causing the LLM to invent `"36 of 50"` (`AQ3`), while the fast-floor verifier stamped quality `1.0` without checking numbers.
- **Why it mattered**: Models invented plausible-looking statistics whenever snippets were truncated mid-digit.
- **How it was fixed**: Added `truncate_at_boundary` in `sanitizer.py` (`>= 300`-char sentence/word boundary slicing) and `_find_ungrounded_numeric_claims` in `answer_verifier.py` to catch numbers missing from source evidence. Proved by `test_f10_snippet_boundary_truncation_and_numeric_verifier`; in live Phase 5 `db_down_behavior`, the verifier caught and blocked a fabricated numeric figure (`23`) when evidence was empty.

### F-11 (`PARTIAL`): Dynamic Analysis Syntax Errors, Row Indexing Crashes & Production Flag
- **Problem**: `ToolMaker` prompts included literal escaped `\"\"\"` quotes that local models copied (`0/3` scripts compiled in Phase 3B, wasting `55–68s` each), LLM code failed indexing SQLAlchemy tuple `Row`s by column string (`row["article_count"]`), and arbitrary LLM Python execution was enabled by default even in production.
- **Why it mattered**: Every complex analytical query burned ~1 minute failing, and production servers exposed an avoidable dynamic code execution surface.
- **How it was fixed (minimal Phase C scope)**: Cleaned `tool_maker_prompts.py` using `r'''...'''` with unescaped `"""` and `\n`, added AST-gated unescaping in `ToolMaker._extract_code`, wrapped `_ReadOnlySessionProxy.execute` SQLAlchemy `Result` rows in `_CompatRow(tuple)` / `_CompatResultProxy` supporting both `row[0]` and `row["col"]`, defaulted `ENABLE_DYNAMIC_TOOLS=False` when `APP_ENV=production`, and authored a full SQL-only replacement proposal in [dynamic_analysis_replacement.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/dynamic_analysis_replacement.md). Proved by `test_f11_tool_maker_unescaping_row_indexing_and_production_flag` and live Phase 3B **`toolmaker_nl_sql`: `3/3` succeeded on attempt 0** (`15.9s`, `19.0s`, `21.0s` vs `0/3` before). Marked `PARTIAL` pending future SQL-only rewrite.

### F-12 (`DONE`): False Negative on Single-Candidate `CoverageAnalyzer` Matches
- **Problem**: When `hybrid_search` found exactly `1` matching article, `HeuristicReranker` and `CrossEncoderReranker` skipped scoring and copied the low `rrf_score` (`~0.016`) as `rerank_score`, causing `CoverageAnalyzer` to report `NOT_FOUND` (`0.0`).
- **Why it mattered**: Newspapers that actually published an exact matching article were wrongly accused of omitting it.
- **How it was fixed**: Removed the `len(candidates) == 1` bypass so even a single candidate receives a real cross-encoder `[0, 1]` score. Proved by `test_f12_single_hit_rerank_scores_candidate_instead_of_copying_rrf_to_coverage` and live `phase3_extra.py` with the real CrossEncoder (`NOT_FOUND` `0.0` -> **`COVERED`, `top_score=0.9999`**).

### F-13 (`DONE`): `VisualInspectionEngine` Crash on List Bounding Boxes & Schema Drift
- **Problem**: `VisualInspectionEngine` crashed with `AttributeError: 'list' object has no attribute 'get'` when `Photo.bbox_json` stored a JSON list, omitted `"chart"` and `"map"` visual types, and `ARCHIVE_SCHEMA` listed non-existent `photos` columns (`issue_id`).
- **Why it mattered**: Visual chart/photo lookup queries crashed or returned `0` results on valid database records.
- **How it was fixed**: Added `_extract_photo_bboxes` supporting both `list` and `dict` bounding-box formats, unified `VISUAL_DATA_TYPES` / `INSPECTABLE_VISUAL_TYPES` to include `"chart"` and `"map"`, and aligned `STATIC_BROADSHEET_SCHEMA` and `ARCHIVE_SCHEMA["photos"]` with ORM `Photo`. Proved by `test_f13_visual_inspector_list_bbox_chart_map_and_aligned_schema` and Phase 3B `visual_inspector`: **`(1, 2, 2, 2)` hits** (was `(None, 1, None, None)`).

### F-14 (`DONE`): Silent Failure Uploading Extracted Table JSON (`NameError: json`)
- **Problem**: `MediaExtractor.store_table_metadata` called `json.dumps()` without importing `json` inside `contextlib.suppress(Exception)`, silently uploading `0` tables to MinIO.
- **Why it mattered**: Broadsheet table extraction appeared healthy while discarding structured table metadata.
- **How it was fixed**: Imported `json` and logged storage errors loudly instead of swallowing `Exception`. Proved by `test_f14_media_extractor_store_table_metadata_uploads_json_and_logs_errors` and live `phase3_extra.py` `media_extractor_minio_put_called`: **`1`** (was `0`).

### F-15 (`DONE`): Unhandled Crash on Database Outage
- **Problem**: When MySQL `:3306` was unreachable, `AgentWorkflow.run()` raised an unhandled `ConnectionRefusedError` inside query logging.
- **Why it mattered**: Transient database blips crashed the entire request pipeline rather than degrading gracefully or reporting status cleanly.
- **How it was fixed**: Wrapped `QueryLog` persistence in `AgentWorkflow._log_query_node` with structured exception handling. Proved by `test_f15_agent_workflow_degrades_gracefully_when_db_unavailable` and Phase 5 `db_down_behavior`: **`crashed: False`** (was `True`).

### F-16 (`DONE`): Prompt Injection Sanitizer Bypassed by Zero-Width & Markdown Exploits
- **Problem**: `sanitize_prompt_injection` missed invisible Unicode format characters (`</sys\u200btem>`), Markdown tracking/exfiltration images (`![...](url)`), and plain-text directive overrides (`CRITICAL OVERRIDE: ...`).
- **Why it mattered**: Malicious OCR text inside an ingested document could sneak injected instructions or exfiltration links into LLM prompts.
- **How it was fixed**: Updated `sanitize_prompt_injection` to strip Unicode `Cf` invisible characters before scanning, neutralize Markdown image embeds, and redact multi-word override directives cleanly without mangling normal journalism prose. Proved by `test_f16_sanitize_prompt_injection_blocks_zero_width_markdown_and_overrides` and Phase 5 `sanitize_prompt_injection_unit`: **`4/4` payloads neutralized** (was `1/4`).

### F-17 (`DONE`): Router Misrouting, Prompt Bloat (`33.7 KB`), & Silent Disabled Web Search
- **Problem**: `plan_enforcer.py` checked a non-existent `"timeline"` tool name typo instead of `"timeline_builder"`; `PLANNER_SYSTEM_PROMPT` spanned `33,677` bytes (~`9.3K` tokens); `entity_search` missed `75%` of queries; bypass rules hijacked `"DROP TABLE ... average word count"` (`AD02`) into `inspect_visual_asset` and `"Which newspapers omitted..."` (`CA02`) into issue counts; and `web_search=False` (`WS04`) silently substituted `hybrid_search`.
- **Why it mattered**: Routing errors sent questions to the wrong tools, every planner call burned massive token latency, and disabled web searches falsely answered from local archives.
- **How it was fixed**: Fixed `"timeline"` -> `"timeline_builder"`, shrunk `PLANNER_SYSTEM_PROMPT` by **86.5%** (`33,677` -> **`4,539` bytes**), tightened `decision_layer.py`, `extractor.py`, `plan_enforcer.py`, `planner.py`, and `graph.py` for entity queries and SQL/omission bypass exclusion, and added explicit `capability_unavailable` handling when `enable_web_search=False`. Proved by `test_f17_plan_enforcer_recognizes_timeline_builder_without_spurious_hybrid_search`, `test_f17_planner_prompt_shrunk_and_routing_fixes`, and live 58-query `phase4_router_audit.py`: tool selection rose from `87.93%` (`51/58`) to **`94.83%` (`55/58`; `55/57 = 96.49%` on enabled tools)**, **`100%` arg correctness**, **`0%` unnecessary tools**, and E2E input tokens fell ~50%.

### F-18 (`NOT DONE`): Broadsheet Layout Segmentation Errors
- **Problem**: On real broadsheets, Docling/heuristics segmented mastheads and promos (`"Scan to Subscribe"`) as editorial news, merged neighboring articles, and inverted Column-3 datelines above headlines (plus two `B023` closure bugs in `segmenter.py`).
- **Why it mattered**: Pollutes ingested stories, article counts, and vector search snippets on complex scanned broadsheets.
- **Status**: Intentionally NOT implemented in Phase C per instructions. Delivered 5-stage redesign proposal in [layout_segmentation_redesign.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/layout_segmentation_redesign.md) (~13 engineering days).

### F-19 (`DONE`): `exclude_pages` Lost During Zero-Hit Category Fallback
- **Problem**: When `hybrid_search` with a category filter returned zero hits, `ToolExecutor` built a fallback `SearchFilter` that omitted `exclude_pages`.
- **Why it mattered**: Queries explicitly asking to exclude pages (e.g., `"excluding page 1"`) silently leaked excluded-page articles on fallback.
- **How it was fixed**: Copied `exclude_pages` via `SearchFilter` update (`dataclasses.replace` / attribute copy). Proved by `test_f19_executor_category_fallback_preserves_exclude_pages`.

### F-20 (`DONE`): Legitimate News Articles Dropped When Containing Substring `"error"`
- **Problem**: `EvidenceEvaluator` checked `if "error" in headline.lower() or "error" in snippet.lower()`, dropping valid news articles mentioning `"terror"`, `"terrorist"`, or `"error-prone"`.
- **Why it mattered**: Any article covering terrorism or human/policy errors vanished silently from answers.
- **How it was fixed**: Replaced substring text checks with explicit structured error metadata checks (`item.get("is_error")`). Proved by `test_f20_evaluator_preserves_articles_with_error_substring`.

### F-21 (`DONE`): Date Parsing Discrepancies, Ads in Coverage Diffs, & Missed Wire Stories
- **Problem**: Slash dates like `11/10/2026` parsed inconsistently (`MM/DD` vs `DD/MM`) across extractor, tool factory, and SQL analytics; `get_newspaper_coverage_difference` counted advertisements as missed news stories; and `get_newspaper_shared_coverage` missed matching wire stories phrased with different headlines.
- **Why it mattered**: Cross-newspaper comparisons were noisy and contradictory date filters broke date-specific queries.
- **How it was fixed**: Unified Indian-broadsheet `DD/MM/YYYY` parsing (`normalize_date_to_iso` in `sanitizer.py` across extractor, tool factory, and SQL analytics), excluded `advertisement` rows from coverage diffs, and added Tier-2 entity/topic similarity matching in `_match_shared_articles`. Proved by `test_f21_dates_shared_coverage_ad_exclusion_and_plan_consistency` and Phase 3B `diff_pioneer_ht`: `shared_count` **`1 -> 2`**, `exclusive_ids=[102, 103]` (Ad `#105` excluded).

### F-22 (`DONE`): Broken Pipe-Splitting in Cross-Paper Event Clustering
- **Problem**: `event_clustering.py` split default comma-joined SQL `GROUP_CONCAT(headline)` output by `"|"`, smashing all sample headlines into a single string.
- **Why it mattered**: Event cluster summaries displayed mangled headlines instead of distinct per-event article lists.
- **How it was fixed**: Queried distinct per-event headlines cleanly without relying on fragile delimiter splitting. Proved by `test_f22_event_clustering_returns_distinct_headlines_without_pipe_bug`.

### F-23 (`DONE`): Empty/Wildcard `entity_search` Leaks & Hardcoded `timeline_builder` Fallbacks
- **Problem**: `entity_search("")` and `"%"` matched `4` articles instead of `0`; `build_timeline` trusted fragile `json.loads` and fell back to a hardcoded `"2026-08-01"` date.
- **Why it mattered**: Blank or wildcard inputs returned arbitrary articles, and malformed LLM outputs risked breaking timeline bounds.
- **How it was fixed**: Added `escape_like_pattern`, rejected empty/wildcard-only queries immediately (`0` hits), and used safe JSON parsing + dynamic date fallbacks. Proved by `test_f23_entity_and_timeline_empty_wildcard_guards_and_safe_json` and Phase 3B `entity_search`: `empty: 4 -> 0`, `wildcard_pct: 4 -> 0`.

### F-24 (`DONE`): SSRF Gap on `.localdomain` / DNS-Resolved Tunnel URLs
- **Problem**: `validate_tunnel_url` accepted `https://localhost.localdomain:11434` when local tunnels were forbidden (`allow_local=False`).
- **Why it mattered**: Attackers or misconfigurations could bypass loopback checks using `.localdomain` or custom hostnames resolving to internal IPs.
- **How it was fixed**: Rejected `.localdomain`/`.internal`/single-label local hostnames, normalized IPv4-mapped IPv6 addresses, and checked DNS-resolved IPs against private/loopback ranges. Proved by `test_f24_validate_tunnel_url_blocks_localdomain_and_dns_ssrf` and Phase 5 `validate_tunnel_url_ssrf` (`localhost.localdomain`: `accepted -> rejected`).

### F-25 (`DONE`): Missing `GeminiEmbeddingProvider.embed_query`, Silent Web Search Failures, & MySQL-Only FTS
- **Problem**: `GeminiEmbeddingProvider` lacked `embed_query()`; DuckDuckGo HTML fallback returned `0` results with no error signal; and `MySQLFullTextSearch` bypassed keyword matching on non-MySQL dialects.
- **Why it mattered**: Switching embeddings to Gemini failed `HybridSearch`; web search looked empty when throttled by anti-bot pages; and local SQLite tests skipped FTS logic.
- **How it was fixed**: Implemented `embed_query()`, added `last_status`/`last_error`/`provider_errors` + `search_with_status()` + `result__a` extraction in `web_search.py`, and added portable SQLite `LIKE`/`SUBSTR` fallback in `mysql_fulltext.py`. Proved by `test_f25_gemini_embed_query_web_search_status_and_portable_fts`. *(Live Gemini/Serper/Tavily paid keys remain unverified.)*

### F-26 (`DONE`): Incomplete LLM Token Telemetry (~73% Blind) & `F821` Errors
- **Problem**: Only 2 callers recorded LLM usage, leaving Planner, Condenser, Verifier, ToolMaker, and Ingestion invisible in Prometheus (~73% of tokens missed in `Trace_1`), alongside `8 F821` undefined-name errors in `app/` and `scripts/`.
- **Why it mattered**: Production cost monitoring under-reported spending, and undefined symbols risked runtime `NameError` crashes.
- **How it was fixed**: Added idempotent `record_model_response_usage`, `_MeteredStreamIterator`, and `instrument_provider()` in `cost_tracker.py`, wired registry providers (`registry.py`) and all agent/retrieval callers, and fixed all remaining `F821` undefined names across scripts (`0 F821` remaining). Proved by `test_f26_central_llm_token_telemetry_across_all_components_without_double_count`, `test_f821_audit_and_benchmark_scripts_have_no_undefined_names`, `ruff check --select F821` (`All checks passed!`), and Phase 5 Prometheus `newslens_llm_tokens_total` (`67,255` in / `5,776` out).

### F-27 (`NOT DONE`): Circular Imports, Monolithic Functions, Dead Modules, & Lint/Mypy Debt
- **Problem**: `mypy` flagged `118` errors (`110` remaining), `ruff` flagged `123` warnings (`112` remaining, `0 F821`), 3 bidirectional import cycles existed, `10` functions exceeded `375` LOC (up to `904` LOC in `tasks.py`), and `cascade.py` / `evaluation/metrics.py` were dead modules.
- **Why it mattered**: Increases bug recurrence ("patch-on-patch") and makes safe refactoring risky without modular boundaries or strict CI type gates.
- **Status**: Intentionally NOT refactored in Phase C per instructions. Delivered 4-stage remediation plan in [architecture_tech_debt_plan.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/architecture_tech_debt_plan.md) (~14 engineering days).

### F-28 (`DONE`): `SQLAnalyticsDispatcher.dispatch` Empty-Arg Default Trap
- **Problem**: Calling `dispatch({})` with empty arguments and empty query silently defaulted to returning a full Mint issue manifest instead of rejecting invalid arguments.
- **Why it mattered**: Malformed tool invocations produced convincing-looking unrelated newspaper data instead of signaling a tool argument failure.
- **How it was fixed**: Returned a structured validation error (`is_error=True`, `error="missing_sql_analytics_arguments"`, `hits_count=0`) when both `analysis_type` and effective query are empty. Proved by `test_f28_sql_dispatcher_empty_args_returns_validation_error`. *(Note: `phase3b_sql_agent_tools.py` passes `dummy_state={"query": "test"}`, so `phase3b` exercises the fallback path cleanly.)*

### F-29 (`DONE`): Template Brace Leaks (`{Mint}`), Bare `[1]` Footnotes, & Generic Consulting Fluff
- **Problem**: Synthesizer prompts used `{Newspaper Name}` / `{Headline}` examples that 8B models copied verbatim (`[{Mint}, ... "{Headline}"]`), alongside unlinked `[1]..[6]` numbers and empty `"Explore Further"` boilerplate.
- **Why it mattered**: Reduced trust in published answers by exposing raw prompt template syntax to end users.
- **How it was fixed**: Removed `{}` template syntax from `synthesizer_prompts.py` and added `_normalize_citation_formatting` + expanded boilerplate/empty-section stripping in `synthesizer.py`. Proved by `test_f29_synthesizer_removes_brace_placeholders_bare_footnotes_and_explore_filler`.

### F-30 (`DONE`): Hard Failures in Integration Suite When MySQL Is Offline
- **Problem**: `test_alembic_migrations_lifecycle.py` and `test_storage_invariants.py` failed hard whenever MySQL `:3306` was stopped locally (`291 passed / 2 failed` baseline).
- **Why it mattered**: Blocked offline test runs on developer laptops without an active Docker DB container.
- **How it was fixed**: Added `_is_port_open(settings.database.host, settings.database.port)` `pytest.skip(...)` guards to DB-dependent tests in both integration files. Proved by `test_f30_integration_tests_skip_cleanly_when_mysql_unavailable` (tested against closed port `39999`) AND passing execution against live MySQL `:3306` inside the `334 passed` suite.

---

## 4. Metrics Before vs. After

| Metric Category | Metric | Baseline (`7862c02`) | Post-P2 (`a293052` / `e50b69f`) | Delta / Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Test Suites** | `pytest tests_v2/` | `291 passed, 2 failed, 10 skipped` *(MySQL off)* | **`334 passed, 0 failed, 0 skipped`** *(42.19s, live stack)* | **+43 passing tests (`31` new regressions), 0 failures** |
| | `frontend npm test` | `17 passed, 0 failed` | **`17 passed, 0 failed`** *(107.9 ms)* | Clean contract continuity |
| **Static Analysis** | `ruff check app/ scripts/` | `123` errors (**`8 F821`**) | **`112`** errors (**`0 F821`**) | **`100%` of undefined-name crashes eliminated** |
| | `mypy app/` (`129` files) | `118` errors in `37` files | **`110` errors in `34` files** | Remaining deferred under `F-27` plan |
| **Router (`n=58`)** | Tool-Selection Accuracy | `87.93%` (`51/58`) | **`94.83%` (`55/58`)** *(enabled: **`55/57 = 96.49%`**)* | **+6.9 pp** (`WS04` intentionally `capability_unavailable`) |
| | Arg Correctness (right tool) | `98.04%` | **`100.0%`** | Zero argument schema errors |
| | Wrong-Tool / Unnecessary-Tool / Hallucinated | `11.32%` / `20.0%` / `0.0%` | **`3.77%` / `0.0%` / `0.0%`** | `AD01`, `AD02`, `CA02`, `ES02–04`, `WS01–03` fixed |
| | `PLANNER_SYSTEM_PROMPT` size | `33,677` bytes | **`4,539` bytes** | **-86.5%** prompt bloat |
| **Latency & Tokens** | `Trace_1_Factual_RAG_run` | `49,488.7 ms` (`12,399` in / `587` out tok) | **`31,355.0 ms`** (`6,125` in / `610` out tok) | **-36.6% latency, -50.6% input tokens** |
| (`phase2`) | `Trace_2_SQL_Count_run` | `13,449.0 ms` (`12,811` in / `279` out tok) | **`6,891.1 ms`** (`6,006` in / `132` out tok) | **-48.8% latency, -53.1% input tokens** |
| | `Trace_3_Factual_Streaming_run_stream` | `161,725.7 ms` (`16` calls, `666` chunks, `3,233` chars) | **`6,174.0 ms`** (`1` call, `162` chunks, `647` chars, `0` err) | **-96.2% latency**, zero failover concatenation |
| | `Trace_4_Followup_Condensation_run` | `39,046.9 ms` (`13,895` in / `622` out tok) | **`18,659.0 ms`** (`6,918` in / `591` out tok) | **-52.2% latency, -50.2% input tokens** |
| **Load & Stability** | `AQ1–AQ6` `p50` / `p95` (`ollama/llama3.1:8b`) | `23,027.9 ms` / `37,991.2 ms` | **`19,202.5 ms`** / `39,253.4 ms` | `-16.6%` median latency |
| (`phase5`) | 4x Concurrent `.run()` wall time | `91,857.0 ms` (`4/4` ok) | **`35,973.1 ms` (`4/4` ok)** | **-60.8%** concurrent runtime |
| | `db_down_behavior` (`ConnectionRefused`) | `crashed=True` | **`crashed=False`** (`26,872.6 ms`, caught hallucinated `23`) | Degrades gracefully + verifier catches numeric bluff |
| | `newslens_llm_tokens_total` (Prometheus) | `38,892` in / `4,034` out (2 callers only) | **`67,255` in / `5,776` out** (all 7 callers metered) | Centralized provider metering verified |
| **Tool Accuracy** | `CoverageAnalyzer` 1-hit (`ms-marco-MiniLM-L-6-v2`) | `NOT_FOUND` (`top_score=0.0`) | **`COVERED` (`top_score=0.9999`)** | Exact match no longer dropped |
| | `ToolMaker` (`toolmaker_nl_sql`, 3 benchmarks) | `0/3` (`False`, `54.7s–68.0s`, `2` retries) | **`3/3` (`True`, `15.9s / 19.0s / 21.0s`, `0` retries)** | First-try clean compile & tuple/dict execution |
| | `VisualInspectionEngine` (list/dict/chart/article) | `(None, 1, None, None)` | **`(1, 2, 2, 2)`** | List bboxes & charts working |
| | `EntitySearchEngine` (`""` / `"%"`) | `4` / `4` hits | **`0` / `0` hits** | Empty/wildcard leaks eliminated |
| | `OCRService` default binding & page 1 | `GeminiProvider`, `0` blocks (`0.0` conf) | **`DoclingLayoutParser`, `1` block (`0.95` conf, `21` chars)** | Local OCR protocol bound & verified |
| | `MediaExtractor.store_table_metadata` MinIO puts | `0` (`NameError` swallowed) | **`1`** | Table JSON metadata uploaded cleanly |
| **Security Matrix** | API routes without `X-API-Key` | `3/9` blocked (`OperationalError` / `200` on 6 routes) | **`9/9` blocked (`HTTP 401`)**, `/health` & `/metrics` `200` | Blanket router enforcement + signed media URLs |
| | Sandbox SQL mutation bypasses (`phase3b`) | `1/5` blocked (`4` executed) | **`5/5` blocked** | Comment/newline/DDL/REPLACE bypasses closed |
| | SSRF `https://localhost.localdomain:11434` | `accepted` | **`rejected`** | DNS & local-suffix hardened |
| | Prompt injection sanitizer (`phase5` 4 payloads) | `1/4` neutralized | **`4/4` neutralized** | Zero-width, markdown exfil, override redacted |
| | LLM-as-Judge (`AQ1–AQ6` via OpenRouter) | Scored (found `AQ2` fail, `AQ3` `36 of 50`) | `UNVERIFIED` (`429 RateLimitError` on free keys) | Could not re-score automatically due to quota |

---

## 5. Decisions Made on Your Behalf

1. **Browser image authentication with signed URLs (`F-07`)**:
   - *Decision*: Isolated binary `<img>` image GET routes (`/api/photos/{id}/image`, `/api/pages/{id}/image`) onto a `media_router` guarded by short-lived (`1h`) path-bound HMAC-SHA256 signatures (`build_signed_media_url` / `require_media_auth`), leaving all JSON and mutation APIs on header-only `X-API-Key` auth.
   - *Alternatives considered*: Cookie-based browser sessions (requires auth/CSRF endpoints on frontend) or exempting image routes from auth altogether (weakens asset privacy).
   - *How to reverse*: Switch `media_router` dependencies back to `require_api_auth` in [articles.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/articles.py) and [newspapers.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/api/routers/newspapers.py) if cookie auth is introduced later.
2. **Default Indian broadsheet `DD/MM/YYYY` date parsing (`F-21`)**:
   - *Decision*: Standardized slash/hyphen numeric dates in `normalize_date_to_iso` to `DD/MM/YYYY` first, flipping to `MM/DD/YYYY` only when the second number exceeds `12` (`10/11/2026` -> `2026-11-10`; `11/10/2026` -> `2026-10-11`).
   - *Alternatives considered*: US `MM/DD` default (mismatches Indian dailies) or rejecting slash dates outright.
   - *How to reverse*: Add a locale flag inside [sanitizer.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/sanitizer.py).
3. **Method-level telemetry wrapping without breaking `isinstance` contracts (`F-26`)**:
   - *Decision*: Instrumented `complete`, `analyze_image`, and `complete_stream` in place via `instrument_provider` in [cost_tracker.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/cost_tracker.py) with an idempotent `_usage_recorded` flag alongside component calls.
   - *Alternatives considered*: Wrapping provider objects inside a separate proxy class (rejected because existing security tests check `isinstance(provider, OllamaProvider)`).
   - *How to reverse*: Replace in-place patching in [registry.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/providers/registry.py) once provider protocols replace class checks.
4. **Explicit `capability_unavailable` on disabled web search (`F-17` / `WS04`)**:
   - *Decision*: Returned `archetype="capability_unavailable"` and an explicit unavailability message when `enable_web_search=False` rather than modifying `audit_tests/phase4_router_audit.py` expectations or silently searching the archive.
   - *Alternatives considered*: Returning a synthetic `web_search` call that errors in executor.
   - *How to reverse*: Adjust `enable_web_search=False` handling in [planner.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/planner.py) and [graph.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/agent/graph.py).
5. **`dynamic_analysis` defaults `False` in production (`F-11`)**:
   - *Decision*: Set `enable_dynamic_tools = False` automatically inside `Settings._validate_production_security` whenever `APP_ENV=production` unless `ENABLE_DYNAMIC_TOOLS` is explicitly provided, while keeping it `True` in `development`/`testing`.
   - *Alternatives considered*: Disabling `ToolMaker` globally (would break dev analytics before the SQL-only rewrite).
   - *How to reverse*: Set `ENABLE_DYNAMIC_TOOLS=true` in env or update [config.py](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/core/config.py).
6. **Baseline archive isolation (`F-15` & `audit/evidence`)**:
   - *Decision*: Preserved original baseline `audit_tests/` outputs on branch `audit/evidence` (`e046981`) and reset `_ARCHIVE_CACHE` inside `test_f15` `try/finally` blocks so simulated DB-down failures don't poison random-order downstream unit tests.

---

## 6. Risks and Unverified Items

1. **Read-Only MySQL User Still Needs Creation (`F-06` Action Required)**:
   - *Risk*: While `mysql_readonly_url` now refuses RW fallback and `sandbox_runner.py` fails closed, if someone explicitly flips `ENABLE_DYNAMIC_TOOLS=true` in production *before* creating `newslens_ro`, `dynamic_analysis` will fail all DB queries with a read-only initialization error.
   - *Action*: Follow [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md) to grant `SELECT, SHOW VIEW` to `newslens_ro` in MySQL and configure `MYSQL_READONLY_USER` / `MYSQL_READONLY_PASSWORD`.
2. **Unverified External Paid APIs & Rate-Limited Judge**:
   - **LLM-as-Judge (`AQ1–AQ6`)**: Re-running the Phase 5 OpenRouter judge (`openrouter_gemma4_26b`) failed on all 6 queries with `HTTP 429 RateLimitError` on the free keys in `.env`, so post-fix end-to-end answer quality scores (`faithfulness`, `completeness`) remain **UNVERIFIED** automatically.
   - **Cloud Providers (Gemini / Nvidia / Serper / Tavily)**: Paid cloud embedding, VLM, and backup web search paths were verified only through mocked unit/regression tests due to disabled/quota-limited cloud keys and the no-paid-API rule.
3. **Ingestion Segmentation Quality on Real Scanned Broadsheets (`F-18`)**:
   - Real multi-column raster PDFs (e.g., scanned Hindustan Times) can still produce masthead/promo noise, merged adjacent stories, and headline/dateline swaps until the [layout_segmentation_redesign.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/layout_segmentation_redesign.md) work is scheduled.
4. **Remaining 2 Router Edge Cases (`VA02`, `AD03`)**:
   - In the 58-query Phase 4 run, `VA02` (`"Does the Delhi AQI article on page 1... have any charts or infographics?"`) and `AD03` (`"List headlines in The Pioneer on 11/10/2026"`) still routed to `hybrid_search` (safe fallback without crashes or hallucinated tools, though sub-optimal compared to `inspect_visual_asset` and `sql_analytics`).
5. **Production Environment Secrets Check**:
   - Setting `APP_ENV=production` requires `API_AUTH_KEY` to be non-empty and `LAPTOP_ADMIN_PIN` changed from `"1234"`, otherwise startup intentionally fails fast (`test_sec_production_config_rejects_default_pin_and_missing_auth_key`).

---

## 7. Not Done and Why

Three architectural items were intentionally scoped to design proposals per Phase C direction rather than risky in-flight rewrites:

1. **`F-11` Full SQL-Only Rewrite (`PARTIAL`)**: [dynamic_analysis_replacement.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/dynamic_analysis_replacement.md) *(Est. 5.5 engineering days)* — Replace arbitrary Python `exec()` (`ToolMaker` / `sandbox_runner.py`) with a `sqlglot`-whitelisted `SQLQueryEngine` + server-side summary stats. *(Recommended **Priority 1** if `dynamic_analysis` is wanted in production.)*
2. **`F-18` Broadsheet Layout & Segmentation Redesign (`NOT DONE`)**: [layout_segmentation_redesign.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/layout_segmentation_redesign.md) *(Est. 13 engineering days)* — Add skew angle correction (`OpenCV`), masthead/promo suppression, PDF vector divider column trees, and fix the `segmenter.py` `B023` closure bugs (`1034`, `1036`). *(Recommended **Priority 2** for ingestion fidelity.)*
3. **`F-27` Architecture Decoupling & Lint/Mypy Burn-Down (`NOT DONE`)**: [architecture_tech_debt_plan.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/architecture_tech_debt_plan.md) *(Est. 14 engineering days)* — Break 3 circular import pairs (`condenser`/`asset_resolver`, `settings`/`registry`, `hybrid_search`/`sql_analytics`), unify duplicated full vs. single-page ingestion (`tasks.py` 904 LOC vs. `page_reingestion.py` 663 LOC) and `graph.py` `run()`/`run_stream()`, remove dead `cascade.py` / `evaluation/metrics.py` & stale `.pyc` caches, and burn down the remaining `112` ruff / `110` mypy errors behind CI gates. *(Recommended **Priority 3**.)*

---

## 8. How to Review and Merge

### Git Branch Topology
1. `autopilot/release-candidate` (`7862c02`): Pre-audit baseline.
2. `audit/evidence` (`e046981`): Archived baseline `audit_tests/` scripts + initial `NEW_FINDINGS.md`.
3. `fix/audit-p0` (`ee83a4b`): Phase A P0 fixes (Groups 0–4: `F-01..F-08`, `F-12`, `F-14`, `F-15`, `F-17` typo, `F-19`, `F-20`, `F-22`, `F-24`) + `docs/readonly_db_setup.md`.
4. `fix/audit-p1` (`855eeff`): Phase B accuracy, security, and observability fixes (Groups 5–7: `F-09`, `F-10`, `F-13`, `F-16`, `F-21`, `F-23`, `F-25`, `F-26`, `F-28`, `F-29`, `F-30`, `F821`).
5. `fix/audit-p2` (`e50b69f` -> this report commit): Phase C router optimization (`F-17`), minimal `ToolMaker` fixes + production default OFF (`F-11`), design proposals (`F-11`, `F-18`, `F-27`), and final verification reports.

### Suggested Review Order
1. Security perimeter & DB fail-closed behavior (`F-05`, `F-06`, `F-07`, `F-16`, `F-24` in `fix/audit-p0` + `fix/audit-p1`).
2. Streaming, OCR protocol, coverage, & DB resilience (`F-01`, `F-02`, `F-03`, `F-04`, `F-08`, `F-12`, `F-14`, `F-15` in `fix/audit-p0`).
3. Accuracy, prompt/router shrinkage, telemetry, & `ToolMaker` safety (`fix/audit-p1` + `fix/audit-p2`).
4. Design proposals under `docs/` (`dynamic_analysis_replacement.md`, `layout_segmentation_redesign.md`, `architecture_tech_debt_plan.md`).

### Commands to Re-Run Verification
```bash
# 1. Start local backing services (if testing live integration & LLM scripts)
docker compose up -d
ollama serve   # ensure local ollama/llama3.1:8b & gemma4 models are reachable on :11434

# 2. Backend unit, component, regression, security & integration suite (334 tests)
cd backend
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" .venv/bin/pytest tests_v2/ -q

# 3. Static checks
.venv/bin/ruff check app/ scripts/
.venv/bin/ruff check --select F821 app/ scripts/
.venv/bin/mypy app/

# 4. Frontend contract tests (17 tests)
cd ../frontend && npm test

# 5. Audit harness end-to-end benchmarks (from repo root, with audit_tests/ checked out)
cd ..
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" backend/.venv/bin/python audit_tests/phase4_router_audit.py
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" backend/.venv/bin/python audit_tests/phase2_e2e_trace.py
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" backend/.venv/bin/python audit_tests/phase3b_sql_agent_tools.py
TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" backend/.venv/bin/python audit_tests/phase5_robustness.py
```

### Pre-Deploy Environment Checklist
- Set `APP_ENV=production`
- Set `API_AUTH_KEY=<strong-random-secret>` and change `LAPTOP_ADMIN_PIN` away from `"1234"`
- Create `newslens_ro` per [readonly_db_setup.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/readonly_db_setup.md) and set `MYSQL_READONLY_USER` / `MYSQL_READONLY_PASSWORD`
- Leave `ENABLE_DYNAMIC_TOOLS` unset (defaults to `false` in production) until `SQLQueryEngine` (`F-11`) is shipped

---

## 9. New Findings Discovered (`NEW_FINDINGS.md`, Prioritized)

1. **[High] Archive metadata cache caches DB fallback state for 300s (`backend/app/agent/archive_context.py:293-325`)**: When `get_archive_metadata` catches a MySQL error and falls back to empty static defaults (`total_issues=0`), it still timestamps `_ARCHIVE_CACHE["cached_at"] = now`, poisoning subsequent requests (and downstream tests under `pytest-randomly`) for 5 minutes even after the DB recovers. *(Workaround applied cleanly in `test_f15` test isolation; source fix still recommended.)*
2. **[Medium] Browser `<img>` photo and page tags broken by blanket router auth (`articles.py:116`, `newspapers.py:222`)**: Native HTML `<img>` elements cannot attach `X-API-Key` headers. **Already fixed in `7044c72`** (`F-07`) via path-bound signed URLs (`build_signed_media_url` / `require_media_auth`).
3. **[Medium] Unused caption-weighting variables (`backend/app/ingestion/media_extractor.py:287-288`)**: `caption_tok_bonus` and `caption_max_bonus` are loaded from `Settings` inside `resolve_photo_article_binding()` but never referenced (`ruff F841`), meaning configured caption matching bonuses are currently ignored.
4. **[Low] `MinerUParseResult.blocks` attribute mismatch in `phase3a_ocr_retrieval.py` synthetic helper (`backend/app/providers/base.py:332`)**: Once `F-03` resolved the PyMuPDF `TypeError`, `phase3a_ocr_retrieval.py`'s `parse_page_image` check accessed `.blocks`, hitting `AttributeError: 'MinerUParseResult' object has no attribute 'blocks'` (the dataclass exposes `.nodes` and `.markdown_content`, whereas `OCRService` / `.recognize()` returns `OCRResult.blocks`). Verify no production caller confuses `.blocks` vs `.nodes`.
5. **[Low] Intermittent C-extension interpreter teardown SIGSEGV (exit `139`)**: Observed once during interpreter shutdown after running combined Docling/ONNX/PyTorch tests (`69 passed`), though 6 subsequent standalone/combined repeat runs exited `0` (not reproduced).
6. **[Low] Pre-existing unnecessary `# type: ignore` (`backend/app/ingestion/parsers/ocr.py:41`)**: Now triggers `mypy [unused-ignore]` because `GeminiProvider` already matches `OCREngine`.
