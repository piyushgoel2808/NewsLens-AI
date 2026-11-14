"""Unit and integration tests for IntakeService and file validation."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.intake import IntakeService, compute_sha256, is_valid_pdf
from app.models.newspaper import Newspaper

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class TestIntakeValidation:
    """Test PDF and ZIP validation helpers."""

    def test_compute_sha256(self) -> None:
        data = b"Sample newspaper content"
        h = compute_sha256(data)
        assert len(h) == 64
        assert h == compute_sha256(data)

    def test_is_valid_pdf_positive(self) -> None:
        pdf_path = FIXTURES_DIR / "sample_digital_frontpage.pdf"
        assert is_valid_pdf(pdf_path.read_bytes()) is True

    def test_is_valid_pdf_negative(self) -> None:
        assert is_valid_pdf(b"Not a PDF file content") is False


class TestIntakeService:
    """Test IntakeService database records and deduplication."""

    @pytest.mark.asyncio
    async def test_process_upload_single_pdf(self) -> None:
        pdf_path = FIXTURES_DIR / "sample_digital_frontpage.pdf"
        pdf_bytes = pdf_path.read_bytes()

        mock_db = AsyncMock(spec=AsyncSession)
        mock_minio = AsyncMock()

        # Configure mock DB queries
        mock_all_news = MagicMock()
        mock_all_news.scalars.return_value.all.return_value = ["The Daily Bugle"]

        mock_newspaper_res = MagicMock()
        mock_newspaper_res.scalar_one_or_none.return_value = Newspaper(id=1, name="The Daily Bugle")

        mock_issue_res = MagicMock()
        mock_issue_res.scalar_one_or_none.return_value = None

        mock_db.execute.side_effect = [mock_all_news, mock_newspaper_res, mock_issue_res]

        service = IntakeService(db=mock_db, minio=mock_minio)
        res = await service.process_upload(
            file_bytes=pdf_bytes,
            filename="frontpage.pdf",
            newspaper_name="The Daily Bugle",
            issue_date=date(1930, 5, 12),
            edition="morning",
            language="en",
        )

        assert res.total_files == 1
        assert len(res.issues_created) == 1
        assert len(res.skipped_duplicates) == 0
        assert 1 in res.compressed_contents
        assert len(res.compressed_contents[1]) < len(pdf_bytes)
        assert mock_minio.put.called
        # Verify minio was called with compressed bytes
        put_kwargs = mock_minio.put.call_args.kwargs
        assert put_kwargs["data"] == res.compressed_contents[1]

    @pytest.mark.asyncio
    async def test_process_upload_invalid_pdf_raises(self) -> None:
        mock_db = AsyncMock(spec=AsyncSession)
        mock_minio = AsyncMock()
        service = IntakeService(db=mock_db, minio=mock_minio)

        with pytest.raises(ValueError, match="not a valid PDF document"):
            await service.process_upload(
                file_bytes=b"Corrupted data stream",
                filename="corrupt.pdf",
                newspaper_name="Times",
                issue_date=date(2020, 1, 1),
            )

    @pytest.mark.asyncio
    async def test_process_upload_zip_archive(self) -> None:
        zip_path = FIXTURES_DIR / "sample_newspaper_archive.zip"
        zip_bytes = zip_path.read_bytes()

        mock_db = AsyncMock(spec=AsyncSession)
        mock_minio = AsyncMock()

        mock_all_news = MagicMock()
        mock_all_news.scalars.return_value.all.return_value = ["Archive Chronicle"]

        mock_newspaper_res = MagicMock()
        mock_newspaper_res.scalar_one_or_none.return_value = Newspaper(
            id=1, name="Archive Chronicle"
        )

        mock_issue_res1 = MagicMock()
        mock_issue_res1.scalar_one_or_none.return_value = None

        mock_issue_res2 = MagicMock()
        mock_issue_res2.scalar_one_or_none.return_value = None

        mock_db.execute.side_effect = [
            mock_all_news,
            mock_newspaper_res,
            mock_issue_res1,
            mock_newspaper_res,
            mock_issue_res2,
        ]

        service = IntakeService(db=mock_db, minio=mock_minio)
        res = await service.process_upload(
            file_bytes=zip_bytes,
            filename="archive.zip",
            newspaper_name="Archive Chronicle",
            issue_date=date(1929, 10, 24),
            edition="morning",
            language="en",
        )

        assert res.total_files == 2
        assert len(res.issues_created) == 2
        assert mock_minio.put.call_count == 2


# ---------------------------------------------------------------------------
# Phase 1.5 Regression Tests: Upload limits, 35.28 MB HT demo PDF, ZIP checks
# ---------------------------------------------------------------------------
class TestPhase1UploadAndZipLimits:
    """Regression tests for audit #8 upload size limits and ZIP bomb/traversal checks."""

    @pytest.mark.asyncio
    async def test_upload_rejects_oversized_payload_with_413_and_allows_35mb_demo_ht_pdf(self) -> None:
        """Verify upload > max_upload_size_mb returns 413, while real 35.28 MB HT PDF passes default >=100 MB limit."""
        from unittest.mock import patch
        from httpx import ASGITransport, AsyncClient
        from app.api.main import create_app
        from app.core.config import get_settings
        from app.models.base import get_db

        settings = get_settings()
        assert settings.max_upload_size_mb >= 100

        app = create_app()
        mock_db = AsyncMock(spec=AsyncSession)
        mock_all_news = MagicMock()
        mock_all_news.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_all_news

        async def _override_db():
            yield mock_db

        app.dependency_overrides[get_db] = _override_db
        transport = ASGITransport(app=app)

        # 1. Synthetic oversized upload (e.g. 2 MB when max_upload_size_mb is patched to 1 MB) -> 413
        oversized_bytes = b"%PDF-1.4\n" + (b"A" * (2 * 1024 * 1024))
        with patch.object(settings, "max_upload_size_mb", 1):
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/ingest/upload",
                    files={"file": ("oversized.pdf", oversized_bytes, "application/pdf")},
                    data={"sync_processing": "false"},
                )
                assert resp.status_code == 413, f"Expected 413 for oversized upload, got {resp.status_code}: {resp.text}"

                prev_resp = await client.post(
                    "/api/ingest/inspect-preview",
                    files={"file": ("oversized.pdf", oversized_bytes, "application/pdf")},
                )
                assert prev_resp.status_code == 413

        # 2. Real 35.28 MB Hindustan Times_Delhi_20261110.pdf passes under default max_upload_size_mb (>= 100 MB)
        demo_ht_path = Path(__file__).resolve().parents[3] / "Newspaper demo" / "Hindustan Times_Delhi_20261110.pdf"
        assert demo_ht_path.exists(), f"Missing demo PDF at {demo_ht_path}"
        ht_bytes = demo_ht_path.read_bytes()
        assert len(ht_bytes) > 35 * 1024 * 1024

        with patch(
            "app.ingestion.metadata.extract_newspaper_and_date_consensus",
            return_value=("Hindustan Times", date(2026, 11, 10), {"date_votes": {}}),
        ):
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                ok_resp = await client.post(
                    "/api/ingest/inspect-preview",
                    files={"file": ("Hindustan Times_Delhi_20261110.pdf", ht_bytes, "application/pdf")},
                )
                assert ok_resp.status_code == 200, f"35.28 MB demo PDF rejected: {ok_resp.status_code} {ok_resp.text}"
                assert ok_resp.json()["detected_newspaper"] == "Hindustan Times"

        app.dependency_overrides.clear()

    @pytest.mark.asyncio
    async def test_zip_with_path_traversal_entry_is_rejected(self) -> None:
        """Verify ZIP archive containing ../evil.pdf is rejected before extraction."""
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("../evil.pdf", b"%PDF-1.4\n%evil")
        zip_bytes = buf.getvalue()

        mock_db = AsyncMock(spec=AsyncSession)
        mock_all_news = MagicMock()
        mock_all_news.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_all_news
        mock_minio = AsyncMock()
        mock_qdrant = MagicMock()
        service = IntakeService(db=mock_db, minio=mock_minio, qdrant=mock_qdrant)

        with pytest.raises(ValueError, match="traversal|unsafe|Invalid ZIP entry"):
            await service.process_upload(
                file_bytes=zip_bytes,
                filename="traversal.zip",
                newspaper_name="Times",
                issue_date=date(2026, 11, 10),
            )

    @pytest.mark.asyncio
    async def test_zip_exceeding_uncompressed_size_or_file_count_limit_is_rejected(self) -> None:
        """Verify small compressed ZIP expanding above max_zip_uncompressed_mb is rejected before z.read()."""
        import io
        import zipfile
        from unittest.mock import patch
        from app.core.config import get_settings

        # Highly compressible 3 MB payload (compresses to ~3 KB in ZIP)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("bomb.pdf", b"%PDF-1.4\n" + (b"0" * (3 * 1024 * 1024)))
        zip_bytes = buf.getvalue()
        assert len(zip_bytes) < 50 * 1024  # under 50 KB compressed

        mock_db = AsyncMock(spec=AsyncSession)
        mock_all_news = MagicMock()
        mock_all_news.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_all_news
        mock_minio = AsyncMock()
        mock_qdrant = MagicMock()
        settings = get_settings()
        service = IntakeService(db=mock_db, minio=mock_minio, qdrant=mock_qdrant)

        with patch.object(settings, "max_zip_uncompressed_mb", 1, create=True):
            with pytest.raises(ValueError, match="uncompressed|limit|size"):
                await service.process_upload(
                    file_bytes=zip_bytes,
                    filename="bomb.zip",
                    newspaper_name="Times",
                    issue_date=date(2026, 11, 10),
                )
