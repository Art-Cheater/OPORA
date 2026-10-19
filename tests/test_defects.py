"""CRUD дефектов, статусы, RBAC и аудит."""

from __future__ import annotations

from decimal import Decimal

from app.extensions import db
from app.models.audit.audit_log import AuditLog
from app.models.auth.user import User
from app.models.defects.defect import Defect
from app.models.requests.request import Request
from app.models.defects.defect_category import DefectCategory
from app.models.defects.defect_status import DefectStatus
from app.models.enums import EntityType
from app.modules.defects.workflow import STATUS_IN_PROGRESS, STATUS_OPEN


def _login(client, email: str, password: str = "pass12345"):
    client.post("/auth/logout", follow_redirects=True)
    resp = client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def _category_id(app) -> str:
    with app.app_context():
        return str(db.session.scalar(db.select(DefectCategory.id).where(DefectCategory.code == "lighting")))


def test_defect_crud_without_request(admin_client, app):
    category_id = _category_id(app)
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-26-1",
            "description": "Не горит светильник",
            "category_id": category_id,
            "address": "ул. Ленина, 10",
            "reported_date": "2026-09-07", "reported_time": "10:00",
            "district": "Ленинский",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:1500]
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    table = admin_client.get("/defects/table").get_json()
    assert "07.09.2026 10:00" in table["table_html"]
    assert "DF-26-1" in table["table_html"]
    detail = admin_client.get(f"/defects/{defect_id}")
    assert detail.status_code == 200
    html = detail.get_data(as_text=True)
    assert "DF-26-1" in html
    assert "Не горит светильник" in html
    with app.app_context():
        item = db.session.get(Defect, defect_id)
        assert item is not None
        status = db.session.get(DefectStatus, item.status_id)
        assert status is not None and status.code == STATUS_OPEN
        audit = db.session.scalar(
            db.select(AuditLog).where(
                AuditLog.entity_type == EntityType.DEFECT.value,
                AuditLog.entity_id == item.id,
            )
        )
        assert audit is not None


def test_defect_manual_coordinates_are_saved(admin_client, app):
    category_id = _category_id(app)
    created = admin_client.post("/defects/new", data={
        "number": "DF-26-MANUAL", "description": "Ручная точка", "category_id": category_id,
        "address": "д. Башарово, Центральная 12", "reported_date": "2026-09-07", "reported_time": "10:00",
        "latitude": "58.7000000", "longitude": "49.7000000", "coordinates_source": "manual", "submit": "Сохранить",
    }, follow_redirects=False)
    assert created.status_code == 302
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    with app.app_context():
        item = db.session.get(Defect, defect_id)
        assert item.latitude == Decimal("58.7000000") and item.longitude == Decimal("49.7000000")
        assert item.coordinates_source == "manual"


def test_defect_requires_report_date_and_time(admin_client, app):
    category_id = _category_id(app)
    base = {
        "number": "DF-26-REPORTED", "description": "Проверка времени",
        "category_id": category_id, "address": "ул. Тестовая, 1", "submit": "Сохранить",
    }
    missing_date = admin_client.post("/defects/new", data={**base, "reported_time": "10:00"})
    missing_time = admin_client.post("/defects/new", data={**base, "number": "DF-26-REPORTED-2", "reported_date": "2026-09-07"})
    assert missing_date.status_code == 200
    assert "Укажите дату дефекта" in missing_date.get_data(as_text=True)
    assert missing_time.status_code == 200
    assert "Укажите время дефекта" in missing_time.get_data(as_text=True)


def test_defect_status_change(admin_client, app):
    category_id = _category_id(app)
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-26-2",
            "description": "Опора наклонена",
            "category_id": category_id,
            "address": "ул. Попова, 5",
            "reported_date": "2026-09-07", "reported_time": "10:00",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    changed = admin_client.post(
        f"/defects/{defect_id}/status",
        data={"status_code": STATUS_IN_PROGRESS, "comment": "Взяли в работу", "submit": "x"},
        follow_redirects=False,
    )
    assert changed.status_code in (200, 302)
    with app.app_context():
        item = db.session.get(Defect, defect_id)
        status = db.session.get(DefectStatus, item.status_id)
        assert status.code == STATUS_IN_PROGRESS


def test_defect_status_can_be_changed_in_edit_form(admin_client, app):
    category_id = _category_id(app)
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-26-EDIT",
            "description": "Статус меняется вместе с карточкой",
            "category_id": category_id,
            "address": "ул. Производственная, 1",
            "reported_date": "2026-09-07", "reported_time": "10:00",
            "district": "Ленинский",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    edit_page = admin_client.get(f"/defects/{defect_id}/edit")
    assert edit_page.status_code == 200
    assert 'name="status_code"' in edit_page.get_data(as_text=True)

    changed = admin_client.post(
        f"/defects/{defect_id}/edit",
        data={
            "number": "DF-26-EDIT",
            "description": "Статус изменён из формы",
            "category_id": category_id,
            "address": "ул. Производственная, 1",
            "reported_date": "2026-09-07", "reported_time": "10:00",
            "district": "Ленинский",
            "status_code": STATUS_IN_PROGRESS,
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert changed.status_code == 302
    with app.app_context():
        item = db.session.get(Defect, defect_id)
        assert item.status.code == STATUS_IN_PROGRESS
        assert any(entry.action == "status_change" for entry in item.history)


def test_defect_list_status_action_and_permission(admin_client, client, app):
    category_id = _category_id(app)
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-26-3",
            "description": "Кабель повреждён",
            "category_id": category_id,
            "address": "ул. Мира, 3",
            "reported_date": "2026-09-07", "reported_time": "10:00",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    table = admin_client.get("/defects/table").get_json()["table_html"]
    assert 'data-opora-action="status"' in table
    assert 'data-opora-action="complete"' in table
    assert "В работе" in table
    assert "Выполнено" in table
    ajax = admin_client.post(
        f"/defects/{defect_id}/status",
        json={"status_code": STATUS_IN_PROGRESS, "comment": "Смена из списка"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert ajax.status_code == 200
    assert ajax.get_json()["ok"] is True
    with app.app_context():
        item = db.session.get(Defect, defect_id)
        status = db.session.get(DefectStatus, item.status_id)
        assert status.code == STATUS_IN_PROGRESS
        audit = db.session.scalar(
            db.select(AuditLog).where(
                AuditLog.entity_type == EntityType.DEFECT.value,
                AuditLog.entity_id == item.id,
                AuditLog.action == "status_change",
            )
        )
        assert audit is not None
    blocked = admin_client.post(
        f"/defects/{defect_id}/status",
        json={"status_code": "fixed"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert blocked.status_code == 400
    assert "форму выполнения" in blocked.get_json()["message"]
    with app.app_context():
        performer = db.session.scalar(db.select(User).where(User.email == "admin@opora.ru"))
        performer_id = str(performer.id)
        performer_name = performer.full_name
    completed = admin_client.post(
        f"/defects/{defect_id}/complete",
        data={
            "completion_date": "2026-02-20",
            "completion_time": "14:30",
            "completion_by_id": performer_id,
            "completion_form_number": "12",
            "order_producer": "Мастер QA",
            "completion_description": "Заменили светильник",
            "submit": "Сохранить выполнение",
        },
        follow_redirects=False,
    )
    assert completed.status_code == 302
    page = admin_client.get(f"/defects/{defect_id}").get_data(as_text=True)
    assert "Согласно бланку-распоряжению №12 от 20.02.2026" in page
    assert f"дефект закрыт мастером {performer_name}" in page
    assert "Скачать бланк-распоряжение" in page
    assert "Заменили светильник" in page
    _login(client, "executor@test.local")
    detail = client.get(f"/defects/{defect_id}")
    assert detail.status_code == 200


def test_defect_files_and_list_shell(admin_client, app):
    page = admin_client.get("/defects/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "opora-loading" in html
    table = admin_client.get("/defects/table")
    assert table.status_code == 200
    payload = table.get_json()
    assert "table_html" in payload
    map_resp = admin_client.get("/defects/map.json")
    assert map_resp.status_code == 200
    assert "points" in map_resp.get_json()


def test_executor_cannot_create_defect_without_required_reported_at(client):
    _login(client, "executor@test.local")
    page = client.get("/defects/")
    assert page.status_code == 200
    created = client.post(
        "/defects/new",
        data={"number": "DF-26-9", "description": "x", "address": "a", "submit": "Сохранить"},
        follow_redirects=False,
    )
    assert created.status_code == 200


def test_defect_ajax_save_explains_the_reason(admin_client, app):
    category_id = _category_id(app)
    response = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-ERR-1",
            "description": "",
            "category_id": category_id,
            "address": "ул. Ленина, 1",
            "reported_date": "2026-10-14",
            "reported_time": "10:00",
            "submit": "Сохранить",
        },
        headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
    )
    assert response.status_code == 400
    body = response.get_json()
    assert body["success"] is False
    assert "Описание" in body["message"]
    assert "заполните поле" in body["message"]


def test_admin_purges_defect_and_request(admin_client, app):
    category_id = _category_id(app)
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-PURGE-1",
            "description": "Удалить совсем",
            "category_id": category_id,
            "address": "ул. Ленина, 3",
            "reported_date": "2026-10-14",
            "reported_time": "11:00",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    removed = admin_client.post(
        f"/defects/{defect_id}/delete",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert removed.status_code == 200
    assert "полностью" in removed.get_json()["message"]
    with app.app_context():
        assert db.session.get(Defect, defect_id) is None

    request_created = admin_client.post(
        "/requests/new",
        data={
            "number": "O-PURGE-1",
            "address": "ул. Ленина, 4",
            "district": "leninsky",
            "pp": "ПП-1",
            "received_at": "2026-10-14T10:00",
            "dispatcher_name": "Иванова А.С.",
            "applicant_name": "Тест",
            "priority": "medium",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert request_created.status_code == 302, request_created.get_data(as_text=True)[:500]
    request_id = request_created.headers["Location"].rstrip("/").split("/")[-1]
    removed_request = admin_client.post(
        f"/requests/{request_id}/delete",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert removed_request.status_code == 200
    assert "полностью" in removed_request.get_json()["message"]
    with app.app_context():
        assert db.session.get(Request, request_id) is None


def test_defect_executor_gates_status_plan_and_comment(admin_client, client, app):
    category_id = _category_id(app)
    with app.app_context():
        master_id = str(db.session.scalar(db.select(User.id).where(User.email == "master@test.local")))
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-26-EXEC",
            "description": "Только исполнитель",
            "category_id": category_id,
            "address": "ул. Ленина, 12",
            "reported_date": "2026-09-07",
            "reported_time": "10:00",
            "executor_id": master_id,
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:400]
    defect_id = created.headers["Location"].rstrip("/").split("/")[-1]
    denied = admin_client.post(
        f"/defects/{defect_id}/status",
        json={"status_code": STATUS_IN_PROGRESS},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert denied.status_code == 400
    assert "исполнитель" in denied.get_json()["message"]
    blocked_plan = admin_client.post(
        "/work-orders/plans/",
        json={"items": [{"entity_type": "defect", "entity_id": defect_id}]},
    )
    assert blocked_plan.status_code == 400
    assert "исполнитель" in blocked_plan.get_json()["message"]

    _login(client, "master@test.local")
    taken = client.post(
        f"/defects/{defect_id}/status",
        json={"status_code": STATUS_IN_PROGRESS, "comment": "Беру в работу"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert taken.status_code == 200
    noted = client.post(
        f"/defects/{defect_id}/comment",
        data={"body": "Проверил шкаф", "submit": "Добавить"},
        follow_redirects=True,
    )
    assert noted.status_code == 200
    assert "Мастер QA" in noted.get_data(as_text=True)
    assert "Проверил шкаф" in noted.get_data(as_text=True)
    added = client.post(
        "/work-orders/plans/",
        json={"items": [{"entity_type": "defect", "entity_id": defect_id}]},
    )
    assert added.status_code == 200, added.get_data(as_text=True)[:400]
    plan_id = added.get_json()["plan"]["id"]
    page = client.get(f"/work-orders/plans/{plan_id}")
    assert page.status_code == 200
    assert f"/defects/{defect_id}" in page.get_data(as_text=True)
