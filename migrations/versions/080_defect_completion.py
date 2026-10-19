"""Закрытие дефекта через форму выполнения и разовый бланк.

Revision ID: 080_defect_completion
Revises: 079_messenger_chat_tools
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "080_defect_completion"
down_revision = "079_messenger_chat_tools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    defect_columns = {column["name"] for column in inspector.get_columns("defects")}
    additions = (
        ("completion_at", sa.Column("completion_at", sa.DateTime(timezone=True), nullable=True)),
        ("completion_by_id", sa.Column("completion_by_id", GUID(), nullable=True)),
        ("completion_form_number", sa.Column("completion_form_number", sa.String(length=100), nullable=True)),
        ("completion_description", sa.Column("completion_description", sa.Text(), nullable=True)),
    )
    for name, column in additions:
        if name not in defect_columns:
            op.add_column("defects", column)
    if bind.dialect.name != "sqlite":
        foreign_keys = {item.get("name") for item in inspector.get_foreign_keys("defects")}
        if "fk_defects_completion_by_users" not in foreign_keys:
            op.create_foreign_key(
                "fk_defects_completion_by_users",
                "defects",
                "users",
                ["completion_by_id"],
                ["id"],
                ondelete="SET NULL",
            )

    inspector = sa.inspect(bind)
    blank_columns = {column["name"] for column in inspector.get_columns("work_order_blanks")}
    if "defect_id" not in blank_columns:
        op.add_column(
            "work_order_blanks",
            sa.Column("defect_id", GUID(), sa.ForeignKey("defects.id", ondelete="CASCADE"), nullable=True),
        )
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("work_order_blanks")}
    if "ix_work_order_blanks_defect_id" not in indexes:
        op.create_index("ix_work_order_blanks_defect_id", "work_order_blanks", ["defect_id"])
    if "uq_work_order_blanks_defect" not in indexes:
        op.create_index(
            "uq_work_order_blanks_defect",
            "work_order_blanks",
            ["defect_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL AND plan_id IS NULL AND defect_id IS NOT NULL"),
            sqlite_where=sa.text("deleted_at IS NULL AND plan_id IS NULL AND defect_id IS NOT NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes("work_order_blanks")}
    if "uq_work_order_blanks_defect" in indexes:
        op.drop_index("uq_work_order_blanks_defect", table_name="work_order_blanks")
    if "ix_work_order_blanks_defect_id" in indexes:
        op.drop_index("ix_work_order_blanks_defect_id", table_name="work_order_blanks")
    blank_columns = {column["name"] for column in inspector.get_columns("work_order_blanks")}
    if "defect_id" in blank_columns:
        op.drop_column("work_order_blanks", "defect_id")

    inspector = sa.inspect(bind)
    if bind.dialect.name != "sqlite":
        foreign_keys = {item.get("name") for item in inspector.get_foreign_keys("defects")}
        if "fk_defects_completion_by_users" in foreign_keys:
            op.drop_constraint("fk_defects_completion_by_users", "defects", type_="foreignkey")
    names = {column["name"] for column in inspector.get_columns("defects")}
    for name in ("completion_description", "completion_form_number", "completion_by_id", "completion_at"):
        if name in names:
            op.drop_column("defects", name)
