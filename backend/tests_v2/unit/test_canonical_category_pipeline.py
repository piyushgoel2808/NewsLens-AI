"""Unit tests for Canonical Category Preservation, Qdrant Payload Indexes, Disagreement Metrics & Planner Routing (Stage 2.2 / Audit #5)."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from qdrant_client.http import models as qmodels

from app.agent.decision_layer import ToolDecisionPolicy
from app.agent.extractor import extract_parameters_from_query
from app.agent.planner import QueryPlanner
from app.core.config import QdrantSettings
from app.ingestion.chunker import DocumentChunk
from app.ingestion.classifier import ArticleClassifier
from app.ingestion.embedder import ArticleEmbedder, ChunkIndexingItem
from app.ingestion.layout import AssembledArticle, PageBBoxMapping
from app.storage.qdrant_store import QdrantStore
from tests_v2.fakes import FakeChatProvider, FakeEmbeddingProvider, StatefulFakeSession

pytestmark = pytest.mark.unit


def test_classifier_never_overwrites_section_with_front_page_and_sets_flag() -> None:
    """Protects REQ-C5 [Audit #5]: Page-1 articles keep topical section instead of 'Front Page' and expose is_front_page."""
    classifier = ArticleClassifier()

    sports_p1 = AssembledArticle(
        headline="Atiqa Mir finishes sixth on FIA World",
        full_text="FIA World championship karting race saw Atiqa Mir clock sixth place in strong cricket and motorsport weekend.",
        primary_page_number=1,
        word_count=65,
        printed_section="SPORTS",
        pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(40.0, 90.0, 400.0, 260.0)])],
    )
    res_sports = classifier.classify_and_score(
        sports_p1,
        total_issue_pages=12,
        printed_section="SPORTS",
    )
    assert res_sports.category == "Sports"
    assert res_sports.section != "Front Page"
    assert res_sports.section == "Sports"
    assert res_sports.is_front_page is True

    generic_p1 = AssembledArticle(
        headline="Cabinet Approves Highway Corridor Project",
        full_text="NEW DELHI: The union cabinet cleared a new national highway expansion plan across northern states.",
        primary_page_number=1,
        word_count=85,
        pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(40.0, 90.0, 400.0, 260.0)])],
    )
    res_gen = classifier.classify_and_score(
        generic_p1,
        total_issue_pages=12,
        vlm_section="Front Page",
    )
    assert res_gen.section != "Front Page"
    assert res_gen.is_front_page is True

    sidebar_p1 = AssembledArticle(
        headline="[SIDEBAR] At a Glance: Championship Standings",
        full_text="Key cricket tournament points table leaders after fifth round matches.",
        primary_page_number=1,
        word_count=50,
        pages_mapping=[PageBBoxMapping(page_number=1, bbox_list=[(420.0, 90.0, 560.0, 260.0)])],
    )
    res_side = classifier.classify_and_score(sidebar_p1, total_issue_pages=12)
    assert res_side.section != "Front Page"
    assert res_side.is_front_page is True

    inside_sports = AssembledArticle(
        headline="India Wins Decisive Fifth Cricket Match",
        full_text="BENGALURU: Bowlers sealed a thrilling cricket victory in the final session.",
        primary_page_number=11,
        word_count=80,
        printed_section="Sports",
        pages_mapping=[PageBBoxMapping(page_number=11, bbox_list=[(40.0, 90.0, 400.0, 260.0)])],
    )
    res_p11 = classifier.classify_and_score(inside_sports, total_issue_pages=12, printed_section="Sports")
    assert res_p11.is_front_page is False


def test_classifier_logs_and_counts_disagreements_and_low_confidence(caplog: pytest.LogCaptureFixture) -> None:
    """Protects REQ-C5 [Audit #5]: Section/category disagreements and low-confidence classifications are logged and counted."""
    from app.core.metrics import (
        CATEGORY_CLASSIFICATION_DISAGREEMENTS_TOTAL,
        CATEGORY_CLASSIFICATION_LOW_CONFIDENCE_TOTAL,
        CATEGORY_CLASSIFICATIONS_TOTAL,
    )

    classifier = ArticleClassifier(low_confidence_threshold=0.70)
    classifier.reset_classification_stats()

    before_classified = CATEGORY_CLASSIFICATIONS_TOTAL._value.get()
    before_disagree = CATEGORY_CLASSIFICATION_DISAGREEMENTS_TOTAL._value.get()
    before_low = CATEGORY_CLASSIFICATION_LOW_CONFIDENCE_TOTAL._value.get()

    with caplog.at_level(logging.WARNING):
        disagree_art = AssembledArticle(
            headline="Supreme Court Grants Bail in Fraud Investigation",
            subheadline="Court Bench Orders Police Custody Hearing Over Scam",
            full_text=(
                "NEW DELHI: The Supreme Court bench heard bail pleas from accused executives in the CBI fraud "
                "investigation after police submitted the charge sheet before the magistrate court."
            ),
            primary_page_number=9,
            word_count=120,
            printed_section="Sports",
            pages_mapping=[PageBBoxMapping(page_number=9, bbox_list=[(40.0, 90.0, 400.0, 320.0)])],
        )
        res_dis = classifier.classify_and_score(disagree_art, total_issue_pages=12, printed_section="Sports")

        low_conf_art = AssembledArticle(
            headline="Annual Notice Posted by Society",
            full_text="Members attended an evening meeting on Wednesday at the local auditorium hall.",
            primary_page_number=4,
            word_count=60,
            pages_mapping=[PageBBoxMapping(page_number=4, bbox_list=[(40.0, 90.0, 400.0, 260.0)])],
        )
        res_low = classifier.classify_and_score(low_conf_art, total_issue_pages=12)

    assert res_dis.section_category_disagreement is True
    assert res_low.is_low_confidence is True
    assert res_low.category_confidence < 0.70

    stats = classifier.get_classification_stats()
    assert stats["classified"] == 2
    assert stats["disagreements"] >= 1
    assert stats["low_confidence"] >= 1

    assert CATEGORY_CLASSIFICATIONS_TOTAL._value.get() >= before_classified + 2
    assert CATEGORY_CLASSIFICATION_DISAGREEMENTS_TOTAL._value.get() >= before_disagree + 1
    assert CATEGORY_CLASSIFICATION_LOW_CONFIDENCE_TOTAL._value.get() >= before_low + 1

    warn_messages = "\n".join(rec.getMessage().lower() for rec in caplog.records if rec.levelno >= logging.WARNING)
    assert "disagree" in warn_messages
    assert "low" in warn_messages and "confidence" in warn_messages


@pytest.mark.asyncio
async def test_embedder_persists_category_author_location_and_front_page_in_qdrant(
    in_memory_qdrant: QdrantStore,
) -> None:
    """Protects REQ-E2 [Audit #5]: ArticleEmbedder writes category, author, location, newspaper_id, and is_front_page into Qdrant payloads."""
    fake_db = StatefulFakeSession()
    embed_provider = FakeEmbeddingProvider(dim=768)
    embedder = ArticleEmbedder(db=fake_db, qdrant=in_memory_qdrant, embed_provider=embed_provider)  # type: ignore[arg-type]

    chunk = DocumentChunk(
        chunk_index=0,
        text="[Newspaper: The Pioneer | Date: 2026-11-10 | Section: Sports | Headline: Atiqa Mir finishes sixth | Page(s): 1]\n\nNEW DELHI: Young racer Atiqa Mir finished sixth.",
        token_count=26,
        header_context="[Newspaper: The Pioneer | Date: 2026-11-10 | Section: Sports | Headline: Atiqa Mir finishes sixth | Page(s): 1]",
        raw_text="NEW DELHI: Young racer Atiqa Mir finished sixth.",
    )
    await embedder.bulk_embed_and_index_issue(
        [
            ChunkIndexingItem(
                article_id=301,
                issue_id=7,
                newspaper_id=12,
                newspaper_name="The Pioneer",
                issue_date="2026-11-10",
                headline="Atiqa Mir finishes sixth on FIA World",
                section="Sports",
                category="Sports",
                author="Rohan Sen",
                location="New Delhi",
                is_front_page=True,
                article_type="news",
                prominence_score=0.91,
                page_numbers=[1],
                entities=["New Delhi", "FIA"],
                topics=["Motorsport"],
                chunk=chunk,
            )
        ]
    )

    q_vec = await embed_provider.embed_one("Atiqa Mir FIA World race")
    hits = await in_memory_qdrant.search(
        query_vector=q_vec,
        top_k=5,
        filters={"category": "Sports", "author": "Rohan Sen", "location": "New Delhi"},
    )
    assert len(hits) == 1
    payload = hits[0].payload
    assert payload["category"] == "Sports"
    assert payload["section"] == "Sports"
    assert payload["author"] == "Rohan Sen"
    assert payload["location"] == "New Delhi"
    assert payload["newspaper_id"] == 12
    assert payload["is_front_page"] is True


@pytest.mark.asyncio
async def test_qdrant_store_registers_keyword_indexes_for_category_author_location() -> None:
    """Protects REQ-E2 [Audit #5]: QdrantStore ensures payload keyword indexes for category, section, author, location, and article_type."""
    fake_client = MagicMock()
    col_resp = MagicMock()
    col_resp.collections = [MagicMock(name="article_chunks_test")]
    col_resp.collections[0].name = "article_chunks_test"
    fake_client.get_collections = AsyncMock(return_value=col_resp)
    fake_client.create_payload_index = AsyncMock()

    store = QdrantStore.__new__(QdrantStore)
    store._settings = QdrantSettings(host="localhost", port=6333, collection_name="article_chunks_test", collection_name_v2="article_chunks_v2_test")
    store._embedding_dim = 1024
    store._collection = "article_chunks_test"
    store._collection_v2 = "article_chunks_v2_test"
    store._client = fake_client

    await store._ensure_single_collection("article_chunks_test", 1024)

    indexed: dict[str, Any] = {}
    for call in fake_client.create_payload_index.call_args_list:
        kwargs = call.kwargs
        indexed[kwargs["field_name"]] = kwargs["field_schema"]

    for keyword_field in ("category", "section", "author", "location", "article_type"):
        assert indexed.get(keyword_field) == qmodels.PayloadSchemaType.KEYWORD
    assert indexed.get("newspaper_id") == qmodels.PayloadSchemaType.INTEGER


def test_planner_maps_config_synonyms_and_routes_sort_by_sports_section_to_sql() -> None:
    """Protects REQ-G2, REQ-H2 [Audit #5]: Extractor maps category_aliases.yaml synonyms and Planner routes 'sort by sports section' to SQL with category_filter."""
    expected_mappings = {
        "Show me sports stories from November": "Sports",
        "Summarize business news today": "Business & Markets",
        "Latest tech updates in the paper": "Technology",
        "Coverage of politics in Delhi": "Politics",
    }
    for query, canonical in expected_mappings.items():
        extracted = extract_parameters_from_query(query)
        assert extracted.get("category_filter") == canonical, (
            f"Query {query!r} resolved to {extracted.get('category_filter')!r}, expected {canonical!r}"
        )

    sort_query = "sort by sports section"
    decision = ToolDecisionPolicy.decide(sort_query)
    assert "sql_analytics" in decision.selected_tools
    assert decision.archetype == "article_catalog"

    planner = QueryPlanner(provider=FakeChatProvider())
    plan = planner._plan_query_heuristic(sort_query, enable_web_search=False)
    sql_calls = [c for c in plan.tool_calls if c.tool_name == "sql_analytics"]
    assert sql_calls, f"Expected sql_analytics tool call for {sort_query!r}, got {[c.tool_name for c in plan.tool_calls]}"
    assert sql_calls[0].arguments.get("analysis_type") == "issue_summary"
    assert sql_calls[0].arguments.get("category_filter") == "Sports"
