"""MySQL FULLTEXT search implementation.

Implements SearchIndex using MySQL's FULLTEXT index on articles(headline, full_text).
This provides lexical/BM25-style retrieval as the keyword search leg of hybrid RAG.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.storage.base import FullTextSearchResult

logger = get_logger(__name__)

_META_NOISE_PATTERN = re.compile(
    r"\b(?:explain|summari[sz]e|tell\s+me\s+about|what\s+happened|article|story|headline|"
    r"newspaper|broadsheet|edition|dated?|published\s+on|page\s*\d+|pg\s*\d+|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\b",
    re.IGNORECASE,
)


def _clean_fulltext_query(query: str) -> str:
    """Strip conversational command words, dates, and page noise to sharpen BM25 keyword precision."""
    # If query contains a quoted headline, prioritize the quoted phrase
    quoted = re.search(r"[\"“']([^\"”']{8,150})[\"”']", query)
    if quoted:
        return quoted.group(1).strip()
    cleaned = _META_NOISE_PATTERN.sub(" ", query)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ?.!,'\"“”")
    return cleaned if len(cleaned) >= 2 else query.strip()


class MySQLFullTextSearch:
    """SearchIndex backed by MySQL FULLTEXT (NATURAL LANGUAGE mode) with ILIKE fallback."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def search(
        self,
        query: str,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[FullTextSearchResult]:
        """Run a FULLTEXT search on articles with automatic ILIKE fallback for short terms/headlines."""
        if not query.strip():
            return []

        clean_q = _clean_fulltext_query(query)
        filters = filters or {}
        newspaper_id = filters.get("newspaper_id")
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        page_number = filters.get("page_number")
        raw_exclude_pages = filters.get("exclude_pages") or []
        exclude_pages = [int(p) for p in (raw_exclude_pages if isinstance(raw_exclude_pages, (list, tuple, set)) else [raw_exclude_pages]) if p is not None]
        raw_categories = (
            filters.get("category_names")
            or filters.get("category_name")
            or filters.get("category")
        )
        category_list: list[str] = []
        if raw_categories:
            if isinstance(raw_categories, (list, tuple, set)):
                category_list = [str(c).strip().lower() for c in raw_categories if str(c).strip()]
            else:
                cand_cat = str(raw_categories).strip().lower()
                if cand_cat:
                    category_list = [cand_cat]

        join_clauses: list[str] = []
        if newspaper_id or date_from or date_to:
            join_clauses.append("JOIN issues i ON a.issue_id = i.id")
        if page_number is not None:
            join_clauses.append("JOIN article_pages ap ON a.id = ap.article_id")
        if category_list:
            join_clauses.append("LEFT JOIN article_categories ac ON a.category_id = ac.id")

        joins = " ".join(join_clauses)
        filter_conditions: list[str] = []
        params: dict[str, Any] = {"query": clean_q, "limit": top_k}

        if newspaper_id:
            filter_conditions.append("i.newspaper_id = :newspaper_id")
            params["newspaper_id"] = newspaper_id
        if date_from:
            filter_conditions.append("i.issue_date >= :date_from")
            params["date_from"] = date_from
        if date_to:
            filter_conditions.append("i.issue_date <= :date_to")
            params["date_to"] = date_to
        if page_number is not None:
            filter_conditions.append("ap.page_number = :page_number")
            params["page_number"] = int(page_number)
        if category_list:
            cat_placeholders: list[str] = []
            for idx, cname in enumerate(category_list):
                c_key = f"cat_name_{idx}"
                cat_placeholders.append(f":{c_key}")
                params[c_key] = cname
            ph_str = ", ".join(cat_placeholders)
            filter_conditions.append(
                f"(LOWER(COALESCE(ac.name, '')) IN ({ph_str}) OR LOWER(COALESCE(a.section, '')) IN ({ph_str}) OR LOWER(COALESCE(a.printed_section, '')) IN ({ph_str}))"
            )
        if exclude_pages:
            excl_placeholders: list[str] = []
            for idx, ex_p in enumerate(exclude_pages):
                p_key = f"excl_page_{idx}"
                excl_placeholders.append(f":{p_key}")
                params[p_key] = int(ex_p)
            filter_conditions.append(
                f"NOT EXISTS (SELECT 1 FROM article_pages ap_ex WHERE ap_ex.article_id = a.id AND ap_ex.page_number IN ({', '.join(excl_placeholders)}))"
            )

        ft_conditions = [
            "MATCH(a.headline, a.full_text) AGAINST (:query IN NATURAL LANGUAGE MODE) > 0",
            *filter_conditions,
        ]
        where_clause = " AND ".join(ft_conditions)

        sql = text(f"""
            SELECT
                a.id AS article_id,
                a.headline,
                LEFT(a.full_text, 200) AS snippet,
                MATCH(a.headline, a.full_text) AGAINST (:query IN NATURAL LANGUAGE MODE) AS score
            FROM articles a
            {joins}
            WHERE {where_clause}
            ORDER BY score DESC
            LIMIT :limit
        """)  # nosec

        async with self._session_factory() as session:
            result = await session.execute(sql, params)
            rows = result.fetchall()

            # Fallback: if FULLTEXT returned 0 hits (e.g. short acronym <= 3 chars or stopword),
            # run a fast parameterized fallback across BOTH headline and full_text with word boundaries
            if not rows and len(clean_q) >= 2:
                like_params = dict(params)
                words = [w.strip() for w in clean_q.split() if len(w.strip()) >= 2]

                term_clauses: list[str] = []
                score_cases: list[str] = []
                for idx, w in enumerate(words[:5]):
                    escaped_w = re.escape(w)
                    if len(w) <= 3:
                        r_key = f"reg_w_{idx}"
                        like_params[r_key] = f"(?i)\\b{escaped_w}\\b"
                        term_clauses.append(f"(a.headline REGEXP :{r_key} OR a.full_text REGEXP :{r_key})")
                        score_cases.append(f"WHEN a.headline REGEXP :{r_key} THEN 2.0")
                    else:
                        l_key = f"like_w_{idx}"
                        like_params[l_key] = f"%{w}%"
                        term_clauses.append(f"(a.headline LIKE :{l_key} OR a.full_text LIKE :{l_key})")
                        score_cases.append(f"WHEN a.headline LIKE :{l_key} THEN 2.0")

                if len(words) > 1:
                    like_params["like_phrase"] = f"%{clean_q[:60]}%"
                    phrase_clause = "(a.headline LIKE :like_phrase OR a.full_text LIKE :like_phrase)"
                    match_condition = f"({phrase_clause} OR ({' AND '.join(term_clauses)}))"
                    score_cases.insert(0, "WHEN a.headline LIKE :like_phrase THEN 3.0")
                elif term_clauses:
                    match_condition = term_clauses[0]
                else:
                    like_params["like_phrase"] = f"%{clean_q[:60]}%"
                    match_condition = "(a.headline LIKE :like_phrase OR a.full_text LIKE :like_phrase)"

                case_expr = " ".join(score_cases)
                score_sql = f"CASE {case_expr} ELSE 1.0 END" if score_cases else "1.0"

                like_conditions = [match_condition, *filter_conditions]
                like_where = " AND ".join(like_conditions)
                like_sql = text(f"""
                    SELECT
                        a.id AS article_id,
                        a.headline,
                        LEFT(a.full_text, 200) AS snippet,
                        {score_sql} AS score
                    FROM articles a
                    {joins}
                    WHERE {like_where}
                    ORDER BY score DESC, a.prominence_score DESC
                    LIMIT :limit
                """)  # nosec
                like_res = await session.execute(like_sql, like_params)
                rows = like_res.fetchall()

        results = [
            FullTextSearchResult(
                article_id=row.article_id,
                headline=row.headline,
                snippet=row.snippet or "",
                score=float(row.score),
            )
            for row in rows
        ]
        logger.info(
            "MySQL FULLTEXT search",
            extra={"query": clean_q[:50], "hits": len(results)},
        )
        return results
