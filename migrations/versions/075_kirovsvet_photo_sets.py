"""Несколько фото у новости и работы на сайте Кировсвет.

Revision ID: 075_kirovsvet_photo_sets
Revises: 074_kirovsvet_plans_works
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "075_kirovsvet_photo_sets"
down_revision = "074_kirovsvet_plans_works"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    if table not in set(sa.inspect(bind).get_table_names()):
        return set()
    return {item["name"] for item in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "image_names" not in _columns("kirovsvet_news"):
        op.add_column("kirovsvet_news", sa.Column("image_names", sa.Text(), nullable=True))
    if "image_names" not in _columns("kirovsvet_works"):
        op.add_column("kirovsvet_works", sa.Column("image_names", sa.Text(), nullable=True))


def downgrade() -> None:
    if "image_names" in _columns("kirovsvet_works"):
        op.drop_column("kirovsvet_works", "image_names")
    if "image_names" in _columns("kirovsvet_news"):
        op.drop_column("kirovsvet_news", "image_names")
