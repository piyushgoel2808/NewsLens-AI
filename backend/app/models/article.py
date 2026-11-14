"""SQLAlchemy ORM models: Article, ArticlePage, ArticleChunk, Photo, Table."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.mysql import JSON, LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

_ARTICLE_TYPES = (
    "news",
    "editorial",
    "opinion",
    "analysis",
    "advertisement",
    "sidebar",
    "photo_caption",
    "table_data",
    "table_content",
    "letter",
    "obituary",
    "review",
    "teaser",
    "index",
    "continuation",
    "unknown",
)


class ArticleCategory(Base):
    """Canonical newsroom category taxonomy."""

    __tablename__ = "article_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("article_categories.id", ondelete="SET NULL"), nullable=True
    )

    articles: Mapped[list[Article]] = relationship("Article", back_populates="category")


class Article(Base):
    __tablename__ = "articles"
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        Index("ix_articles_prominence", "prominence_score"),
        Index("ft_articles_headline_text", "headline", "full_text", mysql_prefix="FULLTEXT"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("issues.id", ondelete="CASCADE"), nullable=False, index=True
    )
    primary_page_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("pages.id", ondelete="SET NULL"), index=True
    )
    category_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("article_categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    category_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    headline: Mapped[str | None] = mapped_column(String(1024))
    subheadline: Mapped[str | None] = mapped_column(String(1024))
    byline_author: Mapped[str | None] = mapped_column(String(512))
    section: Mapped[str | None] = mapped_column(String(255), index=True)
    printed_section: Mapped[str | None] = mapped_column(String(128), nullable=True)
    article_type: Mapped[str] = mapped_column(
        Enum(*_ARTICLE_TYPES, name="article_type_enum"),
        default="unknown",
        nullable=False,
    )
    language: Mapped[str | None] = mapped_column(String(10), index=True)
    # Computed from: page number, headline font size, column span, word count, presence of photo
    prominence_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    word_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    full_text: Mapped[str | None] = mapped_column(LONGTEXT)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    issue: Mapped[Any] = relationship("Issue", back_populates="articles")
    category: Mapped[ArticleCategory | None] = relationship("ArticleCategory", back_populates="articles")
    article_pages: Mapped[list[ArticlePage]] = relationship(
        "ArticlePage", back_populates="article", cascade="all, delete-orphan"
    )
    chunks: Mapped[list[ArticleChunk]] = relationship(
        "ArticleChunk", back_populates="article", cascade="all, delete-orphan"
    )
    photos: Mapped[list[Photo]] = relationship(
        "Photo", back_populates="article", cascade="all, delete-orphan"
    )
    tables: Mapped[list[ArticleTable]] = relationship(
        "ArticleTable", back_populates="article", cascade="all, delete-orphan"
    )
    article_entities: Mapped[list[Any]] = relationship(
        "ArticleEntity", back_populates="article", cascade="all, delete-orphan"
    )
    article_topics: Mapped[list[Any]] = relationship(
        "ArticleTopic", back_populates="article", cascade="all, delete-orphan"
    )
    article_events: Mapped[list[Any]] = relationship(
        "ArticleEvent", back_populates="article", cascade="all, delete-orphan"
    )

    @property
    def is_front_page(self) -> bool:
        """Derive front-page status from page mappings (never from Article.section)."""
        try:
            insp = sa_inspect(self)
            if "article_pages" in insp.unloaded:
                return False
        except Exception:
            pass
        return any(ap.page_number == 1 for ap in (self.article_pages or []))


class ArticlePage(Base):
    """Junction: one article can span multiple pages."""

    __tablename__ = "article_pages"
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        Index("ix_article_pages_article_page", "article_id", "page_number"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # bboxes on this page for this article
    bbox_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    block_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    printed_page_number: Mapped[str | None] = mapped_column(String(50), nullable=True)

    article: Mapped[Article] = relationship("Article", back_populates="article_pages")


class ArticleChunk(Base):
    """Sub-chunk of an article's full_text for embedding/retrieval."""

    __tablename__ = "article_chunks"
    __mapper_args__ = {"confirm_deleted_rows": False}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_type: Mapped[str] = mapped_column(String(20), default="text", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # UUID string pointing to the Qdrant point ID; MySQL never stores the raw vector
    embedding_vector_id: Mapped[str | None] = mapped_column(String(255))

    article: Mapped[Article] = relationship("Article", back_populates="chunks")


class Photo(Base):
    __tablename__ = "photos"
    __mapper_args__ = {"confirm_deleted_rows": False}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="SET NULL")
    )
    page_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    bbox_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    caption: Mapped[str | None] = mapped_column(Text)
    vlm_description: Mapped[str | None] = mapped_column(Text)
    visual_type: Mapped[str | None] = mapped_column(String(50))
    object_key: Mapped[str | None] = mapped_column(String(512))  # MinIO key

    article: Mapped[Article | None] = relationship("Article", back_populates="photos")


class ArticleTable(Base):
    """Extracted table from a page."""

    __tablename__ = "tables"
    __mapper_args__ = {"confirm_deleted_rows": False}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="SET NULL")
    )
    page_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("pages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    bbox_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    extracted_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # Structured table data
    object_key: Mapped[str | None] = mapped_column(String(512))

    article: Mapped[Article | None] = relationship("Article", back_populates="tables")
