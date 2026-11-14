"""Hybrid Reciprocal Rank Fusion (RRF) Search Engine.

Combines dense semantic vector retrieval (Qdrant) and sparse keyword retrieval
(MySQL FULLTEXT) using Reciprocal Rank Fusion (RRF):
    RRF_score(d) = sum_{m in Models} 1 / (k + rank_m(d))
with standard smoothing parameter k = 60.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.article import Article
from app.models.newspaper import Issue, Newspaper
from app.providers.base import EmbeddingProvider
from app.providers.registry import get_registry
from app.retrieval.reranker import CrossEncoderReranker
from app.storage.cache_store import CacheStore
from app.storage.mysql_fulltext import MySQLFullTextSearch
from app.storage.qdrant_store import QdrantStore

logger = get_logger(__name__)

_ALIASES_CFG_PATH = Path(__file__).resolve().parent.parent / "core" / "category_aliases.yaml"
_ALIAS_MAP_CACHE: dict[str, Any] = {
    "mtime": None,
    "canonical": [],
    "synonyms": {},
}


def resolve_canonical_categories_for_query(raw_category: str | None) -> list[str]:
    """Resolve a user category/section label into canonical newsroom category name(s)."""
    if not raw_category or not raw_category.strip():
        return []
    cat_raw = raw_category.strip().lower()
    if any(w in cat_raw for w in ("econom", "financ", "business", "market")):
        return ["Business & Markets", "Economy & Policy"]

    try:
        mtime = _ALIASES_CFG_PATH.stat().st_mtime if _ALIASES_CFG_PATH.exists() else None
    except OSError:
        mtime = None

    if mtime is not None and _ALIAS_MAP_CACHE["mtime"] != mtime:
        try:
            with _ALIASES_CFG_PATH.open("r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            synonyms: dict[str, str] = {}
            for k, v in (cfg.get("printed_section_aliases") or {}).items():
                synonyms[str(k).strip().lower()] = str(v).strip()
            for k, v in (cfg.get("user_query_synonyms") or {}).items():
                synonyms[str(k).strip().lower()] = str(v).strip()
            canonical = [str(c).strip() for c in (cfg.get("canonical_categories") or []) if str(c).strip()]
            _ALIAS_MAP_CACHE["mtime"] = mtime
            _ALIAS_MAP_CACHE["canonical"] = canonical
            _ALIAS_MAP_CACHE["synonyms"] = synonyms
        except Exception:
            pass

    synonyms_map: dict[str, str] = _ALIAS_MAP_CACHE["synonyms"]
    canonical_list: list[str] = _ALIAS_MAP_CACHE["canonical"]
    if cat_raw in synonyms_map:
        return [synonyms_map[cat_raw]]
    exact_canon = next((c for c in canonical_list if c.lower() == cat_raw), None)
    if exact_canon:
        return [exact_canon]
    partial_canon = next((c for c in canonical_list if cat_raw in c.lower()), None)
    if partial_canon:
        return [partial_canon]
    return [raw_category.strip()]


@dataclass
class SearchFilter:
    """Filters for hybrid retrieval."""

    newspaper_id: int | None = None
    newspaper_name: str | None = None
    date_from: str | None = None  # YYYY-MM-DD
    date_to: str | None = None  # YYYY-MM-DD
    article_type: str | None = None
    category_id: int | None = None
    category_name: str | None = None
    min_prominence: float | None = None
    page_number: int | None = None
    exclude_pages: list[int] = field(default_factory=list)
    has_photo: bool | None = None
    has_table: bool | None = None


@dataclass
class HybridSearchResult:
    """Unified result from hybrid search with combined RRF score and citations."""

    article_id: int
    headline: str
    subheadline: str | None
    byline_author: str | None
    section: str | None
    article_type: str
    prominence_score: float
    rrf_score: float
    vector_rank: int | None
    keyword_rank: int | None
    snippet: str
    newspaper_name: str
    issue_date: str
    pages: list[int]
    issue_id: int = 0
    bboxes: list[dict[str, Any]] = field(default_factory=list)
    matched_chunks: list[dict[str, Any]] = field(default_factory=list)
    rerank_score: float | None = None
    parent_article_text: str | None = None
    has_visual_data: bool = False
    visual_type: str | None = None
    photos: list[dict[str, Any]] = field(default_factory=list)
    word_count: int = 0




class HybridSearchEngine:
    """Hybrid Search Engine combining Qdrant dense vectors, MySQL FULLTEXT, and Cross-Encoder Reranking."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        qdrant: QdrantStore | None = None,
        embed_provider: EmbeddingProvider | None = None,
        reranker: CrossEncoderReranker | None = None,
        cache: CacheStore | None = None,
        ft_search: MySQLFullTextSearch | None = None,
        k: int = 60,
    ) -> None:
        self._session_factory = session_factory
        self._settings = get_settings()
        self._qdrant = qdrant or QdrantStore(self._settings.qdrant)
        self._provider = embed_provider
        self._reranker = reranker or CrossEncoderReranker()
        self._ft_search = ft_search or MySQLFullTextSearch(session_factory=session_factory)
        self._cache = cache or CacheStore()
        self._k = k

    def _get_embedding_provider(self) -> EmbeddingProvider:
        if self._provider:
            return self._provider
        registry = get_registry()
        provider = registry.get_provider("embedding")
        if not isinstance(provider, EmbeddingProvider):
            raise TypeError(f"Provider {provider} does not implement EmbeddingProvider")
        return provider

    async def search(
        self,
        query: str,
        top_k: int = 10,
        filters: SearchFilter | None = None,
        dense_weight: float = 0.5,
        sparse_weight: float = 0.5,
        rerank: bool = True,
        query_vector: list[float] | None = None,
    ) -> list[HybridSearchResult]:
        """Execute two-stage hybrid search using Reciprocal Rank Fusion and Cross-Encoder neural reranking."""
        if not query.strip():
            return []

        search_filters_dict: dict[str, Any] = {}
        ft_filters: dict[str, Any] = {}
        if filters:
            np_name = filters.newspaper_name
            np_id = filters.newspaper_id

            if np_id and not np_name:
                try:
                    async with self._session_factory() as s_res:
                        np_row = (await s_res.execute(select(Newspaper.name).where(Newspaper.id == np_id))).scalar_one_or_none()
                        if np_row:
                            np_name = np_row
                except Exception:
                    pass
            elif np_name and not np_id:
                try:
                    async with self._session_factory() as s_res:
                        id_row = (await s_res.execute(select(Newspaper.id).where(Newspaper.name.ilike(f"%{np_name}%")))).scalar_one_or_none()
                        if id_row:
                            np_id = id_row
                except Exception:
                    pass

            if np_name:
                search_filters_dict["newspaper_name"] = np_name
            elif np_id:
                search_filters_dict["newspaper_id"] = np_id

            if np_id:
                ft_filters["newspaper_id"] = np_id

            if filters.page_number:
                search_filters_dict["page_numbers"] = filters.page_number
                ft_filters["page_number"] = filters.page_number
            if filters.category_name:
                target_canons = resolve_canonical_categories_for_query(filters.category_name)
                if target_canons:
                    search_filters_dict["category"] = (
                        target_canons[0] if len(target_canons) == 1 else target_canons
                    )
                    ft_filters["category_names"] = target_canons
            if filters.exclude_pages:
                search_filters_dict["exclude_pages"] = [int(p) for p in filters.exclude_pages]
                ft_filters["exclude_pages"] = [int(p) for p in filters.exclude_pages]
            if filters.has_photo is not None:
                search_filters_dict["has_photo"] = filters.has_photo
            if filters.has_table is not None:
                search_filters_dict["has_table"] = filters.has_table
            if filters.date_from or filters.date_to:
                date_range: dict[str, str] = {}
                if filters.date_from:
                    date_range["gte"] = filters.date_from
                    ft_filters["date_from"] = filters.date_from
                if filters.date_to:
                    date_range["lte"] = filters.date_to
                    ft_filters["date_to"] = filters.date_to
                search_filters_dict["issue_date"] = date_range

        # 1. Run Vector Search (Dense)
        if query_vector is None:
            provider = self._get_embedding_provider()
            embed_model_name = getattr(provider, "model_name", getattr(provider, "_model", "default"))
            try:
                cached_vec = await self._cache.get_embedding(query, model=embed_model_name)
            except Exception:
                cached_vec = None

            if cached_vec:
                query_vector = cached_vec
            else:
                if getattr(provider, "provider_name", "") in ("gemini_embedding", "gemini"):
                    try:
                        query_vector = await provider.embed_one(query, task_type="RETRIEVAL_QUERY")  # type: ignore[call-arg]
                    except TypeError:
                        query_vector = await provider.embed_one(query)
                else:
                    query_vector = await provider.embed_one(query)
                with contextlib.suppress(Exception):
                    await self._cache.set_embedding(query, query_vector, model=embed_model_name)

        # 2. Concurrently execute Vector Search and Sparse FULLTEXT Search
        fetch_k = top_k * 3
        effective_threshold = 0.05 if search_filters_dict else 0.15
        vector_task = self._qdrant.search(
            query_vector=query_vector,
            top_k=fetch_k,
            filters=search_filters_dict if search_filters_dict else None,
            score_threshold=effective_threshold,
        )
        ft_task = self._ft_search.search(
            query=query,
            top_k=fetch_k,
            filters=ft_filters if ft_filters else None,
        )

        vector_res, ft_res = await asyncio.gather(vector_task, ft_task, return_exceptions=True)

        vector_results: list[Any] = []
        if isinstance(vector_res, BaseException):
            logger.warning("Vector search (Qdrant) failed during hybrid search", extra={"error": str(vector_res)})
        elif isinstance(vector_res, list):
            vector_results = vector_res

        keyword_results: list[Any] = []
        if isinstance(ft_res, BaseException):
            logger.warning("FULLTEXT search (MySQL) failed during hybrid search", extra={"error": str(ft_res)})
        elif isinstance(ft_res, list):
            keyword_results = ft_res

        # 3. Compute RRF Scores with Best-Rank Primary Fusion & Bounded Multi-Chunk Bonus
        # Map: article_id -> {vector_rank, keyword_rank, rrf_score, chunks, vector_hits}
        scores: dict[int, dict[str, Any]] = {}

        for rank, v_res in enumerate(vector_results, start=1):
            art_id = getattr(v_res, "article_id", None) or (v_res.payload.get("article_id") if getattr(v_res, "payload", None) else None)
            if art_id is None:
                continue
            chunk_item = dict(v_res.payload) if isinstance(v_res.payload, dict) else {}
            chunk_item["_relevance_score"] = float(getattr(v_res, "score", 0.0))
            chunk_item["_vector_rank"] = rank

            if art_id not in scores:
                scores[art_id] = {
                    "vector_rank": rank,
                    "keyword_rank": None,
                    "rrf_score": dense_weight * (1.0 / (self._k + rank)),
                    "chunks": [chunk_item],
                    "vector_hits": 1,
                }
            else:
                scores[art_id]["vector_rank"] = min(scores[art_id]["vector_rank"], rank)
                scores[art_id]["vector_hits"] += 1
                if scores[art_id]["vector_hits"] <= 4:
                    # Dampened multi-chunk corroboration bonus so long articles do not drown out lead stories
                    scores[art_id]["rrf_score"] += 0.15 * dense_weight * (1.0 / (self._k + rank))
                scores[art_id]["chunks"].append(chunk_item)

        for rank, kw_res in enumerate(keyword_results, start=1):
            art_id = kw_res.article_id
            if art_id is None:
                continue
            if art_id not in scores:
                scores[art_id] = {
                    "vector_rank": None,
                    "keyword_rank": rank,
                    "rrf_score": sparse_weight * (1.0 / (self._k + rank)),
                    "chunks": [],
                    "vector_hits": 0,
                }
            elif scores[art_id]["keyword_rank"] is None:
                scores[art_id]["keyword_rank"] = rank
                scores[art_id]["rrf_score"] += sparse_weight * (1.0 / (self._k + rank))
            else:
                scores[art_id]["keyword_rank"] = min(scores[art_id]["keyword_rank"], rank)

        if not scores:
            return []

        # Two-stage retrieval cascade:
        # Fetch adaptive candidates from RRF hybrid search to pass into second-stage Cross-Encoder
        if filters and (filters.category_name or filters.category_id or filters.page_number):
            candidate_pool_size = max(50, top_k * 4) if rerank else max(25, top_k * 2)
        else:
            candidate_pool_size = min(40, max(15, top_k * 3)) if rerank else top_k
        sorted_candidates = sorted(
            scores.items(),
            key=lambda item: item[1]["rrf_score"],
            reverse=True,
        )[:candidate_pool_size]

        candidate_ids = [item[0] for item in sorted_candidates]

        # 4. Fetch full Article records from MySQL with issues, pages, and categories
        async with self._session_factory() as db:
            stmt = (
                select(Article)
                .where(Article.id.in_(candidate_ids))
                .options(
                    selectinload(Article.issue).selectinload(Issue.newspaper),
                    selectinload(Article.article_pages),
                    selectinload(Article.photos),
                    selectinload(Article.category),
                )
            )
            db_articles_res = await db.execute(stmt)
            articles_map = {a.id: a for a in db_articles_res.scalars().all()}

        # 5. Format unified HybridSearchResult list in RRF order
        final_results: list[HybridSearchResult] = []
        for art_id, score_info in sorted_candidates:
            article = articles_map.get(art_id)
            if not article:
                continue

            # Check post-retrieval filters if specified
            if filters and filters.article_type and article.article_type != filters.article_type:
                continue
            if (
                filters
                and filters.min_prominence
                and article.prominence_score < filters.min_prominence
            ):
                continue
            if filters and filters.category_id and article.category_id != filters.category_id:
                continue
            if filters and filters.category_name:
                target_canons = resolve_canonical_categories_for_query(filters.category_name)
                cat_req = filters.category_name.strip().lower()
                art_cat = (article.category.name if article.category else "").lower()
                art_sec = (article.section or "").lower()
                art_psec = (article.printed_section or "").lower()
                combined_cat_meta = f"{art_cat} {art_sec} {art_psec}"
                if any(tc.lower() == art_cat for tc in target_canons if art_cat):
                    matched_cat = True
                elif any(w in cat_req for w in ["econom", "financ", "business", "market"]):
                    matched_cat = any(
                        w in combined_cat_meta
                        for w in ["business", "market", "econom", "financ", "trade", "commerce", "money", "industry", "corporate"]
                    )
                elif any(w in cat_req for w in ["world", "international", "geopolitic", "foreign", "global"]):
                    matched_cat = any(
                        w in combined_cat_meta
                        for w in ["world", "international", "global", "foreign", "diplomacy"]
                    )
                elif any(w in cat_req for w in ["opinion", "editorial", "column", "commentary"]):
                    matched_cat = (
                        article.article_type == "editorial"
                        or any(w in combined_cat_meta for w in ["opinion", "editorial", "column", "commentary", "view"])
                    )
                elif any(w in cat_req for w in ["crime", "law", "legal", "court"]):
                    matched_cat = any(
                        w in combined_cat_meta
                        for w in ["crime", "law", "legal", "court", "police", "justice"]
                    )
                else:
                    cat_tokens = [
                        tok for tok in cat_req.replace("/", " ").replace("&", " ").split()
                        if len(tok) >= 3 and tok not in {"and", "the", "for"}
                    ]
                    matched_cat = (
                        cat_req in combined_cat_meta
                        or any(tok in combined_cat_meta for tok in cat_tokens)
                    )
                if not matched_cat:
                    continue

            np_name = (
                article.issue.newspaper.name
                if article.issue and article.issue.newspaper
                else "Daily News"
            )
            issue_date = str(article.issue.issue_date) if article.issue else ""
            if filters and issue_date:
                if filters.date_from and len(filters.date_from) == 10 and issue_date < filters.date_from:
                    continue
                if filters.date_to and len(filters.date_to) == 10 and issue_date > filters.date_to:
                    continue
            pages_list = (
                sorted({ap.page_number for ap in article.article_pages})
                if article.article_pages
                else []
            )

            # Hard Safety-Net Invariant: Assert no returned article has an excluded page
            if filters and filters.exclude_pages and any(p in filters.exclude_pages for p in pages_list):
                continue

            # Check positive page filter if specified
            if filters and filters.page_number and filters.page_number not in pages_list:
                continue

            # Snippet & Parent-Document (Small-to-Big) Context Strategy:
            # 1. Capture exact matched chunks for citation precision
            # 2. Enrich with parent article text / full summary for non-truncated synthesis
            exact_match_snippet = ""
            if score_info["chunks"]:
                sorted_chunks = sorted(
                    score_info["chunks"],
                    key=lambda c: float(c.get("_relevance_score") or 0.0),
                    reverse=True,
                )
                chunk_texts = [
                    c.get("chunk_text") or c.get("raw_text") or c.get("text") or ""
                    for c in sorted_chunks
                    if (c.get("chunk_text") or c.get("raw_text") or c.get("text"))
                ]
                exact_match_snippet = "\n\n".join(chunk_texts[:2]) if chunk_texts else ""

            parent_full_text = article.full_text or article.summary or ""

            if exact_match_snippet:
                snippet = (
                    f"[Exact Chunk Match]:\n{exact_match_snippet}\n\n"
                    f"[Article Parent Context]:\n{parent_full_text[:1800]}"
                    if len(parent_full_text) > len(exact_match_snippet)
                    else exact_match_snippet
                )
            else:
                if article.full_text and len(article.full_text.strip()) > 0:
                    snippet = article.full_text[:1800]
                elif article.summary:
                    snippet = article.summary
                else:
                    snippet = ""

            bboxes_list: list[dict[str, Any]] = []
            if article.article_pages:
                for ap in article.article_pages:
                    if ap.bbox_json:
                        if isinstance(ap.bbox_json, list):
                            bboxes_list.extend(ap.bbox_json)
                        elif isinstance(ap.bbox_json, dict):
                            bboxes_list.append(ap.bbox_json)

            # Extract attached photos and visual assets
            article_photos = [
                {
                    "id": p.id,
                    "caption": p.caption or "",
                    "visual_type": p.visual_type or "photo",
                    "vlm_description": p.vlm_description or "",
                    "object_key": p.object_key or "",
                    "bbox": p.bbox_json if p.bbox_json is not None else [],
                }
                for p in (article.photos or [])
            ]

            # Detect if matched chunks or article contain visual infographic / chart data
            has_vis = any(c.get("has_visual_data") or c.get("chunk_type") == "visual" for c in score_info["chunks"]) or bool(article_photos)
            v_type = next((c.get("visual_type") for c in score_info["chunks"] if c.get("visual_type")), None)
            if not v_type and article_photos:
                v_type = article_photos[0]["visual_type"]

            # Sanitize headline and repair OCR font ligatures
            from app.retrieval.sanitizer import repair_text_ligatures
            from app.retrieval.sql_analytics import sanitize_headline

            raw_hl = article.headline or "Untitled"
            clean_hl, eff_byline = sanitize_headline(
                raw_hl,
                subheadline=article.subheadline,
                byline_author=article.byline_author,
                snippet=snippet,
            )
            clean_hl = repair_text_ligatures(clean_hl)
            clean_snippet = repair_text_ligatures(snippet)

            final_results.append(
                HybridSearchResult(
                    article_id=article.id,
                    headline=clean_hl,
                    subheadline=article.subheadline,
                    byline_author=eff_byline or article.byline_author,
                    section=article.section,
                    article_type=article.article_type,
                    prominence_score=article.prominence_score,
                    rrf_score=round(score_info["rrf_score"], 6),
                    vector_rank=score_info["vector_rank"],
                    keyword_rank=score_info["keyword_rank"],
                    snippet=clean_snippet,
                    newspaper_name=np_name,
                    issue_date=issue_date,
                    pages=pages_list,
                    issue_id=article.issue_id,
                    bboxes=bboxes_list,
                    matched_chunks=score_info["chunks"],
                    parent_article_text=parent_full_text,
                    has_visual_data=has_vis,
                    visual_type=v_type,
                    photos=article_photos,
                    word_count=article.word_count or 0,
                )
            )

        # Second-Stage Neural Reranking:
        # Pass adaptive candidate pool into CrossEncoder to compute interaction scores and extract Top K
        if rerank and final_results:
            max_rerank_candidates = min(len(final_results), min(16, max(8, top_k * 2)))
            candidates_data = [
                {
                    "result_obj": r,
                    "headline": r.headline,
                    "snippet": r.snippet,
                    "rrf_score": r.rrf_score,
                    "prominence_score": r.prominence_score,
                }
                for r in final_results[:max_rerank_candidates]
            ]
            reranked_data = await self._reranker.rerank(
                query=query,
                candidates=candidates_data,
                top_k=top_k,
            )
            top_results: list[HybridSearchResult] = []
            for item in reranked_data:
                res_obj: HybridSearchResult = item["result_obj"]
                res_obj.rerank_score = item.get("rerank_score")
                top_results.append(res_obj)
            final_results = top_results
        else:
            final_results = final_results[:top_k]

        logger.info(
            "Hybrid search executed with two-stage cascade",
            extra={
                "query": query[:40],
                "vector_hits": len(vector_results),
                "keyword_hits": len(keyword_results),
                "fused_results": len(final_results),
                "reranked": rerank,
            },
        )

        return final_results
