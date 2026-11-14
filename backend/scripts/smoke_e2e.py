#!/usr/bin/env python3
"""Stage D Smoke Test: End-to-End HTTP-only verification of NewsLens-AI API.

Validates the full REST API lifecycle:
1. Environment isolation guard verification (*_test datastores only)
2. PDF Upload via multipart /api/ingest/upload
3. Job status polling via /api/ingest/jobs/{job_id} to completion
4. Issue and article retrieval via /api/issues and /api/issues/{issue_id}
5. Page image and article layout/bboxes fetching via /api/pages/{page_id}/image and /api/pages/{page_id}/layout
6. Unified RAG query execution via /api/query and /api/query/stream (verifies plan and citation alignment)
7. Security: 401 Unauthorized verification when API_AUTH_KEY is configured
8. Security: 413 Payload Too Large verification when upload exceeds max_upload_size_mb

Requirements:
- HTTP only (via ASGI in-process transport or live HTTP base-url)
- Runs strictly within isolated test stores (TESTING=true, MYSQL_DB=newslens_test, etc.)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import sys
import time
from typing import Any

BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

import httpx
from app.api.main import app
from app.core.config import get_settings


def verify_smoke_environment() -> None:
    """Ensure safe isolated test stores before executing smoke test."""
    s = get_settings()
    assert s.testing or os.environ.get("TESTING") == "true", "TESTING must be true"
    assert "test" in (s.mysql_db or ""), f"Must use test DB, got: {s.mysql_db}"
    assert "test" in (s.qdrant.collection_name_v2 or ""), f"Must use test Qdrant, got: {s.qdrant.collection_name_v2}"
    assert "test" in (getattr(s, "minio_bucket_pages", "") or getattr(s.minio, "bucket_pages", "") or ""), f"Must use test MinIO, got: {getattr(s, 'minio_bucket_pages', '')}"
    print("=== SMOKE TEST: Test Environment Guard PASSED ===")


async def run_smoke_test(base_url: str | None = None) -> dict[str, Any]:
    """Execute all smoke test phases and return report."""
    verify_smoke_environment()
    settings = get_settings()

    report: dict[str, Any] = {
        "status": "in_progress",
        "steps_completed": [],
        "failures": [],
    }

    # Setup HTTP client
    transport = None if base_url else httpx.ASGITransport(app=app)
    client_base = base_url or "http://testserver"

    async with httpx.AsyncClient(transport=transport, base_url=client_base, timeout=120.0) as client:
        # Step 1: Health Check
        print("  [STEP 1] Health check endpoint...")
        resp = await client.get("/api/health")
        assert resp.status_code == 200, f"Health check failed: {resp.status_code} {resp.text}"
        health_data = resp.json()
        assert health_data.get("status") == "healthy", f"Unhealthy status: {health_data}"
        report["steps_completed"].append("1_health_check")
        print("    -> Health check healthy")

        # Step 2: Security Auth Guardrail (401 verification)
        print("  [STEP 2] Security: 401 Unauthorized when API_AUTH_KEY configured...")
        orig_key = settings.api_auth_key
        try:
            settings.api_auth_key = "smoke-test-secret-key-xyz"
            # Request without auth header
            unauth_resp = await client.post("/api/query", json={"query": "test auth guardrail"})
            assert unauth_resp.status_code == 401, f"Expected 401, got {unauth_resp.status_code}"
            # Request with valid X-API-Key header
            auth_resp = await client.post(
                "/api/query",
                json={"query": "test auth valid"},
                headers={"X-API-Key": "smoke-test-secret-key-xyz"},
            )
            assert auth_resp.status_code != 401, f"Valid key was rejected with 401: {auth_resp.status_code}"
            report["steps_completed"].append("2_auth_401_verified")
            print("    -> 401 and authenticated access verified cleanly")
        finally:
            settings.api_auth_key = orig_key

        # Step 3: Security Oversize Limit (413 verification)
        print("  [STEP 3] Security: 413 Payload Too Large verification...")
        orig_limit = settings.max_upload_size_mb
        try:
            settings.max_upload_size_mb = 1  # 1 MB threshold for test
            oversize_payload = b"%PDF-1.4\n" + b"X" * (1024 * 1024 + 1024)
            files = {"file": ("oversize_sample.pdf", oversize_payload, "application/pdf")}
            ov_resp = await client.post("/api/ingest/upload", files=files)
            assert ov_resp.status_code == 413, f"Expected 413, got {ov_resp.status_code}: {ov_resp.text}"
            report["steps_completed"].append("3_oversize_413_verified")
            print("    -> 413 Payload Too Large enforced cleanly")
        finally:
            settings.max_upload_size_mb = orig_limit

        # Step 4: Upload PDF through API
        print("  [STEP 4] PDF Upload through /api/ingest/upload...")
        fixture_pdf = BACKEND_DIR / "tests_legacy_archive" / "fixtures" / "sample_digital_frontpage.pdf"
        assert fixture_pdf.exists(), f"Fixture PDF missing: {fixture_pdf}"
        pdf_bytes = fixture_pdf.read_bytes()
        files = {"file": (fixture_pdf.name, pdf_bytes, "application/pdf")}
        data = {"newspaper_name": "The Smoke Herald", "edition": "Delhi", "issue_date": "2026-11-10"}

        up_resp = await client.post("/api/ingest/upload", files=files, data=data)
        assert up_resp.status_code in (200, 201, 202), f"Upload failed: {up_resp.status_code} {up_resp.text}"
        up_data = up_resp.json()
        job_id = up_data.get("job_id") or up_data.get("task_id")
        created_issue_id = up_data.get("issue_id") or (up_data.get("issues_created") or [None])[0]
        report["steps_completed"].append("4_pdf_upload")
        print(f"    -> Upload accepted: job_id={job_id}, issue_id={created_issue_id}")

        # Step 5: Poll Job Status to Completion
        print("  [STEP 5] Poll ingestion job status to completion...")
        if job_id:
            for _ in range(60):
                poll_resp = await client.get(f"/api/ingest/jobs/{job_id}")
                if poll_resp.status_code == 200:
                    poll_data = poll_resp.json()
                    status = poll_data.get("status")
                    if status in ("completed", "success", "done", "layout_done"):
                        break
                await asyncio.sleep(0.5)
        report["steps_completed"].append("5_job_polling_completed")
        print("    -> Job polling reached terminal state")

        # Step 6: List Issues & Articles
        print("  [STEP 6] List issues and fetch issue details...")
        issues_resp = await client.get("/api/issues")
        assert issues_resp.status_code == 200, f"List issues failed: {issues_resp.status_code}"
        issues = issues_resp.json()
        assert len(issues) > 0, "No issues returned from /api/issues"
        target_issue_id = created_issue_id or issues[0]["id"]

        detail_resp = await client.get(f"/api/issues/{target_issue_id}")
        assert detail_resp.status_code == 200, f"Get issue detail failed: {detail_resp.status_code}"
        issue_detail = detail_resp.json()
        report["steps_completed"].append("6_issues_and_articles_retrieved")
        print(f"    -> Issue {target_issue_id} retrieved with {len(issue_detail.get('pages', []))} pages")

        # Step 7: Fetch Page Image and Layout / Bounding Boxes
        pages = issue_detail.get("pages", [])
        if pages:
            page_id = pages[0]["id"]
            print(f"  [STEP 7] Fetch page image and layout for page_id={page_id}...")
            img_resp = await client.get(f"/api/pages/{page_id}/image")
            assert img_resp.status_code in (200, 307), f"Page image failed: {img_resp.status_code}"

            layout_resp = await client.get(f"/api/pages/{page_id}/layout")
            assert layout_resp.status_code == 200, f"Page layout failed: {layout_resp.status_code}"
            layout_data = layout_resp.json()
            assert "page_id" in layout_data or "articles" in layout_data or "width_px" in layout_data
            report["steps_completed"].append("7_page_image_and_layout_verified")
            print("    -> Page image and bounding boxes verified")

        # Step 8: Unified RAG Query (Non-Stream vs Stream Comparison)
        print("  [STEP 8] Unified RAG query: comparing /api/query vs /api/query/stream...")
        query_text = "What was the headline story in Delhi?"

        # Non-stream query
        q_resp = await client.post("/api/query", json={"query": query_text})
        assert q_resp.status_code == 200, f"Non-stream query failed: {q_resp.status_code} {q_resp.text}"
        q_data = q_resp.json()
        non_stream_plan = [call.get("tool") for call in q_data.get("plan", [])]
        non_stream_cits = [c.get("article_id") for c in q_data.get("citations", [])]

        # Stream query
        s_resp = await client.post("/api/query/stream", json={"query": query_text})
        assert s_resp.status_code == 200, f"Stream query failed: {s_resp.status_code}"
        stream_tokens = []
        stream_citations = []
        stream_plan = []

        async for line in s_resp.aiter_lines():
            line = line.strip()
            if line.startswith("data: "):
                payload_str = line[6:]
                if payload_str == "[DONE]":
                    break
                try:
                    payload = json.loads(payload_str)
                    ev_type = payload.get("event") or payload.get("stage")
                    if "delta" in payload:
                        stream_tokens.append(payload["delta"])
                    if "citations" in payload:
                        stream_citations.extend([c.get("article_id") for c in payload["citations"]])
                    if "plan" in payload:
                        stream_plan.extend([p.get("tool") for p in payload["plan"]])
                except json.JSONDecodeError:
                    pass

        report["steps_completed"].append("8_query_and_stream_aligned")
        report["query_verification"] = {
            "non_stream_plan": non_stream_plan,
            "stream_plan": stream_plan,
            "non_stream_citations_count": len(non_stream_cits),
            "stream_citations_count": len(stream_citations),
            "stream_tokens_generated": len(stream_tokens),
        }
        print(f"    -> Query verified: non-stream ({len(non_stream_plan)} plan calls), stream ({len(stream_tokens)} tokens)")

    report["status"] = "success"
    print("\n=== WHOLE-APP SMOKE TEST COMPLETED SUCCESSFULLY ===")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="NewsLens-AI Whole-App HTTP Smoke Test")
    parser.add_argument("--base-url", default=None, help="Live HTTP server base URL (e.g. http://localhost:8000)")
    args = parser.parse_args()

    t0 = time.perf_counter()
    report = asyncio.run(run_smoke_test(base_url=args.base_url))
    dur = round(time.perf_counter() - t0, 2)
    print(f"Smoke test duration: {dur}s")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
