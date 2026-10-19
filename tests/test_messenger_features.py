"""Редактирование, закреп, поиск, галерея, фон, карточки и присутствие."""

from __future__ import annotations

import base64
import io
from decimal import Decimal

from app.extensions import db
from app.models.auth.user import User
from app.models.defects.defect import Defect
from app.models.defects.defect_category import DefectCategory
from app.models.defects.defect_status import DefectStatus
from app.models.enums import Priority
from app.models.requests.request import Request
from app.models.requests.request_status import RequestStatus
from app.modules.requests.address_format import normalize_address
from app.modules.requests.repositories import RequestRepository

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _login(client, email: str, password: str = "pass12345") -> None:
    client.post("/auth/logout", follow_redirects=True)
    resp = client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def _open(client, peer_email: str) -> str:
    with client.application.app_context():
        peer_id = db.session.scalar(db.select(User.id).where(User.email == peer_email))
    opened = client.post(f"/messenger/api/conversations/open/{peer_id}")
    assert opened.status_code == 200, opened.get_data(as_text=True)[:500]
    return opened.get_json()["id"]


def test_messenger_page_has_chat_tools(admin_client):
    html = admin_client.get("/messenger/").get_data(as_text=True)
    assert 'id="chatSearchBtn"' in html
    assert 'id="chatGallery"' in html
    assert 'id="bgPicker"' in html
    assert 'id="pinBar"' in html
    assert "Прикрепить из Опоры" in html


def test_edit_pin_search_media_and_background(admin_client, app):
    conversation_id = _open(admin_client, "dispatcher@test.local")
    sent = admin_client.post(
        f"/messenger/api/conversations/{conversation_id}/messages",
        json={"body": "Текст для правки и поиска"},
    )
    assert sent.status_code == 201
    message_id = sent.get_json()["message"]["id"]

    edited = admin_client.patch(
        f"/messenger/api/messages/{message_id}",
        json={"body": "Исправленный текст для поиска"},
    )
    assert edited.status_code == 200, edited.get_data(as_text=True)[:500]
    payload = edited.get_json()["message"]
    assert payload["body"] == "Исправленный текст для поиска"
    assert payload["is_edited"] is True

    empty = admin_client.patch(f"/messenger/api/messages/{message_id}", json={"body": "   "})
    assert empty.status_code == 400

    pinned = admin_client.post(f"/messenger/api/messages/{message_id}/pin")
    assert pinned.status_code == 200
    assert pinned.get_json()["message"]["is_pinned"] is True
    assert pinned.get_json()["pinned"]

    listed = admin_client.get(f"/messenger/api/conversations/{conversation_id}/messages")
    assert listed.status_code == 200
    body = listed.get_json()
    assert body["pinned"][0]["id"] == message_id
    assert body["background"] == "default"

    found = admin_client.get(
        f"/messenger/api/conversations/{conversation_id}/search?q=Исправленный"
    )
    assert found.status_code == 200
    assert any(row["id"] == message_id for row in found.get_json()["results"])

    focused = admin_client.get(
        f"/messenger/api/conversations/{conversation_id}/messages?focus_id={message_id}"
    )
    assert any(row["id"] == message_id for row in focused.get_json()["messages"])

    photo = admin_client.post(
        f"/messenger/api/conversations/{conversation_id}/attachments",
        data={"file": (io.BytesIO(PNG_1X1), "chat.png")},
        content_type="multipart/form-data",
    )
    assert photo.status_code == 201, photo.get_data(as_text=True)[:500]
    note = admin_client.post(
        f"/messenger/api/conversations/{conversation_id}/attachments",
        data={"file": (io.BytesIO(b"note"), "note.txt")},
        content_type="multipart/form-data",
    )
    assert note.status_code == 201
    media = admin_client.get(f"/messenger/api/conversations/{conversation_id}/media")
    assert media.status_code == 200
    gallery = media.get_json()
    assert any(item["file"]["name"] == "chat.png" for item in gallery["photos"])
    assert any(item["file"]["name"] == "note.txt" for item in gallery["files"])

    themed = admin_client.put(
        f"/messenger/api/conversations/{conversation_id}/background",
        json={"background": "mint", "scope": "chat"},
    )
    assert themed.status_code == 200
    assert themed.get_json()["background"] == "mint"
    unknown = admin_client.put(
        f"/messenger/api/conversations/{conversation_id}/background",
        json={"background": "nope"},
    )
    assert unknown.status_code == 400

    _login(admin_client, "dispatcher@test.local")
    forbidden = admin_client.patch(
        f"/messenger/api/messages/{message_id}",
        json={"body": "чужая правка"},
    )
    assert forbidden.status_code == 400
    peer_view = admin_client.get(f"/messenger/api/conversations/{conversation_id}/messages")
    assert peer_view.get_json()["background"] == "default"
    assert "Исправленный текст для поиска" in [
        row["body"] for row in peer_view.get_json()["messages"]
    ]


def test_presence_online_offline_and_other_tab(admin_client):
    beat = admin_client.post("/messenger/api/heartbeat", json={"client_id": "tab-a:2"})
    assert beat.status_code == 200
    stale = admin_client.post("/messenger/api/offline", json={"client_id": "tab-a:1"})
    assert stale.status_code == 200

    _login(admin_client, "dispatcher@test.local")
    users = admin_client.get("/messenger/api/users?q=admin@opora.ru")
    assert users.status_code == 200
    admin = next(row for row in users.get_json()["users"] if row["email"] == "admin@opora.ru")
    assert admin["is_online"] is True
    assert admin["last_seen_at"]

    _login(admin_client, "admin@opora.ru", password="admin123")
    gone = admin_client.post("/messenger/api/offline", json={"client_id": "tab-a:2"})
    assert gone.status_code == 200

    _login(admin_client, "dispatcher@test.local")
    users = admin_client.get("/messenger/api/users?q=admin@opora.ru")
    admin = next(row for row in users.get_json()["users"] if row["email"] == "admin@opora.ru")
    assert admin["is_online"] is False
    assert admin["last_seen_at"]


def test_attach_request_and_defect_cards(admin_client, app):
    types = admin_client.get("/messenger/api/card-types")
    assert types.status_code == 200
    names = {item["type"] for item in types.get_json()["types"]}
    assert {"request", "defect", "task", "object", "waybill", "plan", "inquiry"} <= names

    with app.app_context():
        journal_id = RequestRepository.get_default_journal().id
        status_id = db.session.scalar(db.select(RequestStatus.id).where(RequestStatus.code == "new"))
        defect_status = db.session.scalar(db.select(DefectStatus.id).where(DefectStatus.code == "open"))
        category = db.session.scalar(db.select(DefectCategory.id).where(DefectCategory.code == "lighting"))
        req = Request(
            number="26-MSG1",
            title="Не горит у школы",
            description="Проверить светильник",
            address="ул. Сообщения, 1",
            normalized_address=normalize_address("ул. Сообщения, 1"),
            applicant_name="QA",
            priority=Priority.MEDIUM.value,
            status_id=status_id,
            journal_id=journal_id,
            latitude=Decimal("58.60"),
            longitude=Decimal("49.66"),
        )
        defect = Defect(
            number="DF-MSG1",
            description="Темный участок",
            address="ул. Сообщения, 2",
            normalized_address=normalize_address("ул. Сообщения, 2"),
            status_id=defect_status,
            category_id=category,
            latitude=Decimal("58.60"),
            longitude=Decimal("49.66"),
        )
        db.session.add_all([req, defect])
        db.session.commit()
        request_id = req.id
        defect_id = defect.id

    conversation_id = _open(admin_client, "dispatcher@test.local")
    found = admin_client.get("/messenger/api/cards?type=request&q=Сообщения")
    assert found.status_code == 200
    cards = found.get_json()["cards"]
    assert any(card["id"] == str(request_id) for card in cards)

    attached = admin_client.post(
        f"/messenger/api/conversations/{conversation_id}/cards",
        json={"type": "request", "id": str(request_id), "body": "Смотри заявку"},
    )
    assert attached.status_code == 201, attached.get_data(as_text=True)[:800]
    card = attached.get_json()["message"]["card"]
    assert card["type"] == "request"
    assert "26-MSG1" in card["title"]
    assert attached.get_json()["message"]["body"] == "Смотри заявку"

    defect_card = admin_client.post(
        f"/messenger/api/conversations/{conversation_id}/cards",
        json={"type": "defect", "id": str(defect_id)},
    )
    assert defect_card.status_code == 201, defect_card.get_data(as_text=True)[:800]
    assert defect_card.get_json()["message"]["card"]["type"] == "defect"
    assert "DF-MSG1" in defect_card.get_json()["message"]["card"]["title"]
