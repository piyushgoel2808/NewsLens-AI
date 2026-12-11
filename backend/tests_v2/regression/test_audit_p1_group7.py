"""Phase B Group 7 regression tests for remaining F821s and F-25, F-26, F-28, F-30."""

from __future__ import annotations

import ast
import datetime as dt
import importlib.util
from pathlib import Path
from typing import Any, get_type_hints
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import JSON as MYSQL_JSON
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from app.models.article import Article, ArticlePage
from app.models.base import Base
from app.models.newspaper import Issue, Newspaper, Page


def _load_script_module(rel_path: str, name: str) -> object:
    backend_root = Path(__file__).resolve().parents[2]
    script_path = backend_root / rel_path
    spec = importlib.util.spec_from_file_location(name, str(script_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_f821_audit_and_benchmark_scripts_have_no_undefined_names() -> None:
    """Reproduces remaining 5 F821 undefined-name errors in scripts/audit/*.py."""
    backend_root = Path(__file__).resolve().parents[2]

    # 1. audit_stage_a5_headlines.py had `audit_results: list[dict[str, Any]]` without importing Any
    a5_src = (backend_root / "scripts/audit/audit_stage_a5_headlines.py").read_text(encoding="utf-8")
    assert any("typing" in line and "Any" in line for line in a5_src.splitlines()[:25])

    # 2. benchmark_stage_b2_performance.py must resolve all type hints and avoid undefined settings_collection_name
    bench_mod = _load_script_module("scripts/audit/benchmark_stage_b2_performance.py", "bench_b2_mod")
    for fn_name in ("benchmark_innodb_ft_short_tokens", "benchmark_50k_article_regex", "benchmark_qdrant_10k_scaling"):
        hints = get_type_hints(getattr(bench_mod, fn_name))
        assert "return" in hints

    b2_src = (backend_root / "scripts/audit/benchmark_stage_b2_performance.py").read_text(encoding="utf-8")
    tree = ast.parse(b2_src)
    loaded_names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "settings_collection_name" not in loaded_names


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite_g7(type_: Any, compiler: Any, **kw: Any) -> str:
    return "TEXT"


@compiles(MYSQL_JSON, "sqlite")
def _compile_mysql_json_sqlite_g7(type_: Any, compiler: Any, **kw: Any) -> str:
    return "JSON"


class _SyncAsAsyncSessionG7:
    """Minimal async-compatible wrapper around a synchronous SQLite Session."""

    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    @property
    def bind(self) -> Any:
        return self._sync.get_bind()

    async def __aenter__(self) -> _SyncAsAsyncSessionG7:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._sync.close()

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        return self._sync.execute(stmt, params or {})

    async def scalar(self, stmt: Any, params: Any = None) -> Any:
        return self._sync.scalar(stmt, params or {})

    async def commit(self) -> None:
        self._sync.commit()

    async def close(self) -> None:
        self._sync.close()


def _make_sqlite_factory_g7() -> tuple[Any, Any]:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    sync_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def _factory() -> _SyncAsAsyncSessionG7:
        return _SyncAsAsyncSessionG7(sync_factory())

    return engine, _factory


@pytest.mark.asyncio
async def test_f25_gemini_embed_query_web_search_status_and_portable_fts() -> None:
    """Reproduces F-25: GeminiEmbeddingProvider lacks embed_query, WebSearch hides errors, FTS breaks on SQLite."""
    from app.providers.gemini_embedding_provider import GeminiEmbeddingProvider
    from app.retrieval.web_search import WebSearchEngine
    from app.storage.mysql_fulltext import MySQLFullTextSearch

    # 1. GeminiEmbeddingProvider must implement embed_query()
    gem_emb = GeminiEmbeddingProvider(api_key="dummy-key")
    assert hasattr(gem_emb, "embed_query")
    gem_emb.embed_one = AsyncMock(return_value=[0.25, 0.5])  # type: ignore[method-assign]
    vec = await gem_emb.embed_query("RBI repo rate")
    assert vec == [0.25, 0.5]
    gem_emb.embed_one.assert_awaited_once_with("RBI repo rate", task_type="RETRIEVAL_QUERY")

    # 2. WebSearchEngine must surface provider failure metadata instead of silent empty lists
    bad_resp_news = MagicMock(status_code=401, text="Unauthorized API key")
    bad_resp_ddg = MagicMock(status_code=202, text="<html><body>anomaly challenge</body></html>")
    bad_resp_ia = MagicMock(status_code=503, text="Service unavailable")

    async_client = MagicMock()
    async_client.__aenter__ = AsyncMock(return_value=async_client)
    async_client.__aexit__ = AsyncMock(return_value=False)
    async_client.get = AsyncMock(side_effect=[bad_resp_news, bad_resp_ia])
    async_client.post = AsyncMock(return_value=bad_resp_ddg)

    engine_ws = WebSearchEngine(newsdata_api_key="bad-key", serper_api_key="", tavily_api_key="")
    with patch("app.retrieval.web_search.httpx.AsyncClient", return_value=async_client):
        status_payload = await engine_ws.search_with_status("latest RBI repo rate", num_results=3)

    assert status_payload["results"] == []
    assert status_payload["status"] == "error"
    assert "newsdata" in status_payload["errors"]
    assert "duckduckgo" in status_payload["errors"]

    # 3. MySQLFullTextSearch must fall back cleanly on non-MySQL (SQLite) without MATCH/AGAINST syntax error
    engine, factory = _make_sqlite_factory_g7()
    try:
        async with factory() as db:
            np_obj = Newspaper(id=1, name="The Pioneer")
            issue = Issue(id=10, newspaper_id=1, issue_date=dt.date(2026, 11, 10), total_pages=3)
            page1 = Page(id=100, issue_id=10, page_number=1, is_advertisement_page=False)
            page6 = Page(id=101, issue_id=10, page_number=6, is_advertisement_page=False)
            db._sync.add_all([np_obj, issue, page1, page6])
            db._sync.flush()
            a1 = Article(
                id=1001,
                issue_id=10,
                primary_page_id=100,
                headline="Delhi AQI breaches hazardous mark on Diwali",
                full_text="PM2.5 levels crossed 2283 across 59 monitoring stations in Delhi.",
                article_type="news",
            )
            a2 = Article(
                id=1002,
                issue_id=10,
                primary_page_id=101,
                headline="Page 6 municipal tender notice",
                full_text="Routine water pipeline maintenance on page 6.",
                article_type="news",
            )
            db._sync.add_all([a1, a2])
            db._sync.flush()
            db._sync.add_all([
                ArticlePage(article_id=1001, page_id=100, page_number=1, block_order=1),
                ArticlePage(article_id=1002, page_id=101, page_number=6, block_order=1),
            ])
            await db.commit()

        fts = MySQLFullTextSearch(factory)  # type: ignore[arg-type]
        hits = await fts.search("Delhi AQI", top_k=5, filters={"exclude_pages": [6]})
        assert len(hits) == 1
        assert hits[0].article_id == 1001
    finally:
        engine.dispose()
