#!/usr/bin/env python3
"""Find (and optionally delete) orphaned MinIO objects whose issue/page/job IDs no longer exist in MySQL.

Read-only by default. Pass `--delete` to interactively confirm and delete orphaned keys.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import re
import sys
from typing import Any

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


async def scan_minio_orphans(
    *,
    use_test_env: bool = True,
    delete_orphans: bool = False,
) -> dict[str, Any]:
    if use_test_env:
        os.environ["TESTING"] = "true"
        os.environ["MYSQL_DB"] = os.environ.get("MYSQL_DB_TEST", "newslens_test")
        os.environ["DATABASE_URL"] = ""
        os.environ["QDRANT_COLLECTION_NAME"] = os.environ.get(
            "QDRANT_COLLECTION_NAME_TEST", "article_chunks_test"
        )
        os.environ["QDRANT_COLLECTION_NAME_V2"] = os.environ.get(
            "QDRANT_COLLECTION_NAME_V2_TEST", "article_chunks_v2_test"
        )
        os.environ["MINIO_BUCKET_PAGES"] = os.environ.get(
            "MINIO_BUCKET_PAGES_TEST", "newslens-test-pages"
        )
        os.environ["MINIO_BUCKET_ORIGINALS"] = os.environ.get(
            "MINIO_BUCKET_ORIGINALS_TEST", "newslens-test-originals"
        )
        os.environ["STORAGE_BACKEND"] = "minio"

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from app.core.config import get_settings
    from app.models.article import ArticleTable, Photo
    from app.models.ingestion import IngestionJob
    from app.models.newspaper import Issue, Page
    from app.storage import get_object_store

    get_settings.cache_clear()
    settings = get_settings()
    if use_test_env:
        settings.database_url = None
        if not settings.mysql_db.endswith("_test") or "test" not in settings.minio.bucket_pages.lower():
            raise RuntimeError(
                f"SAFETY ABORT: --test-env requires _test DB and test buckets, got "
                f"db={settings.mysql_db!r}, pages={settings.minio.bucket_pages!r}"
            )

    redacted_db = re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", settings.database.async_url)
    print(f"=== MinIO Orphan Scanner ({'TEST' if use_test_env else 'PRODUCTION'}) ===")
    print(f"  MySQL DB      : {settings.mysql_db} ({redacted_db})")
    print(f"  Pages Bucket  : {settings.minio.bucket_pages}")
    print(f"  Orig Bucket   : {settings.minio.bucket_originals}")
    print(f"  Mode          : {'DELETE (requires confirmation)' if delete_orphans else 'READ-ONLY'}\n")

    engine = create_async_engine(settings.database.async_url, echo=False)
    session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    minio_store = get_object_store(settings)
    if hasattr(minio_store, "startup"):
        await minio_store.startup()

    async with session_maker() as db:
        issue_ids = set((await db.execute(select(Issue.id))).scalars().all())
        active_job_ids = set(
            j for j in (await db.execute(select(Issue.source_zip_id))).scalars().all() if j is not None
        )
        all_job_ids = set((await db.execute(select(IngestionJob.id))).scalars().all())
        page_ids = set((await db.execute(select(Page.id))).scalars().all())
        page_raster_keys = set(
            k for k in (await db.execute(select(Page.raster_object_key))).scalars().all() if k
        )
        photo_keys = set(
            k for k in (await db.execute(select(Photo.object_key))).scalars().all() if k
        )
        table_keys = set(
            k for k in (await db.execute(select(ArticleTable.object_key))).scalars().all() if k
        )

    await engine.dispose()

    pages_bucket = settings.minio.bucket_pages
    orig_bucket = settings.minio.bucket_originals
    pages_objects = await minio_store.list_objects(pages_bucket)
    orig_objects = await minio_store.list_objects(orig_bucket)

    orphan_pages_objs: list[dict[str, Any]] = []
    for key in pages_objects:
        parts = key.split("/")
        if len(parts) >= 2 and parts[0] in ("pages", "issues"):
            try:
                iid = int(parts[1])
                if iid not in issue_ids:
                    orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": f"issue_id={iid} not in MySQL"})
                    continue
            except ValueError:
                pass
            if parts[0] == "pages" and page_raster_keys and key not in page_raster_keys:
                orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": "raster_object_key not referenced by any Page row"})
        elif len(parts) >= 2 and parts[0] == "photos":
            try:
                pid = int(parts[1])
                if pid not in page_ids:
                    orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": f"page_id={pid} not in MySQL"})
                    continue
            except ValueError:
                pass
            if photo_keys and key not in photo_keys:
                orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": "object_key not referenced by any Photo row"})
        elif len(parts) >= 2 and parts[0] == "tables":
            try:
                pid = int(parts[1])
                if pid not in page_ids:
                    orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": f"page_id={pid} not in MySQL"})
                    continue
            except ValueError:
                pass
            if table_keys and key not in table_keys:
                orphan_pages_objs.append({"bucket": pages_bucket, "key": key, "reason": "object_key not referenced by any ArticleTable row"})

    orphan_orig_objs: list[dict[str, Any]] = []
    for key in orig_objects:
        parts = key.split("/")
        if len(parts) >= 2 and parts[0] == "originals":
            try:
                jid = int(parts[1])
                if jid not in active_job_ids:
                    reason = (
                        f"job_id={jid} not in MySQL"
                        if jid not in all_job_ids
                        else f"job_id={jid} superseded (not referenced by any Issue.source_zip_id)"
                    )
                    orphan_orig_objs.append({"bucket": orig_bucket, "key": key, "reason": reason})
            except ValueError:
                pass
        elif len(parts) >= 2 and parts[0] == "issues":
            try:
                iid = int(parts[1])
                if iid not in issue_ids:
                    orphan_orig_objs.append({"bucket": orig_bucket, "key": key, "reason": f"issue_id={iid} not in MySQL"})
            except ValueError:
                pass

    all_orphans = orphan_pages_objs + orphan_orig_objs
    print(f"Total objects in {pages_bucket}: {len(pages_objects)} (orphans: {len(orphan_pages_objs)})")
    print(f"Total objects in {orig_bucket}: {len(orig_objects)} (orphans: {len(orphan_orig_objs)})")
    for item in all_orphans:
        print(f"  [ORPHAN] {item['bucket']}/{item['key']} -> {item['reason']}")

    deleted_count = 0
    if delete_orphans and all_orphans:
        ans = input(f"\nType 'DELETE' to permanently remove {len(all_orphans)} orphaned objects: ").strip()
        if ans == "DELETE":
            for item in all_orphans:
                await minio_store.delete(item["bucket"], item["key"])
                deleted_count += 1
            print(f"Deleted {deleted_count} orphaned objects.")
        else:
            print("Aborted deletion.")

    return {
        "pages_bucket": pages_bucket,
        "originals_bucket": orig_bucket,
        "total_pages_objects": len(pages_objects),
        "total_originals_objects": len(orig_objects),
        "orphan_pages_objects": orphan_pages_objs,
        "orphan_originals_objects": orphan_orig_objs,
        "deleted_count": deleted_count,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Find and optionally delete orphaned MinIO objects.")
    parser.add_argument(
        "--prod",
        action="store_true",
        help="Scan configured non-test buckets (default scans isolated _test environment).",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Prompt for confirmation and delete orphaned objects.",
    )
    args = parser.parse_args()
    asyncio.run(scan_minio_orphans(use_test_env=not args.prod, delete_orphans=args.delete))


if __name__ == "__main__":
    main()
