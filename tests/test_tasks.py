"""Задачи директора, исполнитель дефекта и включение в план работ."""

from __future__ import annotations

import uuid

from app.extensions import db
from app.models.auth.field_definition import FieldDefinition
from app.models.auth.position import Position
from app.models.auth.role import Role
from app.models.auth.system_module import SystemModule
from app.models.auth.user import User
from app.models.communication.notification import Notification
from app.models.defects.defect_category import DefectCategory
from app.models.tasks.assigned_task import AssignedTask
from app.modules.auth.services import AuthService
from app.modules.work_orders.plan_service import WorkPlanService
from app.seed.reference_data import ReferenceDataService


def _login(client, email: str, password: str = "pass12345"):
    client.post("/auth/logout", follow_redirects=True)
    response = client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )
    assert response.status_code == 200


def _user_id(app, email: str) -> str:
    with app.app_context():
        user = db.session.scalar(db.select(User).where(User.email == email))
        assert user is not None
        return str(user.id)


def test_director_assigns_task_with_deadline_and_plan(admin_client, client, app):
    master_id = _user_id(app, "master@test.local")
    created = admin_client.post(
        "/tasks/new",
        data={
            "title": "Проверить шкаф на Ленина",
            "description": "Сфотографировать ввод",
            "assignee_id": master_id,
            "due_at": "2026-10-20T18:00",
            "priority": "urgent",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:500]
    desk = admin_client.get("/tasks/")
    html = desk.get_data(as_text=True)
    assert desk.status_code == 200
    assert "Постановка задач" in html
    assert "Проверить шкаф на Ленина" in html
    assert "Создать задачу" in html
    assert "data-task-compose hidden" in html
    assert "task-timer" in html

    with app.app_context():
        master = db.session.get(User, uuid.UUID(master_id))
        note = db.session.scalar(db.select(Notification).where(Notification.user_id == master.id))
        assert note is not None
        assert "задач" in note.title.lower()
        task = db.session.scalar(db.select(AssignedTask).where(AssignedTask.title == "Проверить шкаф на Ленина"))
        assert task is not None
        assert task.due_at is not None
        task_id = task.id
        plan = WorkPlanService.create_and_start(
            master,
            [{"entity_type": "task", "entity_id": str(task_id)}],
        )
        assert any(item.task_id == task_id for item in plan.items if item.deleted_at is None)
        fresh = db.session.get(AssignedTask, task_id)
        assert fresh.status == "in_progress"

    _login(client, "master@test.local")
    own = client.get("/tasks/")
    own_html = own.get_data(as_text=True)
    assert "Проверить шкаф на Ленина" in own_html
    assert "Постановка задач" not in own_html
    denied = client.post(
        "/tasks/new",
        data={"title": "Чужая", "assignee_id": master_id, "priority": "normal"},
    )
    assert denied.status_code == 403


def _custom_telemecanic(app) -> str:
    with app.app_context():
        role = Role(
            code="uchastok-tm",
            name="Телемеханик",
            description="Своя роль участка",
            is_system=False,
            is_active=True,
        )
        db.session.add(role)
        db.session.commit()
        AuthService.create_user("tele@test.local", "pass12345", "Телемеханик QA", "uchastok-tm")
        return _user_id(app, "tele@test.local")


def test_task_opens_as_viewed_then_report_reaches_admin(admin_client, client, app):
    master_id = _user_id(app, "master@test.local")
    created = admin_client.post(
        "/tasks/new",
        data={
            "title": "Бессрочная проверка шкафа",
            "description": "Без даты",
            "assignee_id": master_id,
            "priority": "normal",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:400]
    location = created.headers["Location"]
    desk = admin_client.get("/tasks/")
    desk_html = desk.get_data(as_text=True)
    assert "Отправлена" in desk_html
    assert "0%" in desk_html
    assert "бессрочная" in desk_html.lower()
    assert admin_client.get("/tasks/api/open-count").get_json()["total"] == 1
    with app.app_context():
        note = db.session.scalar(
            db.select(Notification).where(Notification.title == "Вам поставлена задача")
        )
        assert note is not None
        assert "бессроч" in note.message.lower()

    admin_card = admin_client.get(location)
    assert "Отправлена" in admin_card.get_data(as_text=True)

    _login(client, "master@test.local")
    opened = client.get(location)
    opened_html = opened.get_data(as_text=True)
    assert "Просмотрено" in opened_html
    assert "33%" in opened_html
    assert "Взять в работу" in opened_html
    taken = client.post(f"{location}/status", data={"status": "in_progress"}, follow_redirects=True)
    taken_html = taken.get_data(as_text=True)
    assert "В работе" in taken_html
    assert "66%" in taken_html
    assert "taskDoneModal" in taken_html
    closed = client.post(
        f"{location}/status",
        data={"status": "done", "completion_note": "Шкаф в порядке"},
        follow_redirects=True,
    )
    closed_html = closed.get_data(as_text=True)
    assert "Шкаф в порядке" in closed_html
    assert "100%" in closed_html
    with app.app_context():
        admin = db.session.scalar(db.select(User).where(User.email == "admin@opora.ru"))
        report = db.session.scalar(
            db.select(Notification).where(
                Notification.user_id == admin.id,
                Notification.title == "Задача выполнена",
            )
        )
        assert report is not None
        assert "Шкаф в порядке" in report.message

    _login(client, "admin@opora.ru", "admin123")
    report_page = client.get("/reports/works", query_string={"status": "done", "assignee_id": master_id})
    report_html = report_page.get_data(as_text=True)
    assert report_page.status_code == 200
    assert "Отчёты по работам" in report_html
    assert "Бессрочная проверка шкафа" in report_html
    assert "Шкаф в порядке" in report_html
    assert "Бессрочная" in report_html
    assert client.get("/tasks/api/open-count").get_json()["total"] == 0


def test_defect_form_lists_master_and_custom_telemecanic(admin_client, app):
    executor_id = _custom_telemecanic(app)
    page = admin_client.get("/defects/new")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'id="executor_id"' in html
    assert "Телемеханик QA" in html
    assert "Мастер QA" in html
    assert executor_id in html


def test_defect_executor_becomes_task(admin_client, app):
    executor_id = _custom_telemecanic(app)
    with app.app_context():
        category_id = str(db.session.scalar(db.select(DefectCategory.id).where(DefectCategory.code == "lighting")))
    created = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-TASK-1",
            "description": "Нет связи со шкафом",
            "category_id": category_id,
            "address": "ул. Ленина, 12",
            "reported_date": "2026-10-14",
            "reported_time": "09:30",
            "executor_id": executor_id,
            "due_at": "2026-10-16T12:00",
            "submit": "Сохранить",
        },
        follow_redirects=False,
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:800]
    with app.app_context():
        task = db.session.scalar(db.select(AssignedTask).where(AssignedTask.source == "defect"))
        assert task is not None
        assert task.title.startswith("Дефект")
        assert str(task.assignee_id) == executor_id
        assert task.due_at is not None
    with app.app_context():
        number = db.session.scalar(db.select(AssignedTask.number).where(AssignedTask.source == "defect"))
    detail = admin_client.get(created.headers["Location"])
    page = detail.get_data(as_text=True)
    assert "Телемеханик QA" in page
    assert number in page


def test_defect_executor_must_be_master_or_telemecanic(admin_client, app):
    dispatcher_id = _user_id(app, "dispatcher@test.local")
    with app.app_context():
        category_id = str(db.session.scalar(db.select(DefectCategory.id).where(DefectCategory.code == "lighting")))
    response = admin_client.post(
        "/defects/new",
        data={
            "number": "DF-TASK-BAD",
            "description": "Не тот исполнитель",
            "category_id": category_id,
            "address": "ул. Ленина, 14",
            "reported_date": "2026-10-14",
            "reported_time": "09:40",
            "executor_id": dispatcher_id,
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "телемехан" in response.get_data(as_text=True).lower()


def test_seed_retires_system_telemecanic_and_shows_executor(admin_client, app):
    with app.app_context():
        db.session.add(
            Role(
                code="telemecanic",
                name="Телемеханик",
                description="Системная",
                is_system=True,
                is_active=True,
            )
        )
        db.session.add(Position(code="telemecanic", name="Телемеханик", sort_order=45, is_active=True))
        db.session.add(
            Role(
                code="tm-custom",
                name="Телемеханик участка",
                description="Своя",
                is_system=False,
                is_active=True,
            )
        )
        field = db.session.scalar(
            db.select(FieldDefinition)
            .join(SystemModule, FieldDefinition.module_id == SystemModule.id)
            .where(SystemModule.code == "defects", FieldDefinition.code == "executor_id")
        )
        assert field is not None
        field.is_visible = False
        db.session.commit()
        ReferenceDataService.sync_security_roles()
        gone = db.session.scalar(db.select(Role).where(Role.code == "telemecanic", Role.active_filter()))
        assert gone is None
        kept = db.session.scalar(db.select(Role).where(Role.code == "tm-custom", Role.active_filter()))
        assert kept is not None
        position = db.session.scalar(
            db.select(Position).where(Position.code == "telemecanic", Position.active_filter())
        )
        assert position is None
        field = db.session.scalar(
            db.select(FieldDefinition)
            .join(SystemModule, FieldDefinition.module_id == SystemModule.id)
            .where(SystemModule.code == "defects", FieldDefinition.code == "executor_id")
        )
        assert field is not None and field.is_visible is True
    page = admin_client.get("/defects/new")
    assert 'id="executor_id"' in page.get_data(as_text=True)
