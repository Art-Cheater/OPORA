"""Задачи директора, исполнитель дефекта и задача в плане работ.

Revision ID: 077_assigned_tasks
Revises: 076_object_survey_pole_details
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "077_assigned_tasks"
down_revision = "076_object_survey_pole_details"
branch_labels = None
depends_on = None

_TASK_CHECK = (
    "(request_id IS NOT NULL AND defect_id IS NULL AND task_id IS NULL) OR "
    "(request_id IS NULL AND defect_id IS NOT NULL AND task_id IS NULL) OR "
    "(request_id IS NULL AND defect_id IS NULL AND task_id IS NOT NULL)"
)
_OLD_CHECK = (
    "(request_id IS NOT NULL AND defect_id IS NULL) OR "
    "(request_id IS NULL AND defect_id IS NOT NULL)"
)


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    if table not in _tables():
        return set()
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table)}


def _base_columns() -> list:
    return [
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    if "assigned_tasks" not in _tables():
        op.create_table(
            "assigned_tasks",
            *_base_columns(),
            sa.Column("number", sa.String(length=50), nullable=False),
            sa.Column("title", sa.String(length=500), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("assignee_id", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("author_id", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="assigned"),
            sa.Column("source", sa.String(length=20), nullable=False, server_default="director"),
            sa.Column("priority", sa.String(length=20), nullable=False, server_default="normal"),
            sa.Column("address", sa.String(length=500), nullable=False, server_default=""),
            sa.Column("street", sa.String(length=500), nullable=True),
            sa.Column("district", sa.String(length=255), nullable=True),
            sa.Column("pp", sa.String(length=255), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("defect_id", GUID(), sa.ForeignKey("defects.id", ondelete="SET NULL"), nullable=True),
        )
        op.create_index("ix_assigned_tasks_number", "assigned_tasks", ["number"], unique=True)
        op.create_index("ix_assigned_tasks_assignee_id", "assigned_tasks", ["assignee_id"])
        op.create_index("ix_assigned_tasks_author_id", "assigned_tasks", ["author_id"])
        op.create_index("ix_assigned_tasks_status", "assigned_tasks", ["status"])
        op.create_index("ix_assigned_tasks_due_at", "assigned_tasks", ["due_at"])
        op.create_index("ix_assigned_tasks_deleted_created", "assigned_tasks", ["deleted_at", "created_at"])
        op.create_index(
            "uq_assigned_tasks_defect",
            "assigned_tasks",
            ["defect_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL AND defect_id IS NOT NULL"),
            sqlite_where=sa.text("deleted_at IS NULL AND defect_id IS NOT NULL"),
        )

    if "assigned_task_links" not in _tables():
        op.create_table(
            "assigned_task_links",
            *_base_columns(),
            sa.Column("task_id", GUID(), sa.ForeignKey("assigned_tasks.id", ondelete="CASCADE"), nullable=False),
            sa.Column("entity_type", sa.String(length=40), nullable=False),
            sa.Column("entity_id", GUID(), nullable=False),
            sa.Column("label", sa.String(length=500), nullable=False, server_default=""),
        )
        op.create_index("ix_assigned_task_links_task_id", "assigned_task_links", ["task_id"])
        op.create_index("ix_assigned_task_links_entity", "assigned_task_links", ["entity_type", "entity_id"])
        op.create_index(
            "uq_assigned_task_links_entity",
            "assigned_task_links",
            ["task_id", "entity_type", "entity_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        )

    if "executor_id" not in _columns("defects"):
        op.add_column(
            "defects",
            sa.Column("executor_id", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        )
        op.create_index("ix_defects_executor_id", "defects", ["executor_id"])

    if "task_id" not in _columns("work_plan_items"):
        op.add_column(
            "work_plan_items",
            sa.Column("task_id", GUID(), sa.ForeignKey("assigned_tasks.id", ondelete="RESTRICT"), nullable=True),
        )
        op.create_index("ix_work_plan_items_task_id", "work_plan_items", ["task_id"])
        op.create_index(
            "uq_work_plan_items_task",
            "work_plan_items",
            ["plan_id", "task_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL AND task_id IS NOT NULL"),
            sqlite_where=sa.text("deleted_at IS NULL AND task_id IS NOT NULL"),
        )
        with op.batch_alter_table("work_plan_items") as batch:
            batch.drop_constraint("ck_work_plan_items_one_target", type_="check")
            batch.create_check_constraint("ck_work_plan_items_one_target", _TASK_CHECK)


def downgrade() -> None:
    if "task_id" in _columns("work_plan_items"):
        with op.batch_alter_table("work_plan_items") as batch:
            batch.drop_constraint("ck_work_plan_items_one_target", type_="check")
            batch.create_check_constraint("ck_work_plan_items_one_target", _OLD_CHECK)
        op.drop_index("uq_work_plan_items_task", table_name="work_plan_items")
        op.drop_index("ix_work_plan_items_task_id", table_name="work_plan_items")
        op.drop_column("work_plan_items", "task_id")
    if "executor_id" in _columns("defects"):
        op.drop_index("ix_defects_executor_id", table_name="defects")
        op.drop_column("defects", "executor_id")
    if "assigned_task_links" in _tables():
        op.drop_table("assigned_task_links")
    if "assigned_tasks" in _tables():
        op.drop_table("assigned_tasks")
