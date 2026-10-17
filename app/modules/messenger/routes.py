"""Маршруты корпоративного мессенджера."""

from __future__ import annotations

import uuid

from flask import (
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
)
from flask_login import current_user, login_required

from app.core.decorators import permission_required
from app.core.exceptions import NotFoundError, ValidationError
from app.models.auth.constants import PERM_MESSENGER_USE
from app.modules.messenger.blueprint import messenger_bp
from app.modules.messenger.repositories import MessengerRepository
from app.modules.messenger.serializers import (
    serialize_conversation,
    serialize_message,
    serialize_search_result,
    serialize_user,
)
from app.modules.messenger.cards import available_types, resolve_card, search_cards
from app.modules.messenger.backgrounds import background_choices
from app.modules.messenger.services import MessengerService


def _online_timeout() -> int:
    return int(current_app.config.get("MESSENGER_ONLINE_TIMEOUT", 120))


def _client_id() -> str | None:
    payload = request.get_json(silent=True) if request.is_json else None
    if not isinstance(payload, dict):
        payload = request.form if request.form else {}
    client_id = payload.get("client_id") if payload else None
    return str(client_id) if client_id else None


@messenger_bp.route("/")
@login_required
@permission_required(PERM_MESSENGER_USE)
def index():
    return render_template("messenger/index.html")


@messenger_bp.route("/api/heartbeat", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def heartbeat():
    MessengerService.heartbeat(current_user.id, client_id=_client_id())
    return jsonify({"ok": True})


@messenger_bp.route("/api/offline", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def go_offline():
    MessengerService.go_offline(current_user.id, client_id=_client_id())
    return jsonify({"ok": True})


@messenger_bp.route("/api/backgrounds")
@login_required
@permission_required(PERM_MESSENGER_USE)
def backgrounds():
    return jsonify({"backgrounds": background_choices()})


@messenger_bp.route("/api/unread-count")
@login_required
@permission_required(PERM_MESSENGER_USE)
def unread_count():
    from flask import make_response

    total = MessengerRepository.total_unread_count(current_user.id)
    payload = {"total": total}
    if total > 0:
        preview = MessengerRepository.latest_unread_preview(current_user.id)
        if preview:
            payload["preview"] = preview
    response = make_response(jsonify(payload))
    response.set_etag(f"unread-{current_user.id}-{total}", weak=True)
    response.headers["Cache-Control"] = "private, no-cache"
    return response.make_conditional(request)


@messenger_bp.route("/api/events")
@login_required
@permission_required(PERM_MESSENGER_USE)
def events_stream():
    """SSE отключён: держит воркеры gunicorn и вешает сайт.

    Клиенты используют короткий poll `/api/unread-count`.
    """
    return jsonify(
        {
            "ok": False,
            "disabled": True,
            "message": "SSE отключён. Используйте /messenger/api/unread-count.",
        }
    ), 410


@messenger_bp.route("/api/users")
@login_required
@permission_required(PERM_MESSENGER_USE)
def users():
    query = request.args.get("q", "")
    users_list = MessengerRepository.list_users(
        current_user.id,
        query,
        limit=int(current_app.config.get("MESSENGER_USER_LOOKUP_LIMIT", 50)),
    )
    user_ids = [user.id for user in users_list]
    presence_map = MessengerRepository.presence_map(user_ids, _online_timeout())
    return jsonify(
        {
            "users": [
                serialize_user(
                    user,
                    online=presence_map.get(str(user.id), {}).get("is_online", False),
                    last_seen_at=presence_map.get(str(user.id), {}).get("last_seen_at"),
                )
                for user in users_list
            ]
        }
    )


@messenger_bp.route("/api/conversations")
@login_required
@permission_required(PERM_MESSENGER_USE)
def conversations():
    items = MessengerRepository.list_conversations(current_user.id)
    unread_counts = MessengerRepository.unread_counts_for_conversations(
        [conv.id for conv in items],
        current_user.id,
    )
    peer_ids = [conv.other_user_id(current_user.id) for conv in items]
    presence_map = MessengerRepository.presence_map(peer_ids, _online_timeout())
    return jsonify(
        {
            "conversations": [
                serialize_conversation(
                    conv,
                    current_user.id,
                    presence_map=presence_map,
                    unread_count=unread_counts.get(conv.id, 0),
                )
                for conv in items
            ],
            "total_unread": sum(unread_counts.values()),
        }
    )


@messenger_bp.route("/api/conversations/open/<uuid:peer_id>", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def open_conversation(peer_id: uuid.UUID):
    from app.extensions import db
    from app.modules.auth.repositories import UserRepository

    peer = UserRepository.get_by_id(peer_id)
    if peer is None or peer.deleted_at is not None:
        return jsonify({"error": "Сотрудник не найден."}), 404

    try:
        conversation = MessengerRepository.get_or_create_conversation(
            current_user.id,
            peer_id,
            created_by=current_user.id,
        )
        db.session.commit()
        conversation = MessengerRepository.get_conversation(conversation.id) or conversation
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    presence_map = MessengerRepository.presence_map([peer_id], _online_timeout())
    return jsonify(
        serialize_conversation(conversation, current_user.id, presence_map=presence_map)
    )


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/messages")
@login_required
@permission_required(PERM_MESSENGER_USE)
def messages(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404

    before_id = request.args.get("before_id")
    focus_id = request.args.get("focus_id")
    try:
        before_uuid = uuid.UUID(before_id) if before_id else None
        focus_uuid = uuid.UUID(focus_id) if focus_id else None
    except ValueError:
        return jsonify({"error": "Некорректный идентификатор сообщения."}), 400
    MessengerService.mark_read(conversation, current_user.id)
    items = MessengerRepository.list_messages(
        conversation.id,
        before_id=before_uuid,
        focus_id=focus_uuid,
    )

    peer_id = conversation.other_user_id(current_user.id)
    presence_map = MessengerRepository.presence_map([peer_id], _online_timeout())

    return jsonify(
        {
            "conversation": serialize_conversation(
                conversation,
                current_user.id,
                presence_map=presence_map,
                unread_count=0,
            ),
            "messages": [serialize_message(msg, current_user.id) for msg in items],
            "pinned": [
                serialize_message(msg, current_user.id)
                for msg in MessengerRepository.list_pinned(conversation.id)
            ],
            "background": MessengerRepository.chat_background(current_user.id, conversation.id),
        }
    )


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/messages", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def send_message(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
        payload = request.json if request.is_json else request.form
        body = payload.get("body") if payload else None
        reply_raw = payload.get("reply_to_id") if payload else None
        reply_to_id = uuid.UUID(str(reply_raw)) if reply_raw else None
        message = MessengerService.send_message(
            conversation,
            sender_id=current_user.id,
            body=body,
            reply_to_id=reply_to_id,
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Некорректный идентификатор ответа."}), 400
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400

    return jsonify({"message": serialize_message(message, current_user.id)}), 201


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/attachments", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def send_attachment(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
        file = request.files.get("file")
        reply_raw = request.form.get("reply_to_id")
        reply_to_id = uuid.UUID(str(reply_raw)) if reply_raw else None
        message = MessengerService.send_file(
            conversation,
            sender_id=current_user.id,
            file_storage=file,
            reply_to_id=reply_to_id,
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Некорректный идентификатор ответа."}), 400
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400

    return jsonify({"message": serialize_message(message, current_user.id)}), 201


@messenger_bp.route("/api/card-types")
@login_required
@permission_required(PERM_MESSENGER_USE)
def card_types():
    return jsonify({"types": available_types(current_user)})


@messenger_bp.route("/api/cards")
@login_required
@permission_required(PERM_MESSENGER_USE)
def cards():
    entity_type = (request.args.get("type") or "").strip()
    query = request.args.get("q", "")
    return jsonify({"cards": search_cards(current_user, entity_type, query)})


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/cards", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def send_card(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
        payload = request.json if request.is_json else request.form
        entity_type = (payload or {}).get("type")
        raw_id = (payload or {}).get("id")
        card_id = uuid.UUID(str(raw_id))
        card = resolve_card(current_user, str(entity_type or ""), card_id)
        if card is None:
            return jsonify({"error": "Карточка не найдена или нет доступа."}), 404
        reply_raw = (payload or {}).get("reply_to_id")
        reply_to_id = uuid.UUID(str(reply_raw)) if reply_raw else None
        body = (payload or {}).get("body")
        message = MessengerService.send_card(
            conversation,
            sender_id=current_user.id,
            card=card,
            body=body,
            reply_to_id=reply_to_id,
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Некорректная карточка."}), 400
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400

    return jsonify({"message": serialize_message(message, current_user.id)}), 201


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/read", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def mark_read(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
        count = MessengerService.mark_read(conversation, current_user.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404

    return jsonify({"marked": count, "total_unread": MessengerRepository.total_unread_count(current_user.id)})


def _message_for_user(message_id: uuid.UUID):
    from app.extensions import db
    from app.models.messenger.messenger_message import MessengerMessage

    message = db.session.get(MessengerMessage, message_id)
    if message is None or message.deleted_at is not None:
        raise NotFoundError("Сообщение не найдено.")
    conversation = MessengerService.ensure_access(message.conversation_id, current_user.id)
    return conversation, message


@messenger_bp.route("/api/messages/<uuid:message_id>", methods=["PATCH"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def edit_message(message_id: uuid.UUID):
    try:
        conversation, message = _message_for_user(message_id)
        payload = request.get_json(silent=True) or {}
        updated = MessengerService.edit_message(
            conversation,
            message,
            user_id=current_user.id,
            body=payload.get("body"),
        )
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    return jsonify({"message": serialize_message(updated, current_user.id)})


@messenger_bp.route("/api/messages/<uuid:message_id>/pin", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def pin_message(message_id: uuid.UUID):
    try:
        conversation, message = _message_for_user(message_id)
        updated = MessengerService.pin_message(
            conversation,
            message,
            user_id=current_user.id,
            pinned=True,
        )
        pinned = MessengerRepository.list_pinned(conversation.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    return jsonify(
        {
            "message": serialize_message(updated, current_user.id),
            "pinned": [serialize_message(item, current_user.id) for item in pinned],
        }
    )


@messenger_bp.route("/api/messages/<uuid:message_id>/unpin", methods=["POST"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def unpin_message(message_id: uuid.UUID):
    try:
        conversation, message = _message_for_user(message_id)
        updated = MessengerService.pin_message(
            conversation,
            message,
            user_id=current_user.id,
            pinned=False,
        )
        pinned = MessengerRepository.list_pinned(conversation.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    return jsonify(
        {
            "message": serialize_message(updated, current_user.id),
            "pinned": [serialize_message(item, current_user.id) for item in pinned],
        }
    )


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/media")
@login_required
@permission_required(PERM_MESSENGER_USE)
def conversation_media(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    items = MessengerRepository.list_media(conversation.id)
    photos = []
    files = []
    for item in items:
        payload = serialize_message(item, current_user.id)
        if item.is_image:
            photos.append(payload)
        else:
            files.append(payload)
    return jsonify({"photos": photos, "files": files})


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/search")
@login_required
@permission_required(PERM_MESSENGER_USE)
def conversation_search(conversation_id: uuid.UUID):
    query = request.args.get("q", "").strip()
    if len(query) < 2:
        return jsonify({"results": []})
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    items = MessengerRepository.search_conversation_messages(conversation.id, query)
    return jsonify({"results": [serialize_message(item, current_user.id) for item in items]})


@messenger_bp.route("/api/conversations/<uuid:conversation_id>/background", methods=["PUT"])
@login_required
@permission_required(PERM_MESSENGER_USE)
def set_background(conversation_id: uuid.UUID):
    try:
        conversation = MessengerService.ensure_access(conversation_id, current_user.id)
        payload = request.get_json(silent=True) or {}
        scope = "all" if payload.get("scope") == "all" else "chat"
        background = MessengerService.set_background(
            conversation,
            user_id=current_user.id,
            background=str(payload.get("background") or ""),
            scope=scope,
        )
    except NotFoundError as exc:
        return jsonify({"error": exc.message}), 404
    except ValidationError as exc:
        return jsonify({"error": exc.message}), 400
    return jsonify({"background": background})


@messenger_bp.route("/api/search")
@login_required
@permission_required(PERM_MESSENGER_USE)
def search():
    query = request.args.get("q", "").strip()
    if len(query) < 2:
        return jsonify({"results": [], "error": "Минимум 2 символа для поиска."})

    items = MessengerRepository.search_messages(current_user.id, query)
    conversations = MessengerRepository.search_conversations(current_user.id, query)
    users_list = MessengerRepository.list_users(current_user.id, query, limit=20)
    unread_counts = MessengerRepository.unread_counts_for_conversations(
        [conv.id for conv in conversations],
        current_user.id,
    )
    user_ids = [user.id for user in users_list]
    user_ids.extend(conv.other_user_id(current_user.id) for conv in conversations)
    presence_map = MessengerRepository.presence_map(user_ids, _online_timeout())
    results = [serialize_search_result(message, current_user.id) for message in items]

    return jsonify(
        {
            "query": query,
            "results": results,
            "messages": results,
            "conversations": [
                serialize_conversation(
                    conv,
                    current_user.id,
                    presence_map=presence_map,
                    unread_count=unread_counts.get(conv.id, 0),
                )
                for conv in conversations
            ],
            "users": [
                serialize_user(
                    user,
                    online=presence_map.get(str(user.id), {}).get("is_online", False),
                    last_seen_at=presence_map.get(str(user.id), {}).get("last_seen_at"),
                )
                for user in users_list
            ],
        }
    )


@messenger_bp.route("/api/messages/<uuid:message_id>/file")
@login_required
@permission_required(PERM_MESSENGER_USE)
def download_file(message_id: uuid.UUID):
    from app.extensions import db
    from app.models.messenger.messenger_message import MessengerMessage

    msg = db.session.get(MessengerMessage, message_id)
    if msg is None or msg.deleted_at is not None or not msg.has_attachment:
        return jsonify({"error": "Файл не найден."}), 404

    try:
        MessengerService.ensure_access(msg.conversation_id, current_user.id)
    except NotFoundError:
        return jsonify({"error": "Доступ запрещён."}), 403

    try:
        path = MessengerService.get_file_path(msg)
    except NotFoundError:
        return jsonify({"error": "Файл не найден."}), 404

    from app.core.upload_utils import resolve_download_filename

    download_name = resolve_download_filename(
        msg.file_name,
        storage_key=msg.storage_key,
        mime_type=msg.mime_type,
    )

    force_download = request.args.get("download") == "1"
    as_attachment = force_download or not msg.is_image

    return send_file(
        path,
        as_attachment=as_attachment,
        download_name=download_name,
        mimetype=msg.mime_type or "application/octet-stream",
    )
