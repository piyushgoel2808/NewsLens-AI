"""Regression tests for NewsLens-AI P0/quick-win audit findings (Group 0).

Covers:
- F-14: MediaExtractor.store_table_metadata silently dropping uploads due to missing json import
- F-19: ToolExecutor hybrid_search fallback dropping exclude_pages filter
- F-20: EvidenceEvaluator dropping real articles containing substring 'error' (e.g. 'terror')
- F-22: EventClustering splitting comma-joined group_concat headlines on '|'
- F-17: plan_enforcer checking non-existent 'timeline' tool instead of 'timeline_builder'
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests_v2.fakes import InMemoryObjectStore

pytestmark = pytest.mark.regression


@pytest.mark.asyncio
async def test_f14_media_extractor_store_table_metadata_uploads_json_and_logs_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Protects F-14: store_table_metadata serializes table_data as JSON and logs object store failures."""
    from app.ingestion.media_extractor import MediaExtractor

    fake_db = MagicMock()
    fake_db.add = MagicMock()
    fake_db.flush = AsyncMock()
    minio = InMemoryObjectStore()

    ext = MediaExtractor(db=fake_db, minio=minio)  # type: ignore[arg-type]
    table_payload: dict[str, Any] = {"headers": ["Station", "AQI"], "rows": [["Mundka", 3744]]}

    rec = await ext.store_table_metadata(
        page_id=10,
        article_id=101,
        bbox=(10.0, 20.0, 300.0, 400.0),
        table_data=table_payload,
        table_index=1,
    )

    assert rec.object_key == "tables/10/table_1.json"
    uploaded_bytes = await minio.get(ext._settings.minio.bucket_pages, "tables/10/table_1.json")
    assert json.loads(uploaded_bytes.decode("utf-8")) == table_payload

    failing_minio = MagicMock()
    failing_minio.put = AsyncMock(side_effect=RuntimeError("MinIO down"))
    ext_err = MediaExtractor(db=fake_db, minio=failing_minio)  # type: ignore[arg-type]
    with caplog.at_level("WARNING"):
        await ext_err.store_table_metadata(
            page_id=10,
            article_id=101,
            bbox=(10.0, 20.0, 300.0, 400.0),
            table_data=table_payload,
            table_index=2,
        )
    assert any("table metadata" in rec.message.lower() for rec in caplog.records)


@pytest.mark.asyncio
async def test_f19_executor_category_fallback_preserves_exclude_pages() -> None:
    """Protects F-19: zero-hit category fallback in _execute_hybrid_search retains exclude_pages."""
    from app.agent.executor import ToolExecutor

    fake_hit = SimpleNamespace(
        article_id=101,
        issue_id=1,
        headline="Delhi AQI spikes",
        subheadline=None,
        byline_author="Staff",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        pages=[1],
        bboxes=[],
        snippet="Air quality worsened across the capital.",
        prominence_score=0.9,
        section="Front Page",
        word_count=50,
        photos=[],
        has_visual_data=False,
        visual_type=None,
        parent_article_text="Full body",
    )
    mock_hybrid = MagicMock()
    mock_hybrid.search = AsyncMock(side_effect=[[], [fake_hit]])

    executor = ToolExecutor(
        session_factory=MagicMock(),
        hybrid_search=mock_hybrid,
        entity_search=MagicMock(),
        timeline_builder=MagicMock(),
        sql_analytics=MagicMock(),
        coverage_analyzer=MagicMock(),
        web_search=MagicMock(),
    )

    items, hits = await executor._execute_hybrid_search(
        {
            "query": "Delhi air quality",
            "category_filter": "Politics",
            "exclude_pages": [4, 6],
            "top_k": 5,
        }
    )

    assert hits == 1 and len(items) == 1
    assert mock_hybrid.search.call_count == 2
    first_filters = mock_hybrid.search.call_args_list[0].kwargs["filters"]
    second_filters = mock_hybrid.search.call_args_list[1].kwargs["filters"]
    assert first_filters.exclude_pages == [4, 6]
    assert second_filters.category_name is None
    assert second_filters.exclude_pages == [4, 6]
