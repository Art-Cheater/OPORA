"""Фотоотчет объекта: массовая загрузка изображений."""

from __future__ import annotations

import io
import uuid

from app.extensions import db
from app.models.auth.user import User
from app.models.enums import EntityType, WorkObjectKind, WorkObjectStatus
from app.models.files.attachment import Attachment
from app.modules.objects.services import ObjectPayload, ObjectService


def _admin_id():
    return db.session.scalar(db.select(User.id).where(User.email == "admin@opora.ru"))


def _object(app, address="ул. Фотоотчет, 1"):
    with app.app_context():
        obj = ObjectService.create(
            ObjectPayload(
                name=f"Устройство наружного освещения {address}",
                work_type="Устройство наружного освещения",
                object_kind=WorkObjectKind.PLANNED.value,
                address=address,
                plan_year=2026,
                status=WorkObjectStatus.FREE.value,
                create_draft_project=False,
                latitude=None,
                longitude=None,
            ),
            _admin_id(),
        )
        return str(obj.id)


def test_object_detail_has_photo_report(admin_client, app):
    object_id = _object(app)
    page = admin_client.get(f"/objects/{object_id}")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Фотоотчет" in html
    assert 'id="photo-report"' in html
    assert 'name="files"' in html
    assert "multiple" in html


def test_object_photo_bulk_upload_preview_and_delete(admin_client, app):
    object_id = _object(app)
    uploaded = admin_client.post(
        f"/objects/{object_id}/photos",
        data={
            "files": [
                (io.BytesIO(b"\xff\xd8\xff\xe0" + b"one"), "foto1.jpg"),
                (io.BytesIO(b"\xff\xd8\xff\xe0" + b"two"), "foto2.jpg"),
            ],
            "submit": "Загрузить",
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    html = uploaded.get_data(as_text=True)
    assert uploaded.status_code == 200
    assert "foto1.jpg" in html and "foto2.jpg" in html
    assert "В фотоотчёт загружено: 2." in html

    with app.app_context():
        photos = ObjectService.list_photos(uuid.UUID(object_id))
        assert len(photos) == 2
        first = photos[0]

    preview = admin_client.get(f"/objects/{object_id}/photos/{first.id}?inline=1")
    assert preview.status_code == 200
    assert preview.data.startswith(b"\xff\xd8\xff")
    assert "attachment" not in (preview.headers.get("Content-Disposition") or "").lower()

    deleted = admin_client.post(
        f"/objects/{object_id}/photos/{first.id}/delete",
        follow_redirects=True,
    )
    assert deleted.status_code == 200
    with app.app_context():
        left = ObjectService.list_photos(uuid.UUID(object_id))
        assert len(left) == 1
        gone = db.session.get(Attachment, first.id)
        assert gone is not None and gone.deleted_at is not None


def test_object_photo_rejects_pdf(admin_client, app):
    object_id = _object(app)
    resp = admin_client.post(
        f"/objects/{object_id}/photos",
        data={"files": (io.BytesIO(b"%PDF-1.4 schema"), "schema.pdf"), "submit": "Загрузить"},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "только изображения" in resp.get_data(as_text=True)
    with app.app_context():
        assert ObjectService.list_photos(uuid.UUID(object_id)) == []
        leftover = db.session.scalar(
            db.select(Attachment).where(
                Attachment.entity_type == EntityType.WORK_OBJECT.value,
                Attachment.entity_id == uuid.UUID(object_id),
                Attachment.active_filter(),
            )
        )
        assert leftover is None
