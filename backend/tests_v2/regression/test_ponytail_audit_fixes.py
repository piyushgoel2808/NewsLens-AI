"""Regression tests for bugs found during the Ponytail whole-codebase audit."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agent import archive_context
from app.agent.citation_resolver import extract_citations_from_text
from app.agent.evaluator import EvidenceEvaluator
from app.api.routers.articles import analyze_photo_asset
from app.evaluation.chunk_quality import ChunkQualityGate
from app.ingestion.visual_extractor import VisualDataExtractor, repair_and_parse_json
from app.retrieval.entity_filter import EntitySearchResult


def test_repair_and_parse_json_strips_thoughts_and_handles_array() -> None:
    """Protects: ponytail audit — VLM list JSON must not crash dict callers."""
    raw = '<thought>thinking step</thought>\n[{"summary": "chart"}]'
    parsed = repair_and_parse_json(raw)
    assert isinstance(parsed, list)


@pytest.mark.asyncio
async def test_visual_extractor_ignores_list_json_without_crashing() -> None:
    """Protects: ponytail audit — visual_extractor guards isinstance(parsed, dict)."""
    fake_provider = MagicMock()
    fake_provider.analyze_image = AsyncMock(
        return_value=SimpleNamespace(text='[{"visual_type": "photo"}]')
    )
    extractor = VisualDataExtractor(vision_provider=fake_provider)
    cls_res = await extractor.classify_visual_asset(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    assert cls_res.visual_type in {"photo", "table", "logo", "data_chart", "infographic", "decorative"}

    ext_res = await extractor.extract_structured_data(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, visual_type="table")
    assert ext_res is not None
    assert ext_res.visual_type == "table"


def test_visual_extractor_uses_model_config_binding_for_fallback_exclusion() -> None:
    """Protects: ponytail audit — registry.get_task_binding did not exist."""
    extractor = VisualDataExtractor(vision_provider=None)
    fake_cfg = MagicMock()
    fake_cfg.get_binding_for_task.return_value = "ollama_qwen3vl"
    fake_reg = MagicMock()
    fake_reg._model_config = fake_cfg
    fake_reg.get_provider.side_effect = RuntimeError("primary down")

    with (
        patch("app.ingestion.visual_extractor.get_registry", return_value=fake_reg),
        patch.object(extractor, "_get_secondary_fallback_provider", return_value=None) as fb,
    ):
        extractor._get_provider()

    fake_cfg.get_binding_for_task.assert_called_with("visual_extraction")
    fb.assert_called_once_with(exclude_id="ollama_qwen3vl")


@pytest.mark.asyncio
async def test_archive_context_does_not_cache_db_failure_fallback() -> None:
    """Protects: NEW_FINDINGS #4 — transient DB errors must not poison _ARCHIVE_CACHE."""
    archive_context._ARCHIVE_CACHE["cached_at"] = 0.0
    archive_context._ARCHIVE_CACHE["metadata"] = None
    archive_context._ARCHIVE_CACHE["context_str"] = None

    failing_factory = MagicMock()
    failing_factory.return_value.__aenter__.side_effect = RuntimeError("mysql down")

    meta_down = await archive_context.get_archive_metadata(session_factory=failing_factory)
    assert meta_down.total_issues == 0
    assert archive_context._ARCHIVE_CACHE.get("metadata") is None

    ok_session = AsyncMock()
    r1 = MagicMock()
    r1.one_or_none.return_value = (date(2026, 1, 1), date(2026, 1, 2), 3)
    r2 = MagicMock()
    r2.all.return_value = [("The Hindu", 3, date(2026, 1, 1), date(2026, 1, 2))]
    r3 = MagicMock()
    r3.scalars.return_value.all.return_value = ["Politics"]
    ok_session.execute.side_effect = [r1, r2, r3]

    ok_factory = MagicMock()
    ok_factory.return_value.__aenter__.return_value = ok_session

    try:
        meta_ok = await archive_context.get_archive_metadata(session_factory=ok_factory)
        assert meta_ok.total_issues == 3
        assert archive_context._ARCHIVE_CACHE.get("metadata") is not None
    finally:
        archive_context._ARCHIVE_CACHE["cached_at"] = 0.0
        archive_context._ARCHIVE_CACHE["metadata"] = None
        archive_context._ARCHIVE_CACHE["context_str"] = None


@pytest.mark.asyncio
async def test_evaluator_entity_fallback_uses_summary_field() -> None:
    """Protects: ponytail audit — EntitySearchResult has .summary, not .snippet."""
    er = EntitySearchResult(
        article_id=101,
        headline="Policy Update",
        byline_author=None,
        section="Economy",
        article_type="news_report",
        prominence_score=0.8,
        entity_name="RBI",
        entity_type="ORG",
        mention_count=2,
        salience_score=0.9,
        newspaper_name="Mint",
        issue_date="2026-11-10",
        pages=[1],
        summary="RBI kept the repo rate unchanged.",
        issue_id=5,
        bboxes=[],
    )
    fake_ent = MagicMock()
    fake_ent.search_by_entity = AsyncMock(return_value=[er])

    fake_web = MagicMock()
    fake_web.search = AsyncMock(return_value=[])

    evaluator = EvidenceEvaluator(
        entity_search=fake_ent,
        web_search=fake_web,
    )
    state: Any = {"query": "Reliance update", "archetype": "factual_lookup", "enable_web_search": False}

    items, _records = await evaluator.evaluate_and_fallback([], state)
    assert len(items) == 1
    assert items[0]["snippet"] == "RBI kept the repo rate unchanged."


def test_citation_resolver_handles_non_container_pages_value() -> None:
    """Protects: ponytail audit — truthy non-container `pages` must not raise TypeError."""
    raw_items = [
        {
            "article_id": 1,
            "headline": "Lead Story",
            "newspaper_name": "The Pioneer",
            "issue_date": "2026-11-10",
            "page_number": 2,
            "pages": 2,  # truthy non-container
            "snippet": "Some text",
        }
    ]
    resolved = extract_citations_from_text("Lead Story", raw_items, target_page=2)
    assert isinstance(resolved, list)


@pytest.mark.asyncio
async def test_articles_analyze_photo_rejects_non_vision_provider_override() -> None:
    """Protects: ponytail audit — non-vision model override must fall back cleanly."""
    fake_photo = SimpleNamespace(
        id=9,
        object_key="pages/p1.png",
        caption="Test photo",
        article_id=1,
        bbox_json=[0, 0, 100, 100],
        visual_type="photo",
    )
    res_mock = MagicMock()
    res_mock.scalar_one_or_none.return_value = fake_photo
    db = AsyncMock()
    db.execute.return_value = res_mock

    non_vision = object()
    fake_reg = MagicMock()
    fake_reg._model_config.providers = {"text_only": {}}
    fake_reg._model_config.task_bindings = {}
    fake_reg.get_provider_by_id.return_value = non_vision

    fake_store = MagicMock()
    fake_store.get = AsyncMock(return_value=b"pngbytes")

    captured: dict[str, object] = {}

    class _FakeExtractor:
        def __init__(self, vision_provider: object = None) -> None:
            captured["vision_provider"] = vision_provider

        async def process_image_crop(self, image_bytes: bytes, ocr_text: str = "") -> tuple[object, object]:
            return SimpleNamespace(visual_type="photo"), None

    with (
        patch("app.providers.registry.get_registry", return_value=fake_reg),
        patch("app.storage.get_object_store", return_value=fake_store),
        patch("app.ingestion.visual_extractor.VisualDataExtractor", _FakeExtractor),
    ):
        await analyze_photo_asset(photo_id=9, model="text_only", request_data=None, db=db)

    assert captured["vision_provider"] is None


def test_chunk_quality_boundary_check_and_noise_scoring() -> None:
    """Protects: ponytail audit — simplified ChunkQualityGate preserves behavior."""
    assert ChunkQualityGate.check_sentence_boundaries("lowercase start.") == (True, False)
    assert ChunkQualityGate.check_sentence_boundaries(", comma start.") == (True, False)
    assert ChunkQualityGate.check_sentence_boundaries("Valid sentence.") == (False, False)
    assert ChunkQualityGate.check_sentence_boundaries("Valid sentence") == (False, True)
    assert ChunkQualityGate.compute_ocr_noise("g0v3rnm3nt xqzptkrw") > 0.0
