"""Integration tests for shared storage invariants checker across MySQL, Qdrant, and MinIO.

Protects REQ-E1, REQ-E2, REQ-E3, REQ-J7:
1. Verifies storage invariants pass on compliant issues (editorial >= 1 chunk & point, ads 0, photos/tables reachable).
2. Verifies storage invariants catch violations (0 chunks for news, ad chunks, orphan Qdrant points, invalid bboxes, missing objects).
3. Verifies CLI check_storage_invariants.py tool contract.
"""

from __future__ import annotations

import socket
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.article import Article, ArticleChunk, ArticleTable, Photo
from app.models.newspaper import Issue, Newspaper, Page
from app.storage.invariants import verify_storage_invariants
from app.storage.minio_store import MinioStore
from app.storage.qdrant_store import QdrantArticleStore, VectorPoint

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
async def test_verify_storage_invariants_passes_on_compliant_issue() -> None:
    """Protects REQ-E1..REQ-E3: Storage invariants pass when all articles, chunks, photos, and tables satisfy invariants."""
    if not (_is_port_open("localhost", 3306) and _is_port_open("localhost", 6333) and _is_port_open("localhost", 9000)):
        pytest.skip("Local test stores (MySQL, Qdrant, MinIO) not all reachable")

    settings = get_settings()
    assert settings.database.db.endswith("_test")
    qdrant = QdrantArticleStore(settings=settings.qdrant)
    minio = MinioStore(settings=settings.minio)

    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as db:
            # Create test newspaper, issue, page
            np_res = await db.execute(text("INSERT INTO newspapers (name) VALUES ('InvTest NP') ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)"))
            np_id = np_res.lastrowid or 9991

            iss = Issue(newspaper_id=np_id, issue_date=date(2026, 11, 10), ingestion_status="completed")
            db.add(iss)
            await db.flush()
            issue_id = iss.id

            page = Page(issue_id=issue_id, page_number=1, ingestion_status="indexed")
            db.add(page)
            await db.flush()

            # Editorial article with 1 chunk
            art_ed = Article(
                issue_id=issue_id,
                primary_page_id=page.id,
                headline="Compliant Editorial Story",
                article_type="news",
                word_count=150,
                full_text="Compliant news content text body.",
            )
            db.add(art_ed)

            # Ad article with 0 chunks
            art_ad = Article(
                issue_id=issue_id,
                primary_page_id=page.id,
                headline="Commercial Brand Ad",
                article_type="advertisement",
                word_count=50,
                full_text="Ad text",
            )
            db.add(art_ad)
            await db.flush()

            chunk = ArticleChunk(
                article_id=art_ed.id,
                chunk_index=0,
                chunk_type="text",
                text="Compliant news content text body.",
                token_count=10,
            )
            db.add(chunk)

            # Photo with valid bbox and MinIO object
            photo_key = f"test/inv_photo_{issue_id}.jpg"
            await minio.put(settings.minio.bucket_pages, photo_key, b"fake_jpeg_bytes")
            photo = Photo(
                article_id=art_ed.id,
                page_id=page.id,
                object_key=photo_key,
                bbox_json={"bbox": [0.1, 0.1, 0.5, 0.5]},
                caption="Test caption",
            )
            db.add(photo)

            # Table with structured data and MinIO crop
            table_key = f"test/inv_table_{issue_id}.png"
            await minio.put(settings.minio.bucket_pages, table_key, b"fake_png_bytes")
            table_obj = ArticleTable(
                article_id=art_ed.id,
                page_id=page.id,
                object_key=table_key,
                bbox_json={"bbox": [0.2, 0.2, 0.8, 0.8]},
                extracted_json={"headers": ["A", "B"], "rows": [["1", "2"]]},
            )
            db.add(table_obj)
            await db.commit()

            # Upsert Qdrant point for editorial article
            pt_id = str(uuid.uuid4())
            await qdrant.upsert([
                VectorPoint(
                    id=pt_id,
                    vector=[0.05] * 768,
                    payload={"issue_id": issue_id, "article_id": art_ed.id, "chunk_index": 0},
                )
            ])

            try:
                report = await verify_storage_invariants(db, qdrant=qdrant, minio=minio, issue_id=issue_id)
                assert report.is_valid is True
                assert len(report.violations) == 0
                assert report.articles_checked == 2
                assert report.editorial_articles == 1
                assert report.ad_articles == 1
                assert report.chunks_checked >= 1
                assert report.qdrant_points_checked >= 1
                assert report.photos_checked == 1
                assert report.tables_checked == 1
            finally:
                # Cleanup
                await qdrant.delete_by_filter({"issue_id": issue_id})
                await minio.delete(settings.minio.bucket_pages, photo_key)
                await minio.delete(settings.minio.bucket_pages, table_key)
                await db.execute(text(f"DELETE FROM issues WHERE id = {issue_id}"))
                await db.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_verify_storage_invariants_detects_violations() -> None:
    """Protects REQ-E1..REQ-E3: Storage invariants flag 0-chunk news, ad chunks, orphan points, invalid bboxes, missing objects."""
    if not (_is_port_open("localhost", 3306) and _is_port_open("localhost", 6333) and _is_port_open("localhost", 9000)):
        pytest.skip("Local test stores (MySQL, Qdrant, MinIO) not all reachable")

    settings = get_settings()
    qdrant = QdrantArticleStore(settings=settings.qdrant)
    minio = MinioStore(settings=settings.minio)

    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as db:
            np_res = await db.execute(text("INSERT INTO newspapers (name) VALUES ('InvTest NP2') ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)"))
            np_id = np_res.lastrowid or 9992

            iss = Issue(newspaper_id=np_id, issue_date=date(2026, 11, 10), ingestion_status="completed")
            db.add(iss)
            await db.flush()
            issue_id = iss.id

            page = Page(issue_id=issue_id, page_number=1, ingestion_status="indexed")
            db.add(page)
            await db.flush()

            # Editorial article with 0 chunks (VIOLATION)
            art_ed = Article(
                issue_id=issue_id,
                primary_page_id=page.id,
                headline="Orphan Editorial Story",
                article_type="news",
                word_count=200,
            )
            db.add(art_ed)

            # Ad article with 1 chunk (VIOLATION)
            art_ad = Article(
                issue_id=issue_id,
                primary_page_id=page.id,
                headline="Ad That Erroneously Received Chunks",
                article_type="advertisement",
                word_count=80,
            )
            db.add(art_ad)
            await db.flush()

            bad_ad_chunk = ArticleChunk(
                article_id=art_ad.id,
                chunk_index=0,
                chunk_type="text",
                text="Ad content chunk",
                token_count=5,
            )
            db.add(bad_ad_chunk)

            # Photo with inverted/invalid bbox (VIOLATION) & non-existent MinIO key (VIOLATION)
            photo = Photo(
                article_id=art_ed.id,
                page_id=page.id,
                object_key="non_existent/photo.jpg",
                bbox_json={"bbox": [0.8, 0.8, 0.2, 0.2]},  # x1 < x0 -> invalid
                caption="Invalid bbox photo",
            )
            db.add(photo)

            # Table with empty extracted_json (VIOLATION)
            table_obj = ArticleTable(
                article_id=art_ed.id,
                page_id=page.id,
                object_key="non_existent/table.png",
                bbox_json={"bbox": [0.1, 0.1, 0.9, 0.9]},
                extracted_json={},  # empty -> violation
            )
            db.add(table_obj)
            await db.commit()

            # Upsert orphan point referencing non-existent article 888888 (VIOLATION)
            orphan_pt_id = str(uuid.uuid4())
            await qdrant.upsert([
                VectorPoint(
                    id=orphan_pt_id,
                    vector=[0.05] * 768,
                    payload={"issue_id": issue_id, "article_id": 888888},
                )
            ])

            try:
                report = await verify_storage_invariants(db, qdrant=qdrant, minio=minio, issue_id=issue_id)
                assert report.is_valid is False
                viols = " ".join(report.violations)
                # Verify every required invariant was flagged
                assert "0 chunks in MySQL" in viols  # art_ed has 0 chunks
                assert "chunks in MySQL (expected 0)" in viols  # art_ad has chunks
                assert "Orphan point" in viols  # point 888888
                assert "invalid bbox" in viols  # inverted bbox
                assert "not found in MinIO" in viols  # photo non_existent
                assert "empty extracted_json" in viols  # table empty JSON
            finally:
                await qdrant.delete_by_filter({"issue_id": issue_id})
                await db.execute(text(f"DELETE FROM issues WHERE id = {issue_id}"))
                await db.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cli_check_storage_invariants_script_contract() -> None:
    """Protects REQ-J7: scripts/check_storage_invariants.py exits 0 on valid issue or empty database."""
    settings = get_settings()
    if not _is_port_open(settings.database.host, settings.database.port):
        pytest.skip(f"Local MySQL {settings.database.host}:{settings.database.port} not reachable")
    from scripts.check_storage_invariants import run_check

    # Running on non-existent issue should find 0 articles and pass
    code = await run_check(issue_id=999999, check_all=False)
    assert code == 0
