"""Stage B: Minimal Live Sample Ingestion & 8 Queries with Production Configuration.

Enforces:
- Hard Paid-API Cap: max_total_calls=40, max_calls_per_page=5
- Isolated test stores ONLY: newslens_test, article_chunks_test, newslens-test-pages
- Sample pages: Hindustan Times (pages 1, 5, 19) and The Pioneer (pages 1, 6)
- 8 Targeted Queries through AgentWorkflow with Gemini 2.5 Flash + Gemini Embedding
- Production vs Local comparison metrics
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
import contextvars
from datetime import date
import io
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

import pymupdf
import pymysql
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# ---------------------------------------------------------------------------
# HARD SAFETY & ENVIRONMENT GUARDS
# ---------------------------------------------------------------------------
assert os.getenv("TESTING") == "true", "TESTING must be true"
assert os.getenv("MYSQL_DB") == "newslens_test", "MYSQL_DB must be newslens_test"
assert os.getenv("DATABASE_URL") in ("", None), "DATABASE_URL must be empty"
assert os.getenv("QDRANT_COLLECTION_NAME") == "article_chunks_test", "Collection must be article_chunks_test"
assert os.getenv("MINIO_BUCKET_PAGES") == "newslens-test-pages", "Bucket must be newslens-test-pages"
assert os.getenv("MINIO_BUCKET_ORIGINALS") == "newslens-test-originals", "Bucket must be newslens-test-originals"
assert os.getenv("STORAGE_BACKEND") == "minio", "STORAGE_BACKEND must be minio"

print("=== SAFETY GUARDS PASSED ===")

# ---------------------------------------------------------------------------
# PAID CALL TRACKER (Budget: 40 calls total, max 5 per page)
# ---------------------------------------------------------------------------
_current_page_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_current_page_ctx", default=None
)

class PaidCallBudgetExceeded(RuntimeError):
    """Raised immediately if paid API calls exceed the hard cap."""


class PaidCallTracker:
    def __init__(self, max_total_calls: int = 40, max_calls_per_page: int = 5) -> None:
        self.max_total_calls = max_total_calls
        self.max_calls_per_page = max_calls_per_page
        self.by_provider: Counter[str] = Counter()
        self.by_page: dict[str, int] = defaultdict(int)
        self.by_page_providers: dict[str, list[str]] = defaultdict(list)
        self.events: list[dict[str, Any]] = []

    @property
    def total_calls(self) -> int:
        return sum(self.by_provider.values())

    def record(self, provider: str, operation: str, page_key: str | None = None) -> None:
        eff_page = page_key or _current_page_ctx.get()
        self.by_provider[provider] += 1
        total = self.total_calls
        if eff_page:
            self.by_page[eff_page] += 1
            self.by_page_providers[eff_page].append(f"{provider}:{operation}")
        self.events.append(
            {
                "seq": total,
                "provider": provider,
                "operation": operation,
                "page_key": eff_page,
            }
        )
        print(
            f"  [PAID_CALL #{total}/{self.max_total_calls}] provider={provider} "
            f"op={operation} page={eff_page or 'global'}"
        )
        if eff_page and self.by_page[eff_page] > self.max_calls_per_page:
            raise PaidCallBudgetExceeded(
                f"HARD CAP ABORT: Page {eff_page} triggered {self.by_page[eff_page]} paid calls "
                f"(cap={self.max_calls_per_page}): {self.by_page_providers[eff_page]}"
            )
        if total > self.max_total_calls:
            raise PaidCallBudgetExceeded(
                f"HARD CAP ABORT: Total paid calls ({total}) exceeded cap ({self.max_total_calls}): "
                f"{dict(self.by_provider)}"
            )

    def summary_dict(self) -> dict[str, Any]:
        return {
            "total_paid_calls": self.total_calls,
            "max_total_calls_cap": self.max_total_calls,
            "max_calls_per_page_cap": self.max_calls_per_page,
            "calls_by_provider": dict(self.by_provider),
            "calls_by_page": dict(self.by_page),
            "providers_by_page": dict(self.by_page_providers),
        }


def install_paid_call_instrumentation(tracker: PaidCallTracker) -> None:
    # 1. Gemini Chat Provider
    try:
        from app.providers.gemini_provider import GeminiProvider

        for mname in ("complete", "complete_stream", "analyze_image"):
            if hasattr(GeminiProvider, mname):
                orig_fn = getattr(GeminiProvider, mname)
                if not getattr(orig_fn, "_tracked", False):
                    def _make_gemini_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("gemini", op)
                            return await fn(self, *args, **kwargs)
                        _wrap._tracked = True
                        return _wrap
                    setattr(GeminiProvider, mname, _make_gemini_wrap(orig_fn, mname))
    except Exception as e:
        print("Gemini tracking hook error:", e)

    # 2. Gemini Embedding Provider
    try:
        from app.providers.gemini_embedding_provider import GeminiEmbeddingProvider

        for mname in ("embed", "embed_one"):
            if hasattr(GeminiEmbeddingProvider, mname):
                orig_fn = getattr(GeminiEmbeddingProvider, mname)
                if not getattr(orig_fn, "_tracked", False):
                    def _make_embed_wrap(fn: Any, op: str) -> Any:
                        async def _wrap(self: Any, *args: Any, **kwargs: Any) -> Any:
                            tracker.record("gemini_embedding", op)
                            return await fn(self, *args, **kwargs)
                        _wrap._tracked = True
                        return _wrap
                    setattr(GeminiEmbeddingProvider, mname, _make_embed_wrap(orig_fn, mname))
    except Exception as e:
        print("Embedding tracking hook error:", e)


def create_sparse_sampled_pdf(source_path: Path, target_pages_1indexed: list[int]) -> bytes:
    """Create a PDF with exact original page numbers where non-target pages are blank."""
    src = pymupdf.open(source_path)
    dst = pymupdf.open()
    target_0indexed = {p - 1 for p in target_pages_1indexed}
    max_target = max(target_0indexed)

    for i in range(max_target + 1):
        if i in target_0indexed:
            dst.insert_pdf(src, from_page=i, to_page=i)
        else:
            dst.new_page(width=src[0].rect.width, height=src[0].rect.height)
    return dst.tobytes()


async def main() -> None:
    from app.agent.graph import AgentWorkflow
    from app.core.config import get_settings
    from app.ingestion.intake import IntakeService
    from app.ingestion.tasks import run_ingestion_pipeline
    from app.models.article import Article
    from app.models.base import Base
    from app.models.newspaper import Issue, Newspaper
    from app.storage import get_object_store
    from app.storage.qdrant_store import QdrantStore

    tracker = PaidCallTracker(max_total_calls=40, max_calls_per_page=5)
    install_paid_call_instrumentation(tracker)

    settings = get_settings()
    settings.model_config_path = "model_config.prod.yaml"
    settings._model_config_data = None
    model_cfg = settings.load_model_config()

    print("\n" + "=" * 60)
    print("STAGE B: PRODUCTION CONFIGURATION & SPEND PLAN")
    print("=" * 60)
    print("  Model Config: backend/model_config.prod.yaml")
    print("  Planner:     ", model_cfg.task_bindings.get("query_planner"))
    print("  Answerer:    ", model_cfg.task_bindings.get("answerer"))
    print("  Embedding:   ", model_cfg.task_bindings.get("embedding"))
    print("  OCR:         ", model_cfg.task_bindings.get("ocr"))
    print(f"  Hard Budget Cap: {tracker.max_total_calls} calls total, {tracker.max_calls_per_page} calls/page max")
    print("=" * 60 + "\n")

    out_dir = Path("scripts/demo_runs/after_phase_5_prod_sample")
    out_dir.mkdir(parents=True, exist_ok=True)

    engine = create_async_engine(settings.database.async_url, echo=False)
    session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    minio_store = get_object_store(settings)
    if hasattr(minio_store, "startup"):
        await minio_store.startup()
    qstore = QdrantStore(settings.qdrant)
    await qstore._ensure_collection()

    demo_dir = Path("../Newspaper demo").resolve()
    if not demo_dir.exists():
        demo_dir = Path("Newspaper demo").resolve()

    ht_path = demo_dir / "Hindustan Times_Delhi_20261110.pdf"
    pioneer_path = demo_dir / "Pioneer English Delhi 10-11.pdf"

    print(">>> Generating minimal sparse sample PDFs...")
    ht_sample_bytes = create_sparse_sampled_pdf(ht_path, [1, 5, 19])
    pioneer_sample_bytes = create_sparse_sampled_pdf(pioneer_path, [1, 6])
    print(f"  HT sample: {len(ht_sample_bytes)} bytes (pages 1, 5, 19)")
    print(f"  Pioneer sample: {len(pioneer_sample_bytes)} bytes (pages 1, 6)")

    # Ingest the 2 sample issues
    samples_to_ingest = [
        ("Hindustan Times", ht_sample_bytes, "Hindustan Times Sample 2026-11-10.pdf", date(2026, 11, 10)),
        ("The Pioneer", pioneer_sample_bytes, "Pioneer English Sample 10-11.pdf", date(2026, 11, 10)),
    ]

    ingestion_results: list[dict[str, Any]] = []

    async with session_maker() as db:
        intake = IntakeService(db=db, minio=minio_store, qdrant=qstore)
        for brand_name, pdf_b, fname, iss_date in samples_to_ingest:
            print(f"\n>>> Ingesting {brand_name} sample ({fname})...")
            before_calls = dict(tracker.by_provider)
            t_ingest_start = time.perf_counter()

            intake_res = await intake.process_upload(
                file_bytes=pdf_b,
                filename=fname,
                newspaper_name=brand_name,
                issue_date=iss_date,
                edition="Delhi",
                language="en",
                force=True,
                has_explicit_date=True,
            )
            issue_id = intake_res.issues_created[0]
            comp_bytes = intake_res.compressed_contents.get(issue_id, pdf_b)
            storage_key = intake_res.storage_keys.get(issue_id)

            pipe_res = await run_ingestion_pipeline(
                issue_id=issue_id,
                pdf_bytes=comp_bytes,
                storage_key=storage_key,
                dpi=150,
                parser_engine="docling",
                minio=minio_store,
                session_factory=session_maker,
            )
            elapsed_ingest = round(time.perf_counter() - t_ingest_start, 2)
            after_calls = dict(tracker.by_provider)
            print(f"  Ingestion finished in {elapsed_ingest}s: issue_id={issue_id}, articles={pipe_res.get('total_articles')}, chunks={pipe_res.get('total_chunks')}")

            ingestion_results.append({
                "brand": brand_name,
                "issue_id": issue_id,
                "filename": fname,
                "articles": pipe_res.get("total_articles"),
                "chunks": pipe_res.get("total_chunks"),
                "elapsed_seconds": elapsed_ingest,
                "paid_calls_delta": {k: after_calls.get(k, 0) - before_calls.get(k, 0) for k in after_calls},
            })

    # Save ingestion summary
    with open(out_dir / "ingestion_summary.json", "w") as f:
        json.dump(ingestion_results, f, indent=2)

    # ---------------------------------------------------------------------------
    # 8 TARGETED QUERIES
    # ---------------------------------------------------------------------------
    queries = [
        (
            "q1_page_excl",
            "Show articles on page 1 but not page 5 in Hindustan Times",
            "Page exclusion: verify page 1 stories retrieved with zero page 5/19 leakage",
        ),
        (
            "q2_summary",
            "Summarize the Hindustan Times edition of 2026-11-10",
            "Summary: verify broadsheet synthesis grounded in HT front page & national stories",
        ),
        (
            "q3_comparison",
            "Compare the coverage of Delhi air quality and pollution between Hindustan Times and The Pioneer",
            "Cross-newspaper comparison: verify side-by-side comparative retrieval & attribution",
        ),
        (
            "q4_category",
            "List business news articles across the newspapers on 2026-11-10",
            "Category retrieval: verify canonical business classification routing",
        ),
        (
            "q5_non_coverage",
            "Which newspapers did NOT cover the Mars Rover landing on 2026-11-10?",
            "Non-coverage & absence: verify graceful archival silence without hallucination",
        ),
        (
            "q6_prominence",
            "Which newspaper gave more prominence to Delhi air quality or pollution on 2026-11-10?",
            "Topic prominence: verify planner routes to prominence comparison rather than issue counts",
        ),
        (
            "q7_titles",
            "List all article titles from the front page of Hindustan Times on 2026-11-10",
            "Title extraction: verify article headline manifest retrieval on page 1",
        ),
        (
            "q8_events",
            "What were the top events and key developments reported on 2026-11-10?",
            "Event extraction: verify cross-newspaper event clustering and temporal timeline",
        ),
    ]

    print("\n" + "=" * 60)
    print("RUNNING 8 TARGETED PRODUCTION QUERIES VIA AGENTWORKFLOW")
    print("=" * 60)

    workflow = AgentWorkflow(session_factory=session_maker)
    all_query_records: list[dict[str, Any]] = []

    for slug, q_text, desc in queries:
        print(f"\n>>> [{slug}] {desc}")
        print(f"    Query: {q_text!r}")
        before_q_calls = dict(tracker.by_provider)
        t0 = time.perf_counter()

        res = await workflow.run(query=q_text)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        after_q_calls = dict(tracker.by_provider)
        q_calls_delta = {k: after_q_calls.get(k, 0) - before_q_calls.get(k, 0) for k in after_q_calls}

        answer = res.get("synthesized_answer", "")
        plan = res.get("plan", [])
        citations = res.get("citations", [])
        evidence = res.get("evidence_items", [])

        print(f"    Answer length: {len(answer)} chars | Citations: {len(citations)} | Latency: {elapsed_ms}ms")
        print(f"    Paid calls delta: {q_calls_delta}")

        q_record = {
            "query_slug": slug,
            "query_text": q_text,
            "description": desc,
            "elapsed_ms": elapsed_ms,
            "paid_calls_delta": q_calls_delta,
            "plan": plan,
            "evidence_count": len(evidence),
            "citations_count": len(citations),
            "citations": citations,
            "synthesized_answer": answer,
            "raw_result": {k: v for k, v in res.items() if k not in ("plan", "synthesized_answer", "citations")},
        }

        # Save individual query result
        with open(out_dir / f"{slug}.json", "w") as f:
            json.dump(q_record, f, indent=2, default=str)

        all_query_records.append(q_record)

    # Save queries_all.json
    with open(out_dir / "queries_all.json", "w") as f:
        json.dump(all_query_records, f, indent=2, default=str)

    # Save tracker stats
    with open(out_dir / "paid_tracker_summary.json", "w") as f:
        json.dump(tracker.summary_dict(), f, indent=2)

    # ---------------------------------------------------------------------------
    # B.4: COMPARISON: PRODUCTION CONFIG VS LOCAL CONFIG (after_phase_4_live)
    # ---------------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("STAGE B.4: PRODUCTION VS LOCAL (PHASE 4) COMPARISON")
    print("=" * 60)

    p4_dir = Path("scripts/demo_runs/after_phase_4_live")
    comparison: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "production_config": {
            "llm": "Gemini 2.5 Flash",
            "embedding": "Gemini Embedding (768-dim)",
            "ocr": "Docling RapidOCR",
        },
        "local_config": {
            "llm": "Ollama Llama 3.1 8B",
            "embedding": "Ollama EmbeddingGemma-2 (768-dim)",
            "ocr": "Docling RapidOCR",
        },
        "queries_comparison": [],
        "total_paid_calls_used": tracker.total_calls,
        "paid_calls_by_provider": dict(tracker.by_provider),
    }

    slug_map = {
        "q1_page_excl": "q1b_page_excl_ht.json",
        "q2_summary": "q2c_summarize_ht.json",
        "q3_comparison": "q3a_compare_true_names.json",
        "q4_category": "q4b_business.json",
        "q5_non_coverage": "q6a_non_coverage.json",
        "q6_prominence": "q7_prominence.json",
        "q7_titles": "q5c_titles_ht.json",
        "q8_events": "q8_top_events.json",
    }

    for prod_q in all_query_records:
        slug = prod_q["query_slug"]
        p4_file = p4_dir / slug_map.get(slug, f"{slug}.json")
        p4_data = {}
        if p4_file.exists():
            with open(p4_file) as pf:
                p4_data = json.load(pf)

        p4_latency = p4_data.get("elapsed_ms", p4_data.get("latency_ms", 0.0))
        prod_latency = prod_q["elapsed_ms"]

        comp_item = {
            "query_slug": slug,
            "prod_latency_ms": prod_latency,
            "local_p4_latency_ms": p4_latency,
            "latency_speedup": round(p4_latency / max(prod_latency, 1.0), 2) if p4_latency else "N/A",
            "prod_citations": prod_q["citations_count"],
            "local_p4_citations": len(p4_data.get("citations", [])),
            "prod_answer_length": len(prod_q["synthesized_answer"]),
            "local_p4_answer_length": len(p4_data.get("synthesized_answer", "")),
        }
        comparison["queries_comparison"].append(comp_item)
        print(f"  {slug:18}: Prod {prod_latency}ms ({prod_q['citations_count']} cites) vs Local {p4_latency}ms ({len(p4_data.get('citations', []))} cites)")

    with open(out_dir / "comparison_diff.json", "w") as f:
        json.dump(comparison, f, indent=2)

    print("\n" + "=" * 60)
    print("STAGE B COMPLETE")
    print(f"Total Paid Calls Used: {tracker.total_calls} / {tracker.max_total_calls}")
    print("Calls by Provider:    ", dict(tracker.by_provider))
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
