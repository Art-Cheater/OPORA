"""Постановка задач, уведомления и синхронизация с дефектами."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import url_for
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload
from werkzeug.datastructures import FileStorage

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.core.numbering import next_prefixed_number
from app.core.upload_utils import UploadValidationError, save_upload
from app.extensions import db
from app.models.auth.associations import UserRole
from app.models.auth.position import Position
from app.models.auth.role import Role
from app.models.auth.user import User
from app.models.base import as_utc_aware, format_local_dt, utcnow
from app.models.communication.notification import Notification
from app.models.contracts.contract import Contract
from app.models.defects.defect import Defect
from app.models.enums import AuditAction, EntityType, NotificationType
from app.models.external_projects.project import ExternalProject
from app.models.files.attachment import Attachment
from app.models.inquiries.inquiry import Inquiry
from app.models.projects.project import Project
from app.models.requests.request import Request
from app.models.tasks.assigned_task import AssignedTask, AssignedTaskLink
from app.models.tenders.tender_application import TenderApplication
from app.models.work_objects.work_object import WorkObject
from app.models.work_plans.work_plan import WorkPlan
from app.models.work_plans.work_plan_item import WorkPlanItem
from app.modules.tasks.workflow import (
    EXECUTOR_POSITION_CODES,
    EXECUTOR_ROLE_CODES,
    OPEN_TASK_STATUSES,
    PRIORITY_LABELS,
    PRIORITY_NORMAL,
    PRIORITY_URGENT,
    SOURCE_DEFECT,
    SOURCE_DIRECTOR,
    SOURCE_LABELS,
    STATUS_ASSIGNED,
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_PROGRESS,
    STATUS_VIEWED,
    STATUS_IN_PROGRESS,
    STATUS_LABELS,
)

MSK = ZoneInfo("Europe/Moscow")

LINK_TYPES = {
    "request": "Заявка",
    "defect": "Дефект",
    "project": "Проект",
    "object": "Объект",
    "inquiry": "Письмо",
    "contract": "Контракт",
    "tender": "Заявка на торги",
    "external_project": "Проект сторонней организации",
}


def parse_due_at(value: datetime | str | None) -> datetime | None:
    """datetime-local без зоны считаем московским и храним в UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValidationError("Укажите срок в формате даты и времени.") from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=MSK)
    return value.astimezone(timezone.utc)


class TaskService:
    @classmethod
    def list_for(cls, user: User, *, scope: str = "open") -> list[AssignedTask]:
        stmt = (
            select(AssignedTask)
            .options(
                joinedload(AssignedTask.assignee),
                joinedload(AssignedTask.author),
                joinedload(AssignedTask.links),
            )
            .where(AssignedTask.active_filter())
        )
        if not cls.sees_all(user):
            stmt = stmt.where(AssignedTask.assignee_id == user.id)
        scope = (scope or "open").strip().lower()
        now = utcnow()
        if scope == "done":
            stmt = stmt.where(AssignedTask.status == STATUS_DONE)
        elif scope == "cancelled":
            stmt = stmt.where(AssignedTask.status == STATUS_CANCELLED)
        elif scope == "overdue":
            stmt = stmt.where(
                AssignedTask.status.in_(OPEN_TASK_STATUSES),
                AssignedTask.due_at.is_not(None),
                AssignedTask.due_at < now,
            )
        elif scope != "all":
            stmt = stmt.where(AssignedTask.status.in_(OPEN_TASK_STATUSES))
        stmt = stmt.order_by(AssignedTask.due_at.asc().nulls_last(), AssignedTask.created_at.desc()).limit(200)
        return list(db.session.scalars(stmt).unique())

    @staticmethod
    def sees_all(user: User) -> bool:
        return user.is_admin or user.has_permission("tasks.create")

    @classmethod
    def get(cls, task_id: uuid.UUID) -> AssignedTask | None:
        return db.session.scalar(
            select(AssignedTask)
            .options(
                joinedload(AssignedTask.assignee),
                joinedload(AssignedTask.author),
                joinedload(AssignedTask.links),
                joinedload(AssignedTask.defect),
            )
            .where(AssignedTask.id == task_id, AssignedTask.active_filter())
        )

    @classmethod
    def can_view(cls, user: User, task: AssignedTask) -> bool:
        if cls.sees_all(user):
            return True
        return task.assignee_id == user.id

    @classmethod
    def employees(cls) -> list[User]:
        return list(
            db.session.scalars(
                select(User)
                .where(
                    User.active_filter(),
                    User.is_active.is_(True),
                    User.is_blocked.is_(False),
                )
                .order_by(User.full_name.asc())
            )
        )

    @staticmethod
    def _is_telemecanic_label(value: str | None) -> bool:
        text = (value or "").casefold().replace("ё", "е")
        return "телемех" in text

    @classmethod
    def executors(cls) -> list[User]:
        """Мастера и сотрудники с ролью или должностью телемеханика.

        Системную роль с кодом telemecanic не используем: телемеханика заводят своей ролью.
        """
        positions = list(
            db.session.scalars(
                select(Position).where(Position.active_filter(), Position.is_active.is_(True))
            )
        )
        position_ids = [
            item.id
            for item in positions
            if item.code in EXECUTOR_POSITION_CODES or cls._is_telemecanic_label(item.name)
        ]
        roles = list(db.session.scalars(select(Role).where(Role.active_filter(), Role.is_active.is_(True))))
        role_ids = [
            item.id
            for item in roles
            if not (item.code == "telemecanic" and item.is_system)
            and (item.code in EXECUTOR_ROLE_CODES or cls._is_telemecanic_label(item.name))
        ]
        role_user_ids = select(UserRole.user_id).where(
            UserRole.role_id.in_(role_ids or [uuid.UUID(int=0)]),
            UserRole.active_filter(),
        )
        return list(
            db.session.scalars(
                select(User)
                .where(
                    User.active_filter(),
                    User.is_active.is_(True),
                    User.is_blocked.is_(False),
                    or_(
                        User.position_id.in_(position_ids or [uuid.UUID(int=0)]),
                        User.id.in_(role_user_ids),
                    ),
                )
                .order_by(User.full_name.asc())
            )
        )

    @classmethod
    def _ensure_employee(cls, user_id: uuid.UUID) -> User:
        user = db.session.get(User, user_id)
        if user is None or user.deleted_at is not None or not user.is_active or user.is_blocked:
            raise ValidationError("Выбранный сотрудник не найден или неактивен.")
        return user

    @classmethod
    def _ensure_executor(cls, user_id: uuid.UUID) -> User:
        user = cls._ensure_employee(user_id)
        allowed = {item.id for item in cls.executors()}
        if user.id not in allowed:
            raise ValidationError("Исполнителем можно назначить только мастера или телемеханика.")
        return user

    @classmethod
    def create(
        cls,
        *,
        user: User,
        title: str,
        description: str,
        assignee_id: uuid.UUID,
        due_at: datetime | None,
        priority: str,
        links: list[dict],
        files: list[FileStorage],
    ) -> AssignedTask:
        title = (title or "").strip()
        if not title:
            raise ValidationError("Укажите, что нужно сделать.")
        if len(title) > 500:
            raise ValidationError("Название задачи длиннее 500 символов.")
        assignee = cls._ensure_employee(assignee_id)
        priority = priority if priority in PRIORITY_LABELS else PRIORITY_NORMAL
        task = AssignedTask(
            number=next_prefixed_number(AssignedTask, "ЗД"),
            title=title,
            description=(description or "").strip(),
            assignee_id=assignee.id,
            author_id=user.id,
            due_at=due_at,
            status=STATUS_ASSIGNED,
            source=SOURCE_DIRECTOR,
            priority=priority,
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(task)
        db.session.flush()
        cls._replace_links(task, links, user.id)
        cls._store_files(task, files, user.id)
        cls._notify_assigned(task, user.id)
        AuditService.log(
            user_id=user.id,
            action=AuditAction.CREATE.value,
            entity_type=EntityType.ASSIGNED_TASK.value,
            entity_id=task.id,
            description=f"Поставлена задача {task.number} сотруднику {assignee.full_name}",
        )
        db.session.commit()
        return task

    @classmethod
    def sync_from_defect(cls, defect: Defect, user_id: uuid.UUID, due_at: datetime | None) -> AssignedTask | None:
        """Одна живая задача на дефект. Вызывается до commit дефекта."""
        existing = db.session.scalar(
            select(AssignedTask).where(
                AssignedTask.defect_id == defect.id,
                AssignedTask.active_filter(),
            )
        )
        if defect.executor_id is None:
            if existing is not None and existing.status != STATUS_CANCELLED:
                existing.status = STATUS_CANCELLED
                existing.updated_by = user_id
            return existing
        executor = cls._ensure_executor(defect.executor_id)
        title = f"Дефект {defect.number}"
        description = (defect.description or "").strip()
        if existing is None:
            task = AssignedTask(
                number=next_prefixed_number(AssignedTask, "ЗД"),
                title=title,
                description=description,
                assignee_id=executor.id,
                author_id=user_id,
                due_at=due_at,
                status=STATUS_ASSIGNED,
                source=SOURCE_DEFECT,
                priority=PRIORITY_NORMAL,
                address=defect.address or "",
                street=defect.street,
                district=defect.district,
                pp=defect.pp,
                defect_id=defect.id,
                created_by=user_id,
                updated_by=user_id,
            )
            db.session.add(task)
            db.session.flush()
            cls._add_link(task, "defect", defect.id, f"{defect.number} · {defect.address}", user_id)
            cls._notify_assigned(task, user_id)
            return task
        reassigned = existing.assignee_id != executor.id or existing.status == STATUS_CANCELLED
        existing.title = title
        existing.description = description
        existing.assignee_id = executor.id
        existing.due_at = due_at
        existing.address = defect.address or ""
        existing.street = defect.street
        existing.district = defect.district
        existing.pp = defect.pp
        existing.updated_by = user_id
        if existing.status == STATUS_CANCELLED:
            existing.status = STATUS_ASSIGNED
            existing.completed_at = None
        cls._add_link(existing, "defect", defect.id, f"{defect.number} · {defect.address}", user_id)
        if reassigned and existing.status in OPEN_TASK_STATUSES:
            cls._notify_assigned(existing, user_id)
        return existing

    @classmethod
    def on_defect_status(cls, defect: Defect, status_code: str, user_id: uuid.UUID) -> None:
        task = db.session.scalar(
            select(AssignedTask).where(
                AssignedTask.defect_id == defect.id,
                AssignedTask.active_filter(),
            )
        )
        if task is None or task.status in {STATUS_DONE, STATUS_CANCELLED}:
            if task is not None and status_code in {"open", "in_progress"} and task.status == STATUS_CANCELLED:
                task.status = STATUS_ASSIGNED
                task.updated_by = user_id
            return
        if status_code == "fixed":
            task.status = STATUS_DONE
            task.completed_at = task.completed_at or utcnow()
        elif status_code == "cancelled":
            task.status = STATUS_CANCELLED
        elif status_code == "in_progress" and task.status in {STATUS_ASSIGNED, STATUS_VIEWED}:
            task.status = STATUS_IN_PROGRESS
        elif status_code == "open" and task.status == STATUS_IN_PROGRESS:
            task.status = STATUS_VIEWED
        task.updated_by = user_id

    @classmethod
    def for_defect(cls, defect_id: uuid.UUID) -> AssignedTask | None:
        return db.session.scalar(
            select(AssignedTask).where(
                AssignedTask.defect_id == defect_id,
                AssignedTask.active_filter(),
            )
        )

    @classmethod
    def change_status(
        cls,
        task: AssignedTask,
        status: str,
        user: User,
        *,
        note: str = "",
        files: list[FileStorage] | None = None,
    ) -> AssignedTask:
        if status not in STATUS_LABELS:
            raise ValidationError("Неизвестный статус задачи.")
        if task.assignee_id != user.id and not user.has_permission("tasks.status_change") and not user.has_permission("tasks.edit"):
            raise ValidationError("Менять статус может исполнитель или руководитель.")
        if status == task.status:
            return task
        allowed = {
            STATUS_ASSIGNED: {STATUS_VIEWED, STATUS_IN_PROGRESS},
            STATUS_VIEWED: {STATUS_IN_PROGRESS},
            STATUS_IN_PROGRESS: {STATUS_DONE},
            STATUS_DONE: {STATUS_IN_PROGRESS},
            STATUS_CANCELLED: {STATUS_ASSIGNED},
        }
        if status not in allowed.get(task.status, set()):
            raise ValidationError("Такой переход статуса для задачи недоступен.")
        task.status = status
        task.updated_by = user.id
        if status == STATUS_DONE:
            task.completed_at = utcnow()
            task.completion_note = (note or "").strip()
            cls._store_files(task, files or [], user.id)
            cls._notify_completed(task, user.id)
        elif status == STATUS_VIEWED:
            task.viewed_at = task.viewed_at or utcnow()
        else:
            task.completed_at = None
        if task.defect_id and status == STATUS_DONE:
            from app.modules.defects.services import DefectService
            from app.modules.defects.workflow import STATUS_FIXED

            defect = db.session.get(Defect, task.defect_id)
            if defect is not None and defect.status and defect.status.code not in {STATUS_FIXED, "cancelled"}:
                DefectService.change_status(
                    defect,
                    STATUS_FIXED,
                    user.id,
                    comment=f"Задача {task.number} отмечена выполненной",
                    commit=False,
                    enforce_transition=False,
                )
        db.session.commit()
        return task

    @classmethod
    def add_files(cls, task: AssignedTask, files: list[FileStorage], user_id: uuid.UUID) -> None:
        cls._store_files(task, files, user_id)
        db.session.commit()

    @classmethod
    def add_links(cls, task: AssignedTask, links: list[dict], user_id: uuid.UUID) -> None:
        cls._replace_links(task, links, user_id, replace=False)
        db.session.commit()

    @classmethod
    def add_to_plan(cls, task: AssignedTask, user: User) -> WorkPlan:
        if task.status not in OPEN_TASK_STATUSES:
            raise ValidationError("В план можно добавить только открытую задачу.")
        from app.modules.work_orders.plan_service import PLAN_IN_PROGRESS, WorkPlanService

        if task.source == SOURCE_DEFECT and task.defect_id:
            entity_type, entity_id = "defect", task.defect_id
        else:
            entity_type, entity_id = "task", task.id
        plan = db.session.scalar(
            select(WorkPlan)
            .where(
                WorkPlan.master_id == user.id,
                WorkPlan.status == PLAN_IN_PROGRESS,
                WorkPlan.active_filter(),
            )
            .order_by(WorkPlan.created_at.desc())
        )
        if plan is None:
            return WorkPlanService.create_and_start(
                user,
                [{"entity_type": entity_type, "entity_id": str(entity_id)}],
            )
        WorkPlanService.add_item(plan, entity_type=entity_type, entity_id=entity_id, user=user)
        return db.session.get(WorkPlan, plan.id)

    @classmethod
    def plan_links(cls, task: AssignedTask) -> list[dict]:
        linked = [WorkPlanItem.task_id == task.id]
        if task.defect_id is not None:
            linked.append(WorkPlanItem.defect_id == task.defect_id)
        rows = db.session.execute(
            select(WorkPlanItem, WorkPlan)
            .join(WorkPlan, WorkPlanItem.plan_id == WorkPlan.id)
            .where(
                WorkPlanItem.active_filter(),
                WorkPlan.active_filter(),
                or_(*linked),
            )
            .order_by(WorkPlan.created_at.desc())
        ).all()
        result = []
        for item, plan in rows:
            result.append(
                {
                    "number": plan.number or "черновик",
                    "status": plan.status,
                    "url": url_for("work_orders.plan_page", plan_id=plan.id),
                }
            )
        return result

    @classmethod
    def attachments(cls, task_id: uuid.UUID) -> list[Attachment]:
        return list(
            db.session.scalars(
                select(Attachment)
                .where(
                    Attachment.entity_type == EntityType.ASSIGNED_TASK.value,
                    Attachment.entity_id == task_id,
                    Attachment.active_filter(),
                )
                .order_by(Attachment.created_at.asc())
            )
        )

    @classmethod
    def lookup(cls, entity_type: str, query: str) -> list[dict]:
        if entity_type not in LINK_TYPES:
            return []
        needle = f"%{(query or '').strip()}%"
        if len((query or "").strip()) < 1:
            return []
        rows = cls._lookup_rows(entity_type, needle)
        return [
            {"id": str(item.id), "label": label, "entity_type": entity_type, "type_label": LINK_TYPES[entity_type]}
            for item, label in rows[:8]
        ]

    @classmethod
    def link_cards(cls, task: AssignedTask) -> list[dict]:
        cards = []
        for link in task.links or []:
            if link.deleted_at is not None:
                continue
            cards.append(
                {
                    "type_label": LINK_TYPES.get(link.entity_type, link.entity_type),
                    "label": link.label or link.entity_type,
                    "url": cls._entity_url(link.entity_type, link.entity_id),
                }
            )
        return cards

    @staticmethod
    def present(task: AssignedTask) -> dict:
        due = as_utc_aware(task.due_at)
        created = as_utc_aware(task.created_at)
        return {
            "due_iso": due.isoformat() if due else "",
            "created_iso": created.isoformat() if created else "",
            "due_label": format_local_dt(task.due_at) if task.due_at else "",
            "status_label": STATUS_LABELS.get(task.status, task.status),
            "source_label": SOURCE_LABELS.get(task.source, task.source),
            "priority_label": PRIORITY_LABELS.get(task.priority, task.priority),
            "urgent": task.priority == PRIORITY_URGENT,
            "open": task.status in OPEN_TASK_STATUSES,
            "progress": STATUS_PROGRESS.get(task.status, 0),
            "indefinite": task.due_at is None,
        }

    @classmethod
    def mark_viewed(cls, task: AssignedTask, user: User) -> AssignedTask:
        """Исполнитель открыл карточку: «отправлена» становится «просмотрено»."""
        if task.assignee_id != user.id or task.status != STATUS_ASSIGNED:
            return task
        task.status = STATUS_VIEWED
        task.viewed_at = utcnow()
        task.updated_by = user.id
        db.session.commit()
        return task

    @classmethod
    def open_count_for(cls, user: User) -> int:
        stmt = select(db.func.count()).select_from(AssignedTask).where(
            AssignedTask.active_filter(),
            AssignedTask.status.in_(OPEN_TASK_STATUSES),
        )
        if not cls.sees_all(user):
            stmt = stmt.where(AssignedTask.assignee_id == user.id)
        return int(db.session.scalar(stmt) or 0)

    @classmethod
    def work_report(
        cls,
        *,
        assignee_id: uuid.UUID | None = None,
        source: str = "",
        status: str = "",
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> list[AssignedTask]:
        stmt = (
            select(AssignedTask)
            .options(joinedload(AssignedTask.assignee), joinedload(AssignedTask.author))
            .where(AssignedTask.active_filter())
        )
        if assignee_id is not None:
            stmt = stmt.where(AssignedTask.assignee_id == assignee_id)
        if source in {SOURCE_DIRECTOR, SOURCE_DEFECT}:
            stmt = stmt.where(AssignedTask.source == source)
        if status in STATUS_LABELS:
            stmt = stmt.where(AssignedTask.status == status)
        if created_from is not None:
            stmt = stmt.where(AssignedTask.created_at >= created_from)
        if created_to is not None:
            stmt = stmt.where(AssignedTask.created_at <= created_to)
        stmt = stmt.order_by(AssignedTask.created_at.desc()).limit(500)
        return list(db.session.scalars(stmt).unique())

    @classmethod
    def mark_in_progress_in_session(cls, task: AssignedTask, user_id: uuid.UUID) -> None:
        if task.status in {STATUS_ASSIGNED, STATUS_VIEWED}:
            task.status = STATUS_IN_PROGRESS
            task.updated_by = user_id

    @classmethod
    def complete_in_session(cls, task: AssignedTask, user_id: uuid.UUID) -> None:
        task.status = STATUS_DONE
        task.completed_at = utcnow()
        task.updated_by = user_id
        if not (task.completion_note or "").strip():
            task.completion_note = "Закрыта из плана работ."
        cls._notify_completed(task, user_id)

    @classmethod
    def restore_in_session(cls, task: AssignedTask, user_id: uuid.UUID, previous: str | None) -> None:
        if previous in OPEN_TASK_STATUSES:
            task.status = previous
        elif task.status == STATUS_IN_PROGRESS:
            task.status = STATUS_ASSIGNED
        task.completed_at = None
        task.updated_by = user_id

    @classmethod
    def _notify_assigned(cls, task: AssignedTask, actor_id: uuid.UUID) -> None:
        if task.due_at:
            due = f" Срок: {format_local_dt(task.due_at)}."
        else:
            due = " Срок не задан: задача бессрочная."
        db.session.add(
            Notification(
                user_id=task.assignee_id,
                title="Вам поставлена задача",
                message=f"{task.number}. {task.title}.{due}",
                type=NotificationType.INFO.value,
                entity_type=EntityType.ASSIGNED_TASK.value,
                entity_id=task.id,
                link=url_for("tasks.detail", task_id=task.id),
                created_by=actor_id,
                updated_by=actor_id,
            )
        )

    @classmethod
    def _notify_completed(cls, task: AssignedTask, actor_id: uuid.UUID) -> None:
        from app.models.auth.constants import ROLE_ADMIN, ROLE_DIRECTOR

        recipient_ids = set(
            db.session.scalars(
                select(UserRole.user_id)
                .join(Role, Role.id == UserRole.role_id)
                .join(User, User.id == UserRole.user_id)
                .where(
                    Role.code.in_((ROLE_ADMIN, ROLE_DIRECTOR)),
                    Role.active_filter(),
                    UserRole.active_filter(),
                    User.active_filter(),
                    User.is_active.is_(True),
                )
            )
        )
        if task.author_id:
            recipient_ids.add(task.author_id)
        recipient_ids.discard(actor_id)
        if not recipient_ids:
            return
        assignee = task.assignee.full_name if task.assignee else "исполнитель"
        due = format_local_dt(task.due_at) if task.due_at else "бессрочная"
        note = (task.completion_note or "").strip() or "Без описания."
        message = (
            f"{task.number}. {task.title}. Исполнитель: {assignee}. "
            f"Срок: {due}. Отчёт: {note}"
        )
        link = url_for("tasks.detail", task_id=task.id)
        for user_id in recipient_ids:
            db.session.add(
                Notification(
                    user_id=user_id,
                    title="Задача выполнена",
                    message=message,
                    type=NotificationType.SUCCESS.value,
                    entity_type=EntityType.ASSIGNED_TASK.value,
                    entity_id=task.id,
                    link=link,
                    created_by=actor_id,
                    updated_by=actor_id,
                )
            )

    @classmethod
    def _store_files(cls, task: AssignedTask, files: list[FileStorage], user_id: uuid.UUID) -> None:
        for storage in files or []:
            if storage is None or not storage.filename:
                continue
            try:
                saved = save_upload(storage, relative_dir=f"tasks/{task.id}")
            except UploadValidationError as exc:
                raise ValidationError(str(exc)) from exc
            db.session.add(
                Attachment(
                    uploaded_by=user_id,
                    entity_type=EntityType.ASSIGNED_TASK.value,
                    entity_id=task.id,
                    file_name=saved.file_name,
                    storage_key=saved.storage_key,
                    mime_type=saved.mime_type,
                    file_size=saved.file_size,
                    checksum=None,
                    created_by=user_id,
                    updated_by=user_id,
                )
            )

    @classmethod
    def _replace_links(cls, task: AssignedTask, links: list[dict], user_id: uuid.UUID, *, replace: bool = True) -> None:
        if replace:
            for link in list(task.links or []):
                if link.deleted_at is None:
                    link.soft_delete(deleted_by=user_id)
        for row in links or []:
            entity_type = str(row.get("entity_type") or "").strip()
            try:
                entity_id = uuid.UUID(str(row.get("entity_id") or ""))
            except ValueError:
                continue
            if entity_type not in LINK_TYPES:
                continue
            label = cls._confirm_label(entity_type, entity_id, str(row.get("label") or ""))
            cls._add_link(task, entity_type, entity_id, label, user_id)

    @classmethod
    def _add_link(cls, task: AssignedTask, entity_type: str, entity_id: uuid.UUID, label: str, user_id: uuid.UUID) -> None:
        existing = db.session.scalar(
            select(AssignedTaskLink).where(
                AssignedTaskLink.task_id == task.id,
                AssignedTaskLink.entity_type == entity_type,
                AssignedTaskLink.entity_id == entity_id,
                AssignedTaskLink.active_filter(),
            )
        )
        if existing is not None:
            existing.label = label or existing.label
            return
        db.session.add(
            AssignedTaskLink(
                task_id=task.id,
                entity_type=entity_type,
                entity_id=entity_id,
                label=label or LINK_TYPES.get(entity_type, entity_type),
                created_by=user_id,
                updated_by=user_id,
            )
        )

    @classmethod
    def _confirm_label(cls, entity_type: str, entity_id: uuid.UUID, fallback: str) -> str:
        rows = cls._lookup_rows(entity_type, None, entity_id=entity_id)
        if not rows:
            raise ValidationError(f"Связанная запись не найдена: {LINK_TYPES.get(entity_type, entity_type)}.")
        return rows[0][1] or fallback

    @classmethod
    def _lookup_rows(cls, entity_type: str, needle: str | None, entity_id: uuid.UUID | None = None):
        if entity_type == "request":
            stmt = select(Request).where(Request.active_filter())
            if entity_id:
                stmt = stmt.where(Request.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(Request.number.ilike(needle), Request.address.ilike(needle), Request.title.ilike(needle)))
            return [(item, f"{item.number} · {item.address}") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "defect":
            stmt = select(Defect).where(Defect.active_filter())
            if entity_id:
                stmt = stmt.where(Defect.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(Defect.number.ilike(needle), Defect.address.ilike(needle)))
            return [(item, f"{item.number} · {item.address}") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "project":
            stmt = select(Project).where(Project.active_filter())
            if entity_id:
                stmt = stmt.where(Project.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(Project.code.ilike(needle), Project.name.ilike(needle)))
            return [(item, f"{item.code} · {item.name}") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "object":
            stmt = select(WorkObject).where(WorkObject.active_filter())
            if entity_id:
                stmt = stmt.where(WorkObject.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(WorkObject.name.ilike(needle), WorkObject.address.ilike(needle)))
            return [(item, item.name) for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "inquiry":
            stmt = select(Inquiry).where(Inquiry.active_filter())
            if entity_id:
                stmt = stmt.where(Inquiry.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(Inquiry.subject.ilike(needle), Inquiry.from_email.ilike(needle), Inquiry.from_name.ilike(needle)))
            return [(item, item.subject or item.from_email or "Письмо") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "contract":
            stmt = select(Contract).where(Contract.active_filter())
            if entity_id:
                stmt = stmt.where(Contract.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(Contract.number.ilike(needle), Contract.title.ilike(needle)))
            return [(item, f"{item.number} · {item.title}") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "tender":
            stmt = select(TenderApplication).where(TenderApplication.active_filter())
            if entity_id:
                stmt = stmt.where(TenderApplication.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(TenderApplication.number.ilike(needle), TenderApplication.title.ilike(needle)))
            return [(item, f"{item.number} · {item.title}") for item in db.session.scalars(stmt.limit(8))]
        if entity_type == "external_project":
            stmt = select(ExternalProject).where(ExternalProject.active_filter())
            if entity_id:
                stmt = stmt.where(ExternalProject.id == entity_id)
            elif needle:
                stmt = stmt.where(or_(ExternalProject.name.ilike(needle), ExternalProject.organization_name.ilike(needle)))
            return [(item, item.name) for item in db.session.scalars(stmt.limit(8))]
        return []

    @staticmethod
    def _entity_url(entity_type: str, entity_id: uuid.UUID) -> str:
        endpoints = {
            "request": ("requests.detail", "request_id"),
            "defect": ("defects.detail", "defect_id"),
            "project": ("projects.detail", "project_id"),
            "object": ("objects.detail", "object_id"),
            "inquiry": ("inquiries.detail", "inquiry_id"),
            "contract": ("contracts.detail", "contract_id"),
            "tender": ("tenders.detail", "tender_id"),
            "external_project": ("external_projects.detail", "project_id"),
        }
        spec = endpoints.get(entity_type)
        if spec is None:
            return ""
        endpoint, key = spec
        return url_for(endpoint, **{key: entity_id})


def raise_not_found() -> None:
    raise NotFoundError("Задача не найдена.")
