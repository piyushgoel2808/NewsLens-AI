# NewsLens-AI Manual UI Verification Checklist

This checklist guides manual verification of the NewsLens-AI frontend application running in dev mode (`npm run dev`) or production build (`npm run preview`).

---

## 1. Environment & Setup

- [ ] Start backend:
  ```bash
  cd backend
  TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" .venv/bin/uvicorn app.api.main:app --port 8000 --reload
  ```
- [ ] Start frontend:
  ```bash
  cd frontend
  npm run dev
  ```
- [ ] Open browser to `http://localhost:5173`.

---

## 2. Global Keyboard Navigation (`Cmd+1` .. `Cmd+7`)

- [ ] Press `Cmd+1` (or `Ctrl+1`): Navigates immediately to **Assistant** workspace (`/`).
- [ ] Press `Cmd+2` (or `Ctrl+2`): Navigates to **Reader** workspace (`/reader`).
- [ ] Press `Cmd+3` (or `Ctrl+3`): Navigates to **Archive** workspace (`/archive`).
- [ ] Press `Cmd+4` (or `Ctrl+4`): Navigates to **Timeline** workspace (`/timeline`).
- [ ] Press `Cmd+5` (or `Ctrl+5`): Navigates to **Analytics** workspace (`/analytics`).
- [ ] Press `Cmd+6` (or `Ctrl+6`): Navigates to **Visuals** workspace (`/visuals`).
- [ ] Press `Cmd+7` (or `Ctrl+7`): Navigates to **Settings / Model Config** workspace (`/settings`).

---

## 3. Upload & Ingestion Tracking (`UploadTrigger.jsx`)

- [ ] Navigate to **Archive** (`Cmd+3`).
- [ ] Click **Upload Newspaper PDF** and select `Newspaper demo/Pioneer English Delhi 10-11.pdf`.
- [ ] Verify the upload modal appears with an active progress indicator:
  - Phase 1: Uploading multipart payload.
  - Phase 2: Processing layout analysis & OCR.
  - Phase 3: Classification & Vector Indexing.
- [ ] Verify non-blocking status updates: UI remains responsive, polling `/api/ingest/jobs/{job_id}`.
- [ ] Verify completion: Issue card appears in Archive Explorer upon status `completed`.

---

## 4. Archive Explorer & `NEEDS_REVIEW` Filter (`ArchiveExplorer.jsx`)

- [ ] In the Archive Explorer, locate the newly ingested issue card.
- [ ] Verify the metadata badges displayed on the card:
  - Newspaper title (e.g. `The Pioneer` or `Hindustan Times`).
  - Publication date (e.g. `10 Nov 2026`).
  - Total page count, article count, photo count.
- [ ] Filter by Status dropdown:
  - Select `NEEDS_REVIEW` in filter dropdown.
  - Verify issues with low-confidence OCR, conflicting dates, or unclassified folios display the amber `NEEDS_REVIEW` badge.
  - Verify clicking the badge displays the review rationale tooltip.

---

## 5. Broadsheet Reader & Citation Bounding Box Alignment (`BroadsheetReader.jsx`)

- [ ] Open the **Assistant** (`Cmd+1`).
- [ ] Ask: `"Summarize the Pioneer edition of 2026-11-10"`.
- [ ] Locate a citation badge in the answer targeting **Page 2** or **Page 5** (e.g. `[Pioneer p.5]`).
- [ ] Click the citation badge:
  - Verify smooth transition into the **Reader** workspace (`Cmd+2`).
  - Verify the active issue and page number match the citation (e.g. Page 5).
  - Verify the article bounding box highlights on the scanned broadsheet canvas in blue/amber.
  - Verify bounding box geometry aligns precisely over the headline and body text columns (no offset or scaling drift).
  - Verify any attached photos render with red bounding box overlays.

---

## 6. Page Exclusion Guardrail Verification (`AgentAssistant.jsx`)

- [ ] In the **Assistant** (`Cmd+1`), enter the negative page constraint query:
  `"Show articles on page 5 but not page 6"`
- [ ] Inspect the streaming reasoning/response:
  - Verify the tool execution plan includes `include_pages: [5]` and `exclude_pages: [6]`.
  - Verify generated citations contain **zero** articles or snippets from Page 6.
  - Verify the answer text lists only Page 5 articles.

---

## 7. Category & Topic Exploration Pills (`AgentAssistant.jsx`)

- [ ] Below the assistant response, verify the dynamically generated **Exploration Pills** appear.
- [ ] Click an exploration pill (e.g. `"Explore Politics coverage"` or `"View related Sports stories"`).
- [ ] Verify the query submits automatically and filters results by the target canonical category.
