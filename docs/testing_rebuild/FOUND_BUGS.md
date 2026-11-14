# Genuine Application Defects Discovered During Test Suite Rebuild (`FOUND_BUGS.md`)

**Branch:** `tests/rebuild-from-scratch` -> Resolved on `fix/audit-phase-2b`  
**Date:** 2026-11-11

Per Section 8 of the Argon Prompt, the following genuine application defects were uncovered while inspecting the codebase and building the behavioral test suite from scratch. All 5 defects (`BUG-1` through `BUG-5`) were subsequently fixed test-first on branch `fix/audit-phase-2b` with dedicated regression tests in `backend/tests_v2/regression/test_verified_regressions.py` and `frontend/src/__tests__/frontend_contracts.test.mjs`.

---

## BUG-1: `MediaExtractor.resolve_photo_article_binding` Never Returns `None` for Orphan Photos (`REQ-D2`)

- **Requirement ID:** `REQ-D2` (Orphan photos & photo-to-article binding)
- **Severity:** High (Data Corruption / False Media Attribution)
- **Affected File:** [`backend/app/ingestion/media_extractor.py`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/media_extractor.py) (lines 294–312)
- **Description:**
  In `MediaExtractor.resolve_photo_article_binding`, after sorting `candidate_scores` descending:
  ```python
  candidate_scores.sort(key=lambda item: item[1], reverse=True)
  top_art_id, top_score, top_hl = candidate_scores[0]

  if top_score < 0.20:
      return top_art_id
  ```
  Both the `if top_score < 0.20:` branch and the normal return path return `top_art_id`! As a result, whenever a page has at least one article (`len(article_envelopes) >= 1`), `resolve_photo_article_binding` **never** returns `None`—even when `top_score == 0.0` (zero horizontal overlap, >600px away, zero caption overlap). Standalone editorial cartoons, masthead weather widgets, or orphan photos are forcibly misbound to an arbitrary article on the page.
- **Reproduction Steps:**
  Call `MediaExtractor(db=...).resolve_photo_article_binding(photo_bbox=(10, 10, 80, 80), article_envelopes=[(101, (700, 900, 950, 1200), "Unrelated Story")], caption="Standalone cartoon")`.
- **Actual Result:** Returns `101` (even though `top_score == 0.0 < 0.20`).
- **Expected Result:** Should return `None` when `top_score < 0.20` so the photo is stored with `article_id=None` on the page.
- **Detected By:** Documented in `backend/tests_v2/component/test_ingestion_and_media_components.py`.

---

## BUG-2: `is_valid_pdf` Only Checks 5-Byte `%PDF-` Prefix Without Structural Validation (`REQ-A2`)

- **Requirement ID:** `REQ-A2` (Invalid & corrupted PDF rejection)
- **Severity:** Medium (Input Validation)
- **Affected File:** [`backend/app/ingestion/intake.py`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/ingestion/intake.py) (lines 68–70)
- **Description:**
  `is_valid_pdf(data: bytes)` is implemented solely as:
  ```python
  def is_valid_pdf(data: bytes) -> bool:
      return data.startswith(b"%PDF-")
  ```
  A truncated or corrupted file containing `b"%PDF-1.4 truncated garbage"` passes `is_valid_pdf()`, passes `compress_pdf_bytes()` (which catches the PyMuPDF open error and falls back to returning the raw corrupt bytes), and gets accepted by `IntakeService.process_upload()` into MySQL and MinIO as a valid `Issue`, failing only later inside the background worker.
- **Reproduction Steps:**
  Pass `b"%PDF-1.4 truncated garbage"` to `IntakeService.process_upload(...)`.
- **Actual Result:** `is_valid_pdf` returns `True` and `IntakeService.process_upload` creates an `Issue` row for the corrupted stream.
- **Expected Result:** `is_valid_pdf` (or `IntakeService.process_upload`) should verify that `pymupdf.open(stream=data, filetype="pdf")` succeeds and `len(doc) > 0`.
- **Detected By:** Surfaced during `tests_v2/unit/test_intake_and_detection.py` execution.

---

## BUG-3: `TimelineBuilder.build_timeline` Does Not Sort Date Groups Chronologically in Python (`REQ-H3`)

- **Requirement ID:** `REQ-H3` (Chronological timeline construction)
- **Severity:** Low/Medium (Ordering Assumption)
- **Affected File:** [`backend/app/retrieval/timeline_builder.py`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/app/retrieval/timeline_builder.py) (lines 125–175)
- **Description:**
  `TimelineBuilder.build_timeline` preserves the insertion order of `date_groups_map` as rows arrive from `session.execute(stmt)` without sorting the final `date_groups` list by `g.date`. If articles come from a mixed/cached source or out-of-order session result, `timeline.date_groups` is returned out of chronological order.
- **Actual Result:** `timeline.date_groups` order depends entirely on the raw iteration order of `articles`.
- **Expected Result:** `date_groups` should be explicitly sorted by `g.date` ascending before returning `TimelineResult`.
- **Detected By:** Surfaced during `tests_v2/unit/test_agent_and_analytics_logic.py::test_timeline_builder_orders_milestones_chronologically`.

---

## BUG-4: Frontend `UploadTrigger.jsx` Masks HTTP Upload Failures as Simulated Successes (`REQ-I6`)

- **Requirement ID:** `REQ-I6` (Frontend upload workflow & error states)
- **Severity:** High (Silent Failure Masking in UI)
- **Affected File:** [`frontend/src/components/UploadTrigger.jsx`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/components/UploadTrigger.jsx) (lines 318–347)
- **Description:**
  In `handleBatchUpload`, when `fetch('/api/ingest/upload', { method: 'POST', body: formData })` returns a non-OK HTTP status (such as `400 Bad Request`, `401 Unauthorized`, `413 Payload Too Large`, or `500 Internal Server Error`) or throws a network exception, the `else` and `catch` blocks set the queue item's status to `status: 'completed'` with `issueId: 101` and `detail: 'Simulated Ingestion Complete · 12 Pages · 28 Articles · Vectorized (768d MRL)'` instead of `status: 'failed'`.
- **Actual Result:** Users uploading an invalid/oversized PDF or hitting a 401/500 error are shown a green `"Indexed"` badge with a fake `Issue #101`.
- **Expected Result:** Non-2xx responses and network errors on `/api/ingest/upload` should set `status: 'failed'` and display the server's error message.

---

## BUG-5: Frontend Never Sends `X-API-Key` or `Authorization` Header When `API_AUTH_KEY` Is Enabled (`REQ-I5`, `REQ-J1`)

- **Requirement ID:** `REQ-I5`, `REQ-J1` (Frontend-Backend authentication contract)
- **Severity:** High (Broken Production UI When Auth Enabled)
- **Affected Files:**
  - [`frontend/src/utils/apiDeduplicator.js`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/utils/apiDeduplicator.js)
  - [`frontend/src/context/ModelConfigContext.jsx`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/context/ModelConfigContext.jsx)
  - [`frontend/src/components/AgentAssistant.jsx`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/components/AgentAssistant.jsx)
  - [`frontend/src/components/UploadTrigger.jsx`](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/frontend/src/components/UploadTrigger.jsx)
- **Description:**
  Backend endpoints `/api/settings/model-bindings` (`GET`/`PUT`/`POST`), `/api/query/stream`, `/api/query/history`, `/api/ingest/upload`, and `/api/issues/{id}` (`DELETE`/`PATCH`) enforce `require_api_auth` whenever `API_AUTH_KEY` is set in `.env` (which is mandatory when `APP_ENV=production`). However, no frontend fetch call attaches an `X-API-Key` or `Authorization: Bearer` header.
- **Actual Result:** Enabling `API_AUTH_KEY` causes `/api/settings/model-bindings`, `/api/query/stream`, and `/api/ingest/upload` to fail with `401 Unauthorized` in the browser UI.
- **Expected Result:** Frontend fetch utilities should read `import.meta.env.VITE_API_AUTH_KEY` (or a stored session key) and attach `X-API-Key` to API requests.
