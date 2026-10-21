"""Print Hub: состояние задания в CUPS, диагностика шлюзов и принтеров.

Только новые nullable-колонки; данные не меняются.

Revision ID: 082_print_diagnostics
Revises: 081_print_hub
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import JSONType

revision = "082_print_diagnostics"
down_revision = "081_print_hub"
branch_labels = None
depends_on = None

_COLUMNS = {
    "print_jobs": [
        ("external_state", lambda: sa.Column("external_state", sa.String(length=30), nullable=True)),
        ("external_state_at", lambda: sa.Column("external_state_at", sa.DateTime(timezone=True), nullable=True)),
        ("external_message", lambda: sa.Column("external_message", sa.String(length=500), nullable=True)),
    ],
    "printers": [("diagnostics", lambda: sa.Column("diagnostics", JSONType(), nullable=True))],
    "print_gateways": [("diagnostics", lambda: sa.Column("diagnostics", JSONType(), nullable=True))],
}


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {item["name"] for item in inspector.get_columns(table)}


def upgrade() -> None:
    for table, columns in _COLUMNS.items():
        existing = _columns(table)
        for name, make in columns:
            if name not in existing:
                op.add_column(table, make())


def downgrade() -> None:
    for table, columns in _COLUMNS.items():
        existing = _columns(table)
        for name, _make in columns:
            if name in existing:
                with op.batch_alter_table(table) as batch:
                    batch.drop_column(name)
