"""Cross-newspaper Event Clustering and Cross-Broadsheet Story Aggregation.

Protects: REQ-F1, REQ-F2, REQ-H1.
Provides:
- Pairwise entity/topic co-occurrence clustering within 2-day temporal windows
- Top events aggregation sorted by newspaper diversity and article volume
- Common events filtering for stories covered across >= 2 distinct broadsheets.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import desc, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import get_logger
from app.models.article import Article
from app.models.entity import ArticleEntity, ArticleEvent, ArticleTopic, Entity, Event, Topic
from app.models.newspaper import Issue, Newspaper

logger = get_logger(__name__)


def _extract_word_tokens(text: str) -> set[str]:
    """Tokenize text into lowercase alphanumeric keywords."""
    return set(re.findall(r"\b[a-zA-Z0-9]{3,}\b", text.lower()))


def _compute_article_similarity(
    art_a: Any,
    art_b: Any,
    entities_a: set[str],
    entities_b: set[str],
    topics_a: set[str],
    topics_b: set[str],
    words_a: set[str],
    words_b: set[str],
) -> float:
    """Compute composite similarity between two articles based on entities, topics, and headline words."""
    ent_min = min(len(entities_a), len(entities_b))
    ent_sim = len(entities_a & entities_b) / ent_min if ent_min > 0 else 0.0

    top_min = min(len(topics_a), len(topics_b))
    top_sim = len(topics_a & topics_b) / top_min if top_min > 0 else 0.0

    word_union = len(words_a | words_b)
    word_sim = len(words_a & words_b) / word_union if word_union > 0 else 0.0

    if ent_min > 0:
        return 0.50 * ent_sim + 0.30 * top_sim + 0.20 * word_sim
    return 0.60 * word_sim + 0.40 * top_sim


async def cluster_articles_into_events(
    db: AsyncSession,
    issue_ids: Sequence[int] | None = None,
    threshold: float = 0.35,
) -> list[Event]:
    """Cluster articles across issues into Events using entity/topic co-occurrence within 2-day windows."""
    stmt = (
        select(Article)
        .options(
            selectinload(Article.issue).selectinload(Issue.newspaper),
            selectinload(Article.article_entities).selectinload(ArticleEntity.entity),
            selectinload(Article.article_topics).selectinload(ArticleTopic.topic),
        )
        .where(Article.article_type != "advertisement")
    )
    if issue_ids:
        stmt = stmt.where(Article.issue_id.in_(issue_ids))

    res = await db.execute(stmt)
    articles = list(res.scalars().all())
    n = len(articles)
    if n == 0:
        return []

    # Pre-extract entity, topic, and word token sets
    article_entities: list[set[str]] = []
    article_topics: list[set[str]] = []
    article_words: list[set[str]] = []
    article_dates: list[date | None] = []

    for art in articles:
        # Entities
        ents = {
            ae.entity.name.lower()
            for ae in getattr(art, "article_entities", [])
            if getattr(ae, "entity", None) and ae.entity.name
        }
        article_entities.append(ents)

        # Topics
        tops = {
            at.topic.name.lower()
            for at in getattr(art, "article_topics", [])
            if getattr(at, "topic", None) and at.topic.name
        }
        article_topics.append(tops)

        # Words
        hl = getattr(art, "headline", "") or ""
        article_words.append(_extract_word_tokens(hl))

        # Dates
        issue_obj = getattr(art, "issue", None)
        art_date = getattr(issue_obj, "date", None)
        article_dates.append(art_date)

    # Graph adjacency list for connected components
    adj: dict[int, list[tuple[int, float]]] = defaultdict(list)

    for i in range(n):
        for j in range(i + 1, n):
            d_i = article_dates[i]
            d_j = article_dates[j]
            # Enforce 2-day temporal window
            if d_i and d_j and abs((d_i - d_j).days) > 2:
                continue

            sim = _compute_article_similarity(
                art_a=articles[i],
                art_b=articles[j],
                entities_a=article_entities[i],
                entities_b=article_entities[j],
                topics_a=article_topics[i],
                topics_b=article_topics[j],
                words_a=article_words[i],
                words_b=article_words[j],
            )
            if sim >= threshold:
                adj[i].append((j, sim))
                adj[j].append((i, sim))

    # Find connected components
    visited = [False] * n
    created_events: list[Event] = []

    for i in range(n):
        if visited[i]:
            continue
        cluster_indices: list[int] = []
        queue = [i]
        visited[i] = True

        while queue:
            curr = queue.pop()
            cluster_indices.append(curr)
            for neighbor, _ in adj[curr]:
                if not visited[neighbor]:
                    visited[neighbor] = True
                    queue.append(neighbor)

        cluster_arts = [articles[idx] for idx in cluster_indices]
        # Canonical name & date
        primary_art = cluster_arts[0]
        canon_date = article_dates[cluster_indices[0]]

        event_name = primary_art.headline or "Untitled Event"
        event = Event(
            name=event_name,
            canonical_date=canon_date,
            description=f"Clustered event with {len(cluster_arts)} articles across broadsheets.",
        )
        event.article_events = []
        db.add(event)

        for art_idx in cluster_indices:
            art_obj = articles[art_idx]
            ae = ArticleEvent(
                article_id=art_obj.id,
                event_id=event.id,
                confidence=1.0,
            )
            event.article_events.append(ae)
            db.add(ae)

        created_events.append(event)

    await db.commit()
    logger.info(
        "Clustered articles into events",
        extra={"total_articles": n, "events_count": len(created_events)},
    )
    return created_events


async def _format_event_rows(
    db: AsyncSession,
    rows: Sequence[Any],
    limit_per_event: int = 3,
) -> list[dict[str, Any]]:
    """Format event aggregate rows and fetch distinct per-event sample headlines safely."""
    if not rows:
        return []

    event_ids = [r[0] for r in rows]
    headlines_by_event: dict[int, list[str]] = defaultdict(list)
    seen_by_event: dict[int, set[str]] = defaultdict(set)

    hl_stmt = (
        select(ArticleEvent.event_id, Article.headline)
        .join(Article, Article.id == ArticleEvent.article_id)
        .where(ArticleEvent.event_id.in_(event_ids))
        .order_by(ArticleEvent.event_id, desc(Article.prominence_score), Article.id)
    )
    hl_res = await db.execute(hl_stmt)
    hl_rows = hl_res.all()
    if hl_rows and len(hl_rows[0]) == 2:
        for eid, hl in hl_rows:
            hl_clean = str(hl or "").strip()
            if (
                hl_clean
                and hl_clean not in seen_by_event[eid]
                and len(headlines_by_event[eid]) < limit_per_event
            ):
                seen_by_event[eid].add(hl_clean)
                headlines_by_event[eid].append(hl_clean)

    formatted: list[dict[str, Any]] = []
    for r in rows:
        eid = r[0]
        if eid in headlines_by_event:
            sample_headlines = headlines_by_event[eid]
        else:
            raw_hl = str(r[6] or "")
            sep = "|" if "|" in raw_hl else ","
            sample_headlines = [h.strip() for h in raw_hl.split(sep) if h.strip()][:limit_per_event]

        formatted.append({
            "event_id": eid,
            "name": r[1],
            "canonical_date": str(r[2]) if r[2] else None,
            "article_count": int(r[3] or 0),
            "newspaper_count": int(r[4] or 0),
            "newspapers": [n.strip() for n in str(r[5] or "").split(",") if n.strip()],
            "sample_headlines": sample_headlines,
        })
    return formatted


async def get_top_events(
    db: AsyncSession,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Retrieve top events ranked by newspaper diversity and article frequency."""
    stmt = (
        select(
            Event.id,
            Event.name,
            Event.canonical_date,
            func.count(distinct(Article.id)).label("article_count"),
            func.count(distinct(Issue.newspaper_id)).label("newspaper_count"),
            func.group_concat(distinct(Newspaper.name)).label("newspapers_str"),
            func.group_concat(distinct(Article.headline)).label("sample_headlines"),
        )
        .join(ArticleEvent, ArticleEvent.event_id == Event.id)
        .join(Article, Article.id == ArticleEvent.article_id)
        .join(Issue, Issue.id == Article.issue_id)
        .join(Newspaper, Newspaper.id == Issue.newspaper_id)
    )
    if start_date and end_date:
        stmt = stmt.where(Event.canonical_date.between(start_date, end_date))
    elif start_date:
        stmt = stmt.where(Event.canonical_date >= start_date)
    elif end_date:
        stmt = stmt.where(Event.canonical_date <= end_date)

    stmt = (
        stmt.group_by(Event.id, Event.name, Event.canonical_date)
        .order_by(desc("newspaper_count"), desc("article_count"))
        .limit(limit)
    )

    res = await db.execute(stmt)
    return await _format_event_rows(db, res.all())


async def get_common_events(
    db: AsyncSession,
    issue_ids: Sequence[int] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Retrieve shared events covered by at least 2 distinct broadsheets."""
    stmt = (
        select(
            Event.id,
            Event.name,
            Event.canonical_date,
            func.count(distinct(Article.id)).label("article_count"),
            func.count(distinct(Issue.newspaper_id)).label("newspaper_count"),
            func.group_concat(distinct(Newspaper.name)).label("newspapers_str"),
            func.group_concat(distinct(Article.headline)).label("sample_headlines"),
        )
        .join(ArticleEvent, ArticleEvent.event_id == Event.id)
        .join(Article, Article.id == ArticleEvent.article_id)
        .join(Issue, Issue.id == Article.issue_id)
        .join(Newspaper, Newspaper.id == Issue.newspaper_id)
    )
    if issue_ids:
        stmt = stmt.where(Issue.id.in_(issue_ids))
    if start_date and end_date:
        stmt = stmt.where(Event.canonical_date.between(start_date, end_date))
    elif start_date:
        stmt = stmt.where(Event.canonical_date >= start_date)
    elif end_date:
        stmt = stmt.where(Event.canonical_date <= end_date)

    stmt = (
        stmt.group_by(Event.id, Event.name, Event.canonical_date)
        .having(func.count(distinct(Issue.newspaper_id)) >= 2)
        .order_by(desc("newspaper_count"), desc("article_count"))
        .limit(limit)
    )

    res = await db.execute(stmt)
    return await _format_event_rows(db, res.all())
