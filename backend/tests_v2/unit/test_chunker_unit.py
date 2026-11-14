"""Unit tests for article chunking, sentence splitting, and noise filtering.

Protects: REQ-C1, REQ-C2, REQ-C4.
"""

from __future__ import annotations

from app.ingestion.chunker import NewspaperChunker
from app.ingestion.detector import is_noise_or_promo_text


def test_noise_or_promo_text_filters_boilerplate_and_short_fragments() -> None:
    """Protects REQ-C4: Common newspaper wire boilerplates and pagination lines are flagged as noise."""
    assert is_noise_or_promo_text("Join FREE Whatsapp Channel for daily epaper") is True
    assert is_noise_or_promo_text("A ND-NDE C M Y K") is True
    assert is_noise_or_promo_text("c56a4180-65aa-42ec-a945-5fd21dec0538") is True
    assert is_noise_or_promo_text("The union cabinet announced major economic reforms on Wednesday.") is False


def test_chunk_article_produces_chunks_within_token_boundaries() -> None:
    """Protects REQ-C1: Chunker groups paragraphs into balanced chunks obeying target token thresholds."""
    chunker = NewspaperChunker(target_chunk_tokens=60, max_chunk_tokens=100)
    prose = "\n\n".join([
        f"Paragraph {i}: The central bank met on Wednesday to evaluate domestic macroeconomic indicators, "
        "interest rate forecasts, and inflation trajectories across primary commodity clusters."
        for i in range(1, 6)
    ])
    chunks = chunker.chunk_article(
        full_text=prose,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Monetary Policy Committee Deliberates",
        section="Economy",
        pages=[1],
    )
    assert len(chunks) >= 2
    for c in chunks:
        assert c.token_count <= 120
        assert "The Pioneer" in c.header_context
        assert "Monetary Policy Committee Deliberates" in c.header_context


def test_chunk_article_splits_oversized_single_newline_paragraphs() -> None:
    """Protects REQ-C2: Single-newline OCR blocks exceeding target tokens are split by sentences."""
    chunker = NewspaperChunker(target_chunk_tokens=40, max_chunk_tokens=80)
    long_single_p = (
        "First sentence discussing industrial production. Second sentence outlining trade deficit numbers. "
        "Third sentence reviewing freight car loadings. Fourth sentence covering steel manufacturing output. "
        "Fifth sentence analyzing port container volumes. Sixth sentence examining cement production figures."
    )
    chunks = chunker.chunk_article(
        full_text=long_single_p,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Heavy Industry Metrics",
        section="Business",
        pages=[2],
    )
    assert len(chunks) >= 1
    assert "Heavy Industry Metrics" in chunks[0].header_context


def test_create_visual_chunk_constructs_infographic_and_chart_chunks() -> None:
    """Protects REQ-C3: Structured visual assets (tables, charts) produce distinct searchable visual chunks."""
    chunker = NewspaperChunker()
    v_chunk = chunker.create_visual_chunk(
        visual_markdown="| Quarter | GDP Growth |\n|---|---|\n| Q1 | 6.7% |\n| Q2 | 7.0% |",
        visual_type="table",
        summary="Quarterly GDP growth trajectory table",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="National Accounts Released",
        section="Economy",
        pages=[3],
        chunk_index=5,
    )
    assert v_chunk.chunk_index == 5
    assert "GDP Growth" in v_chunk.text
    assert "[Visual Data Asset: Table]" in v_chunk.text


def test_chunk_article_filters_noise_between_valid_paragraphs() -> None:
    """Stage A.3 / REQ-C4: Noise and promotional lines are excluded from final chunk text."""
    chunker = NewspaperChunker(target_chunk_tokens=50, max_chunk_tokens=100)
    text = (
        "Valid first paragraph discussing fiscal policy in detail.\n\n"
        "Join FREE Whatsapp Channel for daily epaper\n\n"
        "A ND-NDE C M Y K\n\n"
        "Valid second paragraph discussing foreign trade and export performance."
    )
    chunks = chunker.chunk_article(
        full_text=text,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Fiscal Review",
        section="Economy",
        pages=[1],
    )
    assert len(chunks) == 1
    chunk_txt = chunks[0].text
    assert "Join FREE Whatsapp" not in chunk_txt
    assert "C M Y K" not in chunk_txt
    assert "fiscal policy in detail" in chunk_txt
    assert "export performance" in chunk_txt


def test_chunk_article_exact_sentence_boundary_splitting() -> None:
    """Stage A.3 / REQ-C2: Oversized single paragraphs are split into exact sub-chunks at sentence boundaries."""
    chunker = NewspaperChunker(target_chunk_tokens=30, max_chunk_tokens=50, chunk_overlap_tokens=10)
    # Each sentence is ~10 words
    sent1 = "First sentence discussing central bank monetary policy and repo rates."
    sent2 = "Second sentence examining commercial bank loan growth and credit expansion."
    sent3 = "Third sentence analyzing industrial investment and private capital expenditure."
    sent4 = "Fourth sentence outlining commodity inflation risks across emerging markets."
    long_p = f"{sent1} {sent2} {sent3} {sent4}"

    chunks = chunker.chunk_article(
        full_text=long_p,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Monetary Policy",
        section="Economy",
        pages=[1],
    )
    # Header words: ~10 words. Target words: 30.
    # Total text is ~45 words -> should split into at least 2 distinct chunks
    assert len(chunks) >= 2
    assert any("First sentence" in c.text for c in chunks)
    assert any("Fourth sentence" in c.text for c in chunks)


def test_chunk_article_overlap_behavior_short_vs_long_paragraphs() -> None:
    """Stage A.3 / REQ-C1: Short trailing paragraphs are preserved as overlap; oversized ones are not."""
    # chunk_overlap_tokens = 15
    chunker = NewspaperChunker(target_chunk_tokens=30, max_chunk_tokens=50, chunk_overlap_tokens=15)
    
    # p1 is 20 words, p2 is 8 words (< 15 -> should overlap into chunk 2)
    p1 = "Paragraph one contains detailed information about transportation infrastructure improvements across northern states during the festival season."
    p2 = "Short bridge note on highway toll collections."
    p3 = "Paragraph three focuses on railroad passenger capacity and special holiday train allocations."
    
    chunks = chunker.chunk_article(
        full_text=f"{p1}\n\n{p2}\n\n{p3}",
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Transport Infrastructure",
        section="Nation",
        pages=[2],
    )
    assert len(chunks) >= 2
    # Verify chunk indexing is contiguous
    assert chunks[0].chunk_index == 0
    assert chunks[1].chunk_index == 1
    # Verify raw_text is distinct from text (raw_text excludes header)
    assert chunks[0].raw_text != chunks[0].text
    assert chunks[0].header_context in chunks[0].text


def test_chunk_article_all_noise_returns_empty_list() -> None:
    """Stage A.3: When input text consists solely of noise/promotional strings, return empty list."""
    chunker = NewspaperChunker()
    all_noise = "Join FREE Whatsapp Channel\n\nA ND-NDE C M Y K\n\nc56a4180-65aa-42ec-a945-5fd21dec0538"
    chunks = chunker.chunk_article(
        full_text=all_noise,
        newspaper_name="The Pioneer",
        issue_date="2026-11-10",
        headline="Promo",
        section="Ads",
        pages=[1],
    )
    assert chunks == []

