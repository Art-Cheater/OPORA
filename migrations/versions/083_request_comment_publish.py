"""Публикация комментария заявки на сайт Кировсвета.

Только новые nullable-колонки; внутренний текст комментария не меняется.

Revision ID: 083_request_comment_publish
Revises: 082_print_diagnostics
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "083_request_comment_publish"
down_revision = "082_print_diagnostics"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {item["name"] for item in inspector.get_columns(table)}


def upgrade() -> None:
    existing = _columns("comments")
    if "published_body" not in existing:
        op.add_column("comments", sa.Column("published_body", sa.Text(), nullable=True))
    if "published_at" not in existing:
        op.add_column("comments", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    existing = _columns("comments")
    if "published_at" in existing:
        with op.batch_alter_table("comments") as batch:
            batch.drop_column("published_at")
    if "published_body" in existing:
        with op.batch_alter_table("comments") as batch:
            batch.drop_column("published_body")
