"""Domain object and synthetic broadsheet PDF factories for NewsLens-AI tests_v2."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import pymupdf

from app.ingestion.detector import DigitalTextBlock
from app.ingestion.layout.analyzer import BlockType, LayoutElement
from app.retrieval.hybrid_search import HybridSearchResult


def make_synthetic_broadsheet_pdf(
    pages_spec: list[dict[str, Any]] | None = None,
    masthead: str = "THE PIONEER | NEW DELHI | TUESDAY, 10 NOVEMBER 2026",
) -> bytes:
    """Create a realistic multi-column digital broadsheet PDF in memory using PyMuPDF."""
    doc = pymupdf.open()
    specs = pages_spec or [
        {
            "header": masthead,
            "headline": "RBI Holds Benchmark Repo Rate Steady Amid Global Uncertainty",
            "body": (
                "NEW DELHI: The Reserve Bank of India on Tuesday decided to keep the policy repo rate "
                "unchanged at 6.50 percent while maintaining a neutral monetary policy stance to anchor inflation."
            ),
            "footer": "Printed and published at The Indian Express (P) Ltd., New Delhi.",
        }
    ]
    for idx, spec in enumerate(specs, start=1):
        page = doc.new_page(width=600, height=840)
        header_line = spec.get("header", f"{masthead} | PAGE {idx}")
        if header_line:
            page.insert_text(pymupdf.Point(36, 28), header_line, fontsize=9)
        headline = spec.get("headline", "")
        if headline:
            page.insert_text(pymupdf.Point(36, 95), headline, fontsize=16)
        body = spec.get("body", "")
        if body:
            page.insert_textbox(pymupdf.Rect(36, 115, 290, 500), body, fontsize=10)
        col2_headline = spec.get("col2_headline", "")
        if col2_headline:
            page.insert_text(pymupdf.Point(310, 95), col2_headline, fontsize=15)
        col2_body = spec.get("col2_body", "")
        if col2_body:
            page.insert_textbox(pymupdf.Rect(310, 115, 564, 500), col2_body, fontsize=10)
        if spec.get("include_photo", True):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 160, 120), False)
            pix.clear_with(180)
            page.insert_image(pymupdf.Rect(36, 520, 260, 680), pixmap=pix)
        footer = spec.get("footer", "")
        if footer:
            page.insert_text(pymupdf.Point(36, 815), footer, fontsize=8)
    pdf_bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


def make_zip_archive(entries: dict[str, bytes]) -> bytes:
    """Build an in-memory ZIP archive from a mapping of archive path -> raw bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in entries.items():
            zf.writestr(arcname, content)
    return buf.getvalue()


def make_digital_block(
    block_id: int,
    text: str,
    bbox: tuple[float, float, float, float] = (40.0, 100.0, 280.0, 160.0),
    mean_font_size: float = 10.5,
    is_bold: bool = False,
) -> DigitalTextBlock:
    """Create a DigitalTextBlock with sensible defaults."""
    return DigitalTextBlock(
        block_id=block_id,
        text=text,
        bbox=bbox,
        lines=[text],
        mean_font_size=mean_font_size,
        is_bold=is_bold,
    )


def make_layout_element(
    element_id: int,
    block_type: BlockType,
    text: str,
    bbox: tuple[float, float, float, float] = (40.0, 100.0, 280.0, 160.0),
    confidence: float = 0.95,
    font_size: float = 11.0,
) -> LayoutElement:
    """Create a LayoutElement for segmentation and classification tests."""
    return LayoutElement(
        element_id=element_id,
        bbox=bbox,
        text=text,
        block_type=block_type,
        font_size=font_size,
        confidence=confidence,
    )


def make_search_result(
    article_id: int = 1,
    issue_id: int = 10,
    newspaper_name: str = "The Pioneer",
    issue_date: str = "2026-11-10",
    headline: str = "Green Hydrogen Grid Expansion",
    snippet: str = "India expanded green hydrogen electrolyzer capacity by 1,500 MW across three states.",
    pages: list[int] | None = None,
    section: str = "Economy",
    article_type: str = "news",
    rrf_score: float = 0.88,
    vector_rank: int | None = 1,
    keyword_rank: int | None = 1,
) -> HybridSearchResult:
    """Create a HybridSearchResult for retrieval, filtering, and agent synthesis tests."""
    return HybridSearchResult(
        article_id=article_id,
        issue_id=issue_id,
        newspaper_name=newspaper_name,
        issue_date=issue_date,
        headline=headline,
        subheadline=None,
        byline_author="Staff Reporter",
        section=section,
        article_type=article_type,
        prominence_score=0.85,
        rrf_score=rrf_score,
        vector_rank=vector_rank,
        keyword_rank=keyword_rank,
        snippet=snippet,
        pages=pages if pages is not None else [1],
        word_count=len(snippet.split()),
    )
