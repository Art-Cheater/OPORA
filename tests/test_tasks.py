"""Задачи директора, исполнитель дефекта и включение в план работ."""

from __future__ import annotations

import uuid

from app.extensions import db
from app.models.auth.user import User
from app.models.communication.notification import Notification
from app.models.defects.defect_category import DefectCategory
from app.models.tasks.assigned_task import AssignedTask
from app.modules.auth.services import AuthService
from app.modules.work_orders.plan_service import WorkPlanService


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


def test_defect_executor_becomes_task(admin_client, app):
    with app.app_context():
        AuthService.create_user("tele@test.local", "pass12345", "Телемеханик QA", "telemecanic")
        category_id = str(db.session.scalar(db.select(DefectCategory.id).where(DefectCategory.code == "lighting")))
        executor_id = _user_id(app, "tele@test.local")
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
