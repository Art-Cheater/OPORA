"""Сериализация данных мессенджера для API."""

from __future__ import annotations

import uuid
from datetime import datetime

from flask import url_for

from app.models.auth.user import User
from app.models.messenger.messenger_conversation import MessengerConversation
from app.models.messenger.messenger_message import MessengerMessage


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def serialize_user(
    user: User,
    *,
    online: bool | None = None,
    last_seen_at: str | None = None,
    current_user_id: uuid.UUID | None = None,
) -> dict:
    data = {
        "id": str(user.id),
        "full_name": user.full_name,
        "email": user.email,
        "department": user.department,
        "position": user.position,
        "role_names": user.role_names,
        "is_active": user.is_active,
        "is_blocked": user.is_blocked,
        "initial": user.full_name[0].upper() if user.full_name else "?",
    }
    if online is not None:
        data["is_online"] = online
    if last_seen_at is not None:
        data["last_seen_at"] = last_seen_at
    if current_user_id is not None:
        data["is_self"] = user.id == current_user_id
    return data


def _serialize_card(message: MessengerMessage) -> dict | None:
    if not message.has_card:
        return None
    from app.modules.messenger.cards import card_meta

    meta = card_meta(message.card_type or "")
    return {
        "type": message.card_type,
        "id": str(message.card_id),
        "title": message.card_title,
        "subtitle": message.card_subtitle or "",
        "url": message.card_url,
        "label": meta["label"],
        "icon": meta["icon"],
    }


def _serialize_reply_preview(message: MessengerMessage, current_user_id: uuid.UUID) -> dict:
    preview = (message.body or "").strip()
    if not preview and message.card_title:
        preview = message.card_title
    if not preview and message.file_name:
        preview = message.file_name
    if len(preview) > 120:
        preview = preview[:120] + "…"
    sender_name = None
    if message.sender is not None:
        sender_name = message.sender.full_name
    return {
        "id": str(message.id),
        "body": preview,
        "has_attachment": message.has_attachment,
        "is_image": message.is_image,
        "file_name": message.file_name,
        "sender_id": str(message.sender_id),
        "sender_name": sender_name,
        "is_mine": message.sender_id == current_user_id,
    }


def serialize_message(message: MessengerMessage, current_user_id: uuid.UUID) -> dict:
    data = {
        "id": str(message.id),
        "conversation_id": str(message.conversation_id),
        "sender_id": str(message.sender_id),
        "body": message.body,
        "is_mine": message.sender_id == current_user_id,
        "is_read": message.is_read,
        "read_at": _iso(message.read_at),
        "created_at": _iso(message.created_at),
        "edited_at": _iso(message.edited_at),
        "is_edited": message.edited_at is not None,
        "pinned_at": _iso(message.pinned_at),
        "is_pinned": message.pinned_at is not None,
        "has_attachment": message.has_attachment,
        "reply_to_id": str(message.reply_to_id) if message.reply_to_id else None,
        "has_card": message.has_card,
    }
    card = _serialize_card(message)
    if card:
        data["card"] = card
    if message.has_attachment:
        data["file"] = {
            "name": message.file_name,
            "mime_type": message.mime_type,
            "size": message.file_size,
            "is_image": message.is_image,
            "url": url_for(
                "messenger.download_file",
                message_id=message.id,
                _external=False,
            ),
        }
    if message.reply_to is not None and message.reply_to.deleted_at is None:
        data["reply_to"] = _serialize_reply_preview(message.reply_to, current_user_id)
    return data


def serialize_conversation(
    conversation: MessengerConversation,
    current_user_id: uuid.UUID,
    *,
    online_map: dict[str, bool] | None = None,
    presence_map: dict[str, dict] | None = None,
    unread_count: int = 0,
) -> dict:
    peer = conversation.other_user(current_user_id)
    peer_id = conversation.other_user_id(current_user_id)
    peer_key = str(peer_id)
    online = False
    last_seen_at = None
    if presence_map and peer_key in presence_map:
        online = bool(presence_map[peer_key].get("is_online"))
        last_seen_at = presence_map[peer_key].get("last_seen_at")
    elif online_map is not None:
        online = online_map.get(peer_key, False)
    return {
        "id": str(conversation.id),
        "peer": serialize_user(peer, online=online, last_seen_at=last_seen_at),
        "last_message_preview": conversation.last_message_preview,
        "last_message_at": _iso(conversation.last_message_at),
        "unread_count": unread_count,
    }


def serialize_search_result(message: MessengerMessage, current_user_id: uuid.UUID) -> dict:
    conversation = message.conversation
    peer = conversation.other_user(current_user_id)
    return {
        "message": serialize_message(message, current_user_id),
        "conversation_id": str(conversation.id),
        "peer": serialize_user(peer),
    }
