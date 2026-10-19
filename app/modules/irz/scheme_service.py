"""PDF-схемы на карточке IRZ (ИП, ПП и прочие шкафы)."""

from __future__ import annotations

import uuid

from flask import current_app

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.enums import AuditAction, EntityType
from app.models.files.attachment import Attachment
from app.models.irz import IRZDevice

PDF_MIME = "application/pdf"


def _is_pdf(mime_type: str | None) -> bool:
    return (mime_type or "").lower().split(";")[0].strip() == PDF_MIME


def list_schemes(device_id: uuid.UUID) -> list[Attachment]:
    rows = db.session.scalars(
        db.select(Attachment)
        .where(
            Attachment.entity_type == EntityType.IRZ_DEVICE.value,
            Attachment.entity_id == device_id,
            Attachment.active_filter(),
        )
        .order_by(Attachment.created_at.desc())
    )
    return [row for row in rows if _is_pdf(row.mime_type)]


def get_scheme(device: IRZDevice, attachment_id: uuid.UUID) -> Attachment:
    attachment = db.session.scalar(
        db.select(Attachment).where(
            Attachment.id == attachment_id,
            Attachment.entity_type == EntityType.IRZ_DEVICE.value,
            Attachment.entity_id == device.id,
            Attachment.active_filter(),
        )
    )
    if attachment is None or not _is_pdf(attachment.mime_type):
        raise NotFoundError("Схема не найдена.")
    return attachment


def add_schemes(device: IRZDevice, file_storages: list, user_id: uuid.UUID) -> list[Attachment]:
    from app.core.upload_utils import UploadValidationError, save_upload

    if not file_storages:
        raise ValidationError("Выберите хотя бы один PDF.")
    max_files = int(current_app.config.get("MAX_UPLOAD_FILES", 20))
    if len(file_storages) > max_files:
        raise ValidationError(f"За один раз можно загрузить не более {max_files} файлов.")

    created: list[Attachment] = []
    names: list[str] = []
    for file_storage in file_storages:
        try:
            saved = save_upload(file_storage, relative_dir=f"irz/{device.id}/schemes")
        except UploadValidationError as exc:
            raise ValidationError(str(exc)) from exc
        if not _is_pdf(saved.mime_type):
            raise ValidationError("В схемы можно загрузить только файлы PDF.")
        attachment = Attachment(
            uploaded_by=user_id,
            entity_type=EntityType.IRZ_DEVICE.value,
            entity_id=device.id,
            file_name=saved.file_name,
            mime_type=saved.mime_type,
            file_size=saved.file_size,
            storage_key=saved.storage_key,
            checksum=None,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(attachment)
        created.append(attachment)
        names.append(saved.file_name)

    AuditService.log(
        user_id=user_id,
        action=AuditAction.UPDATE.value,
        entity_type=EntityType.IRZ_DEVICE.value,
        entity_id=device.id,
        description=f"IRZ {device.imei}: загружены схемы {', '.join(names)}",
        new_values={"schemes": names},
    )
    db.session.commit()
    return created


def delete_scheme(device: IRZDevice, attachment_id: uuid.UUID, user_id: uuid.UUID) -> None:
    attachment = get_scheme(device, attachment_id)
    file_name = attachment.file_name
    attachment.soft_delete(deleted_by=user_id)
    AuditService.log(
        user_id=user_id,
        action=AuditAction.SOFT_DELETE.value,
        entity_type=EntityType.IRZ_DEVICE.value,
        entity_id=device.id,
        description=f"IRZ {device.imei}: удалена схема {file_name}",
        old_values={"scheme": file_name},
    )
    db.session.commit()
