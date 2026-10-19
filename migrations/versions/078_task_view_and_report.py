"""Просмотр задачи и отчёт о выполнении.

Revision ID: 078_task_view_and_report
Revises: 077_assigned_tasks
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "078_task_view_and_report"
down_revision = "077_assigned_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "assigned_tasks" not in tables:
        return
    columns = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("assigned_tasks")}
    if "viewed_at" not in columns:
        op.add_column("assigned_tasks", sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=True))
    if "completion_note" not in columns:
        op.add_column(
            "assigned_tasks",
            sa.Column("completion_note", sa.Text(), nullable=False, server_default=""),
        )


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "assigned_tasks" not in tables:
        return
    columns = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("assigned_tasks")}
    if "completion_note" in columns:
        op.drop_column("assigned_tasks", "completion_note")
    if "viewed_at" in columns:
        op.drop_column("assigned_tasks", "viewed_at")
