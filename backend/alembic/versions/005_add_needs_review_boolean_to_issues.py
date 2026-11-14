"""Add needs_review boolean column to issues and migrate legacy status.

Revision ID: 005
Revises: 004
Create Date: 2026-11-12
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Add dedicated needs_review boolean column with server default 0
    op.add_column(
        "issues",
        sa.Column(
            "needs_review",
            sa.Boolean(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )

    # 2. Migrate legacy 'needs_review' ingestion_status rows:
    # Flag needs_review=1 and normalize ingestion_status to 'completed'
    op.execute(
        "UPDATE issues SET needs_review = 1 WHERE ingestion_status = 'needs_review'"
    )
    op.execute(
        "UPDATE issues SET ingestion_status = 'completed' WHERE ingestion_status = 'needs_review'"
    )


def downgrade() -> None:
    # Reverse: Restore legacy ingestion_status for issues that needed review
    op.execute(
        "UPDATE issues SET ingestion_status = 'needs_review' WHERE needs_review = 1 AND ingestion_status = 'completed'"
    )
    op.drop_column("issues", "needs_review")
