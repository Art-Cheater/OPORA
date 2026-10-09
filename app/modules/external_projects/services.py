"""Создание и изменение проектов сторонних организаций."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.core.audit_service import AuditService
from app.core.exceptions import ValidationError
from app.core.permission_service import PermissionService
from app.core.upload_utils import save_upload
from app.extensions import db
from app.models.auth.user import User
from app.models.base import utcnow
from app.models.contractors.contractor import Contractor
from app.models.enums import AuditAction, EntityType
from app.models.external_projects.project import ExternalProject, ExternalProjectApprover
from app.models.files.attachment import Attachment
from app.modules.contractors.services import ContractorPayload, ContractorService
from app.modules.external_projects.eligibility import (
    MODULE_CODE,
    is_eligible_approver,
    list_approver_choices,
)
from app.modules.external_projects.repositories import ExternalProjectRepository


@dataclass
class ExternalProjectPayload:
    name: str
    organization_name: str
    work_type: str
    contractor_id: uuid.UUID | None = None
    new_contractor_name: str | None = None
    new_contractor_inn: str | None = None
    approvers: dict[uuid.UUID, str] = field(default_factory=dict)
    files: list[FileStorage] = field(default_factory=list)


class ExternalProjectService:
    NAME_MAX = 4000
    ORG_MAX = 2000
    WORK_MAX = 2000
    COMMENT_MAX = 5000

    @staticmethod
    def _clean(value: str | None, size: int | None = None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if size is not None and len(text) > size:
            raise ValidationError(f"Текст длиннее {size} символов.")
        return text

    @classmethod
    def _can_set(cls, user: User, field_name: str) -> bool:
        if user.is_admin or not PermissionService.has_field_rules(user, MODULE_CODE):
            return True
        return PermissionService.can_edit_field(user, MODULE_CODE, field_name)

    @classmethod
    def _text_field(cls, user: User, field_name: str, submitted: str | None, current: str | None) -> str | None:
        if cls._can_set(user, field_name):
            return submitted
        return current

    @classmethod
    def _resolve_contractor_id(cls, payload: ExternalProjectPayload, user: User) -> uuid.UUID:
        if not cls._can_set(user, "contractor_id"):
            raise ValidationError("Нет права указывать подрядчика.")
        if payload.new_contractor_name is not None:
            new_name = cls._clean(payload.new_contractor_name, 500)
            if not new_name:
                raise ValidationError("Укажите наименование нового подрядчика.")
            contractor = ContractorService.create(
                ContractorPayload(name=new_name, inn=payload.new_contractor_inn),
                user.id,
            )
            return contractor.id
        if payload.contractor_id is None:
            raise ValidationError("Выберите подрядчика или добавьте нового.")
        existing = db.session.get(Contractor, payload.contractor_id)
        if existing is None or existing.deleted_at is not None or not existing.is_active:
            raise ValidationError("Выбранный подрядчик не найден.")
        return existing.id

    @classmethod
    def _ensure_approvers(cls, project: ExternalProject | None, approvers: dict[uuid.UUID, str], user: User) -> None:
        if not cls._can_set(user, "approver_ids"):
            if approvers:
                raise ValidationError("Нет права назначать согласующих.")
            return
        already: set[uuid.UUID] = set()
        if project is not None:
            already = {
                row.user_id
                for row in ExternalProjectRepository.active_approvers(project.id)
            }
        eligible = {item.id for item in list_approver_choices() if is_eligible_approver(item)}
        for user_id in approvers:
            if user_id not in eligible and user_id not in already:
                raise ValidationError(
                    "Согласующим можно назначить только мастера, "
                    "Рубцова Максима Викторовича или Щинову Марину Анатольевну."
                )

    @classmethod
    def _sync_approvers(
        cls, project: ExternalProject, approvers: dict[uuid.UUID, str], user: User
    ) -> None:
        if not cls._can_set(user, "approver_ids"):
            return
        can_comment = cls._can_set(user, "comments")
        rows = {
            row.user_id: row
            for row in db.session.scalars(
                db.select(ExternalProjectApprover).where(ExternalProjectApprover.project_id == project.id)
            )
        }
        selected = set(approvers)
        for user_id, row in rows.items():
            if row.deleted_at is None and user_id not in selected:
                row.soft_delete(user.id)
        for user_id, raw_comment in approvers.items():
            comment = cls._clean(raw_comment, cls.COMMENT_MAX) if can_comment else None
            row = rows.get(user_id)
            if row is None:
                row = ExternalProjectApprover(
                    project_id=project.id,
                    user_id=user_id,
                    comment=comment,
                    commented_at=utcnow() if comment else None,
                    created_by=user.id,
                    updated_by=user.id,
                )
                db.session.add(row)
                continue
            if row.deleted_at is not None:
                row.deleted_at = None
            if can_comment and (row.comment or None) != comment:
                row.comment = comment
                row.commented_at = utcnow() if comment else None
            row.updated_by = user.id

    @classmethod
    def _add_files(cls, project: ExternalProject, files: list[FileStorage], user: User) -> int:
        if not files:
            return 0
        if not cls._can_set(user, "files"):
            raise ValidationError("Нет права прикреплять файлы.")
        limit = int(current_app.config.get("MAX_UPLOAD_FILES", 20))
        saved = 0
        for storage in files:
            if not storage or not storage.filename:
                continue
            if saved >= limit:
                raise ValidationError(f"Можно прикрепить не больше {limit} файлов за раз.")
            uploaded = save_upload(storage, relative_dir=f"external_projects/{project.id}")
            db.session.add(
                Attachment(
                    uploaded_by=user.id,
                    entity_type=EntityType.EXTERNAL_PROJECT.value,
                    entity_id=project.id,
                    file_name=uploaded.file_name,
                    storage_key=uploaded.storage_key,
                    mime_type=uploaded.mime_type,
                    file_size=uploaded.file_size,
                    created_by=user.id,
                    updated_by=user.id,
                )
            )
            saved += 1
        return saved

    @classmethod
    def create(cls, payload: ExternalProjectPayload, user: User) -> ExternalProject:
        name = cls._text_field(user, "name", cls._clean(payload.name, cls.NAME_MAX), None)
        organization = cls._text_field(
            user, "organization_name", cls._clean(payload.organization_name, cls.ORG_MAX), None
        )
        work_type = cls._text_field(user, "work_type", cls._clean(payload.work_type, cls.WORK_MAX), None)
        if not name:
            raise ValidationError("Укажите наименование проекта.")
        if not organization:
            raise ValidationError("Укажите организацию, которая делает проект.")
        if not work_type:
            raise ValidationError("Укажите вид работы.")
        cls._ensure_approvers(None, payload.approvers, user)
        contractor_id = cls._resolve_contractor_id(payload, user)
        project = ExternalProject(
            name=name,
            organization_name=organization,
            work_type=work_type,
            contractor_id=contractor_id,
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(project)
        db.session.flush()
        cls._sync_approvers(project, payload.approvers, user)
        file_count = cls._add_files(project, payload.files, user)
        AuditService.log(
            user_id=user.id,
            action=AuditAction.CREATE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Создан проект сторонней организации «{project.name}»",
            new_values={
                "name": project.name,
                "organization_name": project.organization_name,
                "work_type": project.work_type,
                "contractor_id": str(project.contractor_id) if project.contractor_id else None,
                "approvers": len(payload.approvers),
                "files": file_count,
            },
        )
        db.session.commit()
        return project

    @classmethod
    def update(cls, project: ExternalProject, payload: ExternalProjectPayload, user: User) -> ExternalProject:
        name = cls._text_field(user, "name", cls._clean(payload.name, cls.NAME_MAX), project.name)
        organization = cls._text_field(
            user,
            "organization_name",
            cls._clean(payload.organization_name, cls.ORG_MAX),
            project.organization_name,
        )
        work_type = cls._text_field(
            user, "work_type", cls._clean(payload.work_type, cls.WORK_MAX), project.work_type
        )
        if not name or not organization or not work_type:
            raise ValidationError("Заполните наименование, организацию и вид работы.")
        cls._ensure_approvers(project, payload.approvers if cls._can_set(user, "approver_ids") else {}, user)
        if cls._can_set(user, "contractor_id"):
            contractor_id = cls._resolve_contractor_id(payload, user)
        else:
            contractor_id = project.contractor_id
        project.name = name
        project.organization_name = organization
        project.work_type = work_type
        project.contractor_id = contractor_id
        project.updated_by = user.id
        cls._sync_approvers(project, payload.approvers, user)
        file_count = cls._add_files(project, payload.files, user)
        AuditService.log(
            user_id=user.id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Обновлён проект сторонней организации «{project.name}»",
            new_values={"files_added": file_count},
        )
        db.session.commit()
        return project

    @classmethod
    def update_own_comment(cls, project: ExternalProject, user: User, raw_comment: str) -> None:
        row = db.session.scalar(
            db.select(ExternalProjectApprover).where(
                ExternalProjectApprover.project_id == project.id,
                ExternalProjectApprover.user_id == user.id,
                ExternalProjectApprover.active_filter(),
            )
        )
        if row is None:
            raise ValidationError("Комментарий может оставить только назначенное согласующее лицо.")
        comment = cls._clean(raw_comment, cls.COMMENT_MAX)
        row.comment = comment
        row.commented_at = utcnow() if comment else None
        row.updated_by = user.id
        project.updated_by = user.id
        AuditService.log(
            user_id=user.id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Комментарий {user.full_name} к проекту «{project.name}»",
        )
        db.session.commit()

    @classmethod
    def add_files(cls, project: ExternalProject, files: list[FileStorage], user: User) -> None:
        saved = cls._add_files(project, files, user)
        if not saved:
            raise ValidationError("Выберите хотя бы один файл.")
        AuditService.log(
            user_id=user.id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Файлы к проекту «{project.name}»",
            new_values={"files": saved},
        )
        db.session.commit()

    @classmethod
    def delete_file(cls, project: ExternalProject, attachment: Attachment, user: User) -> None:
        if (
            attachment.deleted_at is not None
            or attachment.entity_type != EntityType.EXTERNAL_PROJECT.value
            or attachment.entity_id != project.id
        ):
            raise ValidationError("Файл не найден.")
        attachment.soft_delete(user.id)
        AuditService.log(
            user_id=user.id,
            action=AuditAction.SOFT_DELETE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Удалён файл «{attachment.file_name}» проекта «{project.name}»",
        )
        db.session.commit()

    @classmethod
    def soft_delete(cls, project: ExternalProject, user: User) -> None:
        project.soft_delete(user.id)
        for row in ExternalProjectRepository.active_approvers(project.id):
            row.soft_delete(user.id)
        AuditService.log(
            user_id=user.id,
            action=AuditAction.SOFT_DELETE.value,
            entity_type=EntityType.EXTERNAL_PROJECT.value,
            entity_id=project.id,
            description=f"Удалён проект сторонней организации «{project.name}»",
        )
        db.session.commit()
