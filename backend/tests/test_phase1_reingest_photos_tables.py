"""Regression test for Phase 1.1: Re-ingestion duplicates Photo/ArticleTable rows [audit #7]."""

from __future__ import annotations

import pathlib
import sys
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ingestion.tasks import _execute_ingestion_pipeline
from app.models.article import Article, ArticleCategory, ArticleChunk, ArticlePage, ArticleTable, Photo
from app.models.entity import ArticleEntity, ArticleTopic, Topic
from app.models.newspaper import Issue, Newspaper, Page
from app.providers.base import ExtractedPhotoData

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
PIONEER_PDF = PROJECT_ROOT / "Newspaper demo" / "Pioneer English Delhi 10-11.pdf"


class StatefulFakeDB:
    """Stateful in-memory AsyncSession tracking SQL rows across multiple ingestion runs."""

    def __init__(self) -> None:
        self.newspaper = Newspaper(id=1, name="The Pioneer", default_language="en")
        self.issue = Issue(
            id=1,
            newspaper_id=1,
            newspaper=self.newspaper,
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            ingestion_status="pending",
        )
        self.pages: list[Page] = []
        self.articles: list[Article] = []
        self.article_pages: list[ArticlePage] = []
        self.article_chunks: list[ArticleChunk] = []
        self.article_entities: list[ArticleEntity] = []
        self.article_topics: list[ArticleTopic] = []
        self.photos: list[Photo] = []
        self.tables: list[ArticleTable] = []
        self.categories: list[ArticleCategory] = []
        self.topics: list[Topic] = []
        self._next_id = 100

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None and hasattr(obj, "id"):
            self._next_id += 1
            obj.id = self._next_id
        if isinstance(obj, Page):
            self.pages.append(obj)
        elif isinstance(obj, Article):
            self.articles.append(obj)
        elif isinstance(obj, ArticlePage):
            self.article_pages.append(obj)
        elif isinstance(obj, ArticleChunk):
            self.article_chunks.append(obj)
        elif isinstance(obj, Photo):
            self.photos.append(obj)
        elif isinstance(obj, ArticleTable):
            self.tables.append(obj)
        elif isinstance(obj, ArticleCategory):
            self.categories.append(obj)
        elif isinstance(obj, Topic):
            self.topics.append(obj)
        elif isinstance(obj, ArticleTopic):
            self.article_topics.append(obj)
        elif isinstance(obj, ArticleEntity):
            self.article_entities.append(obj)

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def get(self, entity: Any, ident: Any) -> Any:
        return None

    async def execute(self, stmt: Any) -> Any:
        sql_str = str(stmt)
        res = MagicMock()

        # Handle DELETE statements
        if sql_str.strip().upper().startswith("DELETE"):
            tbl = getattr(stmt, "table", None)
            tname = getattr(tbl, "name", "") if tbl is not None else ""
            if tname == "articles":
                deleted_ids = {a.id for a in self.articles}
                self.articles.clear()
                # Simulate MySQL ON DELETE SET NULL on Photo.article_id and ArticleTable.article_id
                for ph in self.photos:
                    if ph.article_id in deleted_ids:
                        ph.article_id = None
                for tb in self.tables:
                    if tb.article_id in deleted_ids:
                        tb.article_id = None
            elif tname == "article_pages":
                self.article_pages.clear()
            elif tname == "article_chunks":
                self.article_chunks.clear()
            elif tname == "article_entities":
                self.article_entities.clear()
            elif tname == "article_topics":
                self.article_topics.clear()
            elif tname == "photos":
                self.photos.clear()
            elif tname in ("tables", "article_tables"):
                self.tables.clear()
            return res

        # Handle SELECT statements
        if "FROM issues" in sql_str:
            res.scalar_one_or_none.return_value = self.issue
            res.scalars.return_value.all.return_value = [self.issue]
        elif "FROM newspapers" in sql_str:
            res.scalar_one_or_none.return_value = self.newspaper
        elif "FROM pages" in sql_str:
            if "pages.page_number =" in sql_str:
                pno = stmt.compile().params.get("page_number_1", 1)
                found = next((p for p in self.pages if p.page_number == pno), None)
                res.scalar_one_or_none.return_value = found
            elif "SELECT pages.id \nFROM pages" in sql_str or "SELECT pages.id FROM pages" in sql_str:
                res.scalars.return_value.all.return_value = [p.id for p in self.pages]
            else:
                res.scalars.return_value.all.return_value = list(self.pages)
        elif "FROM articles" in sql_str:
            if "SELECT articles.id \nFROM articles" in sql_str or "SELECT articles.id FROM articles" in sql_str:
                res.scalars.return_value.all.return_value = [a.id for a in self.articles]
            else:
                res.scalars.return_value.all.return_value = list(self.articles)
        else:
            res.scalar_one_or_none.return_value = None
            res.scalars.return_value.all.return_value = []
        return res


@pytest.mark.asyncio
async def test_reingest_pioneer_issue_twice_does_not_duplicate_photos_or_tables() -> None:
    """Ingesting the Pioneer demo issue twice must leave identical Photo and ArticleTable counts."""
    import pymupdf

    src_doc = pymupdf.open(PIONEER_PDF)
    sub_doc = pymupdf.open()
    sub_doc.insert_pdf(src_doc, from_page=0, to_page=1)
    pioneer_2p_bytes = sub_doc.tobytes()
    sub_doc.close()
    src_doc.close()

    fake_db = StatefulFakeDB()

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeDB:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    def fake_session_factory() -> FakeSessionCtx:
        return FakeSessionCtx()

    fake_minio = MagicMock()
    minio_puts: list[tuple[str, str]] = []

    async def _put(bucket: str, key: str, data: bytes, content_type: str = "") -> str:
        minio_puts.append((bucket, key))
        return key

    fake_minio.put = AsyncMock(side_effect=_put)

    async def _fake_extract_photos(
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[Any],
        media_items: list[ExtractedPhotoData],
        **kwargs: Any,
    ) -> list[tuple[int | None, Photo]]:
        out: list[tuple[int | None, Photo]] = []
        for idx, m in enumerate(media_items[:3], start=1):
            aid = article_envelopes[0][0] if article_envelopes else None
            ph = Photo(
                page_id=page_id,
                article_id=aid,
                bbox_json={"bbox": list(m.bbox)},
                caption=m.caption or f"Photo {idx}",
                visual_type="table" if idx == 1 else "photo",
                vlm_description="| Col A | Col B |\n|---|---|\n| 1 | 2 |" if idx == 1 else "News photo",
                object_key=f"photos/{page_id}/photo_{idx}.png",
            )
            fake_db.add(ph)
            if idx == 1:
                tb = ArticleTable(
                    page_id=page_id,
                    article_id=aid,
                    bbox_json={"bbox": list(m.bbox)},
                    extracted_json={"markdown": ph.vlm_description},
                    object_key=f"tables/{page_id}/table_{idx}.json",
                )
                fake_db.add(tb)
            out.append((aid, ph))
        return out

    with (
        patch.object(
            sys.modules["app.ingestion.media_extractor"].MediaExtractor,
            "extract_and_store_all_photos_single_pass",
            side_effect=_fake_extract_photos,
        ),
        patch(
            "app.ingestion.embedder.ArticleEmbedder.bulk_embed_and_index_issue",
            new_callable=AsyncMock,
            return_value=10,
        ),
        patch(
            "app.ingestion.embedder.ArticleEmbedder.delete_issue_vectors",
            new_callable=AsyncMock,
        ),
        patch(
            "app.ingestion.metadata_extractor.MetadataExtractor.process_and_persist_bulk_metadata",
            new_callable=AsyncMock,
            return_value={},
        ),
    ):
        # Run 1
        await _execute_ingestion_pipeline(
            issue_id=1,
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=fake_minio,
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )
        run1_articles = len(fake_db.articles)
        run1_photos = len(fake_db.photos)
        run1_tables = len(fake_db.tables)
        assert run1_photos > 0
        assert run1_tables > 0

        # Run 2 (re-ingest same issue_id=1)
        await _execute_ingestion_pipeline(
            issue_id=1,
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=fake_minio,
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )
        run2_articles = len(fake_db.articles)
        run2_photos = len(fake_db.photos)
        run2_tables = len(fake_db.tables)
        orphan_photos = [p for p in fake_db.photos if p.article_id is None]

        assert run2_articles == run1_articles
        assert run2_photos == run1_photos, (
            f"Photo rows duplicated on re-ingestion: run1={run1_photos}, run2={run2_photos} "
            f"(orphaned photos with article_id=None: {len(orphan_photos)})"
        )
        assert run2_tables == run1_tables, (
            f"ArticleTable rows duplicated on re-ingestion: run1={run1_tables}, run2={run2_tables}"
        )
