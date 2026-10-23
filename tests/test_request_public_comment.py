"""Комментарий заявки попадает на сайт только после кнопки «Опубликовать»."""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from importlib.machinery import SourceFileLoader
from pathlib import Path

from app.extensions import db
from app.models.communication.comment import Comment

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "site"))
intake = SourceFileLoader("ks_intake_notes", str(ROOT / "site" / "intake.py")).load_module()
AJAX = {"X-Requested-With": "XMLHttpRequest"}


def _request(admin_client) -> str:
    created = admin_client.post(
        "/requests/new",
        data={
            "number": f"C-{uuid.uuid4().hex[:8]}",
            "address": "Киров, улица Лепсе, дом 1",
            "received_at": "2026-10-23T10:00",
            "dispatcher_name": "Диспетчер QA",
            "applicant_name": "Тест",
            "priority": "medium",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:500]
    return created.headers["Location"].rstrip("/").split("/")[-1]


def test_comment_stays_internal_until_publish(admin_client, app):
    request_id = _request(admin_client)
    added = admin_client.post(
        f"/requests/{request_id}/comment",
        data={"body": "Внутри: позвонить Петрову", "submit": "Добавить комментарий"},
        headers=AJAX,
    )
    assert added.status_code == 200
    assert added.get_json()["success"] is True

    with app.app_context():
        comment = db.session.scalar(db.select(Comment).where(Comment.entity_id == uuid.UUID(request_id)))
        assert comment is not None
        assert comment.body == "Внутри: позвонить Петрову"
        assert comment.published_at is None
        assert comment.published_body is None
        comment_id = str(comment.id)

    page = admin_client.get(f"/requests/{request_id}").get_data(as_text=True)
    modal = admin_client.get(f"/requests/{request_id}", headers=AJAX).get_data(as_text=True)
    assert "Опубликовать на сайт" in page
    assert "Опубликовать на сайт" in modal
    assert f"/comments/{comment_id}/publish" in page

    published = admin_client.post(
        f"/requests/{request_id}/comments/{comment_id}/publish",
        data={"body": "  Бригада будет сегодня вечером  "},
        headers=AJAX,
    )
    assert published.status_code == 200, published.get_data(as_text=True)[:500]
    assert published.get_json()["message"] == "Текст опубликован на сайте."

    with app.app_context():
        comment = db.session.get(Comment, uuid.UUID(comment_id))
        assert comment.body == "Внутри: позвонить Петрову"
        assert comment.published_body == "Бригада будет сегодня вечером"
        assert comment.published_at is not None

    empty = admin_client.post(
        f"/requests/{request_id}/comments/{comment_id}/publish",
        data={"body": "   "},
        headers=AJAX,
    )
    assert empty.status_code == 422

    missing = admin_client.post(
        f"/requests/{request_id}/comments/{uuid.uuid4()}/publish",
        data={"body": "Чужой текст"},
        headers=AJAX,
    )
    assert missing.status_code == 404


def test_public_notes_keep_service_text_and_drop_contacts():
    when = datetime(2026, 10, 23, 8, 0, tzinfo=timezone.utc)
    notes = intake.public_notes([
        (when, "Бригада будет сегодня вечером"),
        (when, "secret@example.com"),
        (when, "Позвоните +7 900 111-22-33"),
    ])
    assert notes[0]["text"] == "Бригада будет сегодня вечером"
    assert notes[0]["at"].startswith("2026-10-23")
    assert all("secret@example.com" not in item["text"] for item in notes)
    assert all("900" not in item["text"] for item in notes)
    assert all(item["text"] for item in notes)
