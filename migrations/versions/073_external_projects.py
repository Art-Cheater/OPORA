"""Проекты сторонних организаций.

Revision ID: 073_external_projects
Revises: 072_webauthn_passkeys
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "073_external_projects"
down_revision = "072_webauthn_passkeys"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "external_projects" not in _tables():
        op.create_table(
            "external_projects",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("updated_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("organization_name", sa.Text(), nullable=False),
            sa.Column("work_type", sa.Text(), nullable=False),
            sa.Column(
                "contractor_id",
                GUID(),
                sa.ForeignKey("contractors.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_external_projects_name", "external_projects", ["name"])
        op.create_index("ix_external_projects_contractor_id", "external_projects", ["contractor_id"])
        op.create_index(
            "ix_external_projects_deleted_created",
            "external_projects",
            ["deleted_at", "created_at"],
        )

    if "external_project_approvers" not in _tables():
        op.create_table(
            "external_project_approvers",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("updated_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "project_id",
                GUID(),
                sa.ForeignKey("external_projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                GUID(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("commented_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_external_project_approvers_project_id",
            "external_project_approvers",
            ["project_id"],
        )
        op.create_index(
            "ix_external_project_approvers_user_id",
            "external_project_approvers",
            ["user_id"],
        )
        op.create_index(
            "uq_external_project_approvers_active",
            "external_project_approvers",
            ["project_id", "user_id"],
            unique=True,
            sqlite_where=sa.text("deleted_at IS NULL"),
            postgresql_where=sa.text("deleted_at IS NULL"),
        )


def downgrade() -> None:
    tables = _tables()
    if "external_project_approvers" in tables:
        op.drop_index("uq_external_project_approvers_active", table_name="external_project_approvers")
        op.drop_index("ix_external_project_approvers_user_id", table_name="external_project_approvers")
        op.drop_index("ix_external_project_approvers_project_id", table_name="external_project_approvers")
        op.drop_table("external_project_approvers")
    if "external_projects" in tables:
        op.drop_index("ix_external_projects_deleted_created", table_name="external_projects")
        op.drop_index("ix_external_projects_contractor_id", table_name="external_projects")
        op.drop_index("ix_external_projects_name", table_name="external_projects")
        op.drop_table("external_projects")
