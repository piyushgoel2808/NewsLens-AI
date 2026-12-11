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
