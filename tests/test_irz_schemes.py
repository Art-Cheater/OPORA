"""Схемы PDF на карточке IRZ и поиск улиц на карте."""

from __future__ import annotations

import io
import uuid
from pathlib import Path

from app.extensions import db
from app.models.files.attachment import Attachment
from app.models.irz import IRZDevice
from app.modules.irz import scheme_service


def _device(app, imei="123456789012399"):
    with app.app_context():
        device = IRZDevice(imei=imei, name=f"ATM21 {imei}", model="ATM21", enabled=True)
        db.session.add(device)
        db.session.commit()
        return str(device.id)


def test_irz_device_has_schemes_tab(admin_client, app):
    device_id = _device(app)
    page = admin_client.get(f"/irz/{device_id}")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Схемы" in html
    assert 'data-tab="schemes"' in html
    assert 'id="irz-schemes"' in html
    assert "PDF-схемы" in html


def test_irz_scheme_pdf_opens_in_viewer(admin_client, app):
    device_id = _device(app, imei="123456789012398")
    uploaded = admin_client.post(
        f"/irz/{device_id}/schemes",
        data={"files": (io.BytesIO(b"%PDF-1.4 cabinet-scheme"), "pp-schema.pdf"), "submit": "Загрузить"},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    html = uploaded.get_data(as_text=True)
    assert uploaded.status_code == 200
    assert "pp-schema.pdf" in html
    assert "data-scheme-frame" in html
    assert f"/irz/{device_id}/schemes/" in html
    assert "tab=schemes" in html or uploaded.request.path.endswith(device_id)

    with app.app_context():
        rows = scheme_service.list_schemes(uuid.UUID(device_id))
        assert len(rows) == 1
        attachment_id = rows[0].id

    preview = admin_client.get(f"/irz/{device_id}/schemes/{attachment_id}?inline=1")
    assert preview.status_code == 200
    assert preview.data.startswith(b"%PDF")
    assert (preview.mimetype or "").startswith("application/pdf")

    page = admin_client.get(f"/irz/{device_id}?tab=schemes")
    page_html = page.get_data(as_text=True)
    assert 'src="' in page_html
    assert str(attachment_id) in page_html
    assert 'class="irz-schemes__frame"' in page_html

    rejected = admin_client.post(
        f"/irz/{device_id}/schemes",
        data={"files": (io.BytesIO(b"\xff\xd8\xff\xe0" + b"nope"), "photo.jpg"), "submit": "Загрузить"},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "только файлы PDF" in rejected.get_data(as_text=True)
    with app.app_context():
        assert len(scheme_service.list_schemes(uuid.UUID(device_id))) == 1
        gone_check = db.session.scalar(
            db.select(Attachment).where(Attachment.id == attachment_id, Attachment.active_filter())
        )
        assert gone_check is not None


def test_irz_map_js_has_street_search(app):
    script = Path("app/static/js/irz-map.js").read_text(encoding="utf-8")
    assert "bindStreetSearch" in script
    assert "/api/geo/search" in script or "geocoder.search" in script
    css = Path("app/static/css/irz.css").read_text(encoding="utf-8")
    assert "irz-street-search" in css
    assert "irz-schemes__frame" in css
