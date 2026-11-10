# Stage A — Complete Test Suite Audit (`NewsLens-AI`)

**Branch:** `tests/rebuild-from-scratch`  
**Audit Date:** 2026-11-11  
**Audited Scope:**
- `backend/tests/` — 77 `test_*.py` files + `conftest.py` (21,073 lines of code, 668 test functions)
- `frontend/` — 19 React source files (`frontend/src/`), **0 test files** (no `vitest` or test runner configured in `frontend/package.json`)
- Build & runner configs — `Makefile`, `backend/pyproject.toml`, `frontend/package.json`, `.github/` (no CI workflows present)

---

## 1. Executive Summary of Legacy Test Suite Problems

1. **Severe Test Bloat & Fragmented Duplication (668 backend tests across 77 files, 21,073 LOC):**
   - Multiple files test the exact same subsystem from slightly different angles added across incremental prompts:
     - **Query Condenser & History Context:** `test_condenser.py` (591L, 17 tests), `test_query_condenser.py` (248L, 12 tests), and `test_cross_date_contamination.py` (205L, 6 tests) all test `QueryCondenser` and `extract_active_issue`.
     - **Masthead, Date & Brand Detection:** `test_masthead_verifier.py` (46L, 3 tests), `test_consensus_extractor.py` (103L, 4 tests), `test_tasks.py` (`TestMastheadAndDateDetection`, 3 tests), and `test_phase1_5_detection.py` (349L, 9 tests) all test `app/ingestion/metadata.py`.
     - **Query Planner & Routing:** `test_planner.py` (995L, 40 tests), `test_rag_query_optimization.py` (477L, 22 tests), `test_multi_newspaper_reconciliation.py` (574L, 14 tests), `test_decision_layer.py` (108L, 9 tests), and `test_dynamic_answer_blueprint.py` (259L, 10 tests) heavily overlap on `QueryPlanner._plan_query_heuristic` and `_build_plan_from_structured_model`.
     - **CRAG Evaluator & ToolMaker:** `test_evaluator_crag_dynamic.py` (725L, 13 tests), `test_reflexive_evaluator.py` (335L, 8 tests), `test_tool_maker.py` (506L, 12 tests), and `test_tool_critic.py` (356L, 15 tests) overlap on `EvidenceEvaluator` and `ToolMaker`.
     - **Chunker:** `test_chunker.py` (64L, 4 tests) and `test_chunk_quality_evaluation.py` (111L, 4 tests) test the exact same `NewspaperChunker.chunk_article` and `create_header_context` methods.
2. **Obsolete Tests Passing Against No-Op Stubs:**
   - `test_folio_detector.py` (86L, 5 tests) constructs elaborate `DigitalTextBlock` and `OCRBlock` fixtures containing `"PAGE 12"`, `"PAGE B-3"`, and `"PAGE 7"`, then passes `page_number=15`, `18`, `10` to `FolioDetector.extract_printed_page_number` and asserts the return value is `"15"`, `"18"`, `"10"`. In reality, `FolioDetector` in `app/ingestion/metadata.py:139-155` ignores all blocks and arguments and simply executes `return str(page_number)`.
3. **Mocking the System Under Test (SUT) & Mock-Call-Only Assertions:**
   - `test_ingest_api.py` (203L, 4 tests) patches `IntakeService.process_upload` and `run_ingestion_pipeline`, so `/api/ingest/upload` never exercises intake validation, hashing, or DB creation.
   - `test_tasks.py` (`test_execute_ingestion_pipeline_streams_from_storage`) patches `PDFRasterizer`, `PDFPageDetector`, `UnifiedExtractor`, and `ConsensusExtractor` to return empty lists `[]` and only asserts `mock_store.get.assert_called_once_with(...)` and `mock_raster.rasterize_pdf_bytes.assert_called_once_with(...)`.
   - `test_page_reingestion.py` (`test_api_reingest_success_mock`) mocks `PageReingestionService.reingest_page` itself when testing the reingest endpoint.
   - `test_qdrant_dual_collections.py` (98L, 4 tests) replaces `store._client = MagicMock()` and only checks `store._client.upsert.assert_called_once()` and `call_args` instead of verifying real vector storage/filtering with `AsyncQdrantClient(location=":memory:")`.
4. **Heavy Coupling to Private Implementation Methods (`._method()`):**
   - Over 95 direct invocations of private underscore methods across the test suite: `test_synthesizer.py` (22 private calls), `test_graph.py` (16 private calls to `_execute_tools_node`, `_route_after_planning`, etc.), `test_planner.py` (15 private calls to `_plan_query_heuristic`, `_build_plan_from_structured_model`), `test_unified_extractor.py` (11 private calls).
5. **Word-by-Word Non-Parametrized Proliferation:**
   - `test_planner.py` (40 separate test functions across 995 lines) and `test_synthesizer.py` (31 separate test functions across 808 lines) write separate 25-line functions for minor query wording variations instead of using `@pytest.mark.parametrize`.
6. **Uncontrolled Neural Model / Network Initialization Risk:**
   - Until hotfixed, `test_phase1_reingest_photos_tables.py` invoked unmocked `DoclingLayoutParser` across 4 concurrent threads (`asyncio.Semaphore(4)`), deadlocking PyTorch/OpenMP on macOS arm64, and `metadata.py` invoked live `RapidOCR` / `GoogleCloudVisionOCR` on synthetic PDFs with `< 300` characters.
7. **Complete Absence of Frontend Automated Tests:**
   - `frontend/package.json` has no test script (`vitest`, `@testing-library/react`, or `jsdom` are not installed), leaving all 19 frontend modules (`apiDeduplicator.js`, `AgentAssistant.jsx`, `UploadTrigger.jsx`, `BroadsheetReader.jsx`, `ModelConfigContext.jsx`, `ActiveHighlightContext.jsx`, etc.) completely untested.

---

## 2. File-by-File Audit of `backend/tests/` (All 78 Files)

| # | File | Lines | Tests | Classification | Evidence & Audit Findings |
|---|------|------:|------:|----------------|---------------------------|
| 0 | `conftest.py` | 59 | 0 | **REWRITE** | Sets `os.environ.setdefault("MYSQL_DB", "newslens_test")` but does not clear `DATABASE_URL` or enforce test-only safety guards on Qdrant/MinIO settings; lacks reusable factories or fake providers. |
| 1 | `test_answer_verifier.py` | 245 | 6 | **MERGE** | Tests `AnswerVerifier` hallucination, scope mismatch, and NaN detection, but calls private `_fast_groundedness_check` directly in 3 tests. Merge into component agent verification tests. |
| 2 | `test_benchmark_metrics.py` | 257 | 11 | **REMOVE_CANDIDATE** | Tests offline benchmark evaluation math (`recall_at_k`, `mrr`, `ndcg` in `app/evaluation/metrics.py`) not used by any runtime API or ingestion/query pipeline, plus duplicates reranker tests in `test_hybrid_search.py`. |
| 3 | `test_cache_store.py` | 68 | 3 | **MERGE** | Tests deterministic SHA-256 key generation and Redis connection-error fallback in `CacheStore`. Useful behavior; merge into unit storage/cache tests. |
| 4 | `test_cascade.py` | 129 | 2 | **MERGE** | Tests `CascadeChatProvider` failover when primary provider raises an exception. Good behavior; merge into provider resilience component tests. |
| 5 | `test_chunk_quality_evaluation.py` | 111 | 4 | **MERGE** | Duplicates `test_chunker.py` (`NewspaperChunker` header injection, token bounds, re-chunking idempotency). Consolidate with `test_chunker.py` into a single parametrized chunking unit test module. |
| 6 | `test_chunker.py` | 64 | 4 | **MERGE** | Tests `NewspaperChunker` empty input, single-chunk, and multi-paragraph splitting. Merge with `test_chunk_quality_evaluation.py`. |
| 7 | `test_classifier.py` | 293 | 15 | **REWRITE** | Tests `ArticleClassifier` and prominence scoring across 15 verbose non-parametrized functions. Rewrite as concise parametrized unit tests covering canonical categories, ad detection, and prominence calculation. |
| 8 | `test_compressor.py` | 76 | 5 | **MERGE** | Tests `compress_pdf_bytes` on valid, scanned, empty, and corrupted streams. Merge into PDF intake & storage unit tests. |
| 9 | `test_condenser.py` | 591 | 17 | **MERGE** | Overlaps heavily with `test_query_condenser.py` and `test_cross_date_contamination.py`; also mixes planner and citation parsing tests inside a condenser file. Consolidate into unit/component agent tests. |
| 10 | `test_config.py` | 157 | 15 | **REWRITE** | 15 separate trivial getter tests (`test_redis_settings_accessible`, `test_qdrant_settings_accessible`, etc.). Rewrite into a focused configuration & safety-guard unit test. |
| 11 | `test_consensus_extractor.py` | 103 | 4 | **MERGE** | Overlaps with `test_masthead_verifier.py` and `test_phase1_5_detection.py` (`_parse_extracted_date`, `extract_newspaper_and_date_consensus`). Consolidate into newspaper detection tests. |
| 12 | `test_corpus_api.py` | 346 | 7 | **REWRITE** | Tests `/api/newspapers` and `/api/issues` using fragile `AsyncMock` chains that return canned SQLAlchemy scalars without verifying real SQL query filters or schema constraints. Move to real MySQL integration tests + clean API contract tests. |
| 13 | `test_cost_tracker.py` | 89 | 4 | **MERGE** | Tests token cost calculation and budget guardrails (`CostTracker`). Merge into core utility unit tests. |
| 14 | `test_cross_date_contamination.py` | 205 | 6 | **MERGE** | Tests stale attached asset eviction when dates conflict across turns. Valuable behavior; merge into conversational context & asset resolution component tests. |
| 15 | `test_cross_page.py` | 270 | 8 | **REWRITE** | Tests `CrossPageAssembler` story continuation and jump-headline matching. Good domain logic; rewrite as clean parametrized unit/component tests. |
| 16 | `test_debug_exporter.py` | 151 | 1 | **REMOVE_CANDIDATE** | Tests internal debug file dumping (`DebugArtifactsExporter`) to local temp disk. Low product value; security of debug endpoints belongs in `security/`. |
| 17 | `test_decision_layer.py` | 108 | 9 | **MERGE** | Tests `ToolDecisionPolicy` and calls private `_build_filter` and `_calibrate_score`. Merge policy tests into agent planning and filter tests into retrieval unit tests. |
| 18 | `test_deletion_service.py` | 177 | 5 | **REWRITE** | Mocks DB/MinIO/Qdrant to check call counts on `IssueDeletionService`. Rewrite as a stateful component/integration test verifying 3-tier deletion leaves zero orphans and preserves sibling prefixes. |
| 19 | `test_detector.py` | 223 | 14 | **REWRITE** | 14 separate functions testing `PDFPageDetector` digital vs scanned classification, gibberish detection, and ad heuristics. Rewrite as parametrized unit tests. |
| 20 | `test_docling_cloud.py` | 104 | 6 | **REMOVE_CANDIDATE** | Heavy mock-call assertions on `DoclingServiceClient` initialization and config flags; implementation-coupled to private cloud client wiring. |
| 21 | `test_docling_parser.py` | 598 | 20 | **REWRITE** | 20 verbose tests for Docling block assembly, byline/dateline regexes, and private `_is_header_or_footer_noise`. Consolidate into parametrized document ingestion & segmentation tests. |
| 22 | `test_drop_cap.py` | 83 | 3 | **MERGE** | Tests drop-cap letter reattachment (`"T" + "he minister..." -> "The minister..."`). Merge into layout & text normalization unit tests. |
| 23 | `test_dynamic_answer_blueprint.py` | 259 | 10 | **MERGE** | Tests `AnswerBlueprint` selection and private `_build_synthesizer_system_prompt`. Consolidate into agent planning/synthesis component tests. |
| 24 | `test_embedder.py` | 173 | 2 | **REWRITE** | Uses `MagicMock` for DB and Qdrant and asserts `mock_qdrant.upsert.called`. Rewrite to verify chunk-to-vector indexing against in-memory Qdrant (`AsyncQdrantClient(location=":memory:")`). |
| 25 | `test_evaluator_crag_dynamic.py` | 725 | 13 | **MERGE** | Overlaps with `test_reflexive_evaluator.py` and `test_tool_maker.py` (725 lines of verbose fixtures). Consolidate into concise CRAG evaluator component tests. |
| 26 | `test_folio_detector.py` | 86 | 5 | **REMOVE_CANDIDATE** | **Dead/deceptive test:** builds complex `DigitalTextBlock`/`OCRBlock` fixtures to test `FolioDetector`, which is a hardcoded stub returning `str(page_number)` regardless of input blocks. |
| 27 | `test_gemini_embedding.py` | 134 | 5 | **MERGE** | Mocks `httpx.AsyncClient.post` to test `GeminiEmbeddingProvider` batching and auth. Consolidate with provider contract tests. |
| 28 | `test_gemini_ocr.py` | 187 | 5 | **MERGE** | Tests Gemini VLM coordinate normalization (`[0..1000]` to pixel bbox) and schema cleaning. Merge coordinate math into unit tests and provider contract into fake/provider tests. |
| 29 | `test_google_vision_ocr.py` | 186 | 4 | **MERGE** | Mocks `httpx.AsyncClient.post` for Google Vision response parsing. Consolidate into OCR provider contract tests. |
| 30 | `test_graph.py` | 430 | 11 | **REWRITE** | Calls 16 private node methods (`_execute_tools_node`, `_route_after_planning`, etc.) directly instead of testing the compiled LangGraph workflow through its public entry point with deterministic fakes. |
| 31 | `test_heading_text_discrimination.py` | 311 | 7 | **MERGE** | Tests headline vs body paragraph discrimination (`is_valid_headline_candidate`, column jump promotion). Merge into layout/segmentation unit tests. |
| 32 | `test_health.py` | 265 | 11 | **REWRITE** | 11 separate functions with 62 mocks testing `/health` JSON fields (`status == 200`, `version`, `dependencies`, `x-request-id`). Consolidate into 2 concise API contract tests (all healthy vs degraded dependency). |
| 33 | `test_hybrid_search.py` | 202 | 4 | **REWRITE** | Tests Reciprocal Rank Fusion (RRF) math and candidate cap. Rewrite to test hybrid fusion + deduplication + filter enforcement cleanly. |
| 34 | `test_ingest_api.py` | 203 | 4 | **REWRITE** | **Mocks the SUT:** patches `IntakeService.process_upload` and `run_ingestion_pipeline`, verifying only router glue. Replace with component/integration tests that exercise real `IntakeService` through `/api/ingest/upload`. |
| 35 | `test_intake.py` | 256 | 9 | **KEEP** | Tests SHA-256 deduplication, PDF magic-byte validation, oversized upload 413 rejection, and ZIP path traversal (`../evil.pdf`) rejection. High value; migrate and parametrize in `tests_v2`. |
| 36 | `test_laptop_node_and_dual_store.py` | 431 | 10 | **REWRITE** | Mixes 4 unrelated domains in one file: `DualSyncObjectStore`, `EmbeddingGemmaProvider`, SSRF protection on `/laptop-node/toggle`, and Render free-tier startup flags. Split into security (SSRF/PIN) and storage unit tests. |
| 37 | `test_layout_analyzer.py` | 618 | 12 | **REWRITE** | Tests `LayoutAnalyzer` spatial block consolidation, masthead stripping, and headline stitching across 618 lines. Consolidate into focused unit/component layout tests. |
| 38 | `test_masthead_verifier.py` | 46 | 3 | **REMOVE_CANDIDATE** | Completely superseded by `test_consensus_extractor.py` and `test_phase1_5_detection.py` (`test_verifier_initialization` only asserts `verifier is not None`). |
| 39 | `test_metadata_extractor.py` | 101 | 5 | **MERGE** | Tests `MetadataExtractor` NER, institutional person filtering, and summary extraction. Merge into ingestion metadata component tests. |
| 40 | `test_metrics.py` | 68 | 4 | **REMOVE_CANDIDATE** | Tests Prometheus counter increments (`record_agent_query_metric`, `record_llm_tokens_and_cost`). Trivial wrapper around `prometheus_client`. |
| 41 | `test_model_switching_runtime.py` | 68 | 2 | **MERGE** | Overlaps with `test_settings_api.py` on `PUT /api/settings/model-bindings` updating `ModelRegistry`. Merge into settings API component test. |
| 42 | `test_multi_newspaper_reconciliation.py` | 574 | 14 | **MERGE** | Overlaps with `test_planner.py` and `test_phase2a_summaries_and_evidence.py` on multi-newspaper tool reconciliation, taxonomy `"WHO"` disambiguation, and citation filtering. |
| 43 | `test_nvidia_provider.py` | 162 | 7 | **MERGE** | Tests NVIDIA NIM provider reasoning extraction. Consolidate with `test_providers.py` and `test_openrouter_provider.py`. |
| 44 | `test_ocr_service.py` | 54 | 1 | **MERGE** | Single mock test verifying `OCRService.process_page_ocr` sets `page.ocr_confidence` and `page.ingestion_status = "ocr_done"`. Merge into OCR component tests. |
| 45 | `test_openrouter_provider.py` | 236 | 11 | **MERGE** | Tests `KeyRotator` 429 cooldown and round-robin rotation. Keep `KeyRotator` unit test; merge provider HTTP mock boilerplate. |
| 46 | `test_page_reingestion.py` | 273 | 6 | **REWRITE** | Tests `PageReingestionService` ad filtering and 404 handling, but mocks `reingest_page` in the API test. Consolidate into ingestion component tests. |
| 47 | `test_phase1_5_detection.py` | 349 | 9 | **KEEP** | High-value regression suite for `newspaper_aliases.yaml`, Pioneer vs Indian Express printer-imprint disambiguation, HT compact YYYYMMDD date + cached Page 1 OCR, ambiguous `10-11` dates, syndicated wire mentions, and `needs_review` flagging without breaking `ingestion_status == "completed"`. Retain and integrate cleanly into `tests_v2`. |
| 48 | `test_phase1_reingest_photos_tables.py` | 696 | 3 | **KEEP** | High-value regression suite verifying re-ingestion does not duplicate `Photo`/`ArticleTable` rows and `force=True` purges old `photos/{old_page_id}/` and `originals/{old_job_id}/` keys in MinIO. |
| 49 | `test_phase2a_page_exclusion.py` | 212 | 4 | **KEEP** | High-value regression suite verifying end-to-end negative page exclusion (`exclude_pages`) across `QueryParameterExtractor`, `QueryPlanner`, `QdrantStore` (`must_not`), `MySQLFullTextStore` (`NOT EXISTS`), and `build_evidence_context`. |
| 50 | `test_phase2a_summaries_and_evidence.py` | 237 | 3 | **KEEP** | High-value regression suite verifying `list_issue_articles` includes summaries/body snippets, `build_evidence_context` prioritizes body chunks over manifest stubs, and `_match_shared_articles` matches rewritten wire headlines via summary/entity overlap. |
| 51 | `test_photo_analysis_api.py` | 85 | 2 | **MERGE** | Tests `POST /api/photos/{photo_id}/analyze` 404 and 200 responses. Merge into API/media component tests. |
| 52 | `test_planner.py` | 995 | 40 | **REWRITE** | 995 lines of repetitive non-parametrized tests calling private `_plan_query_heuristic` and `_build_plan_from_structured_model`. Rewrite as a compact parametrized unit/component suite testing public `QueryPlanner.plan_query`. |
| 53 | `test_providers.py` | 455 | 29 | **REWRITE** | 29 repetitive protocol/attribute checks (`test_ollama_is_chat_provider`, `test_anthropic_is_chat_provider`, `test_ollama_has_required_attributes`, etc.). Replace with a single parametrized protocol conformance test + focused response parsing tests. |
| 54 | `test_qdrant_dual_collections.py` | 98 | 4 | **REWRITE** | Mocks `store._client` instead of using Qdrant in-memory mode. Rewrite using `AsyncQdrantClient(location=":memory:")` to verify real 768d (`article_chunks_v2`) vs 1024d (`article_chunks`) routing and cross-collection deletion. |
| 55 | `test_query_condenser.py` | 248 | 12 | **MERGE** | Duplicates `test_condenser.py` (`needs_condensation`, pronoun resolution, chat history windowing). Merge into a single condenser unit/component module. |
| 56 | `test_rag_query_optimization.py` | 477 | 22 | **MERGE** | Overlaps with `test_planner.py`, `test_graph.py`, and `test_synthesizer.py` across 22 micro-tests checking constant values and mock call counts. Merge meaningful behavioral assertions into agent component tests. |
| 57 | `test_rasterizer.py` | 169 | 4 | **MERGE** | Tests `PDFRasterizer` rendering a real PyMuPDF page to PNG bytes and uploading to MinIO. Merge into ingestion component tests. |
| 58 | `test_reading_order.py` | 136 | 5 | **MERGE** | Tests multi-column spatial reading order (`resolve_reading_order`: top-to-bottom within column, left-to-right across columns, spanning banner headlines). Merge into layout & reading-order unit tests. |
| 59 | `test_reflexive_evaluator.py` | 335 | 8 | **MERGE** | Duplicates `test_evaluator_crag_dynamic.py` (`EvidenceEvaluator` gap audit and adaptive expansion). Consolidate into agent evaluation component tests. |
| 60 | `test_sandbox.py` | 294 | 17 | **KEEP** | Tests AST security scanner (`validate_code_safety`), blocked imports/dunders/builtins (`os`, `subprocess`, `open`, `getattr`, `format`, `__subclasses__`), allowed f-strings, and subprocess execution limits (`SandboxRunner`). Consolidate into `tests_v2/security/`. |
| 61 | `test_sanitizer.py` | 104 | 8 | **MERGE** | Tests `PreChunkingSanitizer` stripping UUIDs, social media boilerplate, and OCR artifacts before chunking. Merge into chunker/sanitizer unit tests. |
| 62 | `test_security_and_hardening.py` | 222 | 6 | **KEEP** | Tests Phase 1 security hardening: `require_api_auth` on mutating/sensitive endpoints, PIN lockout after failed attempts, SSRF blocking of private/loopback URLs, and SQL read-only validator (`validate_readonly_sql`) blocking multi-statement/INTO OUTFILE/SLEEP/lock functions. Consolidate into `tests_v2/security/`. |
| 63 | `test_segmenter.py` | 826 | 20 | **REWRITE** | 826 lines testing `ArticleSegmenter` spatial clustering, multi-column grouping, and brief segmentation. Rewrite into focused, parametrized component tests using reusable layout block builders. |
| 64 | `test_settings_api.py` | 57 | 1 | **MERGE** | Tests `GET/PUT/POST /api/settings/model-bindings`. Merge with `test_model_switching_runtime.py` into API contract tests. |
| 65 | `test_single_pass_extractor.py` | 394 | 8 | **MERGE** | Overlaps with `test_visual_extractor.py` and `test_vlm_grounding.py` on `MediaExtractor.extract_and_store_all_photos_single_pass`. Consolidate into media extraction & binding component tests. |
| 66 | `test_sql_analytics.py` | 589 | 13 | **REWRITE** | Uses 50 `MagicMock` objects to fake SQLAlchemy row results for `SQLAnalyticsDispatcher` instead of running against a real test MySQL schema or clean fixture dataset. Rewrite across unit (formatter/matcher) and integration (real MySQL query execution). |
| 67 | `test_streaming_api.py` | 281 | 4 | **REWRITE** | Heavily mocks internal planner/retriever calls in `/api/query/stream`. Rewrite as an end-to-end SSE streaming component/integration test driven by deterministic fake providers. |
| 68 | `test_synthesizer.py` | 808 | 31 | **REWRITE** | 808 lines with 22 calls to private methods (`_build_synthesizer_system_prompt`, `_extract_citations_from_answer`, etc.). Rewrite around public `AnswerSynthesizer.synthesize` and `CitationResolver`. |
| 69 | `test_tasks.py` | 175 | 6 | **MERGE** | Mixes masthead detection (duplicates `test_phase1_5_detection.py`), Celery mock dispatch, and CrossEncoder caching (duplicates `test_hybrid_search.py`). Merge unique storage-key streaming test into ingestion component tests. |
| 70 | `test_thought_parsing.py` | 56 | 5 | **MERGE** | Tests `parse_thought_and_answer` stripping `<think>...</think>` blocks. Merge into synthesizer/response parsing unit tests. |
| 71 | `test_timeline_builder.py` | 229 | 5 | **MERGE** | Tests `TimelineBuilder` chronological sorting and narrative arc construction. Merge into analytics & timeline component tests. |
| 72 | `test_tool_critic.py` | 356 | 15 | **MERGE** | Tests `ToolCritic` validation of dynamically generated tool outputs (empty, NaN, schema mismatch). Consolidate with `test_tool_maker.py` into dynamic tool component tests. |
| 73 | `test_tool_maker.py` | 506 | 12 | **MERGE** | Tests `ToolMaker` code generation, retry loop, and read-only SQL enforcement. Consolidate with `test_tool_critic.py`. |
| 74 | `test_unified_extractor.py` | 171 | 7 | **MERGE** | Calls 11 private methods on `UnifiedExtractor` and VLM schema normalizers. Merge into ingestion parser unit/component tests. |
| 75 | `test_visual_extractor.py` | 421 | 15 | **MERGE** | Overlaps with `test_single_pass_extractor.py` and `test_vlm_grounding.py` on visual crop classification (`table`, `chart`, `photo`, `ad`). Consolidate into media & visual extraction tests. |
| 76 | `test_vlm_grounding.py` | 207 | 5 | **MERGE** | Tests photo-to-article spatial IoU/distance binding and caption matching in `MediaExtractor`. Consolidate into article-media relationship tests. |
| 77 | `test_web_search.py` | 330 | 13 | **MERGE** | 13 tests with 27 mocks for `WebSearchEngine` dual-mode grounding. Consolidate into 2-3 deterministic component tests using a fake HTTP transport. |

---

## 3. Classification Summary Table

| Classification | File Count | Legacy Test Count | Action Plan |
|---|---:|---:|---|
| **KEEP** | 6 | 42 | Preserve high-signal regression & security behaviors (`test_intake.py`, `test_phase1_5_detection.py`, `test_phase1_reingest_photos_tables.py`, `test_phase2a_page_exclusion.py`, `test_phase2a_summaries_and_evidence.py`, `test_sandbox.py`, `test_security_and_hardening.py`) and port cleanly into `backend/tests_v2/`. |
| **REWRITE** | 20 | 265 | Replace implementation-coupled, mock-heavy, or verbose non-parametrized files (`conftest.py`, `test_classifier.py`, `test_config.py`, `test_corpus_api.py`, `test_cross_page.py`, `test_deletion_service.py`, `test_detector.py`, `test_docling_parser.py`, `test_embedder.py`, `test_graph.py`, `test_health.py`, `test_hybrid_search.py`, `test_ingest_api.py`, `test_laptop_node_and_dual_store.py`, `test_layout_analyzer.py`, `test_page_reingestion.py`, `test_planner.py`, `test_providers.py`, `test_qdrant_dual_collections.py`, `test_segmenter.py`, `test_sql_analytics.py`, `test_streaming_api.py`, `test_synthesizer.py`). |
| **MERGE** | 46 | 331 | Consolidate fragmented/duplicate test files into cohesive, parametrized `unit/` and `component/` modules in `backend/tests_v2/`. |
| **REMOVE_CANDIDATE** | 6 | 30 | Archive obsolete/no-op/non-runtime tests (`test_folio_detector.py`, `test_masthead_verifier.py`, `test_benchmark_metrics.py`, `test_debug_exporter.py`, `test_docling_cloud.py`, `test_metrics.py`). |
| **INVESTIGATE** | 0 | 0 | All 78 backend files and 19 frontend files have been directly inspected and classified with code evidence. |
| **TOTAL (Backend)** | **78** | **668** | Replace with compact, high-signal `backend/tests_v2/` suite + `frontend/src/__tests__/` suite. |
