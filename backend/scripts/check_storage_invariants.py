#!/usr/bin/env python3
"""CLI utility to verify storage invariants across MySQL, Qdrant, and MinIO."""

import argparse
import asyncio
import sys
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.newspaper import Issue
from app.storage.invariants import InvariantReport, verify_storage_invariants
from app.storage.minio_store import MinioStore
from app.storage.qdrant_store import QdrantStore


async def run_check(issue_id: int | None, check_all: bool) -> int:
    settings = get_settings()
    qdrant = QdrantStore(settings=settings.qdrant)
    minio = MinioStore(settings=settings.minio)

    reports: list[InvariantReport] = []

    engine = create_async_engine(settings.database.async_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with session_factory() as db:
            if check_all:
                issues_res = await db.execute(select(Issue.id).order_by(Issue.id))
                target_ids = list(issues_res.scalars().all())
                if not target_ids:
                    print("No issues found in database.")
                    return 0
            elif issue_id is not None:
                target_ids = [issue_id]
            else:
                print("Error: Specify --issue-id N or --all")
                return 2

            print(f"Checking storage invariants for {len(target_ids)} issue(s)...")
            for i_id in target_ids:
                rep = await verify_storage_invariants(db, qdrant, minio, i_id)
                reports.append(rep)
                status = "PASSED" if rep.is_valid else "FAILED"
                print(
                    f"Issue {i_id:4d}: {status} | Articles: {rep.articles_checked:3d} "
                    f"(Ed: {rep.editorial_articles:3d}, Ad: {rep.ad_articles:2d}) | "
                    f"Chunks: {rep.chunks_checked:4d} | Qdrant: {rep.qdrant_points_checked:4d} | "
                    f"Photos: {rep.photos_checked:3d} | Tables: {rep.tables_checked:2d}"
                )
                if not rep.is_valid:
                    for v in rep.violations:
                        print(f"  - VIOLATION: {v}")
    finally:
        await engine.dispose()

    total_failed = sum(1 for r in reports if not r.is_valid)
    print("\nSummary:")
    print(f"Total checked: {len(reports)}, Passed: {len(reports) - total_failed}, Failed: {total_failed}")
    return 1 if total_failed > 0 else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify storage invariants across MySQL, Qdrant, and MinIO")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--issue-id", type=int, help="Single Issue ID to inspect")
    group.add_argument("--all", action="store_true", help="Check all issues in the database")

    args = parser.parse_args()
    code = asyncio.run(run_check(args.issue_id, args.all))
    sys.exit(code)


if __name__ == "__main__":
    main()
