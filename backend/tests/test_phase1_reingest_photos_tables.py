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
from app.models.ingestion import IngestionJob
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
        self.jobs: list[IngestionJob] = []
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
        elif isinstance(obj, IngestionJob):
            self.jobs.append(obj)
        elif isinstance(obj, Issue):
            self.issue = obj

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
            elif tname == "pages":
                self.pages.clear()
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
        patch(
            "app.ingestion.tasks.DoclingLayoutParser.parse_docling_document",
            return_value=[],
        ),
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


class InMemoryMinioStore:
    """Stateful in-memory MinIO store supporting put, delete, delete_prefix, and list_objects."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, bytes]] = {}
        self.fail_next_put: bool = False

    async def ensure_bucket(self, bucket: str) -> None:
        self.buckets.setdefault(bucket, {})

    async def put(self, bucket: str, key: str, data: bytes, content_type: str = "") -> str:
        if self.fail_next_put:
            self.fail_next_put = False
            raise RuntimeError("Simulated MinIO put failure")
        self.buckets.setdefault(bucket, {})[key] = data
        return key

    async def get(self, bucket: str, key: str) -> bytes:
        return self.buckets.get(bucket, {}).get(key, b"")

    async def delete(self, bucket: str, key: str) -> None:
        self.buckets.get(bucket, {}).pop(key, None)

    async def delete_prefix(self, bucket: str, prefix: str) -> int:
        b = self.buckets.get(bucket, {})
        to_del = [k for k in b if k.startswith(prefix)]
        for k in to_del:
            del b[k]
        return len(to_del)

    async def list_objects(self, bucket: str, prefix: str = "") -> list[str]:
        b = self.buckets.get(bucket, {})
        return sorted(k for k in b if k.startswith(prefix))


@pytest.mark.asyncio
async def test_force_reingest_purges_minio_photo_and_original_orphans() -> None:
    """Verify force re-ingestion deletes old photos/{old_page_id}/ and old originals/{old_job_id}/ objects in MinIO."""
    import pymupdf
    from app.core.config import get_settings
    from app.ingestion.intake import IntakeService

    settings = get_settings()
    bucket_pages = settings.minio.bucket_pages
    bucket_originals = settings.minio.bucket_originals

    src_doc = pymupdf.open(PIONEER_PDF)
    sub_doc = pymupdf.open()
    sub_doc.insert_pdf(src_doc, from_page=0, to_page=1)
    pioneer_2p_bytes = sub_doc.tobytes()
    sub_doc.close()
    src_doc.close()

    fake_db = StatefulFakeDB()
    fake_db.issue = None  # Start with no issue so Run 1 creates it, Run 2 force-replaces it

    # Enhance execute for IntakeService queries
    orig_execute = fake_db.execute

    async def _intake_aware_execute(stmt: Any) -> Any:
        sql_str = str(stmt)
        if "SELECT newspapers.name" in sql_str:
            res = MagicMock()
            res.scalars.return_value.all.return_value = [fake_db.newspaper.name]
            return res
        if "FROM issues" in sql_str:
            res = MagicMock()
            res.scalar_one_or_none.return_value = fake_db.issue
            res.scalars.return_value.all.return_value = [fake_db.issue] if fake_db.issue else []
            return res
        if "count(issues.id)" in sql_str.lower():
            res = MagicMock()
            res.scalar.return_value = 0
            return res
        return await orig_execute(stmt)

    fake_db.execute = _intake_aware_execute  # type: ignore[assignment]

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeDB:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    def fake_session_factory() -> FakeSessionCtx:
        return FakeSessionCtx()

    minio_store = InMemoryMinioStore()
    fake_qdrant = MagicMock()
    fake_qdrant.delete_by_filter = AsyncMock()

    async def _fake_extract_photos(
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[Any],
        media_items: list[ExtractedPhotoData],
        **kwargs: Any,
    ) -> list[tuple[int | None, Photo]]:
        out: list[tuple[int | None, Photo]] = []
        for idx, m in enumerate(media_items[:2], start=1):
            aid = article_envelopes[0][0] if article_envelopes else None
            obj_key = f"photos/{page_id}/photo_{idx}.png"
            await minio_store.put(bucket_pages, obj_key, b"fake-png-crop", "image/png")
            ph = Photo(
                page_id=page_id,
                article_id=aid,
                bbox_json={"bbox": list(m.bbox)},
                caption=f"Photo {idx}",
                visual_type="photo",
                vlm_description="News photo",
                object_key=obj_key,
            )
            fake_db.add(ph)
            out.append((aid, ph))
        return out

    with (
        patch(
            "app.ingestion.tasks.DoclingLayoutParser.parse_docling_document",
            return_value=[],
        ),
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
        intake = IntakeService(db=fake_db, minio=minio_store, qdrant=fake_qdrant)  # type: ignore[arg-type]

        # Run 1: initial upload + pipeline
        res1 = await intake.process_upload(
            file_bytes=pioneer_2p_bytes,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            force=False,
            has_explicit_date=True,
        )
        issue_id = res1.issues_created[0]
        await _execute_ingestion_pipeline(
            issue_id=issue_id,
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=minio_store,  # type: ignore[arg-type]
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )

        run1_page_ids = {p.id for p in fake_db.pages}
        run1_photos_objs = await minio_store.list_objects(bucket_pages, prefix="photos/")
        run1_orig_objs = await minio_store.list_objects(bucket_originals, prefix="originals/")
        assert len(run1_photos_objs) > 0
        assert len(run1_orig_objs) == 1

        # Run 2: Force re-ingest (recreates Page rows with new IDs and uploads new original under new job_id)
        res2 = await intake.process_upload(
            file_bytes=pioneer_2p_bytes,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            force=True,
            has_explicit_date=True,
        )
        await _execute_ingestion_pipeline(
            issue_id=res2.issues_created[0],
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=minio_store,  # type: ignore[arg-type]
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )

        run2_page_ids = {p.id for p in fake_db.pages}
        assert run2_page_ids.isdisjoint(run1_page_ids), "Expected new Page IDs after force re-ingestion"

        run2_photos_objs = await minio_store.list_objects(bucket_pages, prefix="photos/")
        run2_orig_objs = await minio_store.list_objects(bucket_originals, prefix="originals/")

        # Assert object counts for photos/ and originals/ did NOT grow
        assert len(run2_photos_objs) == len(run1_photos_objs), (
            f"MinIO photos/ object count grew on force re-ingestion: run1={len(run1_photos_objs)} ({run1_photos_objs}) "
            f"vs run2={len(run2_photos_objs)} ({run2_photos_objs})"
        )
        assert len(run2_orig_objs) == 1, (
            f"MinIO originals/ object count grew on force re-ingestion: {run2_orig_objs}"
        )

        # Assert no object in photos/ references a page_id that no longer exists in MySQL
        for obj_key in run2_photos_objs:
            pid = int(obj_key.split("/")[1])
            assert pid in run2_page_ids, (
                f"Orphaned MinIO photo object {obj_key} points to deleted page_id={pid} (active page_ids={run2_page_ids})"
            )

        # Run 3: If new MinIO original upload fails during force=True, old original MUST NOT be deleted
        prev_orig_key = run2_orig_objs[0]
        minio_store.fail_next_put = True
        await intake.process_upload(
            file_bytes=pioneer_2p_bytes,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            force=True,
            has_explicit_date=True,
        )
        run3_orig_objs = await minio_store.list_objects(bucket_originals, prefix="originals/")
        assert prev_orig_key in run3_orig_objs, (
            f"Old original {prev_orig_key} was deleted even though the new upload failed!"
        )


@pytest.mark.asyncio
async def test_live_minio_force_reingest_purges_photo_and_original_orphans() -> None:
    """Live integration test against isolated test MinIO buckets (newslens-test-pages, newslens-test-originals)."""
    import socket
    import pymupdf
    from app.core.config import MinioSettings
    from app.ingestion.intake import IntakeService
    from app.storage.minio_store import MinioStore

    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", 9000))
    except Exception:
        pytest.skip("Local MinIO :9000 not reachable in current sandbox")
    finally:
        s.close()

    test_minio_settings = MinioSettings(
        endpoint="localhost:9000",
        access_key="minioadmin",
        secret_key="minioadmin123",
        secure=False,
        bucket_pages="newslens-test-pages",
        bucket_originals="newslens-test-originals",
    )
    assert "test" in test_minio_settings.bucket_pages
    assert "test" in test_minio_settings.bucket_originals

    live_minio = MinioStore(settings=test_minio_settings)
    await live_minio.startup()

    # Clean test prefixes before starting
    await live_minio.delete_prefix(test_minio_settings.bucket_pages, "photos/")
    await live_minio.delete_prefix(test_minio_settings.bucket_pages, "pages/")
    await live_minio.delete_prefix(test_minio_settings.bucket_originals, "originals/")

    src_doc = pymupdf.open(PIONEER_PDF)
    sub_doc = pymupdf.open()
    sub_doc.insert_pdf(src_doc, from_page=0, to_page=1)
    pioneer_2p_bytes = sub_doc.tobytes()
    sub_doc.close()
    src_doc.close()

    fake_db = StatefulFakeDB()
    fake_db.issue = None
    orig_execute = fake_db.execute

    async def _intake_aware_execute(stmt: Any) -> Any:
        sql_str = str(stmt)
        if "SELECT newspapers.name" in sql_str:
            res = MagicMock()
            res.scalars.return_value.all.return_value = [fake_db.newspaper.name]
            return res
        if "FROM issues" in sql_str:
            res = MagicMock()
            res.scalar_one_or_none.return_value = fake_db.issue
            res.scalars.return_value.all.return_value = [fake_db.issue] if fake_db.issue else []
            return res
        if "count(issues.id)" in sql_str.lower():
            res = MagicMock()
            res.scalar.return_value = 0
            return res
        return await orig_execute(stmt)

    fake_db.execute = _intake_aware_execute  # type: ignore[assignment]

    class FakeSessionCtx:
        async def __aenter__(self) -> StatefulFakeDB:
            return fake_db

        async def __aexit__(self, *args: Any) -> None:
            pass

    def fake_session_factory() -> FakeSessionCtx:
        return FakeSessionCtx()

    fake_qdrant = MagicMock()
    fake_qdrant.delete_by_filter = AsyncMock()

    async def _live_extract_photos(
        page_image_bytes: bytes,
        page_id: int,
        article_envelopes: list[Any],
        media_items: list[ExtractedPhotoData],
        **kwargs: Any,
    ) -> list[tuple[int | None, Photo]]:
        out: list[tuple[int | None, Photo]] = []
        for idx, m in enumerate(media_items[:2], start=1):
            aid = article_envelopes[0][0] if article_envelopes else None
            obj_key = f"photos/{page_id}/photo_{idx}.png"
            await live_minio.put(test_minio_settings.bucket_pages, obj_key, b"live-png-crop", "image/png")
            ph = Photo(
                page_id=page_id,
                article_id=aid,
                bbox_json={"bbox": list(m.bbox)},
                caption=f"Photo {idx}",
                visual_type="photo",
                vlm_description="News photo",
                object_key=obj_key,
            )
            fake_db.add(ph)
            out.append((aid, ph))
        return out

    from app.core.config import get_settings
    settings = get_settings()

    with (
        patch(
            "app.ingestion.tasks.DoclingLayoutParser.parse_docling_document",
            return_value=[],
        ),
        patch.object(settings, "minio_bucket_pages", "newslens-test-pages"),
        patch.object(settings, "minio_bucket_originals", "newslens-test-originals"),
        patch.object(
            sys.modules["app.ingestion.media_extractor"].MediaExtractor,
            "extract_and_store_all_photos_single_pass",
            side_effect=_live_extract_photos,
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
        intake = IntakeService(db=fake_db, minio=live_minio, qdrant=fake_qdrant)  # type: ignore[arg-type]
        res1 = await intake.process_upload(
            file_bytes=pioneer_2p_bytes,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            force=False,
            has_explicit_date=True,
        )
        await _execute_ingestion_pipeline(
            issue_id=res1.issues_created[0],
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=live_minio,
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )
        run1_page_ids = {p.id for p in fake_db.pages}
        run1_photos = await live_minio.list_objects(test_minio_settings.bucket_pages, prefix="photos/")
        run1_orig = await live_minio.list_objects(test_minio_settings.bucket_originals, prefix="originals/")
        assert len(run1_photos) == 4
        assert len(run1_orig) == 1

        res2 = await intake.process_upload(
            file_bytes=pioneer_2p_bytes,
            filename="Pioneer English Delhi 10-11.pdf",
            newspaper_name="The Pioneer",
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            force=True,
            has_explicit_date=True,
        )
        await _execute_ingestion_pipeline(
            issue_id=res2.issues_created[0],
            pdf_bytes=pioneer_2p_bytes,
            dpi=72,
            parser_engine="docling",
            minio=live_minio,
            session_factory=fake_session_factory,  # type: ignore[arg-type]
        )
        run2_page_ids = {p.id for p in fake_db.pages}
        assert run2_page_ids.isdisjoint(run1_page_ids)
        run2_photos = await live_minio.list_objects(test_minio_settings.bucket_pages, prefix="photos/")
        run2_orig = await live_minio.list_objects(test_minio_settings.bucket_originals, prefix="originals/")
        assert len(run2_photos) == len(run1_photos) == 4
        assert len(run2_orig) == len(run1_orig) == 1
        for obj_key in run2_photos:
            pid = int(obj_key.split("/")[1])
            assert pid in run2_page_ids
