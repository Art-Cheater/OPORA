"""Обратная связь заявителю: текст, кнопка администратора и очередь файлов пульта."""

from __future__ import annotations

import io
from datetime import datetime, timezone

from sqlalchemy.orm import close_all_sessions

from app.extensions import db
from app.models.communication.comment import Comment
from app.models.requests.request import Request
from app.models.requests.request_status import RequestStatus
from app.modules.requests.feedback import feedback_message
from watch.runtime import deliver_text, flush_phone
from watch.store import Store


def test_feedback_text_fills_name_address_and_day_forms():
    start = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
    same = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)
    two = datetime(2026, 10, 3, 9, 0, tzinfo=timezone.utc)
    five = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)
    named = feedback_message("Анна", "Э-26-1", "Ленина 1", start, five)
    assert named.startswith("Здравствуйте, Анна!")
    assert "заявка Э-26-1" in named
    assert "адресу Ленина 1" in named
    assert "за 5 дней" in named
    assert "06.10.2026" in named
    assert "отзыв на картах" in named
    assert "http" not in named
    assert "за 2 дня" in feedback_message("Анна", "Э-26-1", "Ленина 1", start, two)
    same_day = feedback_message("Анна", "Э-26-1", "Ленина 1", start, same)
    assert "за 1 день" in same_day
    blank = feedback_message("—", "Э-26-2", "Мира 4", start, same)
    assert blank.startswith("Здравствуйте!")
    assert "Здравствуйте, " not in blank
    assert feedback_message("  ", "Э-26-2", "Мира 4", start, same).startswith("Здравствуйте!")


def _create(admin_client, address: str) -> str:
    response = admin_client.post(
        "/requests/new",
        data={
            "number": "26-8801",
            "address": address,
            "received_at": "2026-10-01T10:00",
            "dispatcher_name": "Иванова А.С.",
            "applicant_name": "Анна",
            "phone": "+7 900 111-22-33",
            "priority": "medium",
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200, response.get_data(as_text=True)[:500]
    return address


def _prepare(app, address: str, *, complete: bool, phone: str | None) -> str:
    with app.app_context():
        req = db.session.scalar(db.select(Request).where(Request.address == address))
        assert req is not None
        req.phone = phone
        req.received_at = datetime(2026, 10, 1, 7, 0, tzinfo=timezone.utc)
        req.completion_at = datetime(2026, 10, 6, 7, 0, tzinfo=timezone.utc) if complete else None
        status = db.session.scalar(
            db.select(RequestStatus).where(RequestStatus.code == ("completed" if complete else "new"))
        )
        assert status is not None
        req.status_id = status.id
        db.session.commit()
        request_id = str(req.id)
        db.session.remove()
        close_all_sessions()
        db.engine.dispose()
    return request_id


def _login(client, email: str, password: str = "pass12345") -> None:
    client.post("/auth/logout", follow_redirects=True)
    client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )


def test_feedback_button_is_only_for_admin_on_completed_request_with_phone(admin_client, app, client):
    address = "Обратная связь 1"
    _create(admin_client, address)
    open_id = _prepare(app, address, complete=False, phone="+7 900 111-22-33")
    open_page = admin_client.get(f"/requests/{open_id}").get_data(as_text=True)
    assert "Ответить в Telegram" not in open_page
    assert "Дать обратную связь" not in open_page

    done_id = _prepare(app, address, complete=True, phone="+7 900 111-22-33")
    done = admin_client.get(f"/requests/{done_id}")
    done_html = done.get_data(as_text=True)
    assert "Ответить в Telegram" not in done_html
    assert "Дать обратную связь" in done_html
    assert "Здравствуйте, Анна!" in done_html
    assert "по адресу Обратная связь 1" in done_html
    assert "06.10.2026" in done_html
    assert "за 5 дней" in done_html
    actions_at = done_html.find('bi-lightning-charge"></i>Действия')
    button_at = done_html.find("Дать обратную связь")
    files_at = done_html.find('bi-images"></i>Фото и файлы')
    assert 0 <= actions_at < button_at < files_at
    assert f'action="/requests/{done_id}/feedback"' in done_html
    assert 'data-feedback-form' in done_html
    assert 'name="text"' in done_html

    modal = admin_client.get(
        f"/requests/{done_id}",
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "text/html"},
    )
    modal_html = modal.get_data(as_text=True)
    assert "Дать обратную связь" not in modal_html
    assert "Ответить в Telegram" not in modal_html

    no_phone = _prepare(app, address, complete=True, phone=None)
    assert "Дать обратную связь" not in admin_client.get(f"/requests/{no_phone}").get_data(as_text=True)
    _prepare(app, address, complete=True, phone="—")
    assert "Дать обратную связь" not in admin_client.get(f"/requests/{done_id}").get_data(as_text=True)

    _prepare(app, address, complete=True, phone="+7 900 111-22-33")
    for email in ("dispatcher@test.local", "master@test.local"):
        _login(client, email)
        html = client.get(f"/requests/{done_id}").get_data(as_text=True)
        assert "Дать обратную связь" not in html


def test_feedback_post_without_admin_does_not_reach_bot(admin_client, app, client, monkeypatch):
    address = "Обратная связь 2"
    _create(admin_client, address)
    request_id = _prepare(app, address, complete=True, phone="+7 900 111-22-33")
    called = {"n": 0}

    def fake_reply(*_args, **kwargs):
        called["n"] += 1
        called["files"] = kwargs.get("files") or []
        return {"ok": True, "delivered": False, "queued": True}

    monkeypatch.setattr("app.modules.requests.routes.post_reply", fake_reply)
    for email in ("dispatcher@test.local", "master@test.local"):
        _login(client, email)
        response = client.post(
            f"/requests/{request_id}/feedback",
            data={"text": "Здравствуйте! Проверка."},
            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        )
        assert response.status_code == 403
        assert called["n"] == 0

    _login(admin_client, "admin@opora.ru", "admin123")
    response = admin_client.post(
        f"/requests/{request_id}/feedback",
        data={
            "text": "Здравствуйте, Анна! Проверка отзыва на картах.",
            "files": [
                (io.BytesIO(b"\xff\xd8\xff" + b"\x00" * 16), "shot.jpg"),
                (io.BytesIO(b"act"), "act.txt"),
            ],
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert called["n"] == 1
    assert [item["mime"] for item in called["files"]] == ["image/jpeg", "text/plain"]
    assert "900" not in response.get_json()["message"]
    body = response.get_json()
    assert body["success"] is True
    with app.app_context():
        req = db.session.get(Request, request_id)
        comment = db.session.scalar(
            db.select(Comment).where(Comment.entity_id == req.id).order_by(Comment.created_at.desc())
        )
        assert comment is not None
        assert "обратную связь" in comment.body
        assert "Проверка отзыва на картах" in comment.body
        assert "900" not in comment.body
        assert req.phone not in comment.body


def test_watch_keeps_files_until_the_phone_opens_the_bot(tmp_path):
    store = Store(str(tmp_path / "state.sqlite"))
    store.init()
    sent: list[tuple] = []

    class Desk:
        def send(self, chat_id, text, keyboard=None, inline=None):
            sent.append(("text", chat_id, text))
            return {"ok": True}

        def send_media(self, chat_id, path, filename, kind, mime):
            sent.append((kind, filename, path.read_bytes()))
            return {"ok": True}

    queued = deliver_text(
        store,
        Desk(),
        "+7 900 111-22-33",
        "Готово",
        "Э-26-3",
        files=[
            {"name": "shot.jpg", "mime": "image/jpeg", "kind": "photo", "data": b"\xff\xd8\xffjpg"},
            {"name": "act.txt", "mime": "text/plain", "kind": "document", "data": b"act"},
        ],
    )
    assert queued["queued"] is True
    assert sent == []
    item_id, body = store.pending("79001112233")[0]
    assert "Готово" in body
    assert len(store.file_meta(item_id)) == 2
    store.link_phone("79001112233", 7, "2026-10-19T00:01:00+00:00")
    assert flush_phone(store, Desk(), 7, "79001112233") == 1
    assert [item[0] for item in sent] == ["text", "photo", "document"]
    assert sent[1][1] == "shot.jpg"
    assert sent[2][1] == "act.txt"
    assert store.pending("79001112233") == []
    assert list((tmp_path / "outbox").rglob("*")) == []


def test_linked_reply_does_not_block_on_slow_telegram(tmp_path):
    import time

    store = Store(str(tmp_path / "state.sqlite"))
    store.init()
    store.link_phone("79001112233", 7, "2026-10-19T00:01:00+00:00")

    class SlowDesk:
        def send(self, chat_id, text, keyboard=None, inline=None):
            time.sleep(3)
            return {"ok": True}

        def send_media(self, chat_id, path, filename, kind, mime):
            return {"ok": True}

    started = time.time()
    result = deliver_text(store, SlowDesk(), "+7 900 111-22-33", "Готово", "Э-26-4")
    elapsed = time.time() - started
    assert elapsed < 2.5
    assert result["ok"] is True
    assert result["queued"] is True
    assert result["linked"] is True
    assert store.pending("79001112233")
