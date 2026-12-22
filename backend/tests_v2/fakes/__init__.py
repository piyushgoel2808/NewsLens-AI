"""Deterministic provider, storage, and database fakes for NewsLens-AI tests_v2."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import AsyncIterator
from datetime import date
from typing import Any
from unittest.mock import MagicMock

from app.models.article import (
    Article,
    ArticleCategory,
    ArticleChunk,
    ArticlePage,
    ArticleTable,
    Photo,
)
from app.models.entity import ArticleEntity, ArticleTopic, Entity, Topic
from app.models.ingestion import IngestionJob
from app.models.newspaper import Issue, Newspaper, Page
from app.providers.base import (
    Message,
    ModelResponse,
    OCRBlock,
    OCRResult,
    ProviderCapability,
    ToolDefinition,
)


class FakeChatProvider:
    """Deterministic, zero-network ChatModelProvider / VisionModelProvider fake."""

    def __init__(
        self,
        responses: list[str | dict[str, Any] | Exception] | None = None,
        default_text: str = "Grounded synthesis based on [The Pioneer, 2026-11-10, Page 1].",
        provider_name: str = "fake_chat",
        model_name: str = "fake-llm-v1",
    ) -> None:
        self.responses = list(responses or [])
        self.default_text = default_text
        self._provider_name = provider_name
        self.model_name = model_name
        self.calls: list[dict[str, Any]] = []

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def capability(self) -> ProviderCapability:
        return ProviderCapability(
            supports_vision=True,
            supports_tool_use=True,
            supports_structured_output=True,
            supports_streaming=True,
            context_window=128000,
        )

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        response_schema: dict[str, Any] | None = None,
        stream: bool = False,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        **kwargs: Any,
    ) -> ModelResponse:
        self.calls.append({
            "messages": messages,
            "temperature": temperature,
            "response_schema": response_schema,
            "kwargs": kwargs,
        })
        parsed: Any = None
        if self.responses:
            nxt = self.responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            if isinstance(nxt, dict):
                parsed = nxt
                text = json.dumps(nxt)
            else:
                text = str(nxt)
        else:
            text = self.default_text

        return ModelResponse(
            text=text,
            model=self.model_name,
            provider=self._provider_name,
            input_tokens=50,
            output_tokens=25,
            parsed=parsed,
        )

    async def complete_stream(
        self,
        messages: list[Message],
        max_tokens: int = 4096,
        temperature: float = 0.0,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        resp = await self.complete(messages, temperature=temperature, max_tokens=max_tokens, **kwargs)
        words = resp.text.split(" ")
        for idx, word in enumerate(words):
            suffix = " " if idx < len(words) - 1 else ""
            yield word + suffix

    async def analyze_image(
        self,
        image_bytes: bytes,
        prompt: str,
        response_schema: dict[str, Any] | None = None,
        max_tokens: int = 4096,
    ) -> ModelResponse:
        return await self.complete(
            messages=[Message(role="user", content=prompt)],
            response_schema=response_schema,
            max_tokens=max_tokens,
        )


class FakeEmbeddingProvider:
    """Deterministic hash-based embedding provider producing normalized vectors."""

    def __init__(self, dim: int = 768, name: str = "fake_embed") -> None:
        self._dim = dim
        self._name = name
        self.calls: list[list[str]] = []

    @property
    def capability(self) -> ProviderCapability:
        return ProviderCapability(embedding_dim=self._dim)

    @property
    def provider_name(self) -> str:
        return self._name

    @property
    def embedding_dim(self) -> int:
        return self._dim

    def _encode_deterministic(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        tokens = [t.lower().strip(".,:;!?()[]{}\"'") for t in text.split() if len(t) >= 3]
        if not tokens:
            tokens = ["empty"]
        for tok in tokens:
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dim
            sign = 1.0 if (digest[4] % 2 == 0) else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._encode_deterministic(t) for t in texts]

    async def embed_one(self, text: str) -> list[float]:
        self.calls.append([text])
        return self._encode_deterministic(text)


class FakeOCREngine:
    """Deterministic OCR provider returning preconfigured OCRBlocks."""

    def __init__(self, blocks: list[OCRBlock] | None = None, confidence: float = 0.94) -> None:
        self.blocks = list(
            blocks
            or [
                OCRBlock(text="HINDUSTAN TIMES | NEW DELHI | NOVEMBER 10, 2026", bbox=(40, 15, 920, 48), confidence=0.97),
                OCRBlock(text="clean energy transition accelerates across northern grid", bbox=(40, 90, 600, 140), confidence=0.95),
            ]
        )
        self.confidence = confidence
        self.calls: int = 0

    @property
    def provider_name(self) -> str:
        return "fake_ocr"

    async def ocr(self, image_bytes: bytes, lang_hint: str | None = None) -> OCRResult:
        self.calls += 1
        full_text = "\n".join(b.text for b in self.blocks)
        return OCRResult(
            blocks=self.blocks,
            full_text=full_text,
            mean_confidence=self.confidence,
            language=lang_hint or "en",
        )


class InMemoryObjectStore:
    """Stateful in-memory MinIO/ObjectStore fake supporting put, get, delete, delete_prefix, and list_objects."""

    def __init__(self) -> None:
        self.buckets: dict[str, dict[str, bytes]] = {}
        self.fail_next_put: bool = False

    async def startup(self) -> None:
        pass

    async def ensure_bucket(self, bucket: str) -> None:
        self.buckets.setdefault(bucket, {})

    async def put(self, bucket: str, key: str, data: bytes, content_type: str = "") -> str:
        if self.fail_next_put:
            self.fail_next_put = False
            raise RuntimeError("Simulated object store put failure")
        self.buckets.setdefault(bucket, {})[key] = data
        return key

    async def get(self, bucket: str, key: str) -> bytes:
        if key not in self.buckets.get(bucket, {}):
            raise FileNotFoundError(f"NoSuchKey: {bucket}/{key}")
        return self.buckets[bucket][key]

    async def delete(self, bucket: str, key: str) -> None:
        self.buckets.get(bucket, {}).pop(key, None)

    async def delete_prefix(self, bucket: str, prefix: str) -> int:
        b = self.buckets.get(bucket, {})
        keys = [k for k in b if k.startswith(prefix)]
        for k in keys:
            del b[k]
        return len(keys)

    async def list_objects(self, bucket: str, prefix: str = "") -> list[str]:
        b = self.buckets.get(bucket, {})
        return sorted(k for k in b if k.startswith(prefix))


class StatefulFakeSession:
    """Stateful in-memory AsyncSession fake tracking relational entities and ON DELETE behaviors."""

    def __init__(self) -> None:
        self.newspaper = Newspaper(id=1, name="The Pioneer", default_language="en")
        self.issue: Issue | None = Issue(
            id=1,
            newspaper_id=1,
            newspaper=self.newspaper,
            issue_date=date(2026, 11, 10),
            edition="Delhi",
            language="en",
            ingestion_status="pending",
        )
        self.pages: list[Page] = []
        self.articles: list[Article] = []
        self.article_pages: list[ArticlePage] = []
        self.article_chunks: list[ArticleChunk] = []
        self.article_entities: list[ArticleEntity] = []
        self.article_topics: list[ArticleTopic] = []
        self.photos: list[Photo] = []
        self.tables: list[ArticleTable] = []
        self.categories: list[ArticleCategory] = []
        self.entities: list[Entity] = []
        self.topics: list[Topic] = []
        self.jobs: list[IngestionJob] = []
        self._next_id = 100

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None and hasattr(obj, "id"):
            self._next_id += 1
            obj.id = self._next_id
        if isinstance(obj, Page):
            self.pages.append(obj)
        elif isinstance(obj, Article):
            self.articles.append(obj)
        elif isinstance(obj, ArticlePage):
            self.article_pages.append(obj)
        elif isinstance(obj, ArticleChunk):
            self.article_chunks.append(obj)
        elif isinstance(obj, Photo):
            self.photos.append(obj)
        elif isinstance(obj, ArticleTable):
            self.tables.append(obj)
        elif isinstance(obj, ArticleCategory):
            self.categories.append(obj)
        elif isinstance(obj, Entity):
            self.entities.append(obj)
        elif isinstance(obj, Topic):
            self.topics.append(obj)
        elif isinstance(obj, ArticleTopic):
            self.article_topics.append(obj)
        elif isinstance(obj, ArticleEntity):
            self.article_entities.append(obj)
        elif isinstance(obj, IngestionJob):
            self.jobs.append(obj)
        elif isinstance(obj, Issue):
            self.issue = obj

    async def delete(self, obj: Any) -> None:
        if obj is self.issue:
            self.issue = None

    async def flush(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def refresh(self, obj: Any) -> None:
        pass

    async def rollback(self) -> None:
        pass

    import contextlib

    @contextlib.asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        yield

    async def get(self, entity: Any, ident: Any) -> Any:
        if entity is Issue and self.issue and self.issue.id == ident:
            return self.issue
        if entity is Newspaper and self.newspaper.id == ident:
            return self.newspaper
        if entity is Page:
            return next((p for p in self.pages if p.id == ident), None)
        return None

    async def execute(self, stmt: Any) -> Any:
        sql_str = str(stmt)
        res = MagicMock()

        if sql_str.strip().upper().startswith("DELETE"):
            tbl = getattr(stmt, "table", None)
            tname = getattr(tbl, "name", "") if tbl is not None else ""
            if tname == "articles":
                deleted_ids = {a.id for a in self.articles}
                self.articles.clear()
                for ph in self.photos:
                    if ph.article_id in deleted_ids:
                        ph.article_id = None
                for tb in self.tables:
                    if tb.article_id in deleted_ids:
                        tb.article_id = None
            elif tname == "article_pages":
                self.article_pages.clear()
            elif tname == "article_chunks":
                self.article_chunks.clear()
            elif tname == "article_entities":
                self.article_entities.clear()
            elif tname == "article_topics":
                self.article_topics.clear()
            elif tname == "photos":
                self.photos.clear()
            elif tname in ("tables", "article_tables"):
                self.tables.clear()
            elif tname == "pages":
                self.pages.clear()
            return res

        if "SELECT newspapers.name" in sql_str:
            res.scalars.return_value.all.return_value = [self.newspaper.name]
        elif "FROM issues" in sql_str:
            if "count(issues.id)" in sql_str.lower():
                res.scalar.return_value = 0
            else:
                res.scalar_one_or_none.return_value = self.issue
                res.scalars.return_value.all.return_value = [self.issue] if self.issue else []
        elif "FROM newspapers" in sql_str:
            res.scalar_one_or_none.return_value = self.newspaper
            res.scalars.return_value.all.return_value = [self.newspaper]
        elif "FROM pages" in sql_str:
            if "pages.page_number =" in sql_str:
                pno = stmt.compile().params.get("page_number_1", 1)
                found = next((p for p in self.pages if p.page_number == pno), None)
                res.scalar_one_or_none.return_value = found
            elif "SELECT pages.id \nFROM pages" in sql_str or "SELECT pages.id FROM pages" in sql_str:
                res.scalars.return_value.all.return_value = [p.id for p in self.pages]
            else:
                res.scalars.return_value.all.return_value = list(self.pages)
        elif "FROM articles" in sql_str:
            if "SELECT articles.id \nFROM articles" in sql_str or "SELECT articles.id FROM articles" in sql_str:
                res.scalars.return_value.all.return_value = [a.id for a in self.articles]
            else:
                res.scalars.return_value.all.return_value = list(self.articles)
        else:
            res.scalar_one_or_none.return_value = None
            res.scalars.return_value.all.return_value = []
        return res
