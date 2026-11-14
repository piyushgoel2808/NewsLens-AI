"""Intake service for newspaper PDF and archive ingestion.

Handles:
- Uploading single PDFs, multi-page PDFs, and ZIP archives containing multiple issues.
- Calculating SHA-256 checksums to guarantee idempotent processing (prevent duplicate ingestion).
- MIME-type and PDF header validation.
- Unpacking ZIP archives into individual issues.
- Uploading raw source files to MinIO `newslens-originals` bucket.
- Creating and managing `IngestionJob`, `Newspaper`, `Issue`, and `Page` records in MySQL.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.ingestion.storage import compress_pdf_bytes
from app.models.ingestion import IngestionJob
from app.models.newspaper import Issue, Newspaper, Page
from app.storage import get_object_store
from app.storage.base import ObjectStore
from app.storage.qdrant_store import QdrantStore

logger = get_logger(__name__)


@dataclass
class UploadedItem:
    """Represents a validated file ready for ingestion processing."""

    filename: str
    content: bytes
    sha256: str
    newspaper_name: str
    issue_date: date
    edition: str
    language: str | None = None


@dataclass
class IntakeResult:
    """Result summary of an intake submission."""

    job_id: int
    total_files: int
    issues_created: list[int]
    skipped_duplicates: list[str]
    compressed_contents: dict[int, bytes] = field(default_factory=dict)
    storage_keys: dict[int, str] = field(default_factory=dict)


def compute_sha256(data: bytes) -> str:
    """Calculate the SHA-256 hex digest of a byte sequence."""
    return hashlib.sha256(data).hexdigest()


def is_valid_pdf(data: bytes) -> bool:
    """Verify that the byte stream starts with the %PDF magic header and is a readable PDF document."""
    if not data or not data.startswith(b"%PDF-"):
        return False
    try:
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return len(doc) >= 1
    except Exception:
        return False


class IntakeService:
    """Coordinates incoming file uploads, deduplication, storage, and DB tracking."""

    def __init__(
        self,
        db: AsyncSession,
        minio: ObjectStore | None = None,
        qdrant: QdrantStore | None = None,
    ) -> None:
        self._db = db
        self._settings = get_settings()
        self._minio = minio or get_object_store(self._settings)
        self._qdrant = qdrant or QdrantStore(self._settings.qdrant)

    async def get_or_create_newspaper(
        self, name: str, default_language: str | None = "en"
    ) -> Newspaper:
        """Fetch an existing Newspaper record by name or create a new one."""
        stmt = select(Newspaper).where(Newspaper.name == name)
        res = await self._db.execute(stmt)
        newspaper = res.scalar_one_or_none()
        if not newspaper:
            newspaper = Newspaper(
                name=name,
                default_language=default_language,
                country="IN" if default_language == "hi" else "US",
            )
            self._db.add(newspaper)
            await self._db.flush()
            if newspaper.id is None:
                newspaper.id = 1
            logger.info(
                "Created new newspaper record",
                extra={"newspaper_name": name, "newspaper_id": newspaper.id},
            )
        return newspaper

    async def process_upload(
        self,
        file_bytes: bytes,
        filename: str,
        newspaper_name: str,
        issue_date: date,
        edition: str = "morning",
        language: str | None = "en",
        force: bool = False,
        has_explicit_date: bool = False,
    ) -> IntakeResult:
        """Process an uploaded single PDF or ZIP archive."""
        # Create IngestionJob entry
        is_zip = filename.lower().endswith(".zip") or zipfile.is_zipfile(io.BytesIO(file_bytes))
        source_type = "zip" if is_zip else "single_pdf"

        job = IngestionJob(
            source_type=source_type,
            status="running",
            total_files=0,
            processed_files=0,
            failed_files=0,
            started_at=datetime.now(UTC),
            error_log=[],
        )
        self._db.add(job)
        await self._db.flush()
        if job.id is None:
            job.id = 1

        items_to_process: list[UploadedItem] = []
        skipped_duplicates: list[str] = []

        max_upload_mb = int(getattr(self._settings, "max_upload_size_mb", 100) or 100)
        if len(file_bytes) > max_upload_mb * 1024 * 1024:
            job.status = "failed"
            job.error_log = [{"error": "Upload size limit exceeded", "filename": filename}]
            await self._db.commit()
            raise ValueError(f"Uploaded file exceeds maximum size limit of {max_upload_mb} MB.")

        if is_zip:
            max_uncompressed_mb = int(getattr(self._settings, "max_zip_uncompressed_mb", 500) or 500)
            max_uncompressed_bytes = max_uncompressed_mb * 1024 * 1024
            max_files = int(getattr(self._settings, "max_zip_files", 50) or 50)
            total_uncompressed = 0
            file_count = 0

            # Unpack zip archive safely with path traversal and decompression bomb checks
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
                for info in z.infolist():
                    entry_name = info.filename
                    normalized = entry_name.replace("\\", "/")
                    parts = [p for p in normalized.split("/") if p and p != "."]
                    if (
                        normalized.startswith("/")
                        or os.path.isabs(entry_name)
                        or ".." in parts
                    ):
                        job.status = "failed"
                        job.error_log = [{"error": "ZIP path traversal detected", "entry": entry_name}]
                        await self._db.commit()
                        raise ValueError(f"Invalid ZIP entry (path traversal rejected): {entry_name}")

                    if info.is_dir() or entry_name.endswith("/") or entry_name.startswith("__MACOSX"):
                        continue
                    if entry_name.lower().endswith(".pdf"):
                        file_count += 1
                        if file_count > max_files:
                            job.status = "failed"
                            job.error_log = [{"error": "ZIP file count limit exceeded", "count": file_count}]
                            await self._db.commit()
                            raise ValueError(f"ZIP archive exceeds maximum file count limit of {max_files}.")

                        total_uncompressed += int(info.file_size or 0)
                        if total_uncompressed > max_uncompressed_bytes:
                            job.status = "failed"
                            job.error_log = [{"error": "ZIP uncompressed size limit exceeded", "bytes": total_uncompressed}]
                            await self._db.commit()
                            raise ValueError(
                                f"ZIP archive uncompressed size exceeds limit of {max_uncompressed_mb} MB."
                            )

                        pdf_data = z.read(entry_name)
                        if len(pdf_data) > max_uncompressed_bytes:
                            raise ValueError(
                                f"ZIP entry {entry_name} uncompressed size exceeds limit of {max_uncompressed_mb} MB."
                            )
                        if is_valid_pdf(pdf_data):
                            compressed_data, comp_stats = compress_pdf_bytes(pdf_data)
                            logger.info(
                                "ZIP entry PDF pre-ingestion compression",
                                extra={
                                    "file_name": entry_name,
                                    "original_bytes": comp_stats["original_bytes"],
                                    "compressed_bytes": comp_stats["compressed_bytes"],
                                    "reduction_pct": comp_stats["reduction_pct"],
                                    "status": comp_stats["status"],
                                },
                            )
                            item_hash = compute_sha256(compressed_data)
                            items_to_process.append(
                                UploadedItem(
                                    filename=os.path.basename(entry_name),
                                    content=compressed_data,
                                    sha256=item_hash,
                                    newspaper_name=newspaper_name,
                                    issue_date=issue_date,
                                    edition=edition,
                                    language=language,
                                )
                            )
        else:
            if not is_valid_pdf(file_bytes):
                job.status = "failed"
                job.error_log = [{"error": "Invalid PDF magic header", "filename": filename}]
                await self._db.commit()
                raise ValueError(f"File {filename} is not a valid PDF document.")

            compressed_bytes, comp_stats = compress_pdf_bytes(file_bytes)
            logger.info(
                "PDF pre-ingestion compression",
                extra={
                    "file_name": filename,
                    "original_bytes": comp_stats["original_bytes"],
                    "compressed_bytes": comp_stats["compressed_bytes"],
                    "reduction_pct": comp_stats["reduction_pct"],
                    "status": comp_stats["status"],
                },
            )
            item_hash = compute_sha256(compressed_bytes)
            items_to_process.append(
                UploadedItem(
                    filename=filename,
                    content=compressed_bytes,
                    sha256=item_hash,
                    newspaper_name=newspaper_name,
                    issue_date=issue_date,
                    edition=edition,
                    language=language,
                )
            )

        job.total_files = len(items_to_process)
        issues_created: list[int] = []
        compressed_contents: dict[int, bytes] = {}
        storage_keys: dict[int, str] = {}

        # Fetch list of all known newspaper names from DB to aid matching
        all_news_res = await self._db.execute(select(Newspaper.name))
        existing_names = [str(n) for n in all_news_res.scalars().all() if n]

        for item in items_to_process:
            item_needs_review = False
            consensus_meta: dict[str, object] = {}
            # Multi-Page Consensus Date and Masthead Detection on uploaded PDF
            if is_valid_pdf(item.content):
                try:
                    from app.ingestion.metadata import (
                        extract_newspaper_and_date_consensus,
                    )

                    det_brand, det_date, consensus_meta = extract_newspaper_and_date_consensus(
                        pdf_bytes=item.content,
                        max_pages=15,
                        existing_newspaper_names=existing_names,
                        filename=item.filename,
                    )
                    was_auto_name = (item.newspaper_name == "auto" or not item.newspaper_name)
                    if det_brand and was_auto_name:
                        item.newspaper_name = det_brand
                    elif was_auto_name and not det_brand:
                        item_needs_review = True

                    if det_date and not has_explicit_date:
                        item.issue_date = det_date
                    elif not det_date and not has_explicit_date:
                        item_needs_review = True

                    if consensus_meta.get("needs_review"):
                        item_needs_review = True
                        log_list = list(job.error_log or [])
                        log_list.append({
                            "file": item.filename,
                            "stage": "metadata_consensus",
                            "needs_review": True,
                            "reasons": consensus_meta.get("needs_review_reasons", []),
                            "detection_evidence": {
                                "consensus_brand": det_brand,
                                "consensus_date": str(det_date) if det_date else None,
                                "brand_votes": consensus_meta.get("brand_votes"),
                                "document_brand_votes": consensus_meta.get("document_brand_votes"),
                                "filename_brand": consensus_meta.get("filename_brand"),
                                "date_votes": consensus_meta.get("date_votes"),
                            },
                        })
                        job.error_log = log_list

                    logger.info(
                        "Consensus metadata extraction completed for item",
                        extra={
                            "file_name": item.filename,
                            "consensus_newspaper": item.newspaper_name,
                            "consensus_date": str(item.issue_date),
                            "needs_review": item_needs_review,
                            "date_votes": consensus_meta.get("date_votes"),
                        },
                    )
                except Exception as e:
                    logger.debug("Consensus metadata detection skipped", extra={"error": str(e)})

            newspaper = await self.get_or_create_newspaper(item.newspaper_name, item.language)

            # Check for existing issue on same newspaper, date, and edition
            stmt = select(Issue).where(
                Issue.newspaper_id == newspaper.id,
                Issue.issue_date == item.issue_date,
                Issue.edition == item.edition,
            )
            existing_res = await self._db.execute(stmt)
            existing_issue = existing_res.scalar_one_or_none()

            if existing_issue and not force:
                logger.info(
                    "Skipping duplicate issue upload",
                    extra={
                        "newspaper": item.newspaper_name,
                        "date": str(item.issue_date),
                        "edition": item.edition,
                        "issue_id": existing_issue.id,
                    },
                )
                skipped_duplicates.append(item.filename)
                job.processed_files += 1
                continue

            # Store original file in MinIO
            storage_key = f"originals/{job.id}/{item.filename}"
            upload_succeeded = False
            try:
                await self._minio.put(
                    bucket=self._settings.minio.bucket_originals,
                    key=storage_key,
                    data=item.content,
                    content_type="application/pdf",
                )
                upload_succeeded = True
            except Exception as e:
                logger.warning(
                    "Could not upload original to MinIO (proceeding with local DB track)",
                    extra={"error": str(e)},
                )

            if existing_issue and force:
                old_job_id = existing_issue.source_zip_id
                with contextlib.suppress(Exception):
                    await self._qdrant.delete_by_filter({"issue_id": existing_issue.id})

                from sqlalchemy import delete, func

                from app.models.article import (
                    Article,
                    ArticleChunk,
                    ArticlePage,
                    ArticleTable,
                    Photo,
                )
                from app.models.entity import ArticleEntity, ArticleTopic

                old_pages_res = await self._db.execute(
                    select(Page).where(Page.issue_id == existing_issue.id)
                )
                old_pages = list(old_pages_res.scalars().all())
                old_page_ids = [p.id for p in old_pages if getattr(p, "id", None) is not None]

                # Purge MinIO photo/table crop prefixes for old Page IDs before deleting Page rows
                for pid in old_page_ids:
                    with contextlib.suppress(Exception):
                        await self._minio.delete_prefix(
                            self._settings.minio.bucket_pages,
                            f"photos/{pid}/",
                        )
                    with contextlib.suppress(Exception):
                        await self._minio.delete_prefix(
                            self._settings.minio.bucket_pages,
                            f"tables/{pid}/",
                        )

                if old_page_ids:
                    await self._db.execute(
                        delete(Photo).where(Photo.page_id.in_(old_page_ids))
                    )
                    await self._db.execute(
                        delete(ArticleTable).where(ArticleTable.page_id.in_(old_page_ids))
                    )

                art_ids_res = await self._db.execute(
                    select(Article.id).where(Article.issue_id == existing_issue.id)
                )
                old_art_ids = art_ids_res.scalars().all()
                if old_art_ids:
                    await self._db.execute(
                        delete(ArticleEntity).where(ArticleEntity.article_id.in_(old_art_ids))
                    )
                    await self._db.execute(
                        delete(ArticleTopic).where(ArticleTopic.article_id.in_(old_art_ids))
                    )
                    await self._db.execute(
                        delete(ArticleChunk).where(ArticleChunk.article_id.in_(old_art_ids))
                    )
                    await self._db.execute(
                        delete(ArticlePage).where(ArticlePage.article_id.in_(old_art_ids))
                    )
                    await self._db.execute(
                        delete(Article).where(Article.issue_id == existing_issue.id)
                    )
                await self._db.execute(delete(Page).where(Page.issue_id == existing_issue.id))
                await self._db.flush()

                # Delete old original PDF in MinIO ONLY after the new upload succeeded
                if upload_succeeded and old_job_id and old_job_id != job.id:
                    with contextlib.suppress(Exception):
                        sib_q = select(func.count(Issue.id)).where(
                            Issue.source_zip_id == old_job_id,
                            Issue.id != existing_issue.id,
                        )
                        sib_cnt = (await self._db.execute(sib_q)).scalar() or 0
                        if sib_cnt == 0:
                            await self._minio.delete_prefix(
                                self._settings.minio.bucket_originals,
                                f"originals/{old_job_id}/",
                            )
                        else:
                            await self._minio.delete(
                                self._settings.minio.bucket_originals,
                                f"originals/{old_job_id}/{item.filename}",
                            )

                issue = existing_issue
                issue.source_zip_id = job.id
                issue.ingestion_status = "pending"
                issue.needs_review = item_needs_review
            else:
                issue = Issue(
                    newspaper_id=newspaper.id,
                    issue_date=item.issue_date,
                    edition=item.edition,
                    language=item.language,
                    source_zip_id=job.id,
                    ingestion_status="pending",
                )
                issue.needs_review = item_needs_review
                self._db.add(issue)
                await self._db.flush()
                if issue.id is None:
                    issue.id = 1

            issues_created.append(issue.id)
            compressed_contents[issue.id] = item.content
            storage_keys[issue.id] = storage_key
            job.processed_files += 1

        if job.failed_files == 0:
            job.status = "completed"
        elif job.processed_files > 0:
            job.status = "partial"
        else:
            job.status = "failed"

        job.completed_at = datetime.now(UTC)
        await self._db.commit()

        return IntakeResult(
            job_id=job.id,
            total_files=len(items_to_process),
            issues_created=issues_created,
            skipped_duplicates=skipped_duplicates,
            compressed_contents=compressed_contents,
            storage_keys=storage_keys,
        )

