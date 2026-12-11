"""Regression tests for Audit P1 Group 5 findings (F-09, F-10, F-21, F-23)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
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
from app.agent.extractor import extract_parameters_from_query
from app.agent.tool_factory import reconcile_and_sanitize_arguments
from app.models.article import Article, ArticleCategory, ArticlePage
from app.models.base import Base
from app.models.entity import ArticleEntity, ArticleTopic, Entity, Topic
from app.models.newspaper import Issue, Newspaper, Page
from app.retrieval.entity_filter import EntitySearchEngine
from app.retrieval.sql_analytics import SQLAnalyticsEngine, normalize_date_to_iso
from app.retrieval.timeline_builder import TimelineBuilder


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


@pytest.mark.asyncio
async def test_f21_dates_shared_coverage_ad_exclusion_and_plan_consistency() -> None:
    """F-21: Unify DD/MM date normalization across plans, pair AQI wire stories, and exclude ads from coverage diff."""
    # 1. Unified DD/MM date normalization & MM/DD fallback when day > 12 (never produce invalid 2026-25-11)
    assert normalize_date_to_iso("11/10/2026") == "2026-10-11"
    assert normalize_date_to_iso("11/25/2026") == "2026-11-25"
    p_dmy = extract_parameters_from_query("List headlines in The Pioneer on 11/10/2026")
    assert p_dmy["issue_date"] == "2026-10-11"
    p_mdy_fallback = extract_parameters_from_query("List headlines in The Pioneer on 11/25/2026")
    assert p_mdy_fallback["issue_date"] == "2026-11-25"

    # 2. AD03 consistency: plan argument reconciliation must NOT retain contradictory date_from alongside issue_date
    hs_args = reconcile_and_sanitize_arguments(
        tool_name="hybrid_search",
        args={"query": "headlines", "newspaper_name": "The Pioneer", "date_from": "2026-11-10", "date_to": "2026-11-10"},
        extracted=p_dmy,
        query="List headlines in The Pioneer on 11/10/2026",
    )
    assert hs_args["issue_date"] == "2026-10-11"
    assert hs_args["date_from"] == "2026-10-11"
    assert hs_args["date_to"] == "2026-10-11"

    # 3. Shared coverage pairs rewritten Pioneer#101 vs HT#201 AQI stories, and coverage diff excludes Ad #105
    engine, session_factory = _make_sqlite_factory()
    try:
        with session_factory()._s as db:
            np_p = Newspaper(id=1, name="The Pioneer")
            np_ht = Newspaper(id=2, name="Hindustan Times")
            iss_p = Issue(id=102, newspaper_id=1, issue_date=date(2026, 11, 10), ingestion_status="completed", total_pages=12)
            iss_ht = Issue(id=201, newspaper_id=2, issue_date=date(2026, 11, 10), ingestion_status="completed", total_pages=16)
            p_p1 = Page(id=1001, issue_id=102, page_number=1)
            p_p8 = Page(id=1008, issue_id=102, page_number=8)
            p_ht1 = Page(id=2001, issue_id=201, page_number=1)
            cat_env = ArticleCategory(id=1, name="Science & Environment")
            cat_gen = ArticleCategory(id=2, name="General")
            cat_tech = ArticleCategory(id=3, name="Technology")
            ent_delhi = Entity(id=1, name="Delhi", type="location")
            ent_dpcc = Entity(id=2, name="DPCC", type="org")
            top_air = Topic(id=1, name="Air Pollution")
            db.add_all([np_p, np_ht, iss_p, iss_ht, p_p1, p_p8, p_ht1, cat_env, cat_gen, cat_tech, ent_delhi, ent_dpcc, top_air])
            db.flush()

            a101 = Article(
                id=101, issue_id=102, primary_page_id=1001,
                headline="Delhi wakes up to toxic Diwali morning as AQI breaches 2,283",
                section="Front Page", article_type="news", category_id=1, prominence_score=0.95, word_count=65,
                full_text="New Delhi: Delhi woke up on Monday to a toxic Diwali morning with PM2.5 surging across 36 of 59 stations while Mundka reached 3,744 micrograms per cubic metre.",
            )
            a102 = Article(
                id=102, issue_id=102, primary_page_id=1001,
                headline="Nvidia board probes alleged Chinese intelligence link involving CEO Jensen Huang",
                section="Business & Tech", article_type="news", category_id=3, prominence_score=0.85, word_count=55,
                full_text="San Francisco: Nvidia board opened inquiry into chip buyer links.",
            )
            a105 = Article(
                id=105, issue_id=102, primary_page_id=1008,
                headline="[Advertisement] Naraina Industrial Area Tender Notice",
                section="Classifieds", article_type="advertisement", category_id=2, prominence_score=0.25, word_count=20,
                full_text="Sealed tenders are invited for Naraina Industrial Area civic works.",
            )
            a201 = Article(
                id=201, issue_id=201, primary_page_id=2001,
                headline="Smog blankets capital as post-Diwali PM2.5 surges past 3,000 ug/m3",
                section="Front Page", article_type="news", category_id=1, prominence_score=0.94, word_count=60,
                full_text="New Delhi: Dense post-Diwali smog enveloped the capital on Monday with PM2.5 peaking past 3,000 micrograms per cubic metre at Mundka and Stage IV restrictions activated.",
            )
            db.add_all([a101, a102, a105, a201])
            db.flush()
            db.add_all([
                ArticlePage(article_id=101, page_id=1001, page_number=1, block_order=0),
                ArticlePage(article_id=102, page_id=1001, page_number=1, block_order=1),
                ArticlePage(article_id=105, page_id=1008, page_number=8, block_order=0),
                ArticlePage(article_id=201, page_id=2001, page_number=1, block_order=0),
                ArticleEntity(article_id=101, entity_id=1, mention_count=2, salience_score=0.9),
                ArticleEntity(article_id=101, entity_id=2, mention_count=1, salience_score=0.8),
                ArticleEntity(article_id=201, entity_id=1, mention_count=1, salience_score=0.9),
                ArticleEntity(article_id=201, entity_id=2, mention_count=1, salience_score=0.8),
                ArticleTopic(article_id=101, topic_id=1),
                ArticleTopic(article_id=201, topic_id=1),
            ])
            db.commit()

        sql = SQLAnalyticsEngine(session_factory)
        shared = await sql.get_newspaper_shared_coverage("The Pioneer", "Hindustan Times", "2026-11-10")
        assert shared["shared_count"] >= 1
        paired_ids = {(s["source_article_id"], s["comparison_article_id"]) for s in shared["shared_articles"]}
        assert (101, 201) in paired_ids

        diff = await sql.get_newspaper_coverage_difference("The Pioneer", "Hindustan Times", "2026-11-10")
        exclusive_ids = {a["id"] for a in diff["exclusive_articles"]}
        assert 102 in exclusive_ids
        assert 105 not in exclusive_ids
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_f23_entity_and_timeline_empty_wildcard_guards_and_safe_json() -> None:
    """F-23: Empty/wildcard inputs must return no hits, LIKE wildcards must escape, and narrative trajectory uses extract_json_object."""
    from unittest.mock import AsyncMock, MagicMock, patch

    engine, session_factory = _make_sqlite_factory()
    try:
        with session_factory()._s as db:
            np = Newspaper(id=1, name="The Pioneer")
            iss = Issue(id=102, newspaper_id=1, issue_date=date(2026, 11, 10), ingestion_status="completed", total_pages=12)
            p1 = Page(id=1001, issue_id=102, page_number=1)
            ent = Entity(id=1, name="Delhi", type="location")
            db.add_all([np, iss, p1, ent])
            db.flush()
            a101 = Article(
                id=101, issue_id=102, primary_page_id=1001,
                headline="Delhi pollution update 100% hazardous",
                section="Front Page", article_type="news", prominence_score=0.95, word_count=60,
                full_text="New Delhi air quality index reached 100% emergency category on 2026-11-10.",
            )
            a102 = Article(
                id=102, issue_id=102, primary_page_id=1001,
                headline="Nvidia chip review",
                section="Business & Tech", article_type="news", prominence_score=0.85, word_count=50,
                full_text="Nvidia board inquiry continues in San Francisco.",
            )
            db.add_all([a101, a102])
            db.flush()
            db.add_all([
                ArticlePage(article_id=101, page_id=1001, page_number=1, block_order=0),
                ArticlePage(article_id=102, page_id=1001, page_number=1, block_order=1),
                ArticleEntity(article_id=101, entity_id=1, mention_count=2, salience_score=0.9),
            ])
            db.commit()

        es = EntitySearchEngine(session_factory)
        assert await es.search_by_entity("") == []
        assert await es.search_by_entity("   ") == []
        assert await es.search_by_entity("%") == []
        assert await es.search_by_entity("___") == []
        # Valid entity still returns match
        delhi_hits = await es.search_by_entity("Delhi")
        assert len(delhi_hits) == 1
        # Wildcard in graph expansion also fails fast
        empty_graph = await es.expand_entity_cooccurrence_graph("%")
        assert empty_graph["nodes"] == []

        tb = TimelineBuilder(session_factory)
        assert (await tb.build_timeline(query="")).total_articles == 0
        assert (await tb.build_timeline(query="%")).total_articles == 0
        # Literal '%' in query must match only the article containing literal '%', not Nvidia
        pct_tl = await tb.build_timeline(query="100%")
        assert pct_tl.total_articles == 1
        assert pct_tl.date_groups[0].milestones[0].article_id == 101

        # build_narrative_trajectory must parse prose-wrapped JSON and avoid hardcoded '2026-08-01' date fallback
        fake_prov = MagicMock()
        fake_prov.provider_name = "mock"
        fake_prov.model_name = "mock"
        fake_prov.complete = AsyncMock(
            return_value=SimpleNamespace(
                text='Here is your timeline:\n{"topic_summary": "Delhi pollution rose.", "milestones": [{"canonical_event": "AQI Spike", "event_phase": "Peak", "discrepancies": [], "perspectives": [{"newspaper_name": "The Pioneer", "headline": "Delhi pollution update 100% hazardous", "angle": "Env", "key_takeaway": "100% emergency"}]}]}\nDone.',
                input_tokens=10,
                output_tokens=20,
            )
        )
        fake_reg = MagicMock()
        fake_reg.get_chat_provider.return_value = fake_prov
        with patch("app.retrieval.timeline_builder.get_registry", return_value=fake_reg):
            traj = await tb.build_narrative_trajectory("Delhi pollution", use_cache=False)
            assert len(traj.milestones) == 1
            assert traj.milestones[0].canonical_event == "AQI Spike"
            assert traj.milestones[0].date == "2026-11-10"
            assert traj.milestones[0].date != "2026-08-01"
    finally:
        engine.dispose()
