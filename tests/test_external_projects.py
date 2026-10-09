"""Проекты сторонних организаций: карточка, подрядчик, согласующие и файлы."""

from __future__ import annotations

import io

from sqlalchemy import select

from app.extensions import db
from app.models.auth.user import User
from app.models.contractors.contractor import Contractor
from app.models.external_projects.project import ExternalProject, ExternalProjectApprover
from app.models.files.attachment import Attachment
from app.modules.auth.services import AuthService


def _switch_user(client, email, password):
    """Выход и вход в том же клиенте: g живёт на контексте приложения теста."""
    client.post("/auth/logout", follow_redirects=True)
    response = client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Вход выполнен." in response.get_data(as_text=True)
    return response


def _user_id(app, email: str):
    with app.app_context():
        return db.session.scalar(select(User.id).where(User.email == email))


def test_external_project_card_approvers_contractor_and_file(app, admin_client):
    with app.app_context():
        AuthService.create_user(
            "shchinova@test.local",
            "pass12345",
            "Щинова Марина Анатольевна",
            "executor",
        )
        AuthService.create_user(
            "rubtsov@test.local",
            "pass12345",
            "Рубцов Максим Викторович",
            "executor",
        )
        AuthService.create_user(
            "other@test.local",
            "pass12345",
            "Иванов Иван Иванович",
            "executor",
        )

    master_id = _user_id(app, "master@test.local")
    shchinova_id = _user_id(app, "shchinova@test.local")
    rubtsov_id = _user_id(app, "rubtsov@test.local")
    other_id = _user_id(app, "other@test.local")

    form_page = admin_client.get("/external-projects/new")
    assert form_page.status_code == 200
    form_html = form_page.get_data(as_text=True)
    assert "Мастер QA" in form_html
    assert "Щинова Марина Анатольевна" in form_html
    assert "Рубцов Максим Викторович" in form_html
    assert "Иванов Иван Иванович" not in form_html

    rejected = admin_client.post(
        "/external-projects/new",
        data={
            "name": "Секретный проект",
            "organization_name": "Чужая организация",
            "work_type": "Проект",
            "new_contractor": "1",
            "new_contractor_name": "ООО Нельзя",
            "approver_ids": str(other_id),
            "submit": "Сохранить",
        },
    )
    assert rejected.status_code == 200
    assert "Согласующим можно назначить" in rejected.get_data(as_text=True)

    created = admin_client.post(
        "/external-projects/new",
        data={
            "name": "Реконструкция освещения на улице Ленина, участок от дома 1 до дома 40",
            "organization_name": "ООО ПроектСвет",
            "work_type": "Проект наружного освещения",
            "new_contractor": "1",
            "new_contractor_name": "ООО Светпроект",
            "new_contractor_inn": "4345000001",
            "approver_ids": [str(master_id), str(shchinova_id), str(rubtsov_id)],
            f"comment_{master_id}": "Замечание по опоре 12",
            f"comment_{shchinova_id}": "",
            f"comment_{rubtsov_id}": "Без замечаний",
            "files": (io.BytesIO(b"%PDF-1.4 schema"), "schema.pdf"),
            "submit": "Сохранить",
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert created.status_code == 200
    created_html = created.get_data(as_text=True)
    assert "Проект сторонней организации создан." in created_html
    assert "ООО ПроектСвет" in created_html
    assert "ООО Светпроект" in created_html
    assert "Замечание по опоре 12" in created_html
    assert "Без замечаний" in created_html
    assert "Комментария пока нет." in created_html
    assert created_html.count('class="ext-person"') == 3

    with app.app_context():
        project = db.session.scalar(select(ExternalProject).where(ExternalProject.deleted_at.is_(None)))
        assert project is not None
        project_id = project.id
        contractor = db.session.get(Contractor, project.contractor_id)
        assert contractor is not None
        assert contractor.name == "ООО Светпроект"
        contractor_id = contractor.id
        attachment = db.session.scalar(
            select(Attachment).where(Attachment.entity_id == project.id, Attachment.deleted_at.is_(None))
        )
        assert attachment is not None
        attachment_id = attachment.id

    contractors = admin_client.get("/contractors/table?q=Светпроект")
    assert "ООО Светпроект" in contractors.get_json()["table_html"]

    downloaded = admin_client.get(f"/external-projects/{project_id}/files/{attachment_id}/download")
    assert downloaded.status_code == 200
    assert downloaded.data.startswith(b"%PDF")

    second = admin_client.post(
        "/external-projects/new",
        data={
            "name": "Второй проект двора",
            "organization_name": "МУП Свет",
            "work_type": "Схема питания",
            "contractor_id": str(contractor_id),
            "approver_ids": str(shchinova_id),
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert second.status_code == 200
    assert "Второй проект двора" in second.get_data(as_text=True)

    listing = admin_client.get("/external-projects/table?q=Ленина")
    assert "улице Ленина" in listing.get_json()["table_html"]
    assert "Мастер QA" in listing.get_json()["table_html"]

    found = admin_client.get("/search/api?q=ПроектСвет").get_json()
    assert any(item["key"] == "external_projects" for item in found["categories"])

    _switch_user(admin_client, "master@test.local", "pass12345")
    denied_edit = admin_client.post(
        f"/external-projects/{project_id}/edit",
        data={"name": "Чужое", "submit": "Сохранить"},
    )
    assert denied_edit.status_code == 403
    commented = admin_client.post(
        f"/external-projects/{project_id}/comment",
        data={"comment": "Проверил повторно, опора 12 в норме"},
        follow_redirects=True,
    )
    assert commented.status_code == 200
    assert "Проверил повторно" in commented.get_data(as_text=True)
    assert "Без замечаний" in commented.get_data(as_text=True)

    _switch_user(admin_client, "shchinova@test.local", "pass12345")
    home = admin_client.get("/")
    assert "Проекты сторонних организаций" in home.get_data(as_text=True)
    assert admin_client.get("/external-projects/").status_code == 200
    assert admin_client.get("/external-projects/new").status_code == 403
    own = admin_client.post(
        f"/external-projects/{project_id}/comment",
        data={"comment": "Согласовано со стороны Щиновой"},
        follow_redirects=True,
    )
    assert "Согласовано со стороны Щиновой" in own.get_data(as_text=True)

    _switch_user(admin_client, "other@test.local", "pass12345")
    assert admin_client.get("/external-projects/").status_code == 403
    assert "Проекты сторонних организаций" not in admin_client.get("/").get_data(as_text=True)

    _switch_user(admin_client, "admin@opora.ru", "admin123")
    card = admin_client.get(f"/external-projects/{project_id}")
    card_html = card.get_data(as_text=True)
    assert "Проверил повторно, опора 12 в норме" in card_html
    assert "Согласовано со стороны Щиновой" in card_html
    assert "Без замечаний" in card_html

    with app.app_context():
        rows = list(
            db.session.scalars(
                select(ExternalProjectApprover).where(
                    ExternalProjectApprover.project_id == project_id,
                    ExternalProjectApprover.deleted_at.is_(None),
                )
            )
        )
        by_user = {row.user_id: row.comment for row in rows}
        assert by_user[master_id] == "Проверил повторно, опора 12 в норме"
        assert by_user[shchinova_id] == "Согласовано со стороны Щиновой"
        assert by_user[rubtsov_id] == "Без замечаний"

    removed = admin_client.post(f"/external-projects/{project_id}/delete", follow_redirects=True)
    assert removed.status_code == 200
    hidden = admin_client.get("/external-projects/table?q=Ленина")
    assert "улице Ленина" not in hidden.get_json()["table_html"]
    with app.app_context():
        gone = db.session.get(ExternalProject, project_id)
        assert gone.deleted_at is not None
        leftover = db.session.scalar(select(Contractor).where(Contractor.name == "ООО Нельзя"))
        assert leftover is None
