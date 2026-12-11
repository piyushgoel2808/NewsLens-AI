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
