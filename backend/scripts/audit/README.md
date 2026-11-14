# NewsLens-AI Audit & Verification Scripts (`backend/scripts/audit/`)

This directory houses verification, audit, benchmarking, and quality-scoring scripts developed during autopilot verification phases. These tools validate system invariants, model quality, concurrency limits, and regression boundaries against isolated test environments.

> [!IMPORTANT]
> **Safety Guards**: All scripts require isolated test datastores and enforce strict guardrails:
> - `TESTING=true`
> - `MYSQL_DB=newslens_test`
> - `DATABASE_URL=""`
> - `QDRANT_COLLECTION_NAME=article_chunks_test`
> - `MINIO_BUCKET_PAGES=newslens-test-pages`
> - `MINIO_BUCKET_ORIGINALS=newslens-test-originals`
> - `STORAGE_BACKEND=minio`

---

## Script Inventory

| Script | Phase / Stage | Purpose & Description |
|---|---|---|
| `audit_claim_faithfulness.py` | Phase 5 (Stage A.1) | Evaluates factual claim-level faithfulness, citation coverage, and specificity across live agent responses. Outputs `audit_claim_faithfulness_out.json`. |
| `audit_stage_a4_photos.py` | Phase 4 (Stage A.4) | Verifies photo binding precision, distance thresholds, and non-binding of commercial ads. |
| `audit_stage_a5_headlines.py` | Phase 4 (Stage A.5) | Audits printed kicker extraction and section categorization across front-page headlines. |
| `audit_stage_a6_briefs.py` | Phase 4 (Stage A.6) | Tests multi-story brief debundling under headers like *Quick Reads* and *Shorts*. |
| `audit_stage_b3_config.py` | Phase 4 (Stage B.3) | Validates environment variable overrides and configuration loader precedence. |
| `benchmark_stage_b2_performance.py` | Phase 4 (Stage B.2) | Benchmarks retrieval latency, Qdrant payload filters, and MySQL FULLTEXT indexing. |
| `evaluate_answer_quality.py` | Phase 4 (Stage C) | Evaluates 20/20 live query answers for routing accuracy, citations, and absence detection. |
| `run_mutation_tests.py` | Phase 5 (Stage A.3) | Custom AST-based mutation testing engine executing mutation operators across 13 core modules. |
| `run_stage_b_prod_sample.py` | Phase 5 (Stage B) | Ingests sparse 5-page sample with production providers (Gemini 2.5 Flash + Gemini Embedding) and runs 8 verification queries. |
| `run_stage_c_robustness.py` | Phase 5 (Stage C) | Robustness suite: 10 parallel issues, kill-and-resume worker crash recovery, 30-PDF ZIP archive + 413 check, and 20 concurrent queries. |
| `run_stage_c_complete.py` | Phase 4 (Stage C) | Full scale and stress testing harness for local offline models. |
| `generate_human_review_sample.py`| Phase 5 (Stage D) | Formats 8 live query answers side-by-side with exact retrieved snippets and 6 page overlays into `HUMAN_REVIEW_SAMPLE.md`. |
| `compare_runs.py` | Diagnostic | Compares JSON run outputs across regression checkpoints to detect quality regressions. |
| `find_minio_orphans.py` | Diagnostic | Inspects MinIO object storage for unreferenced photos, tables, or rasterized pages. |

---

## How to Run

To run any script in this directory, invoke with Python 3.13 inside the virtual environment with `env -u PYTHONPATH`:

```bash
cd backend
env -u PYTHONPATH TESTING=true MYSQL_DB=newslens_test DATABASE_URL="" \
  QDRANT_COLLECTION_NAME=article_chunks_test \
  QDRANT_COLLECTION_NAME_V2=article_chunks_v2_test \
  MINIO_BUCKET_PAGES=newslens-test-pages \
  MINIO_BUCKET_ORIGINALS=newslens-test-originals \
  STORAGE_BACKEND=minio \
  .venv/bin/python3 scripts/audit/<script_name>.py
```
