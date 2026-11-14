"""Dense Vector Embedding and Qdrant Indexing Engine for Newspaper Chunks."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.ingestion.chunker import DocumentChunk
from app.models.article import ArticleChunk
from app.providers.base import EmbeddingProvider
from app.providers.registry import get_registry
from app.storage.base import VectorPoint
from app.storage.qdrant_store import QdrantStore

logger = get_logger(__name__)


@dataclass
class ChunkIndexingItem:
    """Consolidated chunk and payload metadata for whole-issue bulk vector indexing."""

    article_id: int
    issue_id: int
    newspaper_name: str
    issue_date: str
    headline: str
    section: str | None
    article_type: str
    prominence_score: float
    page_numbers: list[int]
    entities: list[str]
    topics: list[str]
    chunk: DocumentChunk
    has_photo: bool = False
    has_table: bool = False
    chunk_type: str = "text"
    has_visual_data: bool = False
    visual_type: str | None = None
    bbox: list[float] | None = None
    photo_description: str | None = None
    newspaper_id: int | None = None
    category: str | None = None
    author: str | None = None
    location: str | None = None
    is_front_page: bool = False


class ArticleEmbedder:
    """Embeds article chunks and synchronizes vector points into Qdrant and MySQL."""

    def __init__(
        self,
        db: AsyncSession,
        qdrant: QdrantStore | None = None,
        embed_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._db = db
        self._settings = get_settings()
        self._qdrant = qdrant or QdrantStore(self._settings.qdrant)
        self._provider = embed_provider

    def _get_embedding_provider(self) -> EmbeddingProvider:
        """Resolve configured embedding provider."""
        if self._provider:
            return self._provider
        registry = get_registry()
        provider = registry.get_provider("embedding")
        if not isinstance(provider, EmbeddingProvider):
            raise TypeError(f"Provider {provider} does not implement EmbeddingProvider")
        return provider

    async def embed_and_index_chunks(
        self,
        article_id: int,
        issue_id: int,
        newspaper_name: str,
        issue_date: str,
        headline: str,
        section: str | None,
        article_type: str,
        prominence_score: float,
        page_numbers: list[int],
        entities: list[str],
        topics: list[str],
        chunks: list[DocumentChunk],
        has_photo: bool = False,
        has_table: bool = False,
        chunk_type: str = "text",
        has_visual_data: bool = False,
        visual_type: str | None = None,
        bbox: list[float] | None = None,
        photo_description: str | None = None,
        newspaper_id: int | None = None,
        category: str | None = None,
        author: str | None = None,
        location: str | None = None,
        is_front_page: bool | None = None,
    ) -> list[str]:
        """Embed a batch of document chunks, upsert to Qdrant, and persist ArticleChunk records."""
        if not chunks:
            return []

        # 1. Enrich chunk texts with visual/infographic context when present and embed into 768d MRL space
        texts_to_embed: list[str] = []
        for c in chunks:
            if (has_visual_data or chunk_type == "visual" or photo_description) and photo_description:
                v_label = visual_type or "visual_asset"
                texts_to_embed.append(
                    f"[Visual Asset: {v_label}] Headline: {headline} | Visual Description & Data: {photo_description} | Content: {c.text}"
                )
            else:
                texts_to_embed.append(c.text)

        provider = self._get_embedding_provider()
        try:
            vectors = await provider.embed(texts_to_embed, task_type="RETRIEVAL_DOCUMENT")  # type: ignore[call-arg]
        except TypeError:
            vectors = await provider.embed(texts_to_embed)

        vector_ids: list[str] = []
        qdrant_points: list[VectorPoint] = []

        # 2. Prepare points for Qdrant and records for MySQL
        for i, chunk in enumerate(chunks):
            point_id = str(uuid.uuid4())
            vector_ids.append(point_id)

            issue_date_int = (
                int(issue_date[:10].replace("-", ""))
                if issue_date and len(issue_date) >= 10 and issue_date[:10].replace("-", "").isdigit()
                else 0
            )
            payload = {
                "article_id": article_id,
                "issue_id": issue_id,
                "newspaper_id": newspaper_id,
                "newspaper_name": newspaper_name,
                "issue_date": issue_date,
                "issue_date_int": issue_date_int,
                "headline": headline,
                "section": section or "National",
                "category": category or section or "Other",
                "author": author or "",
                "location": location or "",
                "is_front_page": bool(is_front_page) if is_front_page is not None else (1 in page_numbers),
                "article_type": article_type,
                "prominence_score": prominence_score,
                "has_photo": has_photo,
                "has_table": has_table,
                "has_visual_data": has_visual_data or (chunk_type == "visual"),
                "visual_type": visual_type,
                "chunk_type": chunk_type,
                "chunk_index": chunk.chunk_index,
                "page_numbers": page_numbers,
                "entities": entities,
                "topics": topics,
                "chunk_text": chunk.text,
                "raw_text": chunk.raw_text,
                "bbox": bbox or [],
                "photo_description": photo_description or "",
            }

            qdrant_points.append(
                VectorPoint(
                    id=point_id,
                    vector=vectors[i],
                    payload=payload,
                )
            )

            # Create MySQL record
            chunk_record = ArticleChunk(
                article_id=article_id,
                chunk_index=chunk.chunk_index,
                chunk_type=chunk_type,
                text=chunk.text,
                token_count=chunk.token_count,
                embedding_vector_id=point_id,
            )
            self._db.add(chunk_record)

        # 3. Upsert to Qdrant
        await self._qdrant.upsert(qdrant_points)
        await self._db.flush()

        logger.info(
            "Article chunks embedded and indexed in Qdrant",
            extra={
                "article_id": article_id,
                "chunk_type": chunk_type,
                "chunks_count": len(chunks),
                "point_ids": vector_ids[:3],
            },
        )

        return vector_ids

    async def bulk_embed_and_index_issue(
        self,
        items: list[ChunkIndexingItem],
        batch_size: int = 64,
    ) -> int:
        """Batch embed all issue chunks, execute bulk Qdrant upsert, and persist ArticleChunk records in MySQL."""
        if not items:
            return 0

        provider = self._get_embedding_provider()
        is_gemini = getattr(provider, "provider_name", "") in ("gemini_embedding", "gemini")

        # 1. Batch embedding calls in chunks of batch_size (e.g. 64)
        all_texts = [item.chunk.text for item in items]
        all_vectors: list[list[float]] = []

        for i in range(0, len(all_texts), batch_size):
            text_batch = all_texts[i : i + batch_size]
            if is_gemini:
                try:
                    batch_vectors = await provider.embed(text_batch, task_type="RETRIEVAL_DOCUMENT")  # type: ignore[call-arg]
                except TypeError:
                    batch_vectors = await provider.embed(text_batch)
            else:
                batch_vectors = await provider.embed(text_batch)
            all_vectors.extend(batch_vectors)

        # 2. Build Qdrant points and MySQL ArticleChunk records
        qdrant_points: list[VectorPoint] = []
        for item, vector in zip(items, all_vectors, strict=False):
            point_id = str(uuid.uuid4())
            issue_date_int = (
                int(item.issue_date[:10].replace("-", ""))
                if item.issue_date and len(item.issue_date) >= 10 and item.issue_date[:10].replace("-", "").isdigit()
                else 0
            )
            payload = {
                "article_id": item.article_id,
                "issue_id": item.issue_id,
                "newspaper_id": item.newspaper_id,
                "newspaper_name": item.newspaper_name,
                "issue_date": item.issue_date,
                "issue_date_int": issue_date_int,
                "headline": item.headline,
                "section": item.section or "National",
                "category": item.category or item.section or "Other",
                "author": item.author or "",
                "location": item.location or "",
                "is_front_page": bool(item.is_front_page or (1 in item.page_numbers)),
                "article_type": item.article_type,
                "prominence_score": item.prominence_score,
                "has_photo": item.has_photo,
                "has_table": item.has_table,
                "has_visual_data": item.has_visual_data or (item.chunk_type == "visual"),
                "visual_type": item.visual_type,
                "chunk_type": item.chunk_type,
                "chunk_index": item.chunk.chunk_index,
                "page_numbers": item.page_numbers,
                "entities": item.entities,
                "topics": item.topics,
                "chunk_text": item.chunk.text,
                "raw_text": item.chunk.raw_text,
                "bbox": item.bbox or [],
                "photo_description": item.photo_description or "",
            }

            qdrant_points.append(
                VectorPoint(
                    id=point_id,
                    vector=vector,
                    payload=payload,
                )
            )

            chunk_record = ArticleChunk(
                article_id=item.article_id,
                chunk_index=item.chunk.chunk_index,
                chunk_type=item.chunk_type,
                text=item.chunk.text,
                token_count=item.chunk.token_count,
                embedding_vector_id=point_id,
            )
            self._db.add(chunk_record)

        # 3. Single bulk upsert to Qdrant
        await self._qdrant.upsert(qdrant_points)
        await self._db.flush()

        logger.info(
            "Bulk issue indexing completed in Qdrant and MySQL",
            extra={"total_chunks": len(items)},
        )
        return len(items)

    async def delete_issue_vectors(self, issue_id: int) -> None:
        """Purge all vector points associated with an issue_id from Qdrant."""
        try:
            await self._qdrant.delete_by_filter({"issue_id": issue_id})
            logger.info("Purged Qdrant vectors for issue", extra={"issue_id": issue_id})
        except Exception as e:
            logger.warning(
                "Could not delete Qdrant vectors for issue",
                extra={"issue_id": issue_id, "error": str(e)},
            )
