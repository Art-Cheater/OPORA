"""Фон чата для конкретного пользователя."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.types import GUID

if TYPE_CHECKING:
    from app.models.auth.user import User
    from app.models.messenger.messenger_conversation import MessengerConversation


class MessengerChatSetting(BaseModel):
    """Персональный фон: для одного диалога или для всех чатов пользователя."""

    __tablename__ = "messenger_chat_settings"
    __table_args__ = (
        Index("ix_messenger_chat_settings_user_id", "user_id"),
        Index(
            "uq_messenger_chat_settings_user_conv",
            "user_id",
            "conversation_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND conversation_id IS NOT NULL"),
            sqlite_where=text("deleted_at IS NULL AND conversation_id IS NOT NULL"),
        ),
        Index(
            "uq_messenger_chat_settings_user_default",
            "user_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND conversation_id IS NULL"),
            sqlite_where=text("deleted_at IS NULL AND conversation_id IS NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("messenger_conversations.id", ondelete="CASCADE"),
        nullable=True,
    )
    background: Mapped[str] = mapped_column(String(32), nullable=False, default="default")

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    conversation: Mapped[MessengerConversation | None] = relationship(
        "MessengerConversation",
        foreign_keys=[conversation_id],
    )

    def __repr__(self) -> str:
        return f"<MessengerChatSetting user={self.user_id} bg={self.background}>"
