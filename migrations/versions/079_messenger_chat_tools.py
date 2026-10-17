"""Редактирование, закреп, фон чата и явный онлайн-статус.

Revision ID: 079_messenger_chat_tools
Revises: 078_task_view_and_report
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID

revision = "079_messenger_chat_tools"
down_revision = "078_task_view_and_report"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "messenger_messages" in tables:
        columns = {item["name"] for item in inspector.get_columns("messenger_messages")}
        if "edited_at" not in columns:
            op.add_column("messenger_messages", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
        if "pinned_at" not in columns:
            op.add_column("messenger_messages", sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True))
        if "pinned_by" not in columns:
            op.add_column("messenger_messages", sa.Column("pinned_by", GUID(), nullable=True))
            op.create_foreign_key(
                "fk_messenger_messages_pinned_by_users",
                "messenger_messages",
                "users",
                ["pinned_by"],
                ["id"],
                ondelete="SET NULL",
            )

    if "user_presence" in tables:
        columns = {item["name"] for item in inspector.get_columns("user_presence")}
        if "session_online" not in columns:
            op.add_column(
                "user_presence",
                sa.Column("session_online", sa.Boolean(), nullable=False, server_default=sa.false()),
            )
        if "last_client_id" not in columns:
            op.add_column("user_presence", sa.Column("last_client_id", sa.String(length=64), nullable=True))

    if "messenger_chat_settings" not in tables:
        op.create_table(
            "messenger_chat_settings",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("updated_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "conversation_id",
                GUID(),
                sa.ForeignKey("messenger_conversations.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("background", sa.String(length=32), nullable=False),
        )
        op.create_index("ix_messenger_chat_settings_created_at", "messenger_chat_settings", ["created_at"])
        op.create_index("ix_messenger_chat_settings_deleted_at", "messenger_chat_settings", ["deleted_at"])
        op.create_index("ix_messenger_chat_settings_user_id", "messenger_chat_settings", ["user_id"])
        op.create_index(
            "uq_messenger_chat_settings_user_conv",
            "messenger_chat_settings",
            ["user_id", "conversation_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL AND conversation_id IS NOT NULL"),
            sqlite_where=sa.text("deleted_at IS NULL AND conversation_id IS NOT NULL"),
        )
        op.create_index(
            "uq_messenger_chat_settings_user_default",
            "messenger_chat_settings",
            ["user_id"],
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL AND conversation_id IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL AND conversation_id IS NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "messenger_chat_settings" in tables:
        op.drop_table("messenger_chat_settings")
    if "user_presence" in tables:
        columns = {item["name"] for item in inspector.get_columns("user_presence")}
        if "last_client_id" in columns:
            op.drop_column("user_presence", "last_client_id")
        if "session_online" in columns:
            op.drop_column("user_presence", "session_online")
    if "messenger_messages" in tables:
        columns = {item["name"] for item in inspector.get_columns("messenger_messages")}
        if "pinned_by" in columns:
            op.drop_constraint("fk_messenger_messages_pinned_by_users", "messenger_messages", type_="foreignkey")
            op.drop_column("messenger_messages", "pinned_by")
        if "pinned_at" in columns:
            op.drop_column("messenger_messages", "pinned_at")
        if "edited_at" in columns:
            op.drop_column("messenger_messages", "edited_at")
