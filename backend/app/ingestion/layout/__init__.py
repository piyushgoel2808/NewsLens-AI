"""Newspaper Layout Analysis & Story Continuity Subpackage.

Unifies:
1. Spatial 2D column reading order resolution and multi-column bounding box extraction.
2. Rule-based & VLM-driven article boundary segmentation.
3. Cross-page jump stitching and multi-page article continuation assembly.
4. Centralized wire agency, syndication, and dateline token classification.
"""

from __future__ import annotations

from app.ingestion.layout.analyzer import (
    BlockType,
    LayoutAnalyzer,
    LayoutElement,
    OrderedReadingBlock,
    PageLayoutResult,
    ReadingOrderResolver,
)
from app.ingestion.layout.segmenter import (
    JUMP_IN_REGEX,
    JUMP_OUT_REGEX,
    TEASER_REGEX,
    ArticleSegmenter,
    AssembledArticle,
    CrossPageAssembler,
    PageBBoxMapping,
    SegmentedArticle,
    debundle_shorts_article,
)
from app.ingestion.layout.slugs import (
    DATELINE_CITIES,
    HEADLINE_ACTION_VERBS,
    SECTION_HEADER_BLACKLIST,
    STANDALONE_PAGE_BADGE_RE,
    STANDALONE_SECTION_LABEL_RE,
    SYNDICATION_SLUGS,
    WIRE_AGENCIES,
    clean_ocr_text_artifacts,
    extract_kicker_and_clean_headline,
    extract_section_banner,
    extract_section_from_kicker,
    is_brief_section_header,
    is_garbled_ocr_noise,
    is_numbered_feature_subhead,
    is_numeric_stat_box,
    is_pullquote_author_block,
    is_syndication_or_agency_slug,
    is_toc_index_block,
    is_valid_brief_headline_candidate,
    is_valid_headline_candidate,
    normalize_kerned_text,
    starts_with_dateline,
)

__all__ = [
    "ArticleSegmenter",
    "AssembledArticle",
    "BlockType",
    "CrossPageAssembler",
    "DATELINE_CITIES",
    "HEADLINE_ACTION_VERBS",
    "JUMP_IN_REGEX",
    "JUMP_OUT_REGEX",
    "LayoutAnalyzer",
    "LayoutElement",
    "OrderedReadingBlock",
    "PageBBoxMapping",
    "PageLayoutResult",
    "ReadingOrderResolver",
    "SECTION_HEADER_BLACKLIST",
    "STANDALONE_PAGE_BADGE_RE",
    "STANDALONE_SECTION_LABEL_RE",
    "SYNDICATION_SLUGS",
    "SegmentedArticle",
    "TEASER_REGEX",
    "WIRE_AGENCIES",
    "clean_ocr_text_artifacts",
    "debundle_shorts_article",
    "extract_kicker_and_clean_headline",
    "extract_section_banner",
    "extract_section_from_kicker",
    "is_brief_section_header",
    "is_garbled_ocr_noise",
    "is_numbered_feature_subhead",
    "is_numeric_stat_box",
    "is_pullquote_author_block",
    "is_syndication_or_agency_slug",
    "is_toc_index_block",
    "is_valid_brief_headline_candidate",
    "is_valid_headline_candidate",
    "normalize_kerned_text",
    "starts_with_dateline",
]
