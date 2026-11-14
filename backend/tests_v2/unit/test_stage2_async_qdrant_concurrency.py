from __future__ import annotations

import asyncio
import socket
import time
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qmodels

from app.core.config import QdrantSettings, get_settings
from app.storage.base import VectorPoint
from app.storage.qdrant_store import QdrantStore

pytestmark = pytest.mark.unit


def _is_port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except Exception:
        return False
    finally:
        s.close()


@pytest.mark.asyncio
async def test_async_qdrant_client_dependency_injection() -> None:
    """Protects: REQ-F1, REQ-F2 [Stage 2.8]: QdrantStore accepts injected AsyncQdrantClient directly."""
    mock_client = AsyncMock(spec=AsyncQdrantClient)
    settings = QdrantSettings(
        host="non-existent-host-9999",
        port=6333,
        collection_name="test_col",
        collection_name_v2="test_col_v2",
    )
    store = QdrantStore(settings, client=mock_client)
    assert store._client is mock_client

    mock_client.get_collections.return_value = qmodels.CollectionsResponse(collections=[])
    res = await store.ping()
    assert res is True
    mock_client.get_collections.assert_awaited_once()


@pytest.mark.asyncio
async def test_async_qdrant_concurrency_does_not_starve_event_loop(in_memory_qdrant: QdrantStore) -> None:
    """Protects: REQ-F1, REQ-F2 [Stage 2.8]: Concurrent Qdrant operations yield cooperatively to the asyncio event loop."""
    store = in_memory_qdrant
    await store._ensure_collection()

    # Seed 5 vector points
    points = [
        VectorPoint(
            id=str(uuid.uuid4()),
            vector=[0.1 * i] * 768,
            payload={"article_id": 100 + i, "issue_date": "2026-11-10", "category": "General"},
        )
        for i in range(5)
    ]
    await store.upsert(points)

    # Cooperative background ticker to measure event-loop heartbeat during concurrency
    ticks = 0
    stop_event = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not stop_event.is_set():
            ticks += 1
            await asyncio.sleep(0.002)

    ticker_task = asyncio.create_task(ticker())

    try:
        # Launch 20 concurrent search operations
        async def run_search(idx: int) -> int:
            results = await store.search(
                query_vector=[0.1] * 768,
                top_k=3,
                filters={"category": "General"},
            )
            return len(results)

        start_time = time.monotonic()
        results = await asyncio.gather(*[run_search(i) for i in range(20)])
        elapsed = time.monotonic() - start_time

        assert len(results) == 20
        assert all(r > 0 for r in results)

        # Allow at least a couple of scheduler ticks
        await asyncio.sleep(0.01)
    finally:
        stop_event.set()
        await ticker_task

    # The background task must have gotten opportunities to run on the event loop
    assert ticks >= 2, f"Event loop was starved! Only {ticks} ticks ran in {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_async_qdrant_concurrent_upsert_and_search_interleaving(in_memory_qdrant: QdrantStore) -> None:
    """Protects: REQ-F1, REQ-F2 [Stage 2.8]: Search and upsert coroutines interleave concurrently without deadlock."""
    store = in_memory_qdrant
    await store._ensure_collection()

    async def upsert_worker(worker_id: int) -> None:
        pts = [
            VectorPoint(
                id=str(uuid.uuid4()),
                vector=[0.05 * worker_id] * 768,
                payload={"article_id": worker_id * 10 + j, "category": "Economy"},
            )
            for j in range(3)
        ]
        await store.upsert(pts)

    async def search_worker() -> int:
        hits = await store.search(query_vector=[0.1] * 768, top_k=5)
        return len(hits)

    # Launch interleaved upserts and searches
    tasks = []
    for w in range(5):
        tasks.append(upsert_worker(w))
        tasks.append(search_worker())

    results = await asyncio.gather(*tasks, return_exceptions=False)
    assert len(results) == 10


@pytest.mark.asyncio
async def test_live_qdrant_async_concurrency_non_blocking() -> None:
    """Protects: REQ-F1, REQ-F2 [Stage 2.8]: Live server Qdrant client executes concurrent async operations without blocking loop."""
    if not _is_port_open("localhost", 6333):
        pytest.skip("Local Qdrant :6333 not reachable from current sandbox")

    settings = get_settings()
    assert settings.qdrant.collection_name.endswith("_test")
    assert settings.qdrant.collection_name_v2.endswith("_test")

    store = QdrantStore(settings.qdrant, embedding_dim=768)
    try:
        await store._ensure_collection()

        prefix = f"async-live-{uuid.uuid4().hex[:6]}"
        test_points = [
            VectorPoint(
                id=str(uuid.uuid4()),
                vector=[0.05 * i] * 768,
                payload={"article_id": 99900 + i, "category": "Technology", "stage": prefix},
            )
            for i in range(4)
        ]
        await store.upsert(test_points)

        ticks = 0
        stop_event = asyncio.Event()

        async def ticker() -> None:
            nonlocal ticks
            while not stop_event.is_set():
                ticks += 1
                await asyncio.sleep(0.002)

        ticker_task = asyncio.create_task(ticker())

        try:
            # 10 concurrent searches against live Qdrant
            async def run_live_search(idx: int) -> int:
                hits = await store.search(
                    query_vector=[0.05] * 768,
                    top_k=3,
                    filters={"category": "Technology"},
                )
                return len(hits)

            results = await asyncio.gather(*[run_live_search(i) for i in range(10)])
            assert len(results) == 10
            assert all(r > 0 for r in results)
            await asyncio.sleep(0.01)
        finally:
            stop_event.set()
            await ticker_task

        assert ticks >= 2, f"Live Qdrant concurrent queries starved event loop! ticks={ticks}"

        # Clean up test points by filter
        await store.delete_by_filter({"stage": prefix})
    finally:
        await store.close()
