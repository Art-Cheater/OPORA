"""Print Hub: права, принтеры, файлы, очередь, шлюз печати и «Личные документы»."""

from __future__ import annotations

import io
import uuid
from datetime import timedelta

import pytest

from app.extensions import db
from app.models.base import utcnow
from app.models.enums import EntityType
from app.models.files.attachment import Attachment
from app.models.printing.print_hub import (
    FILE_DELETED,
    FILE_READY,
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_DISPATCHED,
    JOB_FAILED,
    JOB_PRINTING,
    JOB_QUEUED,
    JOB_WAITING_GATEWAY,
    PrintFile,
    PrintGateway,
    Printer,
    PrintJob,
)

API = "/print/gateway/api"


def _pdf_bytes(pages: int = 2) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"page {i + 1}")
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture()
def inline(app):
    app.config["PRINT_CONVERT_INLINE"] = True
    return app


class _As:
    """Клиент другого пользователя в том же тесте.

    Фикстура app держит app context на весь тест, а Flask-Login кэширует
    пользователя в g — сбрасываем кэш вокруг каждого запроса.
    """

    def __init__(self, client):
        self.client = client

    def _call(self, method, *args, **kwargs):
        from flask import g

        g.pop("_login_user", None)
        try:
            return getattr(self.client, method)(*args, **kwargs)
        finally:
            g.pop("_login_user", None)

    def get(self, *args, **kwargs):
        return self._call("get", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self._call("post", *args, **kwargs)


def _login_with_permissions(app, client, email, codes):
    from app.models.auth.associations import RolePermission
    from app.models.auth.permission import Permission
    from app.models.auth.role import Role
    from app.modules.auth.services import AuthService

    with app.app_context():
        role = Role(code=f"qa_{email.split('@')[0].replace('-', '_')}", name=email, description="QA")
        db.session.add(role)
        db.session.flush()
        for code in codes:
            permission = db.session.scalar(db.select(Permission).where(Permission.code == code))
            assert permission is not None, code
            db.session.add(RolePermission(role_id=role.id, permission_id=permission.id))
        db.session.commit()
        AuthService.create_user(email, "pass12345", email, role.code)
    _As(client).post("/auth/login", data={"email": email, "password": "pass12345"})
    return _As(client)


def _create_gateway(admin_client, app, name="Шлюз 1") -> tuple[str, str]:
    """Создаёт шлюз через интерфейс и регистрирует его как настоящий агент."""
    html = admin_client.post("/print/gateways", data={"name": name}).get_data(as_text=True)
    token = html.split("oprreg_", 1)[1].split("<", 1)[0]
    token = "oprreg_" + token.strip()
    response = admin_client.application.test_client().post(
        f"{API}/register", json={"registration_token": token, "hostname": "office-pc", "version": "1.0.0"}
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    return data["gateway_id"], data["secret"]


def _auth(gateway_id, secret):
    return {"Authorization": f"Bearer {gateway_id}.{secret}"}


def _poll(app, gateway_id, secret, **info):
    return app.test_client().post(f"{API}/poll", json=info, headers=_auth(gateway_id, secret))


def _create_printer(admin_client, gateway_id, *, host="192.168.10.20", active=True, name="Приёмная", **extra):
    data = {
        "name": name,
        "connection_type": "network_ipp",
        "host": host,
        "port": "631",
        "resource_path": "/ipp/print",
        "gateway_id": gateway_id,
        "paper_sizes": ["A4", "A3"],
        "duplex": "1",
        "is_color": "0",
        **({"is_active": "1"} if active else {}),
        **extra,
    }
    response = admin_client.post("/print/printers/new", data=data)
    assert response.status_code == 302, response.get_data(as_text=True)[:500]
    return response.headers["Location"].rsplit("/", 1)[1]


def _upload(client, name="doc.pdf", data=None):
    payload = {"file": (io.BytesIO(data if data is not None else _pdf_bytes()), name)}
    return client.post("/print/files", data=payload, content_type="multipart/form-data")


# —— Права ——
def test_admin_sees_print_place_in_menu(admin_client):
    html = admin_client.get("/").get_data(as_text=True)
    assert 'data-place-nav="print"' in html
    assert 'data-place-nav="documents"' in html
    assert admin_client.get("/print/").status_code == 200


def test_regular_employee_has_no_print_menu_or_access(client, app):
    client.post("/auth/login", data={"email": "dispatcher@test.local", "password": "pass12345"})
    html = client.get("/").get_data(as_text=True)
    assert 'data-place-nav="print"' not in html
    for url in ("/print/", "/print/printers", "/print/jobs", "/print/gateways", "/print/api/printers"):
        assert client.get(url).status_code == 403, url
    assert client.post("/print/files", data={}).status_code == 403
    assert client.post("/print/jobs", data={}).status_code == 403
    assert client.post("/print/gateways", data={"name": "x"}).status_code == 403
    assert client.post("/print/printers/new", data={"name": "x"}).status_code == 403


def test_print_permissions_are_separate(client, app):
    """Право печатать не даёт управлять принтерами и шлюзами."""
    _login_with_permissions(app, client, "printer-user@test.local", ["print.view", "print.submit"])
    assert client.get("/print/").status_code == 200
    assert client.get("/print/printers").status_code == 200
    assert client.get("/print/printers/new").status_code == 403
    assert client.get("/print/gateways").status_code == 403
    html = client.get("/").get_data(as_text=True)
    assert 'data-place-nav="print"' in html


def test_print_permissions_not_granted_to_default_roles(app):
    from app.seed.reference_data import ReferenceDataService

    for role, codes in ReferenceDataService.ROLE_PERMISSIONS.items():
        if role == "admin":
            continue  # администратору выдаётся весь каталог
        assert not any(str(code).startswith("print.") for code in codes), role


# —— Принтеры ——
def test_create_printer_validates_and_detects_duplicates(admin_client, app):
    gateway_id, _ = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    dup = admin_client.post(
        "/print/printers/new",
        data={"name": "Дубль", "connection_type": "network_ipp", "host": "192.168.10.20", "port": "631", "gateway_id": gateway_id},
    )
    assert dup.status_code == 200 and "Похоже на дубликат" in dup.get_data(as_text=True)
    confirmed = admin_client.post(
        "/print/printers/new",
        data={
            "name": "Дубль",
            "connection_type": "network_ipp",
            "host": "192.168.10.20",
            "port": "631",
            "gateway_id": gateway_id,
            "confirm_duplicate": "1",
        },
    )
    assert confirmed.status_code == 302
    for bad_host in ("8.8.8.8", "127.0.0.1", "http://192.168.1.5", "192.168.1.5/admin"):
        bad = admin_client.post(
            "/print/printers/new", data={"name": "X", "connection_type": "network_ipp", "host": bad_host, "gateway_id": gateway_id}
        )
        assert bad.status_code == 400, bad_host
    usb = admin_client.post("/print/printers/new", data={"name": "USB", "connection_type": "usb", "cups_queue": "HP;rm -rf"})
    assert usb.status_code == 400
    with app.app_context():
        assert db.session.get(Printer, uuid.UUID(printer_id)).paper_sizes == ["A4", "A3"]


def test_printer_location_toggle_and_soft_delete(admin_client, app):
    gateway_id, _ = _create_gateway(admin_client, app)
    admin_client.post("/print/locations/floors", data={"name": "3 этаж"})
    with app.app_context():
        from app.models.printing.print_hub import PrintFloor, PrintRoom

        floor = db.session.scalar(db.select(PrintFloor))
    admin_client.post("/print/locations/rooms", data={"floor_id": str(floor.id), "name": "Кабинет 301"})
    with app.app_context():
        room = db.session.scalar(db.select(PrintRoom))
    printer_id = _create_printer(admin_client, gateway_id, room_id=str(room.id))
    catalog = admin_client.get("/print/printers").get_data(as_text=True)
    assert "Кабинет 301" in catalog and "Приёмная" in catalog
    admin_client.post(f"/print/printers/{printer_id}/toggle")
    with app.app_context():
        assert db.session.get(Printer, uuid.UUID(printer_id)).is_active is False
    assert admin_client.post(f"/print/printers/{printer_id}/delete").status_code == 302
    with app.app_context():
        printer = db.session.get(Printer, uuid.UUID(printer_id))
        assert printer.deleted_at is not None  # мягкое удаление — история остаётся


def test_unchecked_printer_is_not_reported_ready(admin_client, app):
    from app.modules.printing.catalog import printer_availability

    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    with app.app_context():
        printer = db.session.get(Printer, uuid.UUID(printer_id))
        assert printer_availability(printer).code == "unchecked"


def test_probe_requires_online_gateway(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    with app.app_context():
        gw = db.session.get(PrintGateway, uuid.UUID(gateway_id))
        gw.last_seen_at = utcnow() - timedelta(hours=1)
        db.session.commit()
    response = admin_client.post(f"/print/printers/{printer_id}/probe")
    assert response.status_code == 400 and "не на связи" in response.get_json()["error"]
    _poll(app, gateway_id, secret)
    assert admin_client.post(f"/print/printers/{printer_id}/probe").status_code == 200
    commands = _poll(app, gateway_id, secret).get_json()["commands"]
    assert commands and commands[0]["kind"] == "probe" and commands[0]["printer"]["host"] == "192.168.10.20"
    result = {
        "reachable": True,
        "state": "idle",
        "make_and_model": "HP LaserJet",
        "color_supported": False,
        "sides_supported": ["one-sided", "two-sided-long-edge"],
        "media_supported": ["iso_a4_210x297mm"],
        "secret_field": "должно быть отброшено",
    }
    app.test_client().post(
        f"{API}/commands/{commands[0]['id']}/result", json={"ok": True, "result": result}, headers=_auth(gateway_id, secret)
    )
    state = admin_client.get(f"/print/printers/{printer_id}/state").get_json()
    assert state["printer"]["status"] == "ready" and state["probe_pending"] is False
    with app.app_context():
        printer = db.session.get(Printer, uuid.UUID(printer_id))
        assert printer.detected["make_and_model"] == "HP LaserJet"
        assert printer.detected["duplex"] is True


# —— Файлы ——
def test_upload_validates_type_and_content(admin_client, inline):
    ok = _upload(admin_client)
    assert ok.status_code == 200 and ok.get_json()["file"]["ready"] is True
    assert ok.get_json()["file"]["pages"] == 2
    fake = _upload(admin_client, "fake.pdf", b"not a pdf")
    assert fake.status_code == 400 and "не является PDF" in fake.get_json()["error"]
    exe = _upload(admin_client, "virus.exe", b"MZ....")
    assert exe.status_code == 400
    traversal = _upload(admin_client, "../../etc/passwd.pdf")
    assert traversal.status_code == 200  # имя очищено, файл внутри каталога загрузок
    txt = _upload(admin_client, "note.txt", "Привет, принтер".encode("cp1251"))
    assert txt.get_json()["file"]["ready"] is True
    png = _upload(admin_client, "img.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20)
    assert png.get_json()["file"]["failed"] is True  # повреждённая картинка — понятная ошибка


def test_office_without_libreoffice_gives_clear_error(admin_client, inline, monkeypatch):
    import zipfile

    inline.config["PRINT_SOFFICE_BIN"] = "definitely-missing-soffice"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<w:document/>")
    response = _upload(admin_client, "dogovor.docx", buf.getvalue())
    file = response.get_json()["file"]
    assert file["failed"] is True and "Office" in file["status_label"]


def test_zip_disguised_as_docx_is_rejected(admin_client, inline):
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("readme.txt", "not a document")
    response = _upload(admin_client, "dogovor.docx", buf.getvalue())
    assert response.status_code == 400


def test_file_preview_is_owner_only(admin_client, client, app, inline):
    file_id = _upload(admin_client).get_json()["file"]["id"]
    assert admin_client.get(f"/print/files/{file_id}/pdf").status_code == 200
    other = _login_with_permissions(app, app.test_client(), "spy@test.local", ["print.view", "print.submit"])
    assert other.get(f"/print/files/{file_id}/pdf").status_code == 404
    assert other.post(f"/print/files/{file_id}/save").status_code in (403, 404)


# —— Очередь и шлюз ——
def _submit(client, file_id, printer_id, **extra):
    data = {"file_id": file_id, "printer_id": printer_id, "copies": "1", **extra}
    return client.post("/print/jobs", data=data)


def test_full_job_lifecycle_through_gateway(admin_client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    created = _submit(admin_client, file_id, printer_id, copies="2", page_ranges="1-2", sides="two-sided-long-edge", idempotency_key="k1")
    job = created.get_json()["job"]
    assert job["status"] == JOB_QUEUED
    again = _submit(admin_client, file_id, printer_id, idempotency_key="k1").get_json()
    assert again["job"]["id"] == job["id"] and again["created"] is False  # двойной клик — одно задание

    polled = _poll(app, gateway_id, secret).get_json()
    assert len(polled["jobs"]) == 1
    payload = polled["jobs"][0]
    assert payload["options"] == {"copies": 2, "page_ranges": "1-2", "media": "A4", "sides": "two-sided-long-edge"}
    assert "secret" not in str(payload) and payload["printer"]["host"] == "192.168.10.20"
    assert _poll(app, gateway_id, secret).get_json()["jobs"] == []  # уже выдано — второй раз не выдаётся

    gw = app.test_client()
    # До подтверждения файл не отдаётся
    assert gw.get(f"{API}/jobs/{job['id']}/file", headers=_auth(gateway_id, secret)).status_code == 404
    assert gw.post(f"{API}/jobs/{job['id']}/ack", json={"lease_token": "wrong"}, headers=_auth(gateway_id, secret)).status_code == 409
    assert gw.post(f"{API}/jobs/{job['id']}/ack", json={"lease_token": payload["lease_token"]}, headers=_auth(gateway_id, secret)).status_code == 200
    pdf = gw.get(f"{API}/jobs/{job['id']}/file", headers=_auth(gateway_id, secret))
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    assert pdf.headers["X-Content-SHA256"] == payload["file"]["sha256"]
    # После подтверждения пользователь отменить не может — лист мог уйти на принтер
    assert admin_client.post(f"/print/jobs/{job['id']}/cancel").status_code == 400

    gw.post(f"{API}/jobs/{job['id']}/status", json={"status": JOB_PRINTING, "external_job_id": "17"}, headers=_auth(gateway_id, secret))
    done = gw.post(f"{API}/jobs/{job['id']}/status", json={"status": JOB_COMPLETED}, headers=_auth(gateway_id, secret))
    assert done.status_code == 200
    state = admin_client.get(f"/print/jobs/{job['id']}?format=json").get_json()["job"]
    assert state["status"] == JOB_COMPLETED and state["decision_pending"] is True
    # Недопустимый переход после завершения
    bad = gw.post(f"{API}/jobs/{job['id']}/status", json={"status": JOB_PRINTING}, headers=_auth(gateway_id, secret))
    assert bad.status_code == 409


def test_unsupported_options_are_rejected(admin_client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id, duplex="")
    file_id = _upload(admin_client).get_json()["file"]["id"]
    assert _submit(admin_client, file_id, printer_id, sides="two-sided-long-edge").status_code == 400
    assert _submit(admin_client, file_id, printer_id, media="A5").status_code == 400
    assert _submit(admin_client, file_id, printer_id, page_ranges="1-9").status_code == 400
    assert _submit(admin_client, file_id, printer_id, copies="500").status_code == 400


def test_offline_gateway_job_waits_and_unacked_lease_returns(admin_client, app, inline):
    from app.modules.printing.jobs import PrintJobService

    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    with app.app_context():
        gw = db.session.get(PrintGateway, uuid.UUID(gateway_id))
        gw.last_seen_at = utcnow() - timedelta(hours=2)
        db.session.commit()
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job = _submit(admin_client, file_id, printer_id).get_json()["job"]
    assert job["status"] == JOB_WAITING_GATEWAY and "не на связи" in job["hint"]
    claimed = _poll(app, gateway_id, secret).get_json()["jobs"]  # шлюз вернулся — задание выдаётся
    assert [j["id"] for j in claimed] == [job["id"]]
    with app.app_context():
        row = db.session.get(PrintJob, uuid.UUID(job["id"]))
        row.lease_until = utcnow() - timedelta(minutes=1)  # шлюз пропал, не подтвердив получение
        db.session.commit()
        assert PrintJobService.release_expired_leases() == 1
        assert db.session.get(PrintJob, uuid.UUID(job["id"])).status == JOB_QUEUED
    # Повторная выдача безопасна — до подтверждения шлюз не печатает
    assert [j["id"] for j in _poll(app, gateway_id, secret).get_json()["jobs"]] == [job["id"]]


def test_cancel_before_gateway_and_explicit_retry(admin_client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job = _submit(admin_client, file_id, printer_id).get_json()["job"]
    cancelled = admin_client.post(f"/print/jobs/{job['id']}/cancel").get_json()
    assert cancelled["job"]["status"] == JOB_CANCELLED
    assert _poll(app, gateway_id, secret).get_json()["jobs"] == []  # отменённое не выдаётся
    retry = admin_client.post(f"/print/jobs/{job['id']}/retry", data={"idempotency_key": "r1"}).get_json()
    assert retry["ok"] and retry["job"]["id"] != job["id"]


def test_retry_after_uncertain_failure_needs_confirmation(admin_client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job = _submit(admin_client, file_id, printer_id).get_json()["job"]
    payload = _poll(app, gateway_id, secret).get_json()["jobs"][0]
    gw = app.test_client()
    gw.post(f"{API}/jobs/{job['id']}/ack", json={"lease_token": payload["lease_token"]}, headers=_auth(gateway_id, secret))
    gw.post(
        f"{API}/jobs/{job['id']}/status",
        json={"status": JOB_FAILED, "code": "uncertain", "message": "Шлюз перезапустился"},
        headers=_auth(gateway_id, secret),
    )
    first = admin_client.post(f"/print/jobs/{job['id']}/retry")
    assert first.status_code == 409  # лист мог напечататься — без подтверждения не повторяем
    second = admin_client.post(f"/print/jobs/{job['id']}/retry", data={"confirm": "1"})
    assert second.status_code == 200


def test_gateway_cannot_touch_foreign_jobs_and_revocation_works(admin_client, app, inline):
    gw1, s1 = _create_gateway(admin_client, app, "Шлюз A")
    gw2, s2 = _create_gateway(admin_client, app, "Шлюз B")
    printer_id = _create_printer(admin_client, gw1)
    _poll(app, gw1, s1)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job = _submit(admin_client, file_id, printer_id).get_json()["job"]
    assert _poll(app, gw2, s2).get_json()["jobs"] == []  # чужой принтер — чужие задания не видны
    payload = _poll(app, gw1, s1).get_json()["jobs"][0]
    other = app.test_client()
    assert other.post(f"{API}/jobs/{job['id']}/ack", json={"lease_token": payload["lease_token"]}, headers=_auth(gw2, s2)).status_code == 404
    assert other.get(f"{API}/jobs/{job['id']}/file", headers=_auth(gw2, s2)).status_code == 404
    assert other.post(f"{API}/poll", json={}, headers=_auth(gw1, "wrong-secret")).status_code == 401
    assert other.post(f"{API}/poll", json={}).status_code == 401
    admin_client.post(f"/print/gateways/{gw1}/revoke")
    assert _poll(app, gw1, s1).status_code == 401
    with app.app_context():
        # Задание, не подтверждённое отозванным шлюзом, снова ждёт шлюз
        assert db.session.get(PrintJob, uuid.UUID(job["id"])).status == JOB_WAITING_GATEWAY


def test_registration_token_is_single_use_and_expires(admin_client, app):
    html = admin_client.post("/print/gateways", data={"name": "Шлюз"}).get_data(as_text=True)
    token = "oprreg_" + html.split("oprreg_", 1)[1].split("<", 1)[0].strip()
    plain = app.test_client()
    assert plain.post(f"{API}/register", json={"registration_token": token}).status_code == 200
    assert plain.post(f"{API}/register", json={"registration_token": token}).status_code == 401
    html = admin_client.post("/print/gateways", data={"name": "Шлюз 2"}).get_data(as_text=True)
    token2 = "oprreg_" + html.split("oprreg_", 1)[1].split("<", 1)[0].strip()
    with app.app_context():
        gw = db.session.scalar(db.select(PrintGateway).where(PrintGateway.name == "Шлюз 2"))
        gw.registration_expires_at = utcnow() - timedelta(minutes=1)
        db.session.commit()
        assert gw.secret_hash is None and gw.registration_token_hash and token2 not in gw.registration_token_hash
    assert plain.post(f"{API}/register", json={"registration_token": token2}).status_code == 401


def test_jobs_are_private_unless_view_all(admin_client, client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job_id = _submit(admin_client, file_id, printer_id).get_json()["job"]["id"]
    client = _login_with_permissions(app, app.test_client(), "worker@test.local", ["print.view", "print.submit"])
    assert client.get(f"/print/jobs/{job_id}?format=json").status_code == 404
    assert client.post(f"/print/jobs/{job_id}/cancel").status_code == 404
    assert job_id not in client.get("/print/jobs").get_data(as_text=True)
    assert job_id in admin_client.get("/print/jobs").get_data(as_text=True)


# —— «Личные документы» ——
def test_print_existing_personal_document_without_duplicate(admin_client, app, inline):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    admin_client.post(
        "/documents/upload", data={"files": (io.BytesIO(_pdf_bytes(1)), "akt.pdf")}, content_type="multipart/form-data"
    )
    with app.app_context():
        before = db.session.scalar(db.select(db.func.count(Attachment.id)))
        doc = db.session.scalar(db.select(Attachment).where(Attachment.file_name == "akt.pdf"))
        owner_before = doc.entity_id
    prepared = admin_client.post(f"/print/files/from-document/{doc.id}").get_json()
    assert prepared["ok"] and prepared["file"]["ready"]
    again = admin_client.post(f"/print/files/from-document/{doc.id}").get_json()
    assert again["file"]["id"] == prepared["file"]["id"]  # тот же подготовленный файл, без копий
    job = _submit(admin_client, prepared["file"]["id"], printer_id).get_json()["job"]
    assert job["source"] == "Документ CRM"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Attachment.id))) == before  # без дубликата
        assert db.session.get(Attachment, doc.id).entity_id == owner_before  # владелец не менялся
        file = db.session.get(PrintFile, uuid.UUID(prepared["file"]["id"]))
        assert file.pdf_storage_key == doc.storage_key  # PDF печатается из того же файла
    # Чужой документ по подмене ID не открыть
    other = _login_with_permissions(
        app, app.test_client(), "doc-spy@test.local", ["print.view", "print.submit", "documents.use"]
    )
    assert other.post(f"/print/files/from-document/{doc.id}").status_code == 404


def test_save_or_discard_uploaded_file_after_print(admin_client, app, inline):
    from app.modules.printing.files import PrintFileService

    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    file_id = _upload(admin_client, "zayavlenie.pdf").get_json()["file"]["id"]
    job = _submit(admin_client, file_id, printer_id).get_json()["job"]
    # Пока задание живо — решение невозможно
    assert admin_client.post(f"/print/files/{file_id}/save").status_code == 400
    admin_client.post(f"/print/jobs/{job['id']}/cancel")
    saved = admin_client.post(f"/print/files/{file_id}/save").get_json()
    assert saved["ok"]
    assert "zayavlenie.pdf" in admin_client.get("/documents/").get_data(as_text=True)
    with app.app_context():
        item = db.session.get(PrintFile, uuid.UUID(file_id))
        assert item.status == FILE_DELETED and item.saved_attachment_id
        attachment = db.session.get(Attachment, item.saved_attachment_id)
        assert attachment.entity_type == EntityType.PERSONAL_DOCUMENT.value
        assert PrintFileService.source_path  # смоук
    # Второй файл — удалить
    file2 = _upload(admin_client, "tmp.pdf").get_json()["file"]["id"]
    assert admin_client.post(f"/print/files/{file2}/discard").get_json()["ok"]
    with app.app_context():
        item2 = db.session.get(PrintFile, uuid.UUID(file2))
        assert item2.status == FILE_DELETED and item2.original_storage_key is None


def test_cleanup_removes_expired_temp_files_but_not_crm_documents(admin_client, app, inline):
    from app.core.upload_utils import resolve_storage_path
    from app.modules.printing.files import PrintFileService

    admin_client.post(
        "/documents/upload", data={"files": (io.BytesIO(_pdf_bytes(1)), "keep.pdf")}, content_type="multipart/form-data"
    )
    with app.app_context():
        doc = db.session.scalar(db.select(Attachment).where(Attachment.file_name == "keep.pdf"))
    derived_id = admin_client.post(f"/print/files/from-document/{doc.id}").get_json()["file"]["id"]
    upload_id = _upload(admin_client, "old.pdf").get_json()["file"]["id"]
    with app.app_context():
        upload = db.session.get(PrintFile, uuid.UUID(upload_id))
        upload_path = resolve_storage_path(upload.original_storage_key)
        assert upload_path.exists()
        for item in (upload, db.session.get(PrintFile, uuid.UUID(derived_id))):
            item.expires_at = utcnow() - timedelta(minutes=1)
        db.session.commit()
        assert PrintFileService.cleanup_expired() == 2
        assert not upload_path.exists()
        assert resolve_storage_path(doc.storage_key).exists()  # документ CRM на месте


def test_worker_cycle_converts_and_promotes(admin_client, app):
    """Без inline-режима файл готовит print-worker, а задание ждёт в «preparing»."""
    from app.modules.printing.worker import run_once

    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id)
    _poll(app, gateway_id, secret)
    file = _upload(admin_client).get_json()["file"]
    assert file["ready"] is False
    job = _submit(admin_client, file["id"], printer_id).get_json()["job"]
    assert job["status"] == "preparing"
    with app.app_context():
        stats = run_once()
        assert stats["converted"] == 1 and stats["promoted"] == 1
        row = db.session.get(PrintJob, uuid.UUID(job["id"]))
        assert row.status == JOB_QUEUED and row.file.status == FILE_READY


def test_test_page_job_for_disabled_printer(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app)
    printer_id = _create_printer(admin_client, gateway_id, active=False)
    _poll(app, gateway_id, secret)
    response = admin_client.post(f"/print/printers/{printer_id}/test")
    assert response.status_code == 200
    job = response.get_json()["job"]
    assert job["source"] == "Тестовая страница" and job["status"] == JOB_QUEUED
    # Отключённого принтера нет в выборе для сотрудников
    assert printer_id not in str(admin_client.get("/print/api/printers").get_json())


def test_api_printers_hides_connection_details(admin_client, app):
    gateway_id, _ = _create_gateway(admin_client, app)
    _create_printer(admin_client, gateway_id)
    data = admin_client.get("/print/api/printers").get_json()
    assert data["printers"] and "192.168.10.20" not in str(data)


def test_print_tables_in_migration_match_models():
    from pathlib import Path

    source = Path("migrations/versions/081_print_hub.py").read_text(encoding="utf-8")
    for table in ("print_floors", "print_rooms", "print_gateways", "printers", "print_files", "print_jobs", "print_job_events", "print_gateway_commands"):
        assert f'"{table}"' in source
    assert 'down_revision = "080_defect_completion"' in source


def test_dispatched_status_constant_matches():
    assert JOB_DISPATCHED == "dispatched"


def test_gateway_agent_files_download_admin_only(admin_client, client, app):
    response = admin_client.get("/print/gateways/files/opora_print_gateway.py")
    assert response.status_code == 200 and b"VERSION" in response.data
    assert admin_client.get("/print/gateways/files/..%2Fapp%2Fconfig.py").status_code == 404
    assert admin_client.get("/print/gateways/files/config.py").status_code == 404
    other = _login_with_permissions(app, app.test_client(), "files-user@test.local", ["print.view", "print.submit"])
    assert other.get("/print/gateways/files/opora_print_gateway.py").status_code == 403


def test_personal_documents_have_print_button_only_with_permission(admin_client, client, app):
    admin_client.post(
        "/documents/upload", data={"files": (io.BytesIO(_pdf_bytes(1)), "spravka.pdf")}, content_type="multipart/form-data"
    )
    html = admin_client.get("/documents/").get_data(as_text=True)
    assert "/print/?document=" in html
    other = _login_with_permissions(app, app.test_client(), "docs-only@test.local", ["documents.use"])
    other.post("/documents/upload", data={"files": (io.BytesIO(_pdf_bytes(1)), "mine.pdf")}, content_type="multipart/form-data")
    assert "/print/?document=" not in other.get("/documents/").get_data(as_text=True)


# —— Политика адресов принтеров (внутренняя сеть организации 20.0.0.0/8) ——
ALLOWED_PRINTER_IPS = (
    "20.42.0.118",
    "20.0.0.1",
    "20.255.255.254",
    "10.0.0.10",
    "172.16.0.10",
    "172.31.255.254",
    "192.168.1.100",
)
REJECTED_PRINTER_IPS = (
    "172.32.0.1",  # не RFC 1918
    "8.8.8.8",
    "21.0.0.1",
    "999.1.1.1",
    "abc",
    "20.42.0",
    "20.42.0.118.5",
    "127.0.0.1",  # служебные — всегда запрещены
    "0.0.0.0",
    "224.0.0.1",
    "240.0.0.1",
)


@pytest.mark.parametrize("address", ALLOWED_PRINTER_IPS)
def test_printer_ip_allowed(app, address):
    from app.modules.printing.catalog import validate_printer_host, validate_printer_ip

    assert validate_printer_ip(address) == address
    assert validate_printer_host(address) == address


@pytest.mark.parametrize("address", REJECTED_PRINTER_IPS)
def test_printer_ip_rejected(app, address):
    from app.core.exceptions import ValidationError
    from app.modules.printing.catalog import validate_printer_ip

    with pytest.raises(ValidationError):
        validate_printer_ip(address)


def test_numeric_host_is_parsed_as_ip_not_hostname(app):
    from app.core.exceptions import ValidationError
    from app.modules.printing.catalog import validate_printer_host

    for address in ("999.1.1.1", "20.42.0", "172.32.0.1"):
        with pytest.raises(ValidationError):
            validate_printer_host(address)
    assert validate_printer_host("Kyocera-2fl") == "kyocera-2fl"  # сетевое имя проверит шлюз


def test_printer_networks_come_from_central_config(app):
    from app.core.exceptions import ValidationError
    from app.modules.printing.catalog import validate_printer_ip

    app.config["PRINT_ALLOWED_NETWORKS"] = "10.0.0.0/8"
    with pytest.raises(ValidationError):
        validate_printer_ip("20.42.0.118")
    assert validate_printer_ip("10.1.2.3") == "10.1.2.3"


def test_kyocera_m2040dn_on_20_network_saves_and_prints_via_cups_queue(admin_client, app, inline):
    """Сценарий из офиса: сетевой IPP 20.42.0.118, шлюз «комп», очередь CUPS Kyocera_M2040dn."""
    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    response = admin_client.post(
        "/print/printers/new",
        data={
            "name": "Kyocera M2040dn",
            "connection_type": "network_ipp",
            "host": "20.42.0.118",
            "port": "631",
            "resource_path": "/ipp/print",
            "gateway_id": gateway_id,
            "cups_queue": "Kyocera_M2040dn",
            "paper_sizes": ["A4"],
            "is_active": "1",
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)[:400]
    printer_id = response.headers["Location"].rsplit("/", 1)[1]
    polled = _poll(app, gateway_id, secret).get_json()
    assert "20.0.0.0/8" in polled["allowed_networks"]  # шлюз проверяет по тому же списку
    file_id = _upload(admin_client).get_json()["file"]["id"]
    _submit(admin_client, file_id, printer_id)
    job = _poll(app, gateway_id, secret).get_json()["jobs"][0]
    assert job["printer"]["host"] == "20.42.0.118"
    assert job["printer"]["cups_queue"] == "Kyocera_M2040dn"  # печать через существующую очередь CUPS


# —— Статусы CUPS, диагностика и журналы (шлюз 1.1) ——
def _accepted_job(admin_client, app, inline, *, gateway_name="комп"):
    """Задание, принятое шлюзом и CUPS: возвращает (gateway_id, secret, job_id, printer_id)."""
    gateway_id, secret = _create_gateway(admin_client, app, gateway_name)
    printer_id = _create_printer(admin_client, gateway_id, host="20.42.0.118", cups_queue="Kyocera_M2040dn")
    _poll(app, gateway_id, secret)
    file_id = _upload(admin_client).get_json()["file"]["id"]
    job_id = _submit(admin_client, file_id, printer_id).get_json()["job"]["id"]
    payload = _poll(app, gateway_id, secret).get_json()["jobs"][0]
    gw = app.test_client()
    gw.post(f"{API}/jobs/{job_id}/ack", json={"lease_token": payload["lease_token"]}, headers=_auth(gateway_id, secret))
    gw.post(
        f"{API}/jobs/{job_id}/status",
        json={"status": "printing", "external_job_id": "Kyocera_M2040dn-11", "external_state": "queued",
              "message": "Принято CUPS"},
        headers=_auth(gateway_id, secret),
    )
    return gateway_id, secret, job_id, printer_id


def _job(admin_client, job_id):
    return admin_client.get(f"/print/jobs/{job_id}?format=json").get_json()["job"]


def test_accepted_by_cups_is_shown_with_job_id_not_as_error(admin_client, app, inline):
    _, _, job_id, _ = _accepted_job(admin_client, app, inline)
    job = _job(admin_client, job_id)
    assert job["status"] == "printing" and job["external_job_id"] == "Kyocera_M2040dn-11"
    assert job["status_label"].startswith("Принято CUPS") and job["stage"] == 3
    assert job["can_refresh"] is True and job["status_tone"] != "bad"


def test_lost_confirmation_after_502_is_not_failure(admin_client, app, inline):
    """Лист вышел, а подтверждение потерялось (502): статус не «Ошибка», есть «Обновить статус»."""
    _, _, job_id, _ = _accepted_job(admin_client, app, inline)
    with app.app_context():
        row = db.session.get(PrintJob, uuid.UUID(job_id))
        row.external_state_at = utcnow() - timedelta(minutes=30)
        row.printing_at = utcnow() - timedelta(minutes=30)
        db.session.commit()
    job = _job(admin_client, job_id)
    assert job["status"] == "printing" and "Ошибка" not in job["status_label"]
    assert "Обновить статус" in job["hint"] and job["can_refresh"]
    assert job["can_retry"] and job["retry_needs_confirm"]


def test_unconfirmed_result_and_late_confirmation(admin_client, app, inline):
    gateway_id, secret, job_id, _ = _accepted_job(admin_client, app, inline)
    gw = app.test_client()
    r = gw.post(f"{API}/jobs/{job_id}/status", json={"status": "unconfirmed", "code": "watch_timeout",
                                                     "external_state": "unknown", "message": "CUPS уже не хранит задание"},
                headers=_auth(gateway_id, secret))
    assert r.status_code == 200
    job = _job(admin_client, job_id)
    assert job["status"] == "unconfirmed" and job["status_tone"] == "warn" and job["error"] == ""
    assert job["final"] and job["can_refresh"]
    # Ручная проверка уточнила итог — переход из «не подтверждено» разрешён
    r = gw.post(f"{API}/jobs/{job_id}/status", json={"status": "completed", "external_state": "completed"},
                headers=_auth(gateway_id, secret))
    assert r.status_code == 200 and _job(admin_client, job_id)["status"] == "completed"


def test_refresh_status_creates_command_but_no_new_job(admin_client, app, inline):
    gateway_id, secret, job_id, _ = _accepted_job(admin_client, app, inline)
    with app.app_context():
        jobs_before = db.session.scalar(db.select(db.func.count(PrintJob.id)))
    r = admin_client.post(f"/print/jobs/{job_id}/refresh")
    assert r.status_code == 200
    again = admin_client.post(f"/print/jobs/{job_id}/refresh")  # двойной клик — одна команда
    assert again.status_code == 200
    commands = _poll(app, gateway_id, secret).get_json()["commands"]
    refresh = [c for c in commands if c["kind"] == "job_status"]
    assert len(refresh) == 1 and refresh[0]["payload"]["external_job_id"] == "Kyocera_M2040dn-11"
    assert refresh[0]["payload"]["printer"]["cups_queue"] == "Kyocera_M2040dn"
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(PrintJob.id))) == jobs_before
    other = _login_with_permissions(app, app.test_client(), "refresh-spy@test.local", ["print.view", "print.submit"])
    assert other.post(f"/print/jobs/{job_id}/refresh").status_code == 404


def test_print_check_creates_exactly_one_job_and_connection_check_none(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    printer_id = _create_printer(admin_client, gateway_id, host="20.42.0.118", cups_queue="Kyocera_M2040dn", active=False)
    _poll(app, gateway_id, secret)
    with app.app_context():
        before = db.session.scalar(db.select(db.func.count(PrintJob.id)))
    assert admin_client.post(f"/print/printers/{printer_id}/probe").status_code == 200
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(PrintJob.id))) == before  # проверка ничего не печатает
    first = admin_client.post(f"/print/printers/{printer_id}/test", data={"idempotency_key": "tp-1"}).get_json()
    second = admin_client.post(f"/print/printers/{printer_id}/test", data={"idempotency_key": "tp-1"}).get_json()
    assert first["job"]["id"] == second["job"]["id"]
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(PrintJob.id))) == before + 1


def test_status_labels_do_not_claim_offline_without_proof(admin_client, app):
    from app.modules.printing.catalog import gateway_status, printer_availability
    from app.modules.printing.gateways import apply_probe

    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    printer_id = _create_printer(admin_client, gateway_id, host="20.42.0.118", cups_queue="Kyocera_M2040dn", active=False)
    _poll(app, gateway_id, secret)
    with app.app_context():
        printer = db.session.get(Printer, uuid.UUID(printer_id))
        hidden = printer_availability(printer)
        assert hidden.label == "Скрыт из каталога" and "Отключ" not in hidden.label
        printer.is_active = True
        apply_probe(printer, False, {"checks": [{"id": "queue", "status": "timeout", "message": "нет ответа"}],
                                     "error_code": "timeout"})
        assert printer_availability(printer).label == "Не удалось проверить"
        apply_probe(printer, False, {"reachable": True, "state": "stopped", "state_message": "printer-stopped",
                                     "checks": [{"id": "queue", "status": "error", "message": "ОСТАНОВЛЕНА"}]})
        assert printer_availability(printer).label == "Очередь CUPS остановлена"
        apply_probe(printer, True, {"reachable": True, "state": "idle", "checks": [{"id": "queue", "status": "ok"}]})
        assert printer_availability(printer).code == "ready"  # снова доступен после сбоя
        gw = db.session.get(PrintGateway, uuid.UUID(gateway_id))
        gw.last_seen_at = utcnow() - timedelta(minutes=3)
        assert gateway_status(gw).code == "unknown" and printer_availability(printer).code == "gateway_unknown"
        gw.last_seen_at = utcnow() - timedelta(minutes=10)
        assert gateway_status(gw).code == "offline"


def test_probe_checks_visible_in_state_api(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    printer_id = _create_printer(admin_client, gateway_id, host="20.42.0.118", cups_queue="Kyocera_M2040dn")
    _poll(app, gateway_id, secret)
    admin_client.post(f"/print/printers/{printer_id}/probe")
    command = _poll(app, gateway_id, secret).get_json()["commands"][0]
    checks = [
        {"id": "gateway", "label": "Шлюз", "status": "ok", "message": "работает", "ms": 1},
        {"id": "crm_api", "label": "Связь шлюза с «Опорой»", "status": "ok", "message": "ok", "ms": 0},
        {"id": "cups", "label": "Служба CUPS", "status": "ok", "message": "очередей: 8", "ms": 12},
        {"id": "queue", "label": "Очередь CUPS", "status": "error", "message": "Очередь Kyocera_M2040dn: ОСТАНОВЛЕНА", "ms": 3},
        {"id": "printer", "label": "Принтер в сети", "status": "ok", "message": "порт открыт", "ms": 40, "evil": "x"},
    ]
    app.test_client().post(
        f"{API}/commands/{command['id']}/result",
        json={"ok": False, "result": {"checks": checks, "reachable": True, "state": "stopped", "method": "cups"}},
        headers=_auth(gateway_id, secret),
    )
    state = admin_client.get(f"/print/printers/{printer_id}/state").get_json()
    assert state["printer"]["status"] == "stopped"
    shown = {c["id"]: c for c in state["diag"]["checks"]}
    assert shown["queue"]["status_label"] == "Ошибка" and shown["cups"]["status_label"] == "Успешно"
    assert "evil" not in shown["printer"]
    page = admin_client.get(f"/print/printers/{printer_id}").get_data(as_text=True)
    assert "Проверить подключение" in page and "Проверить печать" in page and "Kyocera_M2040dn" in page


def test_gateway_error_time_is_separate_from_last_contact(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    _poll(app, gateway_id, secret, diag={
        "api_ok_at": "2026-10-21T15:05:00+0300",
        "api_error": {"at": "2026-10-21T15:02:11+0300", "stage": "status", "status": 502, "message": "Bad Gateway",
                      "job": "job-k", "token": "oprgw_LEAK"},
        "cups_ok_at": "2026-10-21T15:04:00+0300",
    })
    html = admin_client.get("/print/gateways").get_data(as_text=True)
    assert "Bad Gateway" in html and "отправка статуса задания" in html and "21.10 15:02:11" in html
    assert "oprgw_LEAK" not in html
    with app.app_context():
        gw = db.session.get(PrintGateway, uuid.UUID(gateway_id))
        assert gw.diagnostics["api_error"]["at"].startswith("2026-10-21T15:02")
        assert gw.last_seen_at is not None and "token" not in gw.diagnostics["api_error"]


def test_logs_only_for_gateway_managers(admin_client, app):
    gateway_id, _ = _create_gateway(admin_client, app, "комп")
    for codes in (["print.view", "print.submit"], ["print.view", "print.manage_printers"]):
        other = _login_with_permissions(app, app.test_client(), f"logs-{len(codes)}-{codes[-1][6:9]}@test.local", codes)
        assert other.post(f"/print/gateways/{gateway_id}/logs").status_code == 403
        assert other.get(f"/print/gateways/{gateway_id}/logs/{uuid.uuid4()}").status_code == 403


def test_logs_request_is_whitelisted_and_result_is_sanitized(admin_client, app):
    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    r = admin_client.post(
        f"/print/gateways/{gateway_id}/logs",
        data={"lines": "99999", "levels": ["ERROR", "DROP TABLE"], "sources": ["cups", "/etc/shadow"],
              "path": "/etc/passwd", "command": "cat /etc/shadow"},
    )
    command_id = r.get_json()["command_id"]
    command = next(c for c in _poll(app, gateway_id, secret).get_json()["commands"] if c["kind"] == "logs")
    assert command["payload"] == {"lines": 500, "levels": ["ERROR"], "sources": ["cups"]}
    logs = [
        {"ts": "2026-10-21T15:02:11+0300", "level": "WARNING", "source": "gateway", "stage": "status",
         "job": "job-k", "cups_job": "Kyocera_M2040dn-11", "message": "«Опора»: Bad Gateway, Bearer abc.def oprgw_X1"},
        {"ts": "21/Oct/2026:15:02:12 +0300", "level": "ERROR", "source": "cups", "message": "Backend ipp returned status 4",
         "secret_field": "nope"},
        {"level": "NOPE", "message": "отбросить"},
    ]
    app.test_client().post(f"{API}/commands/{command['id']}/result", json={"ok": True, "result": {"logs": logs}},
                           headers=_auth(gateway_id, secret))
    data = admin_client.get(f"/print/gateways/{gateway_id}/logs/{command_id}").get_json()
    assert data["done"] and len(data["logs"]) == 2
    assert "abc.def" not in str(data) and "oprgw_X1" not in str(data) and "secret_field" not in str(data)
    assert data["logs"][0]["ts"] == "2026-10-21T15:02:11+0300" and data["logs"][1]["level"] == "ERROR"


def test_logs_failure_does_not_change_printer_state(admin_client, app):
    from app.modules.printing.gateways import GatewayService

    gateway_id, secret = _create_gateway(admin_client, app, "комп")
    printer_id = _create_printer(admin_client, gateway_id, host="20.42.0.118", cups_queue="Kyocera_M2040dn")
    _poll(app, gateway_id, secret)
    command_id = admin_client.post(f"/print/gateways/{gateway_id}/logs").get_json()["command_id"]
    with app.app_context():
        from app.models.printing.print_hub import PrintGatewayCommand

        command = db.session.get(PrintGatewayCommand, uuid.UUID(command_id))
        command.created_at = utcnow() - timedelta(hours=1)
        db.session.commit()
        before = db.session.get(Printer, uuid.UUID(printer_id)).last_check_at
        GatewayService.expire_commands()
        assert db.session.get(Printer, uuid.UUID(printer_id)).last_check_at == before
    data = admin_client.get(f"/print/gateways/{gateway_id}/logs/{command_id}").get_json()
    assert data["done"] and "не ответил" in data["error"]


def test_crm_job_events_included_in_logs(admin_client, app, inline):
    gateway_id, secret, job_id, _ = _accepted_job(admin_client, app, inline)
    command_id = admin_client.post(f"/print/gateways/{gateway_id}/logs").get_json()["command_id"]
    data = admin_client.get(f"/print/gateways/{gateway_id}/logs/{command_id}").get_json()
    assert any(e["job"] == job_id and e["cups_job"] == "Kyocera_M2040dn-11" for e in data["crm_events"])
