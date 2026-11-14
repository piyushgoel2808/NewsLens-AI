"""Align article_type enum values with comprehensive taxonomy.

Revision ID: 006
Revises: 005
Create Date: 2026-11-14
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "006"
down_revision: str | None = "005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Expand article_type enum to include opinion, analysis, table_data, letter, etc.
    op.execute(
        "ALTER TABLE articles MODIFY COLUMN article_type "
        "ENUM('news', 'editorial', 'opinion', 'analysis', 'advertisement', "
        "'sidebar', 'photo_caption', 'table_data', 'table_content', 'letter', "
        "'obituary', 'review', 'teaser', 'index', 'continuation', 'unknown') "
        "NOT NULL DEFAULT 'unknown'"
    )


def downgrade() -> None:
    # Revert back to original 8 enum values (normalizing unknown types to 'unknown')
    op.execute(
        "UPDATE articles SET article_type = 'unknown' "
        "WHERE article_type NOT IN ('news', 'editorial', 'sidebar', 'advertisement', "
        "'photo_caption', 'table_content', 'continuation', 'unknown')"
    )
    op.execute(
        "ALTER TABLE articles MODIFY COLUMN article_type "
        "ENUM('news', 'editorial', 'sidebar', 'advertisement', "
        "'photo_caption', 'table_content', 'continuation', 'unknown') "
        "NOT NULL DEFAULT 'unknown'"
    )
