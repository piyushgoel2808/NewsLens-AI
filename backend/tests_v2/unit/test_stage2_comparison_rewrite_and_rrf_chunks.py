"""Protects: REQ-D1, REQ-D2, REQ-E1, REQ-E2.

Plan enforcer comparison query rewriting, prominence ranking, and RRF later chunk preservation.
Ensures short topics (AI, G20, 5G) are never wiped during comparative rewrites,
empty-topic comparisons prioritize prominence_score, and RRF preserves relevant later chunks of long articles.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.models import PlannedToolCall
from app.agent.plan_enforcer import _enforce_direct_tool_completeness
from app.retrieval.hybrid_search import HybridSearchEngine, SearchFilter
from app.retrieval.reranker import CrossEncoderReranker, HeuristicReranker


class TestComparisonRewrite:
    """Verifies that plan enforcement preserves short query topics and flags empty-topic comparisons."""

    def test_preserves_short_topics_in_comparative_queries(self) -> None:
        extracted = {
            "is_comparative": True,
            "newspapers": ["The Pioneer", "Hindustan Times"],
            "query_focus": "AI",
        }
        tool_call = PlannedToolCall(
            tool_name="hybrid_search",
            arguments={"query": "Compare The Pioneer and Hindustan Times coverage on AI"},
        )
        _enforce_direct_tool_completeness(
            tool_calls=[tool_call],
            query="Compare The Pioneer and Hindustan Times coverage on AI",
            archetype="comparative",
            extracted=extracted,
            is_comparative=True,
        )
        assert tool_call.arguments["query"] == "AI"
        assert "top lead stories" not in tool_call.arguments["query"]

    def test_preserves_g20_and_5g_short_topics(self) -> None:
        for topic in ["G20", "5G", "UN", "RBI"]:
            tool_call = PlannedToolCall(
                tool_name="hybrid_search",
                arguments={"query": f"Compare coverage on {topic}"},
            )
            _enforce_direct_tool_completeness(
                tool_calls=[tool_call],
                query=f"Compare coverage on {topic}",
                archetype="comparative",
                extracted={"is_comparative": True},
                is_comparative=True,
            )
            assert tool_call.arguments["query"] == topic

    def test_empty_topic_comparative_query_sets_prominence_ranking(self) -> None:
        extracted = {
            "is_comparative": True,
            "newspapers": ["The Pioneer", "Hindustan Times"],
        }
        tool_call = PlannedToolCall(
            tool_name="hybrid_search",
            arguments={"query": "Compare The Pioneer and Hindustan Times on 2024-11-10"},
        )
        _enforce_direct_tool_completeness(
            tool_calls=[tool_call],
            query="Compare The Pioneer and Hindustan Times on 2024-11-10",
            archetype="comparative",
            extracted=extracted,
            is_comparative=True,
        )
        assert tool_call.arguments["query"] == "top lead stories front page headlines news"
        assert tool_call.arguments.get("order_by") == "prominence_score"
        assert tool_call.arguments.get("is_empty_topic") is True


class TestProminenceRankingForEmptyTopic:
    """Verifies that empty-topic lead queries prioritize prominence_score over stopword lexical overlap."""

    def test_heuristic_reranker_promotes_high_prominence_articles(self) -> None:
        reranker = HeuristicReranker()
        query = "top lead stories front page headlines news"
        candidates = [
            {
                "headline": "Small Interior Brief",
                "snippet": "News and stories from around the city.",
                "prominence_score": 0.15,
                "rrf_score": 0.040,
            },
            {
                "headline": "Lead Front Page Editorial On Economic Reform",
                "snippet": "Government unveils major national infrastructure program.",
                "prominence_score": 0.95,
                "rrf_score": 0.035,
            },
        ]
        reranked = reranker.rerank(query, candidates, top_k=2)
        assert len(reranked) == 2
        assert reranked[0]["headline"] == "Lead Front Page Editorial On Economic Reform"
        assert reranked[0]["prominence_score"] == 0.95

    @pytest.mark.asyncio
    async def test_cross_encoder_reranker_routes_generic_query_to_prominence(self) -> None:
        reranker = CrossEncoderReranker()
        query = "top lead stories front page headlines news"
        candidates = [
            {
                "headline": "Local Brief",
                "snippet": "Short item.",
                "prominence_score": 0.20,
                "rrf_score": 0.040,
            },
            {
                "headline": "Major Front Page Exclusive",
                "snippet": "Cabinet approves defense treaty.",
                "prominence_score": 0.90,
                "rrf_score": 0.030,
            },
        ]
        reranked = await reranker.rerank(query, candidates, top_k=2)
        assert reranked[0]["headline"] == "Major Front Page Exclusive"


class TestRRFRelevantLaterChunkPreservation:
    """Verifies that hybrid search prioritizes the highest scoring later chunks of multi-chunk articles."""

    @pytest.mark.asyncio
    async def test_hybrid_search_snippet_prioritizes_most_relevant_later_chunk(self) -> None:
        from unittest.mock import MagicMock
        from app.models.article import Article
        from app.models.newspaper import Issue, Newspaper

        mock_np = MagicMock(spec=Newspaper)
        mock_np.name = "The Pioneer"

        mock_issue = MagicMock(spec=Issue)
        mock_issue.id = 101
        mock_issue.issue_date = "2024-11-10"
        mock_issue.newspaper = mock_np

        mock_article = MagicMock(spec=Article)
        mock_article.id = 55
        mock_article.headline = "Long Investigative Report On Telecom Spectrum"
        mock_article.subheadline = None
        mock_article.byline_author = "Staff Reporter"
        mock_article.section = "Business"
        mock_article.printed_section = "BUSINESS"
        mock_article.article_type = "news"
        mock_article.prominence_score = 0.85
        mock_article.full_text = "Full body of the long report..."
        mock_article.summary = "Summary of the long report..."
        mock_article.word_count = 1200
        mock_article.article_pages = []
        mock_article.photos = []
        mock_article.category = None
        mock_article.issue = mock_issue

        mock_session = AsyncMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_article]
        mock_res = MagicMock()
        mock_res.scalars.return_value = mock_scalars
        mock_session.execute.return_value = mock_res

        session_factory = MagicMock()
        session_factory.return_value.__aenter__.return_value = mock_session

        fake_qdrant = MagicMock()
        # Simulate 2 vector hits for article 55:
        # Hit 1: Chunk 0 (Introductory filler, low similarity 0.42)
        # Hit 2: Chunk 4 (Crucial specific finding, high similarity 0.94)
        hit1 = MagicMock()
        hit1.score = 0.42
        hit1.article_id = 55
        hit1.payload = {
            "article_id": 55,
            "chunk_index": 0,
            "chunk_text": "Chunk 0: Introduction to the Indian telecommunications market.",
        }
        hit2 = MagicMock()
        hit2.score = 0.94
        hit2.article_id = 55
        hit2.payload = {
            "article_id": 55,
            "chunk_index": 4,
            "chunk_text": "Chunk 4: Highly specific evidence on spectrum auction pricing collusion.",
        }

        fake_qdrant.search = AsyncMock(return_value=[hit1, hit2])

        fake_embedder = MagicMock()
        fake_embedder.embed_one = AsyncMock(return_value=[0.1] * 768)

        fake_ft = MagicMock()
        fake_ft.search = AsyncMock(return_value=[])

        engine = HybridSearchEngine(
            session_factory=session_factory,
            qdrant=fake_qdrant,
            embed_provider=fake_embedder,
            ft_search=fake_ft,
        )

        results = await engine.search(
            query="spectrum auction pricing collusion",
            top_k=5,
            rerank=False,
        )

        assert len(results) == 1
        res = results[0]
        # Chunk 4 (score 0.94) must precede Chunk 0 (score 0.42) in the exact match snippet
        assert "Chunk 4: Highly specific evidence" in res.snippet
        first_chunk_pos = res.snippet.find("Chunk 4: Highly specific evidence")
        second_chunk_pos = res.snippet.find("Chunk 0: Introduction")
        assert first_chunk_pos < second_chunk_pos, "Most relevant later chunk must precede lower scoring early chunk"
