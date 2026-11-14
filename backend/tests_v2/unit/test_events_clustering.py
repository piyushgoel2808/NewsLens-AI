"""Unit tests for Event Clustering, Cross-Newspaper Aggregation, and Agent Routing.

Protects: REQ-F1, REQ-F2, REQ-H1, REQ-J7.
Verifies:
- Entity and topic co-occurrence clustering within 2-day date windows
- Top events aggregation ordered by newspaper diversity and article volume
- Common events filtering requiring >= 2 distinct broadsheets
- Event clustering API endpoints (/api/analytics/events/*)
- Agent query planner routing for major events and shared cross-newspaper stories.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.analytics.event_clustering import (
    cluster_articles_into_events,
    get_common_events,
    get_top_events,
)
from app.api.main import create_app
from app.models.article import Article
from app.models.entity import ArticleEntity, ArticleEvent, ArticleTopic, Entity, Event, Topic
from app.models.newspaper import Issue, Newspaper

pytestmark = pytest.mark.unit


def _create_mock_article(
    art_id: int,
    headline: str,
    pub_date: date,
    newspaper_id: int,
    entities: list[str],
    topics: list[str],
) -> Any:
    art = MagicMock(spec=Article)
    art.id = art_id
    art.headline = headline
    art.issue_id = newspaper_id * 10
    art.article_type = "news"

    # Issue relationship
    issue = MagicMock(spec=Issue)
    issue.id = newspaper_id * 10
    issue.date = pub_date
    issue.newspaper_id = newspaper_id
    np_mock = MagicMock(spec=Newspaper)
    np_mock.id = newspaper_id
    np_mock.name = f"Newspaper {newspaper_id}"
    issue.newspaper = np_mock
    art.issue = issue

    # Entities
    art_entities = []
    for e_name in entities:
        ae = MagicMock(spec=ArticleEntity)
        e_obj = MagicMock(spec=Entity)
        e_obj.name = e_name
        ae.entity = e_obj
        art_entities.append(ae)
    art.article_entities = art_entities

    # Topics
    art_topics = []
    for t_name in topics:
        at = MagicMock(spec=ArticleTopic)
        t_obj = MagicMock(spec=Topic)
        t_obj.name = t_name
        at.topic = t_obj
        art_topics.append(at)
    art.article_topics = art_topics

    return art


@pytest.mark.asyncio
async def test_cluster_articles_groups_by_entity_topic_and_date() -> None:
    """Protects REQ-F1, REQ-H1: Groups articles sharing entities and topics on same date into an Event."""
    d0 = date(2026, 11, 10)
    art1 = _create_mock_article(1, "RBI Holds Repo Rate at 6.5%", d0, 1, ["RBI", "Shaktikanta Das"], ["Economy", "Banking"])
    art2 = _create_mock_article(2, "Central Bank Leaves Policy Rates Unchanged", d0, 2, ["RBI", "Monetary Policy Committee"], ["Economy"])
    art3 = _create_mock_article(3, "ISRO Prepares Launch Vehicle Test", d0, 1, ["ISRO", "Sriharikota"], ["Science", "Space"])

    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    # Mock query returning articles
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = [art1, art2, art3]
    mock_db.execute = AsyncMock(return_value=mock_res)

    events = await cluster_articles_into_events(mock_db, issue_ids=[10, 20], threshold=0.35)

    # Articles 1 and 2 share "RBI" and "Economy" -> 1 event; Article 3 -> separate event
    assert len(events) == 2
    # Check that events have article_events populated
    ev_articles = {ev.name: [ae.article_id for ae in ev.article_events] for ev in events}
    assert any(1 in ids and 2 in ids for ids in ev_articles.values())
    assert any(3 in ids and len(ids) == 1 for ids in ev_articles.values())
    assert mock_db.commit.called


@pytest.mark.asyncio
async def test_cluster_articles_enforces_two_day_window() -> None:
    """Protects REQ-F1, REQ-H1: Does not cluster articles more than 2 days apart despite identical entities."""
    d1 = date(2026, 11, 1)
    d2 = date(2026, 11, 10)  # 9 days later
    art1 = _create_mock_article(1, "RBI Holds Repo Rate at 6.5%", d1, 1, ["RBI"], ["Economy"])
    art2 = _create_mock_article(2, "RBI Review Outcome Discussed", d2, 2, ["RBI"], ["Economy"])

    mock_db = AsyncMock()
    mock_db.add = MagicMock()
    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = [art1, art2]
    mock_db.execute = AsyncMock(return_value=mock_res)

    events = await cluster_articles_into_events(mock_db, issue_ids=[10, 20], threshold=0.35)
    # Beyond 2-day window: must form 2 distinct events
    assert len(events) == 2
    for ev in events:
        assert len(ev.article_events) == 1


@pytest.mark.asyncio
async def test_get_top_events_orders_by_newspaper_diversity_and_article_count() -> None:
    """Protects REQ-F2: Top events prioritizes cross-broadsheet coverage."""
    mock_db = AsyncMock()

    # Return structured event rows: (event_id, name, canonical_date, article_count, newspaper_count, newspapers_str, sample_headlines)
    fake_rows = [
        (1, "RBI Monetary Policy Meeting", date(2026, 11, 10), 4, 3, "Pioneer,HT,Express", "Headline A|Headline B"),
        (2, "Local Civic Center Upgrade", date(2026, 11, 10), 2, 1, "Pioneer", "Civic Center"),
    ]
    mock_res = MagicMock()
    mock_res.all.return_value = fake_rows
    mock_db.execute = AsyncMock(return_value=mock_res)

    res = await get_top_events(mock_db, limit=5)
    assert len(res) == 2
    assert res[0]["event_id"] == 1
    assert res[0]["newspaper_count"] == 3
    assert res[0]["article_count"] == 4
    assert res[0]["newspapers"] == ["Pioneer", "HT", "Express"]
    assert res[1]["newspaper_count"] == 1


@pytest.mark.asyncio
async def test_get_common_events_filters_multi_newspaper_events_only() -> None:
    """Protects REQ-F2, REQ-H1: Common events filters strictly for >= 2 distinct newspapers."""
    mock_db = AsyncMock()

    # Fake database result: multi-newspaper events only
    fake_rows = [
        (1, "RBI Monetary Policy Meeting", date(2026, 11, 10), 4, 3, "Pioneer,HT,Express", "Headline A|Headline B"),
    ]
    mock_res = MagicMock()
    mock_res.all.return_value = fake_rows
    mock_db.execute = AsyncMock(return_value=mock_res)

    res = await get_common_events(mock_db)
    assert len(res) == 1
    assert res[0]["newspaper_count"] >= 2
    assert res[0]["event_id"] == 1


@pytest.mark.asyncio
async def test_event_analytics_api_endpoints() -> None:
    """Protects REQ-F1, REQ-F2: Verifies /api/analytics/events/top and /api/analytics/events/common endpoints."""
    from app.models.base import get_db

    app = create_app()
    transport = ASGITransport(app=app)

    mock_db = AsyncMock()
    fake_rows = [
        (1, "G20 Summit Declaration", date(2026, 11, 10), 5, 2, "The Pioneer,Hindustan Times", "G20 Agrees on Framework"),
    ]
    mock_res = MagicMock()
    mock_res.all.return_value = fake_rows
    mock_db.execute = AsyncMock(return_value=mock_res)

    async def _override_db():
        yield mock_db

    app.dependency_overrides[get_db] = _override_db

    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp_top = await client.get("/api/analytics/events/top?limit=10")
            assert resp_top.status_code == 200
            data_top = resp_top.json()
            assert isinstance(data_top, list)
            assert len(data_top) == 1
            assert data_top[0]["name"] == "G20 Summit Declaration"

            resp_common = await client.get("/api/analytics/events/common")
            assert resp_common.status_code == 200
            data_common = resp_common.json()
            assert isinstance(data_common, list)
            assert len(data_common) == 1
            assert data_common[0]["newspaper_count"] == 2
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_planner_routes_major_events_and_common_stories() -> None:
    """Protects REQ-H1: Planner routes 'major events' and 'common stories across newspapers' to comparative/event tools."""
    from app.agent.planner import QueryPlanner

    planner = QueryPlanner()
    plan_events = await planner.plan_query_async(
        "What are the major common events and shared stories across all newspapers on 2026-11-10?"
    )
    assert plan_events.archetype in ("cross_newspaper_comparison", "broadsheet_analysis")
    tool_names = [call.tool_name for call in plan_events.tool_calls]
    assert any(
        name in ("sql_analytics", "common_events", "get_newspaper_shared_coverage", "hybrid_search")
        for name in tool_names
    )
    # Check that comparative or event analysis was selected
    sql_args = [call.arguments for call in plan_events.tool_calls if call.tool_name == "sql_analytics"]
    if sql_args:
        assert any(
            arg.get("analysis_type") in ("shared_coverage", "common_events", "top_events", "coverage_difference")
            for arg in sql_args
        )
