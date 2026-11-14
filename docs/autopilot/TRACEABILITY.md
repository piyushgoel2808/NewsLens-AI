# Phase 3 Stage 0 — Traceability, Branch Map & Red-on-Original Proof

Generated on branch `autopilot/p3-stage0` stacked on `fix/audit-phase-2b` (`4111af8`), compared against original baseline `main` (`c33ff45`).

---

## 1. Branch Topology (Verified Linear Stack)

History from `main` (`c33ff45`) to `fix/audit-phase-2b` (`4111af8`) is strictly linear:

- `c33ff45` (`main`)
- `ef08c42` (`fix/audit-phase-0`) -> `9977700` -> `fdbcf0a` (`fix/audit-phase-1`)
- `b033a65` -> `d1df059` (`fix/audit-phase-1-5`)
- `b22043e` -> `8ef4a63` -> `c46bb56` (`fix/audit-phase-2a`)
- `42e1610` -> `554e4b1` (`tests/rebuild-from-scratch` — contains `backend/tests_v2/` + `frontend/src/__tests__/`)
- `74e3c30` -> `4da702f` -> `5e85b56` -> `4111af8` (`fix/audit-phase-2b`)
- `autopilot/p3-stage0` (branched directly from `4111af8`)

Config note: `diff -u model_config.prod.yaml backend/model_config.prod.yaml` is byte-identical. `compare_runs.py` currently lives under `backend/scripts/compare_runs.py` (no root `scripts/compare_runs.py` yet).

---

## 2. Red-on-Original Proof (`c33ff45` vs `autopilot/p3-stage0`)

Executed offline suites against clean `../newslens-main` worktree at `c33ff45` (verifying `app.__file__` resolved inside `newslens-main`):
- **Backend on `c33ff45`**: `40 failed, 42 passed` in `12.44s` (0 collection/import errors).
- **Frontend on `c33ff45`**: `12 passed, 2 failed` (`[BUG-4]`, `[BUG-5]`).
- **Backend + Frontend + Live Integration on `autopilot/p3-stage0`**: `74 unit/component/regression + 8 security + 7 live integration + 14 frontend = 103 / 103 PASSED`.

| Fix / Bug ID | Protecting Test | Result on `c33ff45` (Original) | Result Now (`autopilot/p3-stage0`) |
|---|---|---|---|
| **Audit #1** (Summaries/body vs manifest crowding) | `test_evidence_context_prioritizes_body_chunks_over_manifest_stubs`, `test_reg_issue_summary_and_comparison_include_article_summaries_and_snippets`, `test_shared_article_matcher_pairs_lexical_and_rewritten_wire_stories` | **FAIL** (manifest stubs crowded out body chunks `#25`/`#28`; wire rewrite mismatch) | **PASS** |
| **Audit #2** (Negative page exclusions) | `test_reg_negative_page_exclusion_end_to_end`, `test_query_parameter_extractor_parses_positive_and_negative_page_filters[0..5]`, `test_planner_reconciles_multi_newspaper_tools_and_propagates_exclude_pages` | **FAIL** (`MatchValue` validation error on list; missing `exclude_pages` parse) | **PASS** |
| **Audit #3 / 2.3 + BUG-1** (Masthead strip / orphan binding) | `test_reg_photo_filtering_and_orphan_article_binding` | **FAIL** (`Expected None for distant orphan photo, got 101`) | **PASS** |
| **Audit 2.4** (Classification improvements) | `test_reg_printed_section_and_category_classification` | **FAIL** (`Expected Sports, got Local/Metro`) | **PASS** |
| **Audit 1.5 / Brand & Date + needs_review** | `test_reg_pioneer_and_ht_demo_pdf_brand_and_date_consensus`, `test_reg_needs_review_preserves_completed_ingestion_status`, `test_canonical_brand_alias_resolution_from_filenames_and_queries[*]`, `test_publication_date_extraction_and_non_date_token_rejection[*]`, `test_ambiguous_short_date_requires_page_text_corroboration`, `test_printer_imprint_and_syndicated_wire_credits_do_not_vote_for_brand`, `test_consensus_flags_needs_review_on_brand_conflict_or_missing_date` | **FAIL** (`The Pioneer` misdetected as `'The Indian Express'`; WSJ voted as brand; `KeyError: 'needs_review'`; dates missed) | **PASS** |
| **Audit #6** (Ad guard on page re-ingestion) | `test_reg_page_reingestion_stores_ad_in_sql_only_and_indexes_news_only` | **FAIL** (`Expected 0 SQL chunks for advertisement articles, got 1`) | **PASS** |
| **Audit #7** (Re-ingestion idempotency & MinIO orphans) | `test_reg_reingestion_idempotency_no_duplicate_photos_or_tables`, `test_reg_force_reingest_purges_minio_photo_and_original_orphans_safely` | **FAIL** (`assert 4 == 2` duplicate Photos & unpurged MinIO keys) | **PASS** |
| **Audit #8 + Phase 1 Security** (Auth, SSRF, prod PIN, sandbox env scrub, ZIP checks) | `test_sec_api_authentication_and_path_redaction`, `test_sec_laptop_node_tunnel_target_validation`, `test_sec_production_config_rejects_default_pin_and_missing_auth_key`, `test_sec_ast_safety_scanner_rules`, `test_sec_sandbox_execution_and_timeout_bounds`, `test_sec_zip_member_validation_and_upload_size_limits` | **FAIL** (`200` on `/api/query/history` without key; leaked `GEMINI_API_KEY` in subprocess; ZIP traversal did not raise) | **PASS** |
| **BUG-2 & BUG-3** (Corrupt PDF validation & timeline sort) | `test_reg_found_bugs_pdf_validation_and_timeline_sort` | **FAIL** (`is_valid_pdf` returned `True` on truncated `%PDF-1.4`) | **PASS** |
| **BUG-4 & BUG-5** (Frontend upload errors & X-API-Key) | `REQ-I6 [BUG-4]` & `REQ-I5, REQ-J1 [BUG-5]` in `frontend_contracts.test.mjs` | **FAIL** (masked upload error as Simulated Complete; omitted `X-API-Key`) | **PASS** |

---

## 3. Remaining Work Traceability Matrix

| Item | Current Reality (`file:line`) | Existing Protecting Test | Status |
|---|---|---|---|
| **Stage 1.1** Section kickers leak into headlines (`SPORTS ...`, `PAGE 8 GLOBAL ...`) | `slugs.py:166-173` `KICKER_REGEX` lacks `SPORTS` and `PAGE \d+ (GLOBAL\|NATION\|...)`, so `docling.py:527-533` leaves kickers inside `Article.headline`. | `test_reg_printed_section_and_category_classification` (only checks category, not stripped `headline`) | **NOT DONE** |
| **Stage 1.2** Kerned section labels become fake articles (`2 ND OPINION`, `L ETTERS TO THE E DITOR`) | `docling.py:674-686` misses kerned section labels, turning them into articles instead of updating `active_page_section` to `Opinion/Editorial`. | None (current test treats `2 ND OPINION` as a fake headline) | **NOT DONE** |
| **Stage 1.3** Orphan photo threshold calibration & top lead photo negative test | `media_extractor.py:337,354` hardcodes spatial weights and `top_score < 0.20` (`36/88` orphans on Pioneer); no config externalization, no `>=15` crop audit, no top lead photo (`y0 ≈ 0.06h`) negative test on `detector.py`. | `test_reg_photo_filtering_and_orphan_article_binding` (masthead strip + 1 distant orphan) | **PARTIAL** |
| **Stage 2 Item 1** Briefs debundling on Docling path (original `#4`) | `_debundle_shorts_cluster` only runs in `segmenter.py:610-744` (`SegmentedArticle` vs `RawBlock`); `docling.py:460-862` never calls debundling and treats 1–4 word heads as subheads (`lines 696-702`). | `test_article_segmenter_separates_multicolumn_stories_and_preserves_briefs` (legacy segmenter only, not Docling) | **NOT DONE** |
| **Stage 2 Item 2** Canonical category end-to-end (original `#5`) | `classifier.py:394-395` sets `section = "Front Page"` on page 1; `embedder.py:127-150` & `qdrant_store.py:84-93` omit `category`, `author`, `location`; `hybrid_search.py:129-177` omits Qdrant/FT category filter; `extractor.py:150-163` hardcodes `_SECTION_PATTERNS`; no `reindex-qdrant` CLI; no `"sort by sports section"` SQL route. | None | **NOT DONE** |
| **Stage 2 Item 3** Binding details from original `#3` | `tasks.py:676-683` & `page_reingestion.py:499` include ad articles in `article_envelopes`; `media_extractor.py:254-273` lets lexical overlap short-circuit spatial distance; `media_extractor.py:583` passes `res.description or reg.caption_hint`; `docling.py:880-909` allows multiple photos to share one caption. | Partial (`test_reg_photo_filtering_and_orphan_article_binding`) | **PARTIAL** |
| **Stage 2 Item 4** Non-coverage vs no-issue-uploaded | `coverage_analyzer.py:119-126` returns `PROCESSING_ERROR` for `not issues` and `generate_coverage_matrix:275-280` inner-joins `Issue` on date filter skipping papers with no issue in window; `formatters.py:69-82` lacks separate `no_issue_uploaded` wording. | `test_stage2_coverage_scoping.py` | **DONE** (`406410d`) |
| **Stage 2 Item 5** Docling `"continued on page N"` stitching | `docling.py:460-862` never populates `jump_to_page` or `jump_from_page` on emitted `SegmentedArticle` objects. | `test_stage2_docling_continuation_stitching.py` | **DONE** (`6173dd2`) |
| **Stage 2 Item 6** Query cache invalidation | `reingest_page:679-684`, `tasks.py:889-894`, `DeletionService.delete_issue:264-274` clear cache; `newspapers.py:600-615` only clears on `date_changed` (`edition`/`language`/`newspaper_id` edits skipped); added live Redis test in Stage 0. | `test_stage2_query_cache_invalidation.py` + `test_live_redis_cache_invalidation_on_delete_and_reingest` | **DONE** (`8601da3`) |
| **Stage 2 Item 7** FULLTEXT short tokens (`RBI`, `SBI`, `TCS`, `AI`, `UN`, `G20`) | `mysql_fulltext.py:120-138` only LIKE-falls-back when `not rows` and only checks `a.headline` for whole `clean_q` (misses multi-word queries or body-only tokens). | `test_mysql_fulltext_short_tokens.py` | **DONE** (`d5d9566`) |
| **Stage 2 Item 8** Async Qdrant (`AsyncQdrantClient`) | `qdrant_store.py:12-53` uses `AsyncQdrantClient` (`git grep QdrantClient` shows 0 sync clients across `app/`, `backend/scripts/`, `scripts/`), but lacks an event-loop non-blocking concurrency test. | `test_stage2_async_qdrant_concurrency.py` + `test_live_qdrant_dual_collection_persistence_and_filtering` | **DONE** (`e4ee22a`) |
| **Stage 2 Item 9** Failover context re-budgeting & prompt-injection delimiting | `synthesizer.py:419,502` builds messages once outside provider cascade loop; `prompt_context.py:305-389` interpolates article content without neutralizing closing delimiters. | `test_stage2_failover_budgeting_and_prompt_injection.py` | **DONE** (`beb9e53`) |
| **Stage 2 Item 10** Folio support & schema drift | `metadata.py:152-170` `FolioDetector` is a stub returning `str(page_number)`; `Page` (`newspaper.py:75-95`) & `ArticlePage` (`article.py:108-126`) ORMs omit `printed_page_number` added in migration `002`. | `test_stage2_folio_and_schema_drift.py` | **DONE** (`8eff3e0`) |
| **Stage 2 Item 11** `needs_review` boolean column + consumers | `Issue` ORM (`newspaper.py:41-65`) has no `needs_review` Boolean column or Alembic migration (`005`); `archive_context.py`, `sql_analytics.py`, `newspapers.py`, `ArchiveExplorer.jsx`, `UploadTrigger.jsx` rely on `ingestion_status` without `needs_review` column handling. | `test_stage2_needs_review_column.py` + `frontend_contracts.test.mjs` | **DONE** (`329ce4b`) |
| **Stage 2 Item 12** Plan enforcer comparison rewrite & RRF later chunks | `plan_enforcer.py:292-300` rewrites short comparison queries to `"top lead stories front page headlines news"` and lacks `prominence_score` ranking; `hybrid_search.py:238-251,389-394` stores chunks in arrival order without relevance preservation. | `test_stage2_comparison_rewrite_and_rrf_chunks.py` | **DONE** (`6ca82e5`) |
| **Stage 2 Item 13** Task bindings & duplicated `model_config.prod.yaml` | `config.py:329` binds `"answerer"` only (`answer_verifier.py:119` requests `"synthesizer"`); both `model_config.prod.yaml` and `backend/model_config.prod.yaml` exist (`backend/Dockerfile` vs root context must be verified). | `test_stage2_task_bindings_and_config.py` | **DONE** (`e9daef7`) |
| **Stage 2 Item 14** Single `AgentWorkflow.run_stream()` & shared single-page helper | `query.py:152-500` duplicates workflow orchestration separate from `graph.py:85-809`; `tasks.py` and `page_reingestion.py` duplicate single-page processing. | `test_stage2_streaming_and_single_page_pipeline.py` + `test_query_stream_sse_contract_emits_stage_tokens_citations_and_done` | **DONE** (`7bd3050`) |
| **Stage 3.1** Chunk-quality gate | `app/evaluation/` only has `__init__.py` & `metrics.py`; no `chunk_quality.py` or `/api/analytics/chunk-quality` endpoint. | `test_chunk_quality_gate.py` | **DONE** (`8d429ef`) |
| **Stage 3.2** Minimal events clustering | `Event` & `ArticleEvent` ORMs exist (`entity.py:99-138`) plus migrations, but no clustering job, `top_events`/`common_events` analytics, or event routing. | `test_events_clustering.py` | **DONE** (`15e212e`) |
| **Stage 4.1** Shared storage invariants checker & CLI | Invariants across MySQL, Qdrant, and MinIO only checked on single-page SQL level; no cross-tier checker for non-ad vs ad chunks/points, MinIO reachability, and orphan vectors. | `test_storage_invariants.py` (`3 / 3` passing on live test stores) | **DONE** (`8199cb8`) |
| **Stage 4.2-4.5** 17 archetypes golden suite, coverage gap fill, mutation & bug injection drill, 3x random runs | Basic suites pass; need 17-archetype golden query regression tests, branch coverage comparison, mutation testing with 6-bug injection drill, and 3x random order runs. | In progress | **IN PROGRESS** |
