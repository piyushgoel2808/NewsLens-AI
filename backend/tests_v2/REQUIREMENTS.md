# Stage B — Functional Requirements & Test Budget Specification (`NewsLens-AI`)

This document establishes the authoritative functional requirements of NewsLens-AI across areas **A–J**, derived from the codebase, API contracts, database models, and real broadsheet workflows. Every test in `backend/tests_v2/` and `frontend/src/__tests__/` maps to one or more stable Requirement IDs below.

---

## Area A: PDF Intake (`REQ-A*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-A1** | Valid PDF Upload & SHA-256 Deduplication | Uploading a valid PDF (`%PDF-` header, parseable by PyMuPDF) computes a deterministic SHA-256 hash, persists the original PDF in object storage, creates `Newspaper`, `Issue`, and `IngestionJob` records, and skips duplicate re-ingestion unless `force=True`. | `unit` / `component` |
| **REQ-A2** | Invalid & Corrupted File Rejection | Non-PDF payloads (empty bytes, plain text, HTML, truncated/corrupted PDF streams with 0 pages or broken xref tables) are rejected with a clear validation error (`400 Bad Request` or `status="failed"` in batch intake) without creating orphan `Issue` rows. | `unit` / `component` |
| **REQ-A3** | Force Re-ingestion & Orphan Purge | Uploading an existing issue with `force=True` replaces the old issue's articles, pages, photos, tables, Qdrant vectors, and MinIO `photos/{old_page_id}/` + `originals/{old_job_id}/` objects without duplicating `Photo` or `ArticleTable` rows or deleting the previous original if the new upload fails. | `regression` / `integration` |
| **REQ-A4** | Multi-PDF ZIP Archive Upload | Uploading a `.zip` archive extracts all valid `.pdf` members (ignoring `__MACOSX` and hidden dot-files) and creates an independent `Issue` per valid PDF. | `component` |
| **REQ-A5** | ZIP Path Traversal & Bomb Protection | ZIP archives containing path traversal entries (`../`, absolute `/etc/passwd` paths), excessive member counts, or uncompressed byte totals exceeding `max_zip_uncompressed_bytes` are rejected before extraction. | `security` |
| **REQ-A6** | File-Size & Resource Limits | Uploads exceeding `max_upload_size_mb` (default 100 MB, supporting 35 MB scanned broadsheets like Hindustan Times) are rejected with HTTP `413 Payload Too Large` during chunked streaming before loading unbounded bytes into RAM. | `security` / `component` |

---

## Area B: Newspaper Detection (`REQ-B*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-B1** | Canonical Brand Resolution via Alias Table | `newspaper_aliases.yaml` maps all configured publications and aliases (e.g., `HT`, `Hindustan Times`, `The Pioneer`, `dailypioneer.com`, `PNS`, `Economic Times`, `Mint`, `The Hindu`) to their canonical newspaper name across both ingestion (`metadata.py`) and query extraction (`extractor.py`). | `unit` |
| **REQ-B2** | Publication Date Extraction Across Formats | `extract_newspaper_and_date_consensus` accurately parses `DD Month YYYY`, `Month DD, YYYY`, `YYYY-MM-DD`, `DD-MM-YYYY`, compact `YYYYMMDD` (`20261110`), and compact `DDMMYYYY` (`10112026`) while rejecting non-date identifier digit runs (`issue_20240131_v2`, `scan_12345678`, `tel_9120261110`) and ambiguous 8-digit tokens (`12112026` where both `YYYYMMDD` and `DDMMYYYY` are valid calendar dates). | `unit` |
| **REQ-B3** | Ambiguous Short Date (`DD-MM`) Corroboration | Short filename tokens like `10-11` (`Pioneer English Delhi 10-11.pdf`) resolve to a concrete date (`2026-11-10`) only when corroborated by page header/folio text or explicit user date; without corroboration, no year is guessed and `needs_review=True` is set. | `unit` / `regression` |
| **REQ-B4** | Scanned PDF Masthead & Date OCR Fallback | When digital text is missing a brand or date (e.g., scanned page 1 of Hindustan Times), `MastheadVerifier` crops only the top 22% of Page 1, runs OCR at most once per PDF (cached by SHA-256), and combines the result with filename signals. | `component` / `regression` |
| **REQ-B5** | Printer-Imprint & Syndicated Wire Immunity | Bottom-of-page printer imprints (`"printed at The Indian Express (P) Ltd."` on The Pioneer) and body-text syndicated attributions (`"By arrangement with The Wall Street Journal"`, `"reported by The New York Times"`) never count as masthead/folio brand votes. | `unit` / `regression` |
| **REQ-B6** | Conflicting Metadata & Non-Blocking `needs_review` | When filename brand conflicts with multi-page document folio consensus or brand/date confidence is below threshold, `needs_review=True` and `needs_review_reasons` are recorded in `IngestionJob.error_message` JSON while `Issue.ingestion_status` still transitions cleanly to `"completed"`. | `component` / `regression` |

---

## Area C: Document Ingestion (`REQ-C*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-C1** | Digital vs Scanned Page Classification & Gibberish Detection | `PDFPageDetector` classifies pages with clean embedded text and low image coverage as `digital`, pages dominated by full-page scan images or gibberish font mappings (`\ufffd`, repeated `'b'` glyph corruption, control chars) as `scanned`, and full-page commercial layouts as `advertisement`. | `unit` |
| **REQ-C2** | Multi-Column Spatial Reading Order & Drop-Cap Reattachment | `resolve_reading_order` orders blocks top-to-bottom within vertical columns and left-to-right across columns while placing multi-column spanning headlines above their subordinate columns; drop-cap initials (`"T"` + `"he Prime Minister..."`) are consolidated without space corruption. | `unit` |
| **REQ-C3** | Article Boundary Segmentation & Short Brief Preservation | `ArticleSegmenter` and `DoclingLayoutParser` group headline, subheadline/deck, byline, dateline, and body paragraphs into distinct `SegmentedArticle` objects, keeping short news briefs with valid headlines standalone rather than merging unrelated column stories. | `component` |
| **REQ-C4** | Cross-Page Story Continuation (`CrossPageAssembler`) | Stories with continuation markers (`"Continued on page 4"` / `"Continued from page 1"`) or matching jump slugs/headlines assemble into a single multi-page article with ordered `page_numbers`, while anti-collision rules prevent merging unrelated short headlines. | `unit` / `component` |
| **REQ-C5** | Advertisement & Editorial Classification & Prominence | `ArticleClassifier` classifies articles into canonical types (`news`, `editorial`, `opinion`, `business`, `sports`, `advertisement`, etc.) and computes bounded prominence scores (`0.0–1.0`) based on page number, vertical placement, area, and headline typography; commercial ads are excluded from RAG vector indexing. | `unit` |
| **REQ-C6** | Pre-Chunking Sanitization & Context-Injected Chunking | `PreChunkingSanitizer` strips layout UUIDs and promotional boilerplate; `NewspaperChunker` splits articles into token-bounded chunks (`target_chunk_tokens`, `max_chunk_tokens`) where every chunk begins with a single `[Newspaper: ... | Date: ... | Headline: ... | Page(s): ...]` header prefix without duplicating headers on re-chunking. | `unit` |
| **REQ-C7** | Visual Table/Chart Extraction & NER Metadata | `MediaExtractor` / `VisualDataExtractor` extracts structured Markdown for tables/charts and captions for photos; `MetadataExtractor` extracts entities (`PERSON`, `ORG`, `GPE`, `EVENT` without misclassifying institutional acronyms as `PERSON`), topics, and 2–3 sentence summaries. | `component` |

---

## Area D: Article and Media Relationships (`REQ-D*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-D1** | Spatial Photo-to-Article Binding & Caption Matching | `MediaExtractor` binds extracted `Photo` and `ArticleTable` items to the enclosing or nearest article envelope on the same page using spatial IoU/containment and vertical/horizontal proximity, preserving extracted captions. | `component` |
| **REQ-D2** | Orphan Photo Handling & Page Association | Photos that do not overlap any text article (e.g., standalone photo features or editorial cartoons) are persisted with a valid `page_id` and `article_id=None` without crashing the pipeline or being misbound to distant unrelated articles across the page. | `component` |
| **REQ-D3** | Advertisement & Micro-Icon Media Filtering | Commercial advertisement crops and tiny decorative/logo icons below minimum pixel dimensions are excluded from article photo binding and vector indexing. | `unit` / `component` |

---

## Area E: Database and Indexing (`REQ-E*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-E1** | Relational Persistence & Page Relationships (MySQL) | Ingesting an issue persists `Newspaper`, `Issue`, `Page`, `Article`, `ArticlePage` (supporting multi-page spans), `ArticleChunk`, `Photo`, `ArticleTable`, `Entity`, `ArticleEntity`, `Topic`, and `ArticleTopic` with referential integrity in `newslens_test`. | `integration` |
| **REQ-E2** | Dual-Collection Vector Indexing & Routing (Qdrant) | `QdrantStore` routes 1024-dim vectors to `article_chunks` (`_test`) and 768-dim vectors to `article_chunks_v2` (`_test`), storing complete payload metadata (`article_id`, `issue_id`, `newspaper_name`, `issue_date`, `page_numbers`, `section`, `article_type`, `prominence_score`). | `component` / `integration` |
| **REQ-E3** | 3-Tier Deletion & Cross-Store Consistency | Deleting an issue (`DELETE /api/issues/{issue_id}`) removes its MySQL records, deletes its vectors from both Qdrant collections by `issue_id` filter, and purges only its MinIO page/photo/original prefixes without touching sibling jobs or issues. | `component` / `integration` |
| **REQ-E4** | Deterministic Cache Keys & Graceful Redis Degradation | `CacheStore` generates deterministic SHA-256 keys normalized for query casing/whitespace and filter ordering, and degrades gracefully (returning `None` / no-op) when Redis is unreachable. | `unit` |

---

## Area F: Retrieval and Search (`REQ-F*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-F1** | Hybrid Retrieval & Reciprocal Rank Fusion (RRF) | `HybridSearchEngine` combines dense Qdrant vector results and lexical MySQL FULLTEXT results using Reciprocal Rank Fusion (`1 / (k + rank)`), deduplicating chunks by `article_id`/`chunk_id` and capping cross-encoder reranking candidates. | `unit` / `component` |
| **REQ-F2** | Positive & Negative Page Filtering (`pages` & `exclude_pages`) | Queries specifying included pages (`"on page 1"`) or excluded pages (`"not on page 1"`, `"excluding pages 1 and 3"`, `"inside pages only"`, `"pages other than 1"`) enforce positive and negative page filters across `QueryParameterExtractor`, `QueryPlanner`, Qdrant (`must_not` on `page_numbers`), MySQL FULLTEXT (`NOT EXISTS`), and `build_evidence_context`. | `unit` / `component` / `regression` |
| **REQ-F3** | Newspaper, Date, and Category Filtering | Retrieval filters accurately scope results by canonical `newspaper_name`, `issue_date` (single date or range), and `section`/`article_type` (excluding `advertisement` unless explicitly requested). | `component` / `integration` |

---

## Area G: AI Query Agent (`REQ-G*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-G1** | Conversational Condenser & Stale-Asset Eviction | `QueryCondenser` resolves pronouns (`"it"`, `"that newspaper"`, `"the second story"`) using recent chat history while evicting stale attached visual assets or historical dates when the user switches to a different issue date or newspaper. | `unit` / `component` |
| **REQ-G2** | Query Planning & Multi-Newspaper Tool Reconciliation | `QueryPlanner` classifies query archetypes and emits reconciled tool calls (`hybrid_search`, `sql_analytics`, `compare_coverage`, `inspect_visual_asset`), preserving all mentioned newspapers and propagating `exclude_pages` and date constraints. | `unit` / `component` |
| **REQ-G3** | Evidence Context Construction & Manifest Prioritization | `build_evidence_context` includes substantive article summaries and body snippets in issue manifests and prioritizes retrieved `hybrid_search` body chunks over `sql_analytics_manifest` stubs so the synthesizer never claims body text is missing when chunks were retrieved. | `component` / `regression` |
| **REQ-G4** | Answer Synthesis, Thought Stripping & Spatial Citations | `AnswerSynthesizer` and `CitationResolver` strip `<think>...</think>` reasoning traces, ground claims in retrieved evidence with structured citations (`issue_id`, `article_id`, `newspaper_name`, `page_number`, `bboxes`), and never cite internal manifest/aggregate tool rows as articles. | `unit` / `component` |
| **REQ-G5** | Provider Failure Cascade & Answer Verification | `CascadeChatProvider` fails over to backup providers on timeout/429/5xx errors; `AnswerVerifier` flags hallucinated numbers, `NaN` tokens, or publication scope mismatches. | `component` |

---

## Area H: Analytics and Comparison (`REQ-H*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-H1** | Cross-Newspaper Coverage Comparison & Rewritten Story Matching | Comparing two newspapers (`compare_coverage` / `sql_analytics`) identifies shared stories (matching both lexical headline tokens and rewritten wire headlines via summary + named-entity overlap), exclusive coverage, and prominence differences. | `unit` / `component` / `regression` |
| **REQ-H2** | Issue Summary, Article Counts & Category Breakdowns | Issue-level queries return accurate article counts, section/category distributions, and prominence-ordered article manifests enriched with summaries and lead snippets. | `component` / `integration` |
| **REQ-H3** | Chronological Timeline & Entity Graph Construction | `TimelineBuilder` orders narrative milestones chronologically with citations; entity endpoints (`/api/entities/{name}/graph`) return co-occurring entities and article links. | `component` |

---

## Area I: Frontend (`REQ-I*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-I1** | Request Deduplication & Cache Invalidation (`apiDeduplicator`) | `deduplicatedFetch` coalesces concurrent identical `GET` requests into a single network call, caches responses within `ttlMs`, and invalidates cache entries on non-`GET` mutations (`POST`/`PUT`/`DELETE`). | `frontend` |
| **REQ-I2** | Citation Syntax Sanitization & Thought Separation (`AgentAssistant`) | `sanitizeCitationSyntax` transforms raw `[{The Hindu}, {2026-08-22}, Page 15, "Headline"]` markers into clickable `#cite:pub=...&page=...` links; `splitThoughtAndAnswer` and `sanitizeAnswerText` cleanly separate `<think>` reasoning traces from user-facing answers. | `frontend` |
| **REQ-I3** | Archival Silence Detection & Citation Suppression (`AgentAssistant`) | When an assistant response indicates zero archival reporting (`isAbsenceDetected`), distractor citation pills are suppressed and the Archival Silence notice with Web Search re-run is displayed. | `frontend` |
| **REQ-I4** | Highlight & Reader Navigation Context (`ActiveHighlightContext`) | Clicking a spatial citation (`highlightArticle`) updates `selectedIssueId`, `selectedPageNumber`, `selectedArticleId`, and `highlightedBboxes`, switches `activeTab` to `'reader'`, and clears stale attached assets from other articles. | `frontend` |
| **REQ-I5** | Model Configuration & Architecture Presets (`ModelConfigContext`) | `ModelConfigProvider` loads `/api/settings/model-bindings`, computes `activePreset` (`cloud_full`, `cloud_hybrid`, `local_offline`, `custom`), persists binding changes to `localStorage` and `PUT /api/settings/model-bindings`, and toggles `midnight`/`archival` themes. | `frontend` |
| **REQ-I6** | Upload Workflow & Error State Handling (`UploadTrigger`) | Selecting PDF files triggers `/api/ingest/inspect-preview`, displays detected newspaper and date in the queue, and submits `/api/ingest/upload` with form fields (`newspaper_name`, `issue_date`, `edition`, `parser_engine`, `force`). *(Unresolved/Buggy behavior noted in `FOUND_BUGS.md`: `UploadTrigger.jsx` currently marks failed HTTP uploads as `'completed'` demo simulations instead of `'failed'`.)* | `frontend` |

---

## Area J: Security and Reliability (`REQ-J*`)

| ID | Requirement | Expected Application Behavior | Target Layer |
|---|---|---|---|
| **REQ-J1** | API Key Authentication on Protected Endpoints | When `API_AUTH_KEY` is configured, protected endpoints (`POST /api/ingest/upload`, `DELETE /api/issues/{id}`, `PUT /api/settings/model-bindings`, `GET /api/query/history`, debug artifacts) reject unauthenticated requests with `401 Unauthorized` and accept valid `X-API-Key` or `Authorization: Bearer` headers using constant-time comparison (`hmac.compare_digest`). | `security` |
| **REQ-J2** | Admin PIN Rate-Limiting & Lockout | Repeated failed Admin PIN attempts on `/api/settings/laptop-node/toggle` trigger a temporary lockout (`429 Too Many Requests`) after the configured failure threshold. | `security` |
| **REQ-J3** | SSRF Prevention on Laptop Node & Webhook URLs | `validate_safe_external_url` blocks loopback (`127.0.0.1`, `localhost`, `::1`), RFC1918 private networks (`10.x`, `172.16-31.x`, `192.168.x`), link-local/cloud metadata (`169.254.169.254`), and non-HTTP schemes (`file://`, `gopher://`) unless `allow_local_ollama_node=True` in local development. | `security` |
| **REQ-J4** | Read-Only SQL Enforcement for Dynamic Tools | `validate_readonly_sql` permits only single `SELECT`/`WITH` queries and rejects DDL/DML (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`), multi-statement semicolons, `INTO OUTFILE`/`DUMPFILE`, `LOAD_FILE`, `SLEEP`/`BENCHMARK`, and lock functions. | `security` |
| **REQ-J5** | Python AST Sandbox Security & Resource Bounds | `validate_code_safety` and `SandboxRunner` block dangerous imports (`os`, `sys`, `subprocess`, `socket`, `pathlib`, `shutil`), builtins (`open`, `eval`, `exec`, `getattr`, `format`, `__import__`), and dunder attribute access (`__class__`, `__subclasses__`, `__globals__`) while allowing safe `pandas`/`math`/`json`/f-string analysis within subprocess timeout and output limits. | `security` |
| **REQ-J6** | Prompt-Injection & Secret Leakage Resistance | Malicious instructions embedded inside newspaper article text or user queries cannot override read-only SQL/sandbox boundaries or leak API keys (`gemini_api_key`, `openai_api_key`, `api_auth_key`) in `/api/settings/*` or `/api/models/available` responses. | `security` |
| **REQ-J7** | Test Environment Isolation Guardrails | Test runners and ingestion verification scripts refuse to execute destructive operations unless `MYSQL_DB` ends with `_test`, Qdrant collection names end with `_test`, and MinIO bucket names contain `test`. | `security` / `integration` |

---

## Planned Test Architecture & Budget Summary

| Category | Target Budget | Planned Test Functions (Parametrized) | Directory |
|---|---:|---:|---|
| **Backend Unit Tests** | 25–40 | ~30 | `backend/tests_v2/unit/` |
| **Backend Component Tests** | 10–20 | ~16 | `backend/tests_v2/component/` |
| **Backend Integration Tests** | 8–15 | ~10 | `backend/tests_v2/integration/` |
| **Backend Security Tests** | 5–10 | ~8 | `backend/tests_v2/security/` |
| **Backend Regression Tests** | Focused | ~8 | `backend/tests_v2/regression/` |
| **Frontend Tests** | 10–15 | ~12 | `frontend/src/__tests__/` |
| **Total** | **~65–105** | **~84 functions** (replacing 668 legacy functions) | |
