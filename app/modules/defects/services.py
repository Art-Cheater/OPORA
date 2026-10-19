"""Сервис дефектов."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from flask import request
from werkzeug.datastructures import FileStorage

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.core.geo.quality import quality_for
from app.core.upload_utils import save_upload
from app.extensions import db
from app.models.auth.constants import PERM_DEFECTS_STATUS_CHANGE, PERM_REQUESTS_EDIT
from app.models.auth.user import User
from app.models.communication.comment import Comment
from app.models.defects.defect import Defect
from app.models.defects.defect_history import DefectHistory
from app.models.enums import AuditAction, EntityType
from app.models.files.attachment import Attachment
from app.modules.defects.repositories import DefectRepository
from app.modules.defects.workflow import (
    STATUS_CANCELLED,
    STATUS_FIXED,
    STATUS_IN_PROGRESS,
    STATUS_OPEN,
    can_transition,
)
from app.modules.requests.services import RequestService


@dataclass
class DefectPayload:
    number: str
    description: str
    category_id: uuid.UUID
    address: str
    original_address: str | None
    normalized_address: str | None
    region: str | None
    district: str | None
    settlement: str | None
    street: str | None
    house: str | None
    address_source: str | None
    address_external_id: str | None
    latitude: Decimal | None
    longitude: Decimal | None
    responsible_id: uuid.UUID | None
    executor_id: uuid.UUID | None = None
    due_at: datetime | None = None
    pp: str | None = None
    reported_date: date | None = None
    reported_time: time | None = None
    coordinates_source: str | None = None


class DefectService:
    TRACKED_FIELDS = [
        "number",
        "description",
        "category_id",
        "address",
        "district",
        "responsible_id",
        "executor_id",
        "status_id",
        "pp",
    ]

    @staticmethod
    def _client_ip() -> str | None:
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.remote_addr

    @staticmethod
    def _user_agent() -> str | None:
        return request.headers.get("User-Agent")

    @classmethod
    def _log_audit(cls, user_id, action, entity_id, description, old_values=None, new_values=None):
        AuditService.log(
            user_id=user_id,
            action=action,
            entity_type=EntityType.DEFECT.value,
            entity_id=entity_id,
            description=description,
            old_values=old_values,
            new_values=new_values,
            ip_address=cls._client_ip(),
            user_agent=cls._user_agent(),
        )

    @staticmethod
    def _log_history(defect: Defect, user_id, action: str, comment: str | None = None, details=None, previous_status_id=None):
        db.session.add(
            DefectHistory(
                defect_id=defect.id,
                status_id=defect.status_id,
                previous_status_id=previous_status_id,
                action=action,
                comment=comment,
                details=details,
                changed_by=user_id,
                created_by=user_id,
                updated_by=user_id,
            )
        )

    @staticmethod
    def _snapshot(item: Defect) -> dict[str, Any]:
        return {
            "number": item.number,
            "description": item.description,
            "address": item.address,
            "district": item.district,
            "status_id": str(item.status_id),
            "category_id": str(item.category_id),
            "responsible_id": str(item.responsible_id) if item.responsible_id else None,
            "executor_id": str(item.executor_id) if item.executor_id else None,
            "pp": item.pp,
        }

    @classmethod
    def validate_payload(cls, payload: DefectPayload, *, require_reported_at: bool = False) -> None:
        if not payload.number.strip():
            raise ValidationError("Номер дефекта обязателен.")
        if not (payload.description or "").strip():
            raise ValidationError("Описание обязательно.")
        if not (payload.address or "").strip():
            raise ValidationError("Адрес обязателен.")
        if payload.latitude is not None and not Decimal("-90") <= payload.latitude <= Decimal("90"):
            raise ValidationError("Широта должна быть в диапазоне от -90 до 90.")
        if payload.longitude is not None and not Decimal("-180") <= payload.longitude <= Decimal("180"):
            raise ValidationError("Долгота должна быть в диапазоне от -180 до 180.")
        if payload.coordinates_source not in {None, "manual", "cleared", "geocoder", "import", "unknown"}:
            raise ValidationError("Некорректный источник координат.")
        if require_reported_at and payload.reported_date is None:
            raise ValidationError("Укажите дату дефекта.")
        if require_reported_at and payload.reported_time is None:
            raise ValidationError("Укажите время дефекта.")
        RequestService._prepare_address(payload)
        if payload.category_id is None:
            raise ValidationError("Укажите категорию дефекта.")
        if payload.executor_id is not None:
            from app.modules.tasks.services import TaskService

            TaskService._ensure_executor(payload.executor_id)

    @classmethod
    def create(cls, payload: DefectPayload, user_id: uuid.UUID) -> Defect:
        cls.validate_payload(payload, require_reported_at=True)
        exists = db.session.scalar(
            db.select(Defect.id).where(Defect.number == payload.number.strip()).limit(1)
        )
        if exists is not None:
            raise ValidationError("Дефект с таким номером уже существует.")
        status = DefectRepository.get_status_by_code(STATUS_OPEN)
        if status is None:
            raise ValidationError("Статус «Открыт» не найден.")
        item = Defect(
            number=payload.number.strip(),
            description=payload.description.strip(),
            address=payload.address,
            original_address=payload.original_address,
            normalized_address=payload.normalized_address,
            region=payload.region,
            district=payload.district,
            settlement=payload.settlement,
            street=payload.street,
            house=payload.house,
            address_source=payload.address_source,
            address_external_id=payload.address_external_id,
            latitude=payload.latitude,
            longitude=payload.longitude,
            coordinates_source=(None if payload.coordinates_source == "cleared" else payload.coordinates_source) or ("geocoder" if payload.latitude is not None and payload.longitude is not None else None),
            geocode_quality=quality_for(
                (None if payload.coordinates_source == "cleared" else payload.coordinates_source) or ("geocoder" if payload.latitude is not None and payload.longitude is not None else None),
                house=payload.house,
            ),
            reported_date=payload.reported_date,
            reported_time=payload.reported_time,
            category_id=payload.category_id,
            responsible_id=payload.responsible_id,
            executor_id=payload.executor_id,
            pp=(payload.pp or "").strip() or None,
            status_id=status.id,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(item)
        try:
            db.session.flush()
        except IntegrityError as exc:
            db.session.rollback()
            raise ValidationError("Дефект с таким номером уже существует.") from exc
        from app.core.address.work_map_point_service import WorkMapPointService
        from app.modules.requests.services import RequestService
        WorkMapPointService.sync(item, "defect", RequestService._geocode_latlng, user_id)
        from app.modules.tasks.services import TaskService

        TaskService.sync_from_defect(item, user_id, payload.due_at)
        cls._log_audit(user_id, AuditAction.CREATE.value, item.id, f"Создан дефект {item.number}", None, cls._snapshot(item))
        cls._log_history(item, user_id, "create", "Создан дефект")
        db.session.commit()
        return item

    @classmethod
    def update(cls, item: Defect, payload: DefectPayload, user_id: uuid.UUID) -> Defect:
        cls.validate_payload(payload)
        old = cls._snapshot(item)
        item.number = payload.number.strip()
        item.description = payload.description.strip()
        item.address = payload.address
        item.original_address = payload.original_address
        item.normalized_address = payload.normalized_address
        item.region = payload.region
        item.district = payload.district
        item.settlement = payload.settlement
        item.street = payload.street
        item.house = payload.house
        item.address_source = payload.address_source
        item.address_external_id = payload.address_external_id
        item.latitude = payload.latitude
        item.longitude = payload.longitude
        item.coordinates_source = (None if payload.coordinates_source == "cleared" else payload.coordinates_source) or ("geocoder" if payload.latitude is not None and payload.longitude is not None else None)
        item.geocode_quality = quality_for(item.coordinates_source, house=payload.house)
        item.reported_date = payload.reported_date
        item.reported_time = payload.reported_time
        item.category_id = payload.category_id
        item.responsible_id = payload.responsible_id
        item.executor_id = payload.executor_id
        item.pp = (payload.pp or "").strip() or None
        item.updated_by = user_id
        from app.core.address.work_map_point_service import WorkMapPointService
        from app.modules.requests.services import RequestService
        WorkMapPointService.sync(item, "defect", RequestService._geocode_latlng, user_id)
        from app.modules.tasks.services import TaskService

        TaskService.sync_from_defect(item, user_id, payload.due_at)
        cls._log_audit(user_id, AuditAction.UPDATE.value, item.id, f"Изменён дефект {item.number}", old, cls._snapshot(item))
        cls._log_history(item, user_id, "update", "Изменение дефекта", {"old": old, "new": cls._snapshot(item)})
        db.session.commit()
        return item

    @staticmethod
    def _executor_name(item: Defect) -> str:
        executor = item.executor
        if executor is not None and executor.full_name:
            return executor.full_name
        return "назначенный исполнитель"

    @classmethod
    def can_change_status(cls, item: Defect, user_id: uuid.UUID) -> bool:
        """Исполнитель, а если он не назначен — любой, кому уже можно менять статус."""
        if item.executor_id is not None:
            return item.executor_id == user_id
        user = db.session.get(User, user_id)
        if user is None:
            return False
        return bool(
            user.is_admin
            or user.has_any_permission(PERM_REQUESTS_EDIT, PERM_DEFECTS_STATUS_CHANGE)
        )

    @classmethod
    def assert_status_actor(cls, item: Defect, user_id: uuid.UUID) -> None:
        if cls.can_change_status(item, user_id):
            return
        if item.executor_id is not None:
            raise ValidationError(
                f"Статус дефекта может менять только исполнитель: {cls._executor_name(item)}."
            )
        raise ValidationError("Недостаточно прав для смены статуса дефекта.")

    @classmethod
    def assert_can_add_to_plan(cls, item: Defect, user_id: uuid.UUID) -> None:
        if item.executor_id is None or item.executor_id == user_id:
            return
        raise ValidationError(
            f"В план этот дефект может добавить только исполнитель: {cls._executor_name(item)}."
        )

    @classmethod
    def change_status(
        cls,
        item: Defect,
        status_code: str,
        user_id: uuid.UUID,
        comment: str | None = None,
        *,
        commit: bool = True,
        enforce_transition: bool = True,
        allow_fixed: bool = False,
    ) -> Defect:
        if status_code == STATUS_FIXED and not allow_fixed:
            raise ValidationError("Чтобы закрыть дефект, заполните форму выполнения.")
        cls.assert_status_actor(item, user_id)
        new_status = DefectRepository.get_status_by_code(status_code)
        if new_status is None:
            raise ValidationError("Статус не найден.")
        current = item.status.code if item.status else ""
        if not can_transition(current, status_code) and enforce_transition:
            raise ValidationError("Недопустимый переход статуса.")
        previous_id = item.status_id
        item.status_id = new_status.id
        item.updated_by = user_id
        cls._log_audit(
            user_id,
            AuditAction.STATUS_CHANGE.value,
            item.id,
            f"Статус дефекта {item.number}: {current} → {status_code}",
            {"status": current},
            {"status": status_code},
        )
        cls._log_history(item, user_id, "status_change", comment, {"from": current, "to": status_code}, previous_id)
        from app.modules.tasks.services import TaskService

        TaskService.on_defect_status(item, status_code, user_id)
        if commit:
            db.session.commit()
        return item

    @classmethod
    def mark_in_progress_in_session(cls, item: Defect, user_id: uuid.UUID) -> Defect:
        """Перевести дефект «В работе» без commit. Для сохранения плана работ."""
        current = item.status.code if item.status else ""
        if current == STATUS_IN_PROGRESS:
            return item
        return cls.change_status(item, STATUS_IN_PROGRESS, user_id, comment="Дефект включён в план работ", commit=False)

    @classmethod
    def restore_from_plan_in_session(cls, item: Defect, user_id: uuid.UUID, previous_code: str | None) -> Defect:
        previous = (previous_code or "").strip()
        current = item.status.code if item.status else ""
        if not previous or current != STATUS_IN_PROGRESS or previous == STATUS_IN_PROGRESS:
            return item
        return cls.change_status(
            item,
            previous,
            user_id,
            comment="Дефект возвращён из плана работ",
            commit=False,
            enforce_transition=False,
        )

    @staticmethod
    def _normalize_text(value: str | None) -> str | None:
        text = (value or "").strip()
        return text or None

    @classmethod
    def complete_defect(
        cls,
        item: Defect,
        user_id: uuid.UUID,
        *,
        completion_at: datetime | None = None,
        completion_by_id: uuid.UUID | None = None,
        completion_form_number: str | None = None,
        completion_description: str | None = None,
        comment: str | None = None,
        commit: bool = True,
    ) -> Defect:
        """Сохранить форму выполнения и только затем перевести дефект в «Устранён»."""
        cls.assert_status_actor(item, user_id)
        current = item.status.code if item.status else ""
        if current == STATUS_CANCELLED:
            raise ValidationError("Отменённый дефект нельзя отметить выполненным.")
        if current not in {STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_FIXED}:
            raise ValidationError("Дефект в этом статусе нельзя отметить выполненным.")
        legacy_comment = (comment or "").strip()
        if legacy_comment:
            completion_at = completion_at or datetime.now(ZoneInfo("Europe/Moscow"))
            completion_by_id = completion_by_id or user_id
            completion_description = completion_description or legacy_comment
        if completion_at is None:
            raise ValidationError("Укажите дату и время выполнения.")
        if completion_by_id is None:
            raise ValidationError("Выберите исполнителя.")
        performer = db.session.get(User, completion_by_id)
        if performer is None or performer.deleted_at is not None or not performer.is_active or performer.is_blocked:
            raise ValidationError("Выбранный исполнитель не найден или неактивен.")
        description = (completion_description or "").strip()
        if not description:
            raise ValidationError("Опишите выполненные работы.")
        if completion_at.tzinfo is None:
            completion_at = completion_at.replace(tzinfo=ZoneInfo("Europe/Moscow"))
        completion_at = completion_at.astimezone(timezone.utc)
        item.completion_at = completion_at
        item.completion_by_id = performer.id
        item.completion_form_number = cls._normalize_text(completion_form_number)
        item.completion_description = description
        history_comment = f"Дефект выполнен: {performer.full_name}"
        if current == STATUS_FIXED:
            item.updated_by = user_id
            cls._log_history(item, user_id, "complete", history_comment, {"completion_description": description})
        else:
            cls.change_status(
                item,
                STATUS_FIXED,
                user_id,
                comment=history_comment,
                commit=False,
                allow_fixed=True,
            )
        if commit:
            db.session.commit()
        return item

    @classmethod
    def mark_fixed_in_session(cls, item: Defect, user_id: uuid.UUID, *, comment: str | None = None) -> bool:
        """Закрывает дефект без commit. Для завершения путевого листа."""
        if not cls.can_change_status(item, user_id):
            return False
        current = item.status.code if item.status else ""
        if not can_transition(current, STATUS_FIXED):
            return False
        new_status = DefectRepository.get_status_by_code(STATUS_FIXED)
        if new_status is None:
            return False
        previous_id = item.status_id
        item.status_id = new_status.id
        item.updated_by = user_id
        cls._log_audit(
            user_id,
            AuditAction.STATUS_CHANGE.value,
            item.id,
            f"Статус дефекта {item.number}: {current} → {STATUS_FIXED}",
            {"status": current},
            {"status": STATUS_FIXED},
        )
        cls._log_history(
            item,
            user_id,
            "status_change",
            comment,
            {"from": current, "to": STATUS_FIXED},
            previous_id,
        )
        return True

    @classmethod
    def delete(cls, item: Defect, user_id: uuid.UUID) -> None:
        number = item.number
        item.soft_delete(deleted_by=user_id)
        cls._log_audit(user_id, AuditAction.SOFT_DELETE.value, item.id, f"Удалён дефект {number}")
        db.session.commit()

    @classmethod
    def purge(cls, item: Defect, user_id: uuid.UUID) -> None:
        """Полностью убирает дефект, его задачу и строки планов. Только для администратора."""
        from sqlalchemy import delete, or_

        from app.models.communication.comment import Comment
        from app.models.communication.notification import Notification
        from app.models.defects.defect_history import DefectHistory
        from app.models.files.attachment import Attachment
        from app.models.maps.work_map_point import WorkMapPoint
        from app.models.tasks.assigned_task import AssignedTask, AssignedTaskLink
        from app.models.waybills.waybill_stop import WaybillStop
        from app.models.work_plans.work_plan_item import WorkPlanItem

        number = item.number
        defect_id = item.id
        task_ids = list(
            db.session.scalars(db.select(AssignedTask.id).where(AssignedTask.defect_id == defect_id))
        )
        db.session.execute(
            delete(WorkPlanItem).where(
                or_(
                    WorkPlanItem.defect_id == defect_id,
                    WorkPlanItem.task_id.in_(task_ids or [uuid.UUID(int=0)]),
                )
            )
        )
        db.session.execute(delete(WaybillStop).where(WaybillStop.defect_id == defect_id))
        db.session.execute(delete(WorkMapPoint).where(WorkMapPoint.entity_type == "defect", WorkMapPoint.entity_id == defect_id))
        db.session.execute(
            delete(Comment).where(Comment.entity_type == EntityType.DEFECT.value, Comment.entity_id == defect_id)
        )
        db.session.execute(
            delete(Attachment).where(Attachment.entity_type == EntityType.DEFECT.value, Attachment.entity_id == defect_id)
        )
        db.session.execute(
            delete(Notification).where(
                Notification.entity_type == EntityType.DEFECT.value,
                Notification.entity_id == defect_id,
            )
        )
        if task_ids:
            db.session.execute(delete(AssignedTaskLink).where(AssignedTaskLink.task_id.in_(task_ids)))
            db.session.execute(
                delete(Attachment).where(
                    Attachment.entity_type == EntityType.ASSIGNED_TASK.value,
                    Attachment.entity_id.in_(task_ids),
                )
            )
            db.session.execute(
                delete(Notification).where(
                    Notification.entity_type == EntityType.ASSIGNED_TASK.value,
                    Notification.entity_id.in_(task_ids),
                )
            )
            db.session.execute(delete(AssignedTask).where(AssignedTask.id.in_(task_ids)))
        db.session.execute(
            delete(AssignedTaskLink).where(
                AssignedTaskLink.entity_type == "defect",
                AssignedTaskLink.entity_id == defect_id,
            )
        )
        db.session.execute(delete(DefectHistory).where(DefectHistory.defect_id == defect_id))
        db.session.expunge(item)
        db.session.execute(delete(Defect).where(Defect.id == defect_id))
        cls._log_audit(user_id, AuditAction.DELETE.value, defect_id, f"Дефект {number} удалён полностью")
        db.session.commit()

    @classmethod
    def add_comment(cls, item: Defect, body: str, user_id: uuid.UUID) -> Comment:
        comment = Comment(
            author_id=user_id,
            entity_type=EntityType.DEFECT.value,
            entity_id=item.id,
            body=body.strip(),
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(comment)
        cls._log_audit(user_id, AuditAction.UPDATE.value, item.id, f"Комментарий к дефекту {item.number}")
        cls._log_history(item, user_id, "comment", body.strip()[:200])
        db.session.commit()
        return comment

    @classmethod
    def add_attachments(cls, item: Defect, files: list[FileStorage], user_id: uuid.UUID) -> list[Attachment]:
        saved: list[Attachment] = []
        for storage in files:
            if not storage or not storage.filename:
                continue
            uploaded = save_upload(storage, relative_dir=f"defects/{item.id}")
            att = Attachment(
                uploaded_by=user_id,
                entity_type=EntityType.DEFECT.value,
                entity_id=item.id,
                file_name=uploaded.file_name,
                storage_key=uploaded.storage_key,
                mime_type=uploaded.mime_type,
                file_size=uploaded.file_size,
                created_by=user_id,
                updated_by=user_id,
            )
            db.session.add(att)
            saved.append(att)
        if not saved:
            raise ValidationError("Выберите хотя бы один файл.")
        cls._log_audit(user_id, AuditAction.UPDATE.value, item.id, f"Файлы к дефекту {item.number}")
        cls._log_history(item, user_id, "attachment", f"Загружено файлов: {len(saved)}")
        db.session.commit()
        return saved

    @classmethod
    def delete_attachment(cls, item: Defect, attachment: Attachment, user_id: uuid.UUID) -> None:
        if attachment.entity_type != EntityType.DEFECT.value or attachment.entity_id != item.id:
            raise NotFoundError("Файл не найден.")
        attachment.soft_delete(deleted_by=user_id)
        cls._log_audit(user_id, AuditAction.SOFT_DELETE.value, item.id, f"Удалён файл дефекта {item.number}")
        cls._log_history(item, user_id, "attachment_delete", attachment.file_name)
        db.session.commit()
