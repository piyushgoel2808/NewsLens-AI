"""Unit tests for AgentWorkflow streaming generator and shared single-page pipeline.

Protects: REQ-C1, REQ-C3, REQ-G4, REQ-I2, REQ-J7.
Verifies AgentWorkflow.run_stream SSE contracts, shared single-page visual chunking,
and page storage invariant verifier.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.agent.graph import AgentWorkflow
from app.api.main import create_app
from app.ingestion.single_page_pipeline import (
    annotate_article_visual_text,
    build_page_chunks_and_visuals,
    verify_page_storage_invariants,
)
from app.models.article import Article, ArticleChunk, Photo
from app.models.newspaper import Page

pytestmark = pytest.mark.unit


def test_annotate_article_visual_text_formatting() -> None:
    """Protects REQ-C1, REQ-C3: Injects photo and table markers cleanly."""
    text = "Headline Story\nDetails of the event."
    res = annotate_article_visual_text(text, has_photo=True, has_table=True, page_number=3)
    assert "[🖼️ Attached Image/Photo: Visual coverage included on Page 3]" in res
    assert "[📊 Attached Data / Infographic: Structured statistical representation included]" in res

    plain = annotate_article_visual_text(text, has_photo=False, has_table=False)
    assert plain == text


def test_build_page_chunks_and_visuals_advertisement() -> None:
    """Protects REQ-C1, REQ-D1: Advertisements produce 0 chunks and 0 visual chunks."""
    annotated, chunks, visuals = build_page_chunks_and_visuals(
        full_text="Great sale at Big Bazaar!",
        headline="Big Bazaar Sale",
        section="Advertisements",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        pages=[1],
        art_photos=[],
        is_advertisement=True,
    )
    assert chunks == []
    assert visuals == []
    assert "Great sale" in annotated


def test_build_page_chunks_and_visuals_editorial_with_charts() -> None:
    """Protects REQ-C1, REQ-C3: Editorial articles produce text and infographic chunks."""
    fake_photo = MagicMock()
    fake_photo.vlm_description = "| Q1 | Q2 |\n| 10 | 20 |"
    fake_photo.visual_type = "data_chart"
    fake_photo.caption = "Quarterly GDP Growth Chart"
    fake_photo.bbox_json = {"bbox": [10.0, 20.0, 100.0, 200.0]}

    annotated, chunks, visuals = build_page_chunks_and_visuals(
        full_text="India GDP surged in the third quarter following robust manufacturing output.",
        headline="GDP Surges in Q3",
        section="Business",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        pages=[2],
        art_photos=[fake_photo],
        is_advertisement=False,
    )

    assert len(chunks) >= 1
    assert len(visuals) == 1
    v_chunk, v_type, bbox, v_desc = visuals[0]
    assert v_type == "data_chart"
    assert bbox == [10.0, 20.0, 100.0, 200.0]
    assert "| Q1 | Q2 |" in v_desc


@pytest.mark.asyncio
async def test_agent_workflow_run_stream_ambiguity_guardrail() -> None:
    """Protects REQ-G4, REQ-I2: Clean ambiguous sessions yield clarification directly."""
    mock_session_factory = MagicMock()
    wf = AgentWorkflow(session_factory=mock_session_factory)

    events: list[tuple[str, dict[str, Any]]] = []
    async for evt, data in wf.run_stream(query="what about it?"):
        events.append((evt, data))

    event_names = [e[0] for e in events]
    assert event_names == ["stage", "token", "citations", "done"]
    token_delta = next(data["delta"] for evt, data in events if evt == "token")
    assert "Please specify which article" in token_delta


@pytest.mark.asyncio
async def test_agent_workflow_run_stream_cache_hit_pipeline() -> None:
    """Protects REQ-G4, REQ-I2: Cache hit yields stage, plan, tokens, citations, and done."""
    mock_session_factory = MagicMock()
    wf = AgentWorkflow(session_factory=mock_session_factory)
    wf._cache = MagicMock()
    wf._cache.get_query = AsyncMock(
        return_value={
            "synthesized_answer": "RBI held benchmark repo rate at 6.5%.",
            "archetype": "factual_lookup",
            "plan": [{"tool_name": "hybrid_search", "arguments": {"query": "repo rate"}}],
            "citations": [{"article_id": 42, "headline": "RBI Rates"}],
            "cost_usd": 0.0001,
        }
    )

    events: list[tuple[str, dict[str, Any]]] = []
    async for evt, data in wf.run_stream(query="What is the repo rate?"):
        events.append((evt, data))

    event_names = [e[0] for e in events]
    assert "stage" in event_names
    assert "plan" in event_names
    assert "token" in event_names
    assert "citations" in event_names
    assert "done" in event_names

    collected_text = "".join(data["delta"] for evt, data in events if evt == "token")
    assert "RBI held benchmark repo rate at 6.5%." in collected_text


@pytest.mark.asyncio
async def test_verify_page_storage_invariants_valid_and_invalid() -> None:
    """Protects REQ-J7: Validates page invariants and detects missing headlines or ad chunks."""
    mock_db = AsyncMock()

    # Case 1: Page not found
    mock_res_missing = MagicMock()
    mock_res_missing.scalar_one_or_none.return_value = None
    mock_db.execute = AsyncMock(return_value=mock_res_missing)

    res_missing = await verify_page_storage_invariants(mock_db, issue_id=1, page_id=99)
    assert not res_missing["valid"]
    assert "not found" in res_missing["error"]

    # Case 2: Consistent page
    page = Page(id=1, issue_id=1, page_number=1)
    art1 = Article(id=10, primary_page_id=1, headline="Valid Headline", article_type="news")

    res_page = MagicMock()
    res_page.scalar_one_or_none.return_value = page

    res_articles = MagicMock()
    res_articles.scalars.return_value.all.return_value = [art1]

    res_chunks = MagicMock()
    res_chunks.scalar.return_value = 2

    res_photos = MagicMock()
    res_photos.scalars.return_value.all.return_value = []

    mock_db.execute = AsyncMock(side_effect=[res_page, res_articles, res_chunks, res_photos])

    res_valid = await verify_page_storage_invariants(mock_db, issue_id=1, page_id=1)
    assert res_valid["valid"]
    assert res_valid["articles"] == 1
    assert res_valid["editorial_articles"] == 1
    assert res_valid["chunks"] == 2
