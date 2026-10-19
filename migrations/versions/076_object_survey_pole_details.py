"""Обследование: номер существующей опоры, признаки и комментарий.

Revision ID: 076_object_survey_pole_details
Revises: 075_kirovsvet_photo_sets
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "076_object_survey_pole_details"
down_revision = "075_kirovsvet_photo_sets"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    if table not in set(sa.inspect(bind).get_table_names()):
        return set()
    return {item["name"] for item in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    cols = _columns("object_survey_poles")
    if not cols:
        return
    if "pole_number" not in cols:
        op.add_column("object_survey_poles", sa.Column("pole_number", sa.String(length=64), nullable=True))
    if "keep_wires" not in cols:
        op.add_column(
            "object_survey_poles",
            sa.Column("keep_wires", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "high_voltage" not in cols:
        op.add_column(
            "object_survey_poles",
            sa.Column("high_voltage", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "has_cabinets" not in cols:
        op.add_column(
            "object_survey_poles",
            sa.Column("has_cabinets", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    cols = _columns("object_survey_poles")
    if "has_cabinets" in cols:
        op.drop_column("object_survey_poles", "has_cabinets")
    if "high_voltage" in cols:
        op.drop_column("object_survey_poles", "high_voltage")
    if "keep_wires" in cols:
        op.drop_column("object_survey_poles", "keep_wires")
    if "pole_number" in cols:
        op.drop_column("object_survey_poles", "pole_number")
