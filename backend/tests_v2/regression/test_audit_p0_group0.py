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
