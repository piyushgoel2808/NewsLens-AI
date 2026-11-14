from __future__ import annotations

import socket
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.article import Article, ArticlePage
from app.models.newspaper import Issue, Newspaper, Page
from app.storage.mysql_fulltext import MySQLFullTextSearch

pytestmark = pytest.mark.integration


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
async def test_mysql_fulltext_short_tokens_fallback_across_headline_and_body() -> None:
    """Protects: REQ-F1, REQ-E1: Short acronym tokens (RBI, SBI, TCS, AI, UN, G20) in body or headline match via fallback."""
    if not _is_port_open("localhost", 3306):
        pytest.skip("Local MySQL :3306 not reachable from current sandbox")

    settings = get_settings()
    assert settings.database.db.endswith("_test")
    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    test_prefix = 987000
    np_id = test_prefix + 1
    issue_id = test_prefix + 2

    # Clean up any leftover test data
    async with factory() as session:
        await session.execute(text(f"DELETE FROM article_pages WHERE page_id IN (SELECT id FROM pages WHERE issue_id = {issue_id})"))
        await session.execute(text(f"DELETE FROM articles WHERE issue_id = {issue_id}"))
        await session.execute(text(f"DELETE FROM pages WHERE issue_id = {issue_id}"))
        await session.execute(text(f"DELETE FROM issues WHERE id = {issue_id}"))
        await session.execute(text(f"DELETE FROM newspapers WHERE id = {np_id}"))
        await session.commit()

        np = Newspaper(id=np_id, name="Test Daily Financial", default_language="en")
        session.add(np)
        await session.flush()

        iss = Issue(
            id=issue_id,
            newspaper_id=np_id,
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            ingestion_status="completed",
        )
        session.add(iss)
        await session.flush()

        pg1 = Page(id=test_prefix + 10, issue_id=issue_id, page_number=1, width_px=600, height_px=900)
        pg2 = Page(id=test_prefix + 20, issue_id=issue_id, page_number=2, width_px=600, height_px=900)
        session.add_all([pg1, pg2])
        await session.flush()

        # Insert 6 articles with short tokens in body (not in headline):
        arts = [
            Article(
                id=test_prefix + 101,
                issue_id=issue_id,
                headline="Central Bank Holds Benchmark Lending Rates Steady",
                full_text="MUMBAI: The RBI decided to hold benchmark policy repo rates unchanged at 6.5 percent on Tuesday.",
                section="Economy",
                article_type="news",
                prominence_score=0.9,
            ),
            Article(
                id=test_prefix + 102,
                issue_id=issue_id,
                headline="State Bank Net Profit Rises Fifteen Percent",
                full_text="MUMBAI: Robust loan disbursements and lower bad debt provisions helped SBI report higher quarterly earnings.",
                section="Business",
                article_type="news",
                prominence_score=0.85,
            ),
            Article(
                id=test_prefix + 103,
                issue_id=issue_id,
                headline="IT Services Major Signs Multi-Year Cloud Migration Deal",
                full_text="BENGALURU: Top IT exporter TCS will modernize legacy banking platforms for European lenders.",
                section="Business",
                article_type="news",
                prominence_score=0.8,
            ),
            Article(
                id=test_prefix + 104,
                issue_id=issue_id,
                headline="Leaders Agree on Global Financial Safety Net",
                full_text="NEW DELHI: The G20 declaration emphasized multilateral development bank reforms and debt relief.",
                section="World",
                article_type="news",
                prominence_score=0.75,
            ),
            Article(
                id=test_prefix + 105,
                issue_id=issue_id,
                headline="Tech Giants Commit to Autonomous Model Evaluations",
                full_text="SAN FRANCISCO: Leading frontier AI labs agreed to pre-deployment safety red teaming frameworks.",
                section="Technology",
                article_type="news",
                prominence_score=0.7,
            ),
            Article(
                id=test_prefix + 106,
                issue_id=issue_id,
                headline="Security Council Demands Immediate Humanitarian Pauses",
                full_text="NEW YORK: The UN resolution received overwhelming support during the emergency session.",
                section="World",
                article_type="news",
                prominence_score=0.65,
            ),
            Article(
                id=test_prefix + 107,
                issue_id=issue_id,
                headline="High Speed Train Journey Completed Under Adverse Weather",
                full_text="Said officials: The railway line remained operational throughout the rain.",
                section="National",
                article_type="news",
                prominence_score=0.95,  # high prominence to ensure it would rank high if matched
            ),
        ]
        session.add_all(arts)
        await session.flush()

        # Link articles to pages
        for a in arts:
            session.add(ArticlePage(article_id=a.id, page_id=pg1.id, page_number=1))
        await session.commit()

    ft_search = MySQLFullTextSearch(session_factory=factory)

    try:
        # Test each short acronym token where token exists ONLY in body
        test_cases = [
            ("RBI", test_prefix + 101),
            ("SBI", test_prefix + 102),
            ("TCS", test_prefix + 103),
            ("G20", test_prefix + 104),
            ("AI", test_prefix + 105),
            ("UN", test_prefix + 106),
        ]

        for token, expected_art_id in test_cases:
            hits = await ft_search.search(token, top_k=10, filters={"newspaper_id": np_id})
            hit_ids = [h.article_id for h in hits]
            assert expected_art_id in hit_ids, f"Short token '{token}' failed to find article {expected_art_id}; got {hit_ids}"
            # Verify negative assertion: article 107 ("train", "said", "under", "rain") must NOT match AI or UN
            if token in ("AI", "UN"):
                assert (test_prefix + 107) not in hit_ids, f"Short token '{token}' matched non-target article {test_prefix + 107} with false positive substring match!"

        # Multi-word query containing short token
        ai_hits = await ft_search.search("frontier AI labs", top_k=10, filters={"newspaper_id": np_id})
        assert any(h.article_id == test_prefix + 105 for h in ai_hits)
        assert not any(h.article_id == test_prefix + 107 for h in ai_hits)

    finally:
        try:
            async with factory() as session:
                await session.execute(text(f"DELETE FROM article_pages WHERE page_id IN (SELECT id FROM pages WHERE issue_id = {issue_id})"))
                await session.execute(text(f"DELETE FROM articles WHERE issue_id = {issue_id}"))
                await session.execute(text(f"DELETE FROM pages WHERE issue_id = {issue_id}"))
                await session.execute(text(f"DELETE FROM issues WHERE id = {issue_id}"))
                await session.execute(text(f"DELETE FROM newspapers WHERE id = {np_id}"))
                await session.commit()
        finally:
            await engine.dispose()
