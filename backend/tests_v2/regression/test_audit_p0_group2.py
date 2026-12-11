"""Regression tests for NewsLens-AI Group 2 audit findings (OCR pipeline).

Covers:
- F-03: DoclingLayoutParser.parse_page_image PyMuPDF convert_to_pdf(image_bytes) TypeError crash
- F-04: DoclingLayoutParser OCREngine protocol compliance & OCRService fail-loud handling
"""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw, ImageFont

pytestmark = pytest.mark.regression


def _render_test_headline_png(text: str = "CENTRAL BANK KEEPS REPO RATE AT 6.50 PERCENT") -> bytes:
    """Render high-contrast text onto a white PNG image."""
    img = Image.new("RGB", (1100, 260), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 36)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 80), text, fill="black", font=font)
    draw.text((40, 145), "Inflation pressure moderated across northern food markets in November.", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_f03_docling_parse_page_image_extracts_text_and_rejects_invalid_bytes() -> None:
    """Protects F-03: parse_page_image wraps valid images into PDF cleanly and raises ValueError on empty/corrupt bytes."""
    from app.ingestion.parsers.docling import DoclingLayoutParser

    parser = DoclingLayoutParser(is_cloud=False)
    png_bytes = _render_test_headline_png()

    res = await parser.parse_page_image(png_bytes, page_number=1, lang="en")
    assert res.page_number == 1
    combined_text = (res.markdown_content or "") + " " + " ".join(n.text for n in res.nodes)
    assert "REPO" in combined_text.upper() or "CENTRAL BANK" in combined_text.upper(), (
        f"Expected OCR text from PNG via Docling parse_page_image, got: {combined_text!r}"
    )

    with pytest.raises(ValueError, match="Empty"):
        await parser.parse_page_image(b"")

    with pytest.raises(ValueError, match="Invalid image"):
        await parser.parse_page_image(b"corrupt-non-image-payload")


@pytest.mark.asyncio
async def test_f04_docling_implements_ocr_engine_and_ocr_service_fails_loudly() -> None:
    """Protects F-04: DoclingLayoutParser satisfies OCREngine; OCRService uses it locally and fails loudly on missing engine or empty bytes."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.ingestion.parsers.docling import DoclingLayoutParser
    from app.ingestion.parsers.ocr import OCRService
    from app.providers.base import OCREngine, ProviderError
    from app.providers.registry import ModelRegistry
    from tests_v2.fakes import InMemoryObjectStore

    parser = DoclingLayoutParser(is_cloud=False)
    assert isinstance(parser, OCREngine)

    page_obj = SimpleNamespace(id=1, raster_object_key="pages/1.png", ocr_confidence=0.0, ingestion_status="rasterized")
    fake_db = MagicMock()
    res_mock = MagicMock()
    res_mock.scalar_one_or_none.return_value = page_obj
    fake_db.execute = AsyncMock(return_value=res_mock)
    fake_db.flush = AsyncMock()

    reg = ModelRegistry.__new__(ModelRegistry)
    reg.get_provider = MagicMock(return_value=parser)  # type: ignore[method-assign]
    reg.get_provider_by_id = MagicMock(side_effect=AssertionError("Should not fall back to gemini_vision"))  # type: ignore[method-assign]

    with patch("app.providers.registry.get_registry", return_value=reg):
        svc = OCRService(db=fake_db, minio=InMemoryObjectStore())  # type: ignore[arg-type]
        assert isinstance(svc._ocr, DoclingLayoutParser)

        ocr_res = await svc.process_page_ocr(page_id=1, image_bytes=_render_test_headline_png())
        assert ocr_res.full_text.strip() != ""
        assert "REPO" in ocr_res.full_text.upper() or "CENTRAL BANK" in ocr_res.full_text.upper()
        assert page_obj.ingestion_status == "ocr_done"
        assert page_obj.ocr_confidence > 0.0

        with pytest.raises(ValueError, match="empty"):
            await svc.process_page_ocr(page_id=1, image_bytes=b"")

    broken_reg = MagicMock()
    broken_reg.get_provider.side_effect = ProviderError("No OCR configured")
    with patch("app.providers.registry.get_registry", return_value=broken_reg):
        svc_broken = OCRService(db=fake_db, minio=InMemoryObjectStore())  # type: ignore[arg-type]
        with pytest.raises(ProviderError):
            await svc_broken.process_page_ocr(page_id=1, image_bytes=_render_test_headline_png())
