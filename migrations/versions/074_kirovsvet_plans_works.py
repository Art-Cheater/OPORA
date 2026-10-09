"""Планы строительства и работы на сайте Кировсвет.

Revision ID: 074_kirovsvet_plans_works
Revises: 073_external_projects
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "074_kirovsvet_plans_works"
down_revision = "073_external_projects"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    names = _tables()
    if "kirovsvet_plans" not in names:
        op.create_table(
            "kirovsvet_plans",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("plan_year", sa.Integer(), nullable=False),
            sa.Column("address", sa.String(length=300), nullable=False),
            sa.Column("deadline", sa.String(length=120), nullable=False),
            sa.Column("luminaire_count", sa.Integer(), nullable=False),
            sa.Column("length_km", sa.Numeric(6, 2), nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_kirovsvet_plans_year", "kirovsvet_plans", ["plan_year"])
    if "kirovsvet_works" not in names:
        op.create_table(
            "kirovsvet_works",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("image_name", sa.String(length=80), nullable=True),
            sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_kirovsvet_works_created", "kirovsvet_works", ["created_at"])


def downgrade() -> None:
    names = _tables()
    if "kirovsvet_works" in names:
        op.drop_index("ix_kirovsvet_works_created", table_name="kirovsvet_works")
        op.drop_table("kirovsvet_works")
    if "kirovsvet_plans" in names:
        op.drop_index("ix_kirovsvet_plans_year", table_name="kirovsvet_plans")
        op.drop_table("kirovsvet_plans")
