from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.routers.newspapers import UpdateIssueRequest, patch_issue
from app.models.newspaper import Issue, Newspaper


class FakeDbSession:
    def __init__(self, issue: Issue) -> None:
        self.issue = issue
        self.committed = False
        self.refreshed = False

    async def execute(self, stmt: Any) -> Any:
        res = MagicMock()
        res.scalar_one_or_none.return_value = self.issue
        return res

    async def commit(self) -> None:
        self.committed = True

    async def refresh(self, obj: Any) -> None:
        self.refreshed = True


@pytest.mark.asyncio
async def test_patch_issue_edition_change_invalidates_query_cache() -> None:
    """Protects: REQ-E4, REQ-A2: Non-date metadata edit (edition) evicts Redis query cache."""
    np = Newspaper(id=1, name="The Pioneer")
    iss = Issue(id=10, newspaper_id=1, newspaper=np, issue_date=date(2026, 11, 10), edition="Early Morning")
    fake_db = FakeDbSession(iss)

    mock_cache = AsyncMock()
    mock_cache.clear_all = AsyncMock()
    mock_cache.close = AsyncMock()

    with patch("app.storage.cache_store.CacheStore", return_value=mock_cache):
        req = UpdateIssueRequest(edition="Late City Final")
        res = await patch_issue(issue_id=10, request=req, db=fake_db, _auth="valid-key")  # type: ignore[arg-type]

    assert res["edition"] == "Late City Final"
    assert fake_db.committed is True
    mock_cache.clear_all.assert_awaited_once()
    mock_cache.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_patch_issue_language_change_invalidates_query_cache() -> None:
    """Protects: REQ-E4, REQ-A2: Non-date metadata edit (language) evicts Redis query cache."""
    np = Newspaper(id=1, name="The Pioneer")
    iss = Issue(id=10, newspaper_id=1, newspaper=np, issue_date=date(2026, 11, 10), language="en")
    fake_db = FakeDbSession(iss)

    mock_cache = AsyncMock()
    mock_cache.clear_all = AsyncMock()
    mock_cache.close = AsyncMock()

    with patch("app.storage.cache_store.CacheStore", return_value=mock_cache):
        req = UpdateIssueRequest(language="hi")
        res = await patch_issue(issue_id=10, request=req, db=fake_db, _auth="valid-key")  # type: ignore[arg-type]

    assert res["language"] == "hi"
    assert fake_db.committed is True
    mock_cache.clear_all.assert_awaited_once()


@pytest.mark.asyncio
async def test_patch_issue_newspaper_id_change_updates_qdrant_and_invalidates_cache() -> None:
    """Protects: REQ-E4, REQ-A2: Newspaper reassignment updates Qdrant payload and evicts cache."""
    np = Newspaper(id=1, name="The Pioneer")
    iss = Issue(id=10, newspaper_id=1, newspaper=np, issue_date=date(2026, 11, 10))
    fake_db = FakeDbSession(iss)

    mock_cache = AsyncMock()
    mock_cache.clear_all = AsyncMock()
    mock_cache.close = AsyncMock()

    mock_qdrant = AsyncMock()
    mock_qdrant.set_payload_by_filter = AsyncMock()

    with (
        patch("app.storage.cache_store.CacheStore", return_value=mock_cache),
        patch("app.api.routers.newspapers.QdrantStore", return_value=mock_qdrant),
    ):
        req = UpdateIssueRequest(newspaper_id=2)
        res = await patch_issue(issue_id=10, request=req, db=fake_db, _auth="valid-key")  # type: ignore[arg-type]

    assert res["newspaper_id"] == 2
    mock_cache.clear_all.assert_awaited_once()
    mock_qdrant.set_payload_by_filter.assert_awaited_once_with(
        payload={"newspaper_id": 2},
        filters={"issue_id": 10},
    )
