"""Сервисы мессенджера."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app
from sqlalchemy import update

from app.core.exceptions import NotFoundError, ValidationError
from app.core.upload_utils import resolve_storage_path
from app.extensions import db
from app.models.messenger.messenger_conversation import MessengerConversation
from app.models.messenger.messenger_message import MessengerMessage
from app.models.auth.user import User
from app.modules.messenger.repositories import MessengerRepository


class MessengerService:
    """Бизнес-логика корпоративного мессенджера."""

    @staticmethod
    def _preview(body: str | None, file_name: str | None, card_title: str | None = None) -> str:
        if body and body.strip():
            text = body.strip()
            return text[:200] + ("…" if len(text) > 200 else "")
        if card_title:
            return card_title[:200]
        if file_name:
            return "вложение"
        return "Сообщение"

    @classmethod
    def _push_recipient(cls, conversation: MessengerConversation, sender_id: uuid.UUID, message: MessengerMessage) -> None:
        """Best-effort push: ошибка провайдера не отменяет уже сохранённое сообщение."""
        recipient_id = conversation.other_user_id(sender_id)
        if recipient_id == sender_id:
            return
        sender = db.session.get(User, sender_id)
        name = (sender.full_name if sender else "Пользователь").strip()
        preview = cls._preview(message.body, message.file_name, message.card_title)[:110]
        from app.modules.notifications.push_service import PushNotificationService
        PushNotificationService.send_to_user(
            recipient_id,
            title="Новое сообщение",
            body=f"{name}: {preview}",
            url=f"/messenger/?c={conversation.id}",
            icon="/static/favicon.png",
        )

    @classmethod
    def ensure_access(cls, conversation_id: uuid.UUID, user_id: uuid.UUID) -> MessengerConversation:
        conversation = MessengerRepository.get_conversation(conversation_id)
        if conversation is None or not MessengerRepository.user_in_conversation(conversation, user_id):
            raise NotFoundError("Диалог не найден.")
        return conversation

    @classmethod
    def send_message(
        cls,
        conversation: MessengerConversation,
        *,
        sender_id: uuid.UUID,
        body: str | None,
        reply_to_id: uuid.UUID | None = None,
    ) -> MessengerMessage:
        body = (body or "").strip()
        if not body:
            raise ValidationError("Текст сообщения не может быть пустым.")

        reply_to = None
        if reply_to_id is not None:
            reply_to = MessengerRepository.get_message(reply_to_id)
            if (
                reply_to is None
                or reply_to.conversation_id != conversation.id
            ):
                raise ValidationError("Сообщение для ответа не найдено.")

        message = MessengerMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            body=body,
            reply_to_id=reply_to.id if reply_to else None,
            created_by=sender_id,
            updated_by=sender_id,
        )
        db.session.add(message)
        conversation.last_message_at = datetime.now(timezone.utc)
        conversation.last_message_preview = cls._preview(body, None)
        conversation.updated_by = sender_id
        db.session.commit()
        message = MessengerRepository.get_message(message.id) or message
        cls._push_recipient(conversation, sender_id, message)
        return message

    @classmethod
    def send_file(
        cls,
        conversation: MessengerConversation,
        *,
        sender_id: uuid.UUID,
        file_storage,
        reply_to_id: uuid.UUID | None = None,
    ) -> MessengerMessage:
        from app.core.upload_utils import UploadValidationError, save_upload

        try:
            saved = save_upload(
                file_storage, relative_dir=f"messenger/{conversation.id}"
            )
        except UploadValidationError as exc:
            raise ValidationError(str(exc)) from exc

        reply_to = None
        if reply_to_id is not None:
            reply_to = MessengerRepository.get_message(reply_to_id)
            if (
                reply_to is None
                or reply_to.conversation_id != conversation.id
            ):
                raise ValidationError("Сообщение для ответа не найдено.")

        message = MessengerMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            body=None,
            file_name=saved.file_name,
            storage_key=saved.storage_key,
            mime_type=saved.mime_type,
            file_size=saved.file_size,
            reply_to_id=reply_to.id if reply_to else None,
            created_by=sender_id,
            updated_by=sender_id,
        )
        db.session.add(message)
        conversation.last_message_at = datetime.now(timezone.utc)
        conversation.last_message_preview = cls._preview(None, saved.file_name)
        conversation.updated_by = sender_id
        db.session.commit()
        message = MessengerRepository.get_message(message.id) or message
        cls._push_recipient(conversation, sender_id, message)
        return message

    @classmethod
    def send_card(
        cls,
        conversation: MessengerConversation,
        *,
        sender_id: uuid.UUID,
        card: dict,
        body: str | None = None,
        reply_to_id: uuid.UUID | None = None,
    ) -> MessengerMessage:
        card_id = card.get("id")
        try:
            card_uuid = uuid.UUID(str(card_id))
        except (ValueError, TypeError):
            raise ValidationError("Карточка не найдена.") from None
        title = (card.get("title") or "").strip()
        if not title or not card.get("type") or not card.get("url"):
            raise ValidationError("Карточка не найдена.")

        reply_to = None
        if reply_to_id is not None:
            reply_to = MessengerRepository.get_message(reply_to_id)
            if reply_to is None or reply_to.conversation_id != conversation.id:
                raise ValidationError("Сообщение для ответа не найдено.")

        comment = (body or "").strip() or None
        message = MessengerMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            body=comment,
            card_type=str(card["type"])[:20],
            card_id=card_uuid,
            card_title=title[:500],
            card_subtitle=(card.get("subtitle") or "")[:500] or None,
            card_url=str(card["url"])[:700],
            reply_to_id=reply_to.id if reply_to else None,
            created_by=sender_id,
            updated_by=sender_id,
        )
        db.session.add(message)
        conversation.last_message_at = datetime.now(timezone.utc)
        conversation.last_message_preview = cls._preview(comment, None, title)
        conversation.updated_by = sender_id
        db.session.commit()
        message = MessengerRepository.get_message(message.id) or message
        cls._push_recipient(conversation, sender_id, message)
        return message

    @classmethod
    def mark_read(cls, conversation: MessengerConversation, user_id: uuid.UUID) -> int:
        now = datetime.now(timezone.utc)
        result = db.session.execute(
            update(MessengerMessage)
            .where(
                MessengerMessage.conversation_id == conversation.id,
                MessengerMessage.sender_id != user_id,
                MessengerMessage.is_read.is_(False),
                MessengerMessage.active_filter(),
            )
            .values(
                is_read=True,
                read_at=now,
                updated_at=now,
                updated_by=user_id,
            )
            .execution_options(synchronize_session=False)
        )
        count = int(result.rowcount or 0)
        if count:
            db.session.commit()
        return count

    @staticmethod
    def get_file_path(message: MessengerMessage) -> Path:
        if not message.storage_key:
            raise NotFoundError("Файл не найден.")
        try:
            path = resolve_storage_path(message.storage_key)
        except FileNotFoundError as exc:
            raise NotFoundError("Файл не найден.") from exc
        if not path.exists():
            raise NotFoundError("Файл не найден.")
        return path

    @classmethod
    def edit_message(
        cls,
        conversation: MessengerConversation,
        message: MessengerMessage,
        *,
        user_id: uuid.UUID,
        body: str | None,
    ) -> MessengerMessage:
        if message.sender_id != user_id:
            raise ValidationError("Можно изменить только своё сообщение.")
        text = (body or "").strip()
        if len(text) > 8000:
            raise ValidationError("Сообщение слишком длинное.")
        if not text and not message.has_attachment and not message.has_card:
            raise ValidationError("Текст сообщения не может быть пустым.")
        now = datetime.now(timezone.utc)
        message.body = text or None
        message.edited_at = now
        message.updated_by = user_id
        if MessengerRepository.latest_message_id(conversation.id) == message.id:
            conversation.last_message_preview = cls._preview(text or None, message.file_name, message.card_title)
            conversation.updated_by = user_id
        db.session.commit()
        return MessengerRepository.get_message(message.id) or message

    @classmethod
    def pin_message(
        cls,
        conversation: MessengerConversation,
        message: MessengerMessage,
        *,
        user_id: uuid.UUID,
        pinned: bool,
    ) -> MessengerMessage:
        if message.conversation_id != conversation.id:
            raise NotFoundError("Сообщение не найдено.")
        if pinned:
            if message.pinned_at is None and MessengerRepository.pinned_count(conversation.id) >= 5:
                raise ValidationError("Можно закрепить не больше 5 сообщений.")
            message.pinned_at = datetime.now(timezone.utc)
            message.pinned_by = user_id
        else:
            message.pinned_at = None
            message.pinned_by = None
        message.updated_by = user_id
        db.session.commit()
        return MessengerRepository.get_message(message.id) or message

    @classmethod
    def set_background(
        cls,
        conversation: MessengerConversation,
        *,
        user_id: uuid.UUID,
        background: str,
        scope: str,
    ) -> str:
        from app.modules.messenger.backgrounds import CHAT_BACKGROUNDS

        key = (background or "").strip()
        if key not in CHAT_BACKGROUNDS:
            raise ValidationError("Такой фон недоступен.")
        if scope == "all":
            MessengerRepository.clear_chat_background_overrides(user_id)
            MessengerRepository.save_chat_background(user_id, None, key)
        else:
            MessengerRepository.save_chat_background(user_id, conversation.id, key)
        db.session.commit()
        return MessengerRepository.chat_background(user_id, conversation.id)

    @staticmethod
    def heartbeat(user_id: uuid.UUID, client_id: str | None = None) -> None:
        MessengerRepository.touch_presence(user_id, client_id=client_id)
        if db.session.new or db.session.dirty:
            db.session.commit()

    @staticmethod
    def go_offline(user_id: uuid.UUID, client_id: str | None = None) -> None:
        MessengerRepository.mark_offline(user_id, client_id=client_id)
        if db.session.dirty:
            db.session.commit()
