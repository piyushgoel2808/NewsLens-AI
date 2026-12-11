"""Regression tests for Audit P1 Group 5 findings (F-09, F-10, F-21, F-23)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects.mysql import JSON as MySQLJSON
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.entity  # noqa: F401
import app.models.query  # noqa: F401
from app.agent.answer_verifier import AnswerVerifier
from app.models.article import Article, ArticleCategory, ArticlePage
from app.models.base import Base
from app.models.newspaper import Issue, Newspaper, Page
from app.retrieval.sql_analytics import SQLAnalyticsEngine


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    return "TEXT"


@compiles(MySQLJSON, "sqlite")
def _compile_mysql_json_sqlite(type_: Any, compiler: Any, **kw: Any) -> str:
    return "TEXT"


class _SyncAsAsyncSession:
    def __init__(self, sync_session: Session) -> None:
        self._s = sync_session

    async def __aenter__(self) -> _SyncAsAsyncSession:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            self._s.rollback()
        self._s.close()

    async def execute(self, statement: Any, params: Any = None, *args: Any, **kwargs: Any) -> Any:
        if params is not None:
            return self._s.execute(statement, params, *args, **kwargs)
        return self._s.execute(statement, *args, **kwargs)


def _make_sqlite_factory() -> tuple[Any, Any]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    sync_maker = sessionmaker(bind=engine, expire_on_commit=False)

    def _factory() -> _SyncAsAsyncSession:
        return _SyncAsAsyncSession(sync_maker())

    return engine, _factory


@pytest.mark.asyncio
async def test_f09_issue_summary_uses_issue_total_pages_and_filtered_breakdowns() -> None:
    """F-09: get_issue_summary must report issue.total_pages and compute breakdowns on filtered articles."""
    engine, session_factory = _make_sqlite_factory()
    try:
        with session_factory()._s as db:
            np = Newspaper(id=1, name="The Pioneer")
            iss = Issue(
                id=102,
                newspaper_id=1,
                issue_date=date(2026, 11, 10),
                ingestion_status="completed",
                total_pages=12,
            )
            p1 = Page(id=1001, issue_id=102, page_number=1)
            p6 = Page(id=1006, issue_id=102, page_number=6)
            cat_env = ArticleCategory(id=1, name="Science & Environment")
            cat_law = ArticleCategory(id=2, name="Crime & Law")
            db.add_all([np, iss, p1, p6, cat_env, cat_law])
            db.flush()

            a1 = Article(
                id=101, issue_id=102, primary_page_id=1001, headline="AQI breaches 2283",
                section="Front Page", article_type="news", category_id=1, prominence_score=0.95, word_count=120,
                full_text="Air quality hit 2283 across monitoring stations.",
            )
            a2 = Article(
                id=102, issue_id=102, primary_page_id=1001, headline="Nvidia chip probe",
                section="Business & Tech", article_type="news", category_id=1, prominence_score=0.85, word_count=100,
                full_text="Nvidia board inquiry continues.",
            )
            a4 = Article(
                id=104, issue_id=102, primary_page_id=1006, headline="SC reserves verdict on governor bills",
                section="Nation", article_type="news", category_id=2, prominence_score=0.80, word_count=90,
                full_text="Supreme Court reserved verdict on Article 200.",
            )
            a5 = Article(
                id=105, issue_id=102, primary_page_id=1006, headline="Naraina Industrial Tender Notice",
                section="Classifieds", article_type="advertisement", category_id=2, prominence_score=0.20, word_count=30,
                full_text="Sealed tenders invited.",
            )
            db.add_all([a1, a2, a4, a5])
            db.flush()
            db.add_all([
                ArticlePage(article_id=101, page_id=1001, page_number=1, block_order=0),
                ArticlePage(article_id=102, page_id=1001, page_number=1, block_order=1),
                ArticlePage(article_id=104, page_id=1006, page_number=6, block_order=0),
                ArticlePage(article_id=105, page_id=1006, page_number=6, block_order=1),
            ])
            db.commit()

        sql = SQLAnalyticsEngine(session_factory)
        summary = await sql.get_issue_summary(
            newspaper_name="The Pioneer",
            issue_date="2026-11-10",
            page_filter=1,
        )
        assert summary["total_pages"] == 12
        assert summary["total_articles"] == 2
        assert summary["total_issue_articles"] == 4
        assert summary["section_breakdown"] == {"Front Page": 1, "Business & Tech": 1}
        assert summary["type_breakdown"] == {"news": 2}
        assert summary["category_breakdown"] == {"Science & Environment": 2}
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_f10_snippet_boundary_truncation_and_numeric_verifier() -> None:
    """F-10: Snippets must never slice mid-token/number (e.g. '36 of 5'), and verifier must reject hallucinated numbers."""
    engine, session_factory = _make_sqlite_factory()
    full_article_text = (
        "New Delhi: Delhi woke up on Monday to a grey, toxic morning, recording its most polluted "
        "Diwali in five years as firecrackers pushed PM2.5 levels across 36 of 59 monitoring stations "
        "until stations went blank. IQAir recorded AQI of 1,603 in Shahdara and 1,175 in Defence Colony "
        "at 10 pm, while Mundka reached 3,744 micrograms per cubic metre at 2 am and JNU hit 3,023."
    )
    # Reproduce legacy 160-char pre-truncated summary cutting '36 of 59' into '36 of 5'
    truncated_summary = full_article_text[:160]
    assert truncated_summary.endswith("36 of 5")

    try:
        with session_factory()._s as db:
            np = Newspaper(id=1, name="The Pioneer")
            iss = Issue(id=102, newspaper_id=1, issue_date=date(2026, 11, 10), ingestion_status="completed", total_pages=12)
            p1 = Page(id=1001, issue_id=102, page_number=1)
            db.add_all([np, iss, p1])
            db.flush()
            art = Article(
                id=101,
                issue_id=102,
                primary_page_id=1001,
                headline="Delhi wakes up to toxic Diwali morning as AQI breaches 2,283",
                subheadline="36 of 59 air monitoring stations go blank overnight",
                section="Front Page",
                article_type="news",
                prominence_score=0.95,
                word_count=65,
                summary=truncated_summary,
                full_text=full_article_text,
            )
            db.add(art)
            db.flush()
            db.add(ArticlePage(article_id=101, page_id=1001, page_number=1, block_order=0))
            db.commit()

        sql = SQLAnalyticsEngine(session_factory)
        summary = await sql.get_issue_summary(newspaper_name="The Pioneer", issue_date="2026-11-10")
        snip = summary["articles"][0]["snippet"]
        assert len(snip) >= 200
        assert "36 of 59" in snip
        assert not snip.endswith("36 of 5")

        verifier = AnswerVerifier()
        evidence = [
            {
                "source_tool": "sql_analytics_manifest",
                "article_id": 101,
                "newspaper_name": "The Pioneer",
                "issue_date": "2026-11-10",
                "headline": "Delhi wakes up to toxic Diwali morning as AQI breaches 2,283",
                "subheadline": "36 of 59 air monitoring stations go blank overnight",
                "snippet": snip,
            }
        ]
        # Hallucinated '36 of 50' (true denominator 59) must be rejected by deterministic numeric verification.
        bad_verdict = verifier._fast_groundedness_check(
            draft_answer="Delhi recorded hazardous PM2.5 across 36 of 50 monitoring stations.",
            evidence_items=evidence,
            query="What is the 1st news on page 1 of The Pioneer on 2026-11-10?",
        )
        assert bad_verdict is not None
        assert bad_verdict.is_valid is False
        assert bad_verdict.has_hallucination is True

        # Grounded '36 of 59' and formatted numbers (e.g. 2283 / 2,283) must pass cleanly.
        good_verdict = verifier._fast_groundedness_check(
            draft_answer="On Page 1 [The Pioneer, 2026-11-10], AQI breached 2,283 across 36 of 59 monitoring stations.",
            evidence_items=evidence,
            query="What is the 1st news on page 1 of The Pioneer on 2026-11-10?",
        )
        assert good_verdict is None or good_verdict.is_valid is True
    finally:
        engine.dispose()
