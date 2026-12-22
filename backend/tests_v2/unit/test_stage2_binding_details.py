"""Unit tests for Stage 2.3 / Audit #3: Binding details, ad exclusion, 1-to-1 caption lock, and spatial priority."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.ingestion.media_extractor import MediaExtractor
from app.ingestion.parsers.docling import DoclingLayoutParser, DoclingParsedItem, _is_ad_content
from app.ingestion.single_pass_extractor import VisualRegionResult
from app.providers.base import ExtractedPhotoData

pytestmark = pytest.mark.unit


def _make_media_extractor() -> MediaExtractor:
    return MediaExtractor(db=MagicMock(), minio=MagicMock())


def test_lexical_overlap_never_overrides_spatial_proximity_across_page() -> None:
    """Protects REQ-D1 [Stage 2.3, #3]: A photo adjacent to Article 101 must not be stolen by distant Article 102 via caption keyword matching."""
    ext = _make_media_extractor()
    envelopes = [
        (
            101,
            (60.0, 100.0, 500.0, 500.0),
            "City Metro Line Expands to Northern Suburbs",
            [(60.0, 100.0, 500.0, 500.0)],
        ),
        (
            102,
            (600.0, 1100.0, 1100.0, 1600.0),
            "Foreign Minister Signs Bilateral Trade Accord in Tokyo",
            [(600.0, 1100.0, 1100.0, 1600.0)],
        ),
    ]
    # Photo directly underneath Article 101 (20px below, 440px horizontal overlap)
    photo_box = (60.0, 520.0, 500.0, 800.0)
    # Caption mentions multiple keywords from distant Article 102
    caption = "Diplomats gather in Tokyo as bilateral trade accord talks conclude."

    bound = ext.resolve_photo_article_binding(
        photo_bbox=photo_box,
        article_envelopes=envelopes,
        caption=caption,
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert bound == 101, f"Expected adjacent article 101, but got {bound}"


def test_one_caption_binds_to_at_most_one_photo() -> None:
    """Protects REQ-D1 [Stage 2.3, #3]: When multiple pictures are near one caption, exactly one picture gets the caption."""
    parser = DoclingLayoutParser(is_cloud=False)
    items = [
        DoclingParsedItem(label="picture", text="", bbox=(100.0, 100.0, 500.0, 300.0), page_number=1),
        DoclingParsedItem(label="picture", text="", bbox=(100.0, 360.0, 500.0, 560.0), page_number=1),
        DoclingParsedItem(label="caption", text="Historic monument illuminated during evening festival.", bbox=(100.0, 310.0, 500.0, 340.0), page_number=1),
    ]
    photos = parser.extract_page_media_items(items, page_height_px=2000.0)
    assert len(photos) == 2

    # Exactly one photo gets the caption; the other gets empty string
    captions = [p.caption for p in photos if p.caption]
    assert len(captions) == 1
    assert captions[0] == "Historic monument illuminated during evening festival."
    empty_captions = [p.caption for p in photos if not p.caption]
    assert len(empty_captions) == 1


def test_docling_is_ad_content_does_not_corrupt_active_page_section() -> None:
    """Protects REQ-C1, REQ-C5 [Stage 2.3, #3]: An inline advertisement must not set active_page_section='Advertisement' for subsequent articles."""
    parser = DoclingLayoutParser(is_cloud=False)
    items = [
        DoclingParsedItem(label="section_header", text="Nation", bbox=(60.0, 80.0, 300.0, 110.0), page_number=1),
        DoclingParsedItem(label="title", text="Prime Minister Inaugurates National Health Mission", bbox=(60.0, 120.0, 500.0, 160.0), page_number=1),
        DoclingParsedItem(label="paragraph", text="NEW DELHI: The new initiative aims to expand primary healthcare clinics.", bbox=(60.0, 170.0, 500.0, 350.0), page_number=1),
        # Inline ad box
        DoclingParsedItem(label="paragraph", text="Bauma Conexpo Call to register toll free 1800-111-222 for equipment expo", bbox=(600.0, 120.0, 1100.0, 250.0), page_number=1),
        # Subsequent news article on same page
        DoclingParsedItem(label="title", text="Supreme Court Upholds Electoral Reform Legislation", bbox=(60.0, 420.0, 500.0, 460.0), page_number=1),
        DoclingParsedItem(label="paragraph", text="NEW DELHI: A five-judge constitutional bench dismissed the petitions on Tuesday.", bbox=(60.0, 470.0, 500.0, 650.0), page_number=1),
    ]
    articles = parser.assemble_articles(page_number=1, items=items, width_px=1200, height_px=1800)

    # Find the second news article
    sc_art = next((a for a in articles if "Supreme Court" in a.headline), None)
    assert sc_art is not None, "Supreme Court article should have been segmented"
    assert not sc_art.headline.startswith("[Advertisement]"), f"Headline was marked as ad: {sc_art.headline}"
    assert sc_art.section != "Advertisement", f"Section should not be Advertisement: {sc_art.section}"
    assert sc_art.section == "Nation", f"Section should retain 'Nation': {sc_art.section}"


def test_docling_normal_news_with_exhibition_keyword_not_flagged_as_ad() -> None:
    """Protects REQ-C1 [Stage 2.3, #3]: A news story mentioning 'exhibition' or 'discount' in prose is not falsely flagged as advertisement."""
    prose = "The national art exhibition at the modern gallery drew thousands of visitors on opening day."
    assert not _is_ad_content(prose), f"Normal news prose was incorrectly classified as ad: {prose}"


def test_chart_linked_to_article_via_nearby_caption() -> None:
    """Protects REQ-D1 [Stage 2.3, #3]: A data chart/infographic links to its article using nearby caption keywords."""
    ext = _make_media_extractor()
    envelopes = [
        (
            201,
            (60.0, 100.0, 520.0, 700.0),
            "Direct Tax Collections Rise 15 Percent On Strong Corporate Earnings",
            [(60.0, 100.0, 520.0, 700.0)],
        ),
        (
            202,
            (600.0, 100.0, 1100.0, 700.0),
            "Highway Authority Speeds Up Land Acquisition Process",
            [(600.0, 100.0, 1100.0, 700.0)],
        ),
    ]
    # Chart graphic between columns, slightly closer to 201
    chart_box = (450.0, 750.0, 750.0, 1100.0)
    chart_caption = "Chart 1: Quarterly direct tax revenue trajectory showing 15 percent growth."

    bound = ext.resolve_photo_article_binding(
        photo_bbox=chart_box,
        article_envelopes=envelopes,
        caption=chart_caption,
        page_width_px=1200.0,
        page_height_px=1800.0,
    )
    assert bound == 201, f"Expected chart to link to tax collection article 201, got {bound}"


@pytest.mark.asyncio
async def test_printed_caption_hint_used_for_matching_not_vlm_description() -> None:
    """Protects REQ-D1 [Stage 2.3, #3]: resolve_photo_article_binding must receive printed caption hint rather than verbose VLM description."""
    ext = _make_media_extractor()
    ext._db.flush = AsyncMock()  # type: ignore[assignment]
    ext._db.add = MagicMock()  # type: ignore[assignment]
    ext.resolve_photo_article_binding = MagicMock(return_value=101)  # type: ignore[method-assign]
    ext._minio.put = AsyncMock()  # type: ignore[assignment]
    ext.store_table_metadata = AsyncMock()  # type: ignore[assignment]

    fake_vlm_desc = "A high-angle drone photograph capturing thousands of vehicles on a highway."
    fake_caption_hint = "Prime Minister inspects newly completed expressway corridor."

    vlm_result = VisualRegionResult(
        region_id="media_0",
        visual_type="photo",
        description=fake_vlm_desc,
        key_metrics=[],
        confidence=0.95,
    )
    ext._single_pass_extractor.extract_all_regions = AsyncMock(return_value=[vlm_result])  # type: ignore[assignment]

    import io

    from PIL import Image
    img = Image.new("RGB", (800, 1000), color=(200, 200, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    page_bytes = buf.getvalue()

    await ext.extract_and_store_all_photos_single_pass(
        page_image_bytes=page_bytes,
        page_id=1,
        article_envelopes=[(101, (40.0, 40.0, 760.0, 400.0), "Expressway Opens", [(40.0, 40.0, 760.0, 400.0)])],
        media_items=[ExtractedPhotoData(bbox=(40.0, 450.0, 400.0, 750.0), caption=fake_caption_hint)],
        all_docling_items=[],
        page_width_px=800,
        page_height_px=1000,
    )

    # Check that resolve_photo_article_binding was called with fake_caption_hint, NOT fake_vlm_desc
    assert ext.resolve_photo_article_binding.called
    called_caption = ext.resolve_photo_article_binding.call_args.kwargs.get("caption")
    assert called_caption == fake_caption_hint, f"Expected caption hint '{fake_caption_hint}', but got '{called_caption}'"


def test_ad_articles_excluded_from_article_envelopes() -> None:
    """Protects REQ-D3 [Stage 2.3, #3]: Advertisements must never be included in article envelopes for photo binding."""
    ext = _make_media_extractor()
    # If an envelope somehow has an ad headline or ad container, resolve_photo_article_binding rejects it
    envelopes = [
        (999, (50.0, 50.0, 500.0, 500.0), "[Advertisement] Special Festive Gold Offer", [(50.0, 50.0, 500.0, 500.0)]),
        (998, (50.0, 550.0, 500.0, 1000.0), "[Public Notice] Municipal Corporation Auction", [(50.0, 550.0, 500.0, 1000.0)]),
    ]
    # Photo directly inside the ad envelope
    photo_box = (100.0, 100.0, 400.0, 400.0)
    bound = ext.resolve_photo_article_binding(
        photo_bbox=photo_box,
        article_envelopes=envelopes,
        caption="Jewelry display in showcase",
        page_width_px=1000.0,
        page_height_px=1500.0,
    )
    assert bound is None, f"Photo should not bind to advertisement envelope, but bound to {bound}"

