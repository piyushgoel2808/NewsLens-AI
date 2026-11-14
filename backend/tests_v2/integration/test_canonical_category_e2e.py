"""End-to-end integration tests for Canonical Category Filtering & Page-1 Sports Flow on real MySQL (Stage 2.2 / Audit #5)."""

from __future__ import annotations

import socket
import uuid
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.agent.executor import ToolExecutor
from app.agent.planner import QueryPlanner
from app.agent.state import AgentState
from app.core.config import get_settings
from app.ingestion.chunker import NewspaperChunker
from app.ingestion.classifier import ArticleClassifier
from app.ingestion.embedder import ArticleEmbedder, ChunkIndexingItem
from app.ingestion.layout import AssembledArticle, PageBBoxMapping
from app.models.article import Article, ArticleCategory, ArticlePage
from app.models.newspaper import Issue, Newspaper, Page
from app.retrieval.coverage_analyzer import CoverageAnalyzer
from app.retrieval.entity_filter import EntitySearchEngine
from app.retrieval.hybrid_search import HybridSearchEngine, SearchFilter
from app.retrieval.sql_analytics import SQLAnalyticsEngine
from app.retrieval.timeline_builder import TimelineBuilder
from app.retrieval.web_search import WebSearchEngine
from app.storage.cache_store import CacheStore
from app.storage.mysql_fulltext import MySQLFullTextSearch
from app.storage.qdrant_store import QdrantStore
from tests_v2.fakes import FakeChatProvider, FakeEmbeddingProvider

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


async def _get_or_create_category(db: AsyncSession, name: str) -> ArticleCategory:
    row = (await db.execute(select(ArticleCategory).where(ArticleCategory.name == name))).scalar_one_or_none()
    if row is None:
        row = ArticleCategory(name=name)
        db.add(row)
        await db.flush()
    return row


@pytest.mark.asyncio
async def test_mysql_fulltext_hybrid_and_sql_analytics_category_filtering_e2e(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-F1, REQ-F2, REQ-H2 [Audit #5]: Page-1 Sports story flows end-to-end through Classifier, MySQL FULLTEXT, Qdrant payload filtering, SQLAnalytics, and 'sort by sports section' execution."""
    if not _is_port_open("localhost", 3306):
        pytest.skip("Local MySQL :3306 not reachable from current sandbox")

    settings = get_settings()
    assert settings.database.db.endswith("_test")
    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    suffix = uuid.uuid4().hex[:8]
    np_id: int | None = None

    try:
        classifier = ArticleClassifier()
        p1_sports = AssembledArticle(
            headline="Atiqa Mir finishes sixth on FIA World",
            subheadline="Motorsports Championship Weekend Update",
            byline_author="Aarav Mehta",
            full_text="NEW DELHI: Indian racer Atiqa Mir finished sixth in the FIA World championship qualifier as tournament standings tightened ahead of finals.",
            primary_page_number=1,
            word_count=90,
            printed_section="SPORTS",
            pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(40.0, 90.0, 420.0, 320.0)])],
        )
        cls_sports = classifier.classify_and_score(p1_sports, total_issue_pages=12, printed_section="SPORTS")
        assert cls_sports.category == "Sports"
        assert cls_sports.section != "Front Page"
        assert cls_sports.is_front_page is True

        p1_politics = AssembledArticle(
            headline=f"Parliament Debates Election Reforms Bill {suffix}",
            byline_author="Meera Nair",
            full_text="NEW DELHI: Ministers and opposition leaders debated electoral funding reforms in Parliament during the winter tournament schedule discussion.",
            primary_page_number=1,
            word_count=95,
            printed_section="NATION",
            pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(440.0, 90.0, 820.0, 320.0)])],
        )
        cls_politics = classifier.classify_and_score(p1_politics, total_issue_pages=12, printed_section="NATION")
        assert cls_politics.category == "Politics"
        assert cls_politics.section != "Front Page"

        embed_provider = FakeEmbeddingProvider(dim=768)
        chunker = NewspaperChunker(target_chunk_tokens=150, chunk_overlap_tokens=20, max_chunk_tokens=250)

        async with session_factory() as db:
            np_row = Newspaper(name=f"The Pioneer E2E {suffix}", default_language="en")
            db.add(np_row)
            await db.flush()
            np_id = np_row.id

            issue_row = Issue(
                newspaper_id=np_row.id,
                issue_date=date(2026, 11, 10),
                edition="Delhi",
                language="en",
                total_pages=12,
                ingestion_status="completed",
            )
            db.add(issue_row)
            await db.flush()
            page1 = Page(issue_id=issue_row.id, page_number=1, is_advertisement_page=False)
            db.add(page1)
            await db.flush()

            cats_by_name = {cname: (await _get_or_create_category(db, cname)).id for cname in ("Sports", "Politics")}
            art_sports = Article(
                issue_id=issue_row.id,
                primary_page_id=page1.id,
                category_id=cats_by_name["Sports"],
                category_confidence=cls_sports.category_confidence,
                headline=p1_sports.headline,
                subheadline=p1_sports.subheadline,
                byline_author=p1_sports.byline_author,
                section=cls_sports.section,
                printed_section="SPORTS",
                article_type=cls_sports.article_type,
                language="en",
                prominence_score=cls_sports.prominence_score,
                word_count=p1_sports.word_count,
                full_text=p1_sports.full_text,
            )
            art_politics = Article(
                issue_id=issue_row.id,
                primary_page_id=page1.id,
                category_id=cats_by_name["Politics"],
                category_confidence=cls_politics.category_confidence,
                headline=p1_politics.headline,
                byline_author=p1_politics.byline_author,
                section=cls_politics.section,
                printed_section="NATION",
                article_type=cls_politics.article_type,
                language="en",
                prominence_score=cls_politics.prominence_score,
                word_count=p1_politics.word_count,
                full_text=p1_politics.full_text,
            )
            db.add_all([art_sports, art_politics])
            await db.flush()
            db.add_all(
                [
                    ArticlePage(article_id=art_sports.id, page_id=page1.id, page_number=1, block_order=1),
                    ArticlePage(article_id=art_politics.id, page_id=page1.id, page_number=1, block_order=2),
                ]
            )

            embedder = ArticleEmbedder(db=db, qdrant=in_memory_qdrant, embed_provider=embed_provider)
            indexing_items: list[ChunkIndexingItem] = []
            for art_obj, asm_obj, cls_obj in [(art_sports, p1_sports, cls_sports), (art_politics, p1_politics, cls_politics)]:
                for chk in chunker.chunk_article(
                    full_text=asm_obj.full_text,
                    newspaper_name=np_row.name,
                    issue_date="2026-11-10",
                    headline=asm_obj.headline,
                    section=cls_obj.section or "General",
                    pages=[1],
                ):
                    indexing_items.append(
                        ChunkIndexingItem(
                            article_id=art_obj.id,
                            issue_id=issue_row.id,
                            newspaper_id=np_row.id,
                            newspaper_name=np_row.name,
                            issue_date="2026-11-10",
                            headline=asm_obj.headline,
                            section=cls_obj.section,
                            category=cls_obj.category,
                            author=asm_obj.byline_author,
                            location="New Delhi",
                            is_front_page=cls_obj.is_front_page,
                            article_type=cls_obj.article_type,
                            prominence_score=cls_obj.prominence_score,
                            page_numbers=[1],
                            entities=["New Delhi"],
                            topics=[],
                            chunk=chk,
                        )
                    )
            await embedder.bulk_embed_and_index_issue(indexing_items)
            await db.commit()

        ft = MySQLFullTextSearch(session_factory=session_factory)
        ft_sports = await ft.search("tournament", filters={"newspaper_id": np_id, "category_names": ["Sports"]})
        assert [r.article_id for r in ft_sports] == [art_sports.id]

        hybrid = HybridSearchEngine(
            session_factory=session_factory,
            qdrant=in_memory_qdrant,
            embed_provider=embed_provider,
            cache=CacheStore(redis_url="redis://127.0.0.1:59999/0"),
        )
        hy_sports = await hybrid.search(
            query="tournament",
            top_k=5,
            filters=SearchFilter(newspaper_id=np_id, category_name="Sports"),
            rerank=False,
        )
        assert [r.article_id for r in hy_sports] == [art_sports.id]
        assert hy_sports[0].section != "Front Page"

        sql_engine = SQLAnalyticsEngine(session_factory=session_factory)
        summary = await sql_engine.list_issue_articles(issue_id=issue_row.id, category_filter="Sports")
        assert summary["total_articles"] == 1
        assert summary["articles"][0]["id"] == art_sports.id
        assert summary["articles"][0]["category"] == "Sports"
        assert summary["articles"][0]["section"] != "Front Page"
        assert summary["articles"][0]["is_front_page"] is True

        dist = await sql_engine.get_topic_distribution(newspaper_id=np_id)
        assert any(row.get("category") == "Sports" for row in dist)

        cnt = await sql_engine.count_articles(newspaper_name=np_row.name, category_filter="Sports")
        assert cnt["count"] == 1
        assert [a["article_id"] for a in cnt["articles"]] == [art_sports.id]

        planner = QueryPlanner(provider=FakeChatProvider())
        plan = planner._plan_query_heuristic("sort by sports section", enable_web_search=False)
        executor = ToolExecutor(
            session_factory=session_factory,
            hybrid_search=hybrid,
            entity_search=EntitySearchEngine(session_factory=session_factory),
            timeline_builder=TimelineBuilder(session_factory=session_factory),
            sql_analytics=sql_engine,
            coverage_analyzer=CoverageAnalyzer(session_factory=session_factory, hybrid_search_engine=hybrid),
            web_search=WebSearchEngine(),
        )
        state: AgentState = {
            "query": "sort by sports section",
            "active_issue_id": issue_row.id,
            "active_newspaper_name": np_row.name,
            "active_issue_date": "2026-11-10",
            "archetype": plan.archetype,
        }
        plan_dicts = [{"tool_name": c.tool_name, "arguments": dict(c.arguments), "purpose": c.purpose} for c in plan.tool_calls]
        evidence_items, _records, _updates = await executor.execute_tools(plan_dicts, state)
        returned_art_ids = {it["article_id"] for it in evidence_items if it.get("article_id")}
        assert art_sports.id in returned_art_ids
        assert art_politics.id not in returned_art_ids
    finally:
        if np_id is not None:
            async with session_factory() as db:
                np_del = await db.get(Newspaper, np_id)
                if np_del:
                    await db.delete(np_del)
                await db.commit()
        await engine.dispose()
