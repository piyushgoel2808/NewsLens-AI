# NewsLens-AI Test Rebuild State Tracker (`STATE.md`)

**Branch:** `tests/rebuild-from-scratch`  
**Last Updated:** 2026-11-11

## Stage Progress

- [x] **1. Inspect the project** — Completed full inventory of `backend/app/` (96 Python modules, 8 API routers), `backend/tests/` (78 files, 21,073 LOC, 668 test functions), `frontend/src/` (19 files, 0 existing tests), `Makefile`, and `backend/pyproject.toml`.
- [x] **2. Audit existing tests (Stage A)** — Completed file-by-file classification (`KEEP`: 6, `REWRITE`: 20, `MERGE`: 46, `REMOVE_CANDIDATE`: 6) with concrete evidence in [TEST_AUDIT.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/TEST_AUDIT.md).
- [x] **3. Create the requirements inventory (Stage B)** — Defined stable requirements `REQ-A1` through `REQ-J7` across all 10 product areas in [REQUIREMENTS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/backend/tests_v2/REQUIREMENTS.md).
- [x] **4. Propose the smaller test architecture (Stage C)** — Established `backend/tests_v2/` (`unit/`, `component/`, `integration/`, `security/`, `regression/`, `factories/`, `fakes/`) and `frontend/src/__tests__/`.
- [x] **5. Establish the test-count budget** — Target ~82–104 high-signal items; implemented **95 total items** (83 backend + 12 frontend), down from 668 legacy backend tests.
- [x] **6. Build the new infrastructure (Stage D.1)** — Created `backend/tests_v2/conftest.py` (with `*_test` safety guardrails), deterministic provider fakes (`fakes/`), and domain factories (`factories/`).
- [x] **7. Implement tests from scratch (Stage D.2)** — Implemented `unit/` (50 items), `component/` (14 items), `regression/` (6 items), `security/` (7 items), `integration/` (6 items), and `frontend/src/__tests__/frontend_contracts.test.mjs` (12 items). Documented `BUG-1`..`BUG-5` in [FOUND_BUGS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/FOUND_BUGS.md).
- [x] **8. Verify that critical tests can detect failures (Stage E.1)** — Verified 5 deliberate code mutations (`M1`–`M5`) fail immediately (`rc=1`) and pass upon restoration (`rc=0`) with zero residual diff in `backend/app/`.
- [x] **9. Run stability and regression checks (Stage E.2)** — Verified 3 consecutive runs of `test-fast` (`70 passed` in `9.83s`, `9.28s`, `9.41s`), full `tests_v2` (`80 passed, 3 skipped in 11.77s`), and `test-frontend` (`12 passed in 0.13s`).
- [x] **10. Archive obsolete tests after coverage comparison (Stage F.1)** — Archived `backend/tests/` to `backend/tests_legacy_archive/` and set `backend/tests_v2/` as default in `backend/pyproject.toml`.
- [x] **11. Update test commands and documentation (Stage F.2)** — Configured `test-fast`, `test-integration`, `test-security`, `test-frontend`, `test-all`, `test-legacy` in `Makefile` and authored [TESTING_GUIDE.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/TESTING_GUIDE.md).
- [x] **12. Produce the final report** — Authored [FINAL_REPORT.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/FINAL_REPORT.md) and [FOUND_BUGS.md](file:///Users/piyushgoel/Downloads/Projects/NewsLens-AI/docs/testing_rebuild/FOUND_BUGS.md).
