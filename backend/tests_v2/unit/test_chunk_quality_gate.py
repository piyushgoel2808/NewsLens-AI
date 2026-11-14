"""Unit tests for Chunk-Quality Gate and Analytics endpoint.

Protects: REQ-C1, REQ-E1, REQ-J7.
Verifies evaluation of chunking output: min/max word counts, sentence boundary integrity,
duplicate detection via Jaccard similarity, OCR noise scoring, quality gate thresholds,
and GET /api/analytics/chunk-quality endpoint contract.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.main import create_app
from app.evaluation.chunk_quality import (
    AggregateQualityReport,
    ChunkQualityGate,
    ChunkQualityReport,
    evaluate_chunk_quality,
    evaluate_chunks_collection,
)
from app.models.article import Article, ArticleChunk
from app.models.newspaper import Issue, Page

pytestmark = pytest.mark.unit


def test_evaluate_chunk_detects_stubs_and_oversized() -> None:
    """Protects REQ-C1, REQ-E1: Identifies stubs (<20 words) and oversized (>800 words) chunks."""
    gate = ChunkQualityGate(min_words=20, max_words=800)

    # Stub: 10 words
    stub_text = "The quick brown fox jumps over the lazy dog today."
    rep_stub = gate.evaluate_chunk(stub_text, chunk_id=1)
    assert rep_stub.is_stub
    assert not rep_stub.is_oversized
    assert rep_stub.word_count == 10
    assert rep_stub.status in ("warn", "reject")
    assert any("stub" in iss.lower() for iss in rep_stub.issues)

    # Oversized: 850 words
    long_text = " ".join(["deliberation"] * 850) + "."
    rep_long = gate.evaluate_chunk(long_text, chunk_id=2)
    assert rep_long.is_oversized
    assert not rep_long.is_stub
    assert rep_long.word_count == 850
    assert rep_long.status in ("warn", "reject")

    # Clean normal chunk: 50 words
    clean_text = (
        "New Delhi: The Reserve Bank of India has maintained the key repo rate at 6.5 percent "
        "following its three-day Monetary Policy Committee meeting. The central bank emphasized "
        "that monetary policy must remain actively disinflationary to ensure headline inflation aligns "
        "durably with the statutory target of four percent over the forecast horizon."
    )
    rep_clean = gate.evaluate_chunk(clean_text, chunk_id=3)
    assert not rep_clean.is_stub
    assert not rep_clean.is_oversized
    assert rep_clean.quality_score >= 0.85
    assert rep_clean.status == "pass"


def test_evaluate_chunk_detects_mid_sentence_boundaries() -> None:
    """Protects REQ-C1, REQ-E1: Flags chunks that begin or end mid-sentence."""
    gate = ChunkQualityGate()

    # Starts mid-sentence (lowercase and mid-clause)
    mid_start = "and therefore the executive committee deferred the final decision until the next session."
    rep_start = gate.evaluate_chunk(mid_start, chunk_id=1)
    assert rep_start.starts_mid_sentence
    assert any("start" in iss.lower() for iss in rep_start.issues)

    # Ends mid-sentence (no terminal punctuation)
    mid_end = "The Union Cabinet met on Wednesday afternoon to discuss infrastructure investment, which"
    rep_end = gate.evaluate_chunk(mid_end, chunk_id=2)
    assert rep_end.ends_mid_sentence
    assert any("end" in iss.lower() for iss in rep_end.issues)

    # Proper sentence boundaries
    proper = (
        "The Supreme Court observed that bail cannot be withheld as a punitive measure. "
        "Individual liberty remains the cornerstone of constitutional jurisprudence."
    )
    rep_proper = gate.evaluate_chunk(proper, chunk_id=3)
    assert not rep_proper.starts_mid_sentence
    assert not rep_proper.ends_mid_sentence
    assert rep_proper.sentence_boundary_valid


def test_evaluate_chunks_detects_duplicates_via_jaccard() -> None:
    """Protects REQ-C1, REQ-E1: Flags near-duplicate chunks sharing > 85% word tokens."""
    gate = ChunkQualityGate(jaccard_threshold=0.85)

    chunk_a = (
        "The national highway project between Delhi and Jaipur has been approved with an outlay of "
        "twenty thousand crore rupees by the infrastructure committee on Tuesday afternoon."
    )
    # Near identical copy with minor variation
    chunk_b = (
        "The national highway project between Delhi and Jaipur has been approved with an outlay of "
        "twenty thousand crore rupees by the infrastructure committee on Tuesday morning."
    )
    unrelated_chunk = (
        "Indian athletes secured three gold medals at the Asian Championships in Tashkent, showcasing "
        "exceptional resilience in the wrestling and archery categories."
    )

    reports = gate.evaluate_chunks([
        {"id": 101, "text": chunk_a},
        {"id": 102, "text": chunk_b},
        {"id": 103, "text": unrelated_chunk},
    ])

    assert len(reports) == 3
    rep_a, rep_b, rep_c = reports[0], reports[1], reports[2]

    assert rep_a.duplicate_of_chunk_id is None
    assert rep_b.duplicate_of_chunk_id == 101
    assert rep_b.jaccard_max_sim >= 0.85
    assert rep_b.status == "reject"
    assert rep_c.duplicate_of_chunk_id is None
    assert rep_c.status == "pass"


def test_evaluate_chunk_calculates_ocr_noise() -> None:
    """Protects REQ-C1, REQ-E1: Penalizes garbled OCR tokens, illegal Unicode, and excessive consonants."""
    gate = ChunkQualityGate()

    clean_text = (
        "State governments have been requested to expedite the implementation of rural drinking water "
        "schemes across drought-prone districts in central India."
    )
    rep_clean = gate.evaluate_chunk(clean_text, chunk_id=1)
    assert rep_clean.ocr_noise_score < 0.08

    noisy_text = (
        "St@te g0v3rnm3nts \ufffd\ufffd expdt zxcvbnm bcdfghjklmnpqrstvwxyz ###@@!! %%% 1234567 "
        "th3 irr1gat10n pr0j3ct \ufffd\ufffd\ufffd wzxcvbnmkjhgfdsa"
    )
    rep_noisy = gate.evaluate_chunk(noisy_text, chunk_id=2)
    assert rep_noisy.ocr_noise_score >= 0.25
    assert rep_noisy.quality_score < 0.60
    assert rep_noisy.status in ("warn", "reject")


def test_aggregate_quality_report_triggers_needs_review_below_threshold() -> None:
    """Protects REQ-E1, REQ-J7: Triggers needs_review flag when average quality score is below threshold."""
    gate = ChunkQualityGate(review_threshold=0.60)

    # 1. Clean issue -> passes review threshold
    clean_chunks = [
        {
            "id": 1,
            "text": (
                "India reported a merchandise trade deficit of eighteen billion dollars for the month of October "
                "driven by sustained global demand and steady domestic manufacturing output across major states."
            ),
        },
        {
            "id": 2,
            "text": (
                "Export figures in key sectors such as pharmaceuticals, electronic components, and engineering "
                "goods showed resilient double digit growth according to trade ministry preliminary estimates."
            ),
        },
    ]
    agg_clean = gate.evaluate_collection(clean_chunks, issue_id=1)
    assert agg_clean.total_chunks == 2
    assert agg_clean.overall_quality_score >= 0.70
    assert not agg_clean.needs_review

    # 2. Noisy/stub issue -> triggers needs_review
    bad_chunks = [
        {"id": 3, "text": "stub"},
        {"id": 4, "text": "\ufffd\ufffd\ufffd bcdfghjklmnpqrstvwxyz 1234567"},
        {"id": 5, "text": "and continues here without capital"},
    ]
    agg_bad = gate.evaluate_collection(bad_chunks, issue_id=2)
    assert agg_bad.overall_quality_score < 0.60
    assert agg_bad.needs_review
    assert agg_bad.warn_count + agg_bad.reject_count >= 2


@pytest.mark.asyncio
async def test_chunk_quality_api_endpoint_contract() -> None:
    """Protects REQ-E1, REQ-J7: GET /api/analytics/chunk-quality returns aggregate and per-chunk metrics."""
    from app.models.base import get_db

    app = create_app()
    transport = ASGITransport(app=app)

    fake_issue = Issue(id=42, newspaper_id=1, total_pages=1, needs_review=False)
    fake_chunk1 = ArticleChunk(
        id=1,
        article_id=10,
        chunk_index=0,
        text="The Reserve Bank maintained repo rate at 6.5% after the monetary policy meeting.",
    )
    fake_chunk2 = ArticleChunk(
        id=2,
        article_id=10,
        chunk_index=1,
        text="stub",
    )

    mock_db = AsyncMock()
    # Mock queries: 1) issue lookup, 2) chunks lookup with join to Article
    mock_res_issue = MagicMock()
    mock_res_issue.scalar_one_or_none.return_value = fake_issue

    mock_res_chunks = MagicMock()
    mock_res_chunks.scalars.return_value.all.return_value = [fake_chunk1, fake_chunk2]

    mock_db.execute = AsyncMock(side_effect=[mock_res_issue, mock_res_chunks])

    async def _override_db():
        yield mock_db

    app.dependency_overrides[get_db] = _override_db

    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/analytics/chunk-quality?issue_id=42")
            assert resp.status_code == 200
            data = resp.json()
            assert data["issue_id"] == 42
            assert data["total_chunks"] == 2
            assert "overall_quality_score" in data
            assert "needs_review" in data
            assert len(data["chunk_reports"]) == 2
            assert data["chunk_reports"][0]["status"] in ("pass", "warn")
            assert data["chunk_reports"][1]["is_stub"] is True
    finally:
        app.dependency_overrides.clear()
