"""Файлы для печати: загрузка, документы CRM, подготовка PDF и очистка.

Правила хранения:
- всё, что создаёт Print Hub, лежит под UPLOAD_FOLDER/print/ — только это он и удаляет;
- документ CRM (Attachment) не копируется: PrintFile ссылается на него, а PDF
  при необходимости строится рядом, в print/derived/;
- «Сохранить в личные документы» переносит загруженный исходник в personal/{user}/
  и создаёт Attachment обычным для раздела способом.
"""

from __future__ import annotations

import hashlib
import shutil
import uuid
from datetime import timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import func, select, update
from werkzeug.datastructures import FileStorage

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.core.upload_utils import resolve_storage_path, safe_upload_filename
from app.extensions import db
from app.models.base import as_utc_aware, utcnow
from app.models.enums import AuditAction, EntityType
from app.models.files.attachment import Attachment
from app.models.printing.print_hub import (
    DECISION_DELETED,
    DECISION_PENDING,
    DECISION_SAVED,
    FILE_CONVERTING,
    FILE_DELETED,
    FILE_FAILED,
    FILE_KIND_DERIVED,
    FILE_KIND_UPLOAD,
    FILE_READY,
    FILE_UPLOADED,
    JOB_ACTIVE,
    PrintFile,
    PrintJob,
)
from app.modules.printing import converter
from app.modules.printing.converter import ConversionError

PRINT_PREFIX = "print/"
PERSONAL_ENTITY = EntityType.PERSONAL_DOCUMENT.value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _owned_key(key: str | None) -> bool:
    return bool(key) and str(key).startswith(PRINT_PREFIX)


def _remove_owned(key: str | None) -> None:
    """Удаляет файл только из каталога Print Hub."""
    if not _owned_key(key):
        return
    try:
        resolve_storage_path(key).unlink(missing_ok=True)
    except FileNotFoundError:
        pass


class PrintFileService:
    @staticmethod
    def max_upload_bytes() -> int:
        return max(1, int(current_app.config.get("PRINT_MAX_UPLOAD_MB", 25))) * 1024 * 1024

    @staticmethod
    def ttl() -> timedelta:
        return timedelta(hours=max(1, int(current_app.config.get("PRINT_TEMP_TTL_HOURS", 24))))

    @staticmethod
    def get_own(user_id: uuid.UUID, file_id) -> PrintFile:
        try:
            fid = uuid.UUID(str(file_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Файл не найден.") from exc
        item = db.session.get(PrintFile, fid)
        if item is None or item.owner_id != user_id or item.deleted_at is not None:
            raise NotFoundError("Файл не найден.")
        return item

    # —— Сценарий B: новый файл специально для печати ——
    @classmethod
    def upload(cls, user_id: uuid.UUID, file_storage: FileStorage | None) -> PrintFile:
        if file_storage is None or not file_storage.filename:
            raise ValidationError("Выберите файл.")
        name = safe_upload_filename(file_storage.filename, default_stem="document")
        display_name = (Path(str(file_storage.filename).replace("\\", "/")).name or name)[:500]
        key = f"{PRINT_PREFIX}uploads/{user_id}/{uuid.uuid4()}_{name}"
        path = resolve_storage_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        limit = cls.max_upload_bytes()
        written = 0
        try:
            with path.open("wb") as out:
                while True:
                    chunk = file_storage.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > limit:
                        raise ValidationError(f"Файл больше {limit // (1024 * 1024)} МБ.")
                    out.write(chunk)
            detected = converter.detect(path, name)
        except ConversionError as exc:
            path.unlink(missing_ok=True)
            raise ValidationError(str(exc)) from exc
        except ValidationError:
            path.unlink(missing_ok=True)
            raise
        item = PrintFile(
            owner_id=user_id,
            kind=FILE_KIND_UPLOAD,
            original_name=display_name,
            original_storage_key=key,
            original_mime=detected.mime,
            original_size=written,
            status=FILE_UPLOADED,
            expires_at=utcnow() + cls.ttl(),
            decision=DECISION_PENDING,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(item)
        db.session.commit()
        cls._maybe_convert_inline(item)
        return item

    # —— Сценарий A: документ уже есть в CRM ——
    @staticmethod
    def own_personal_document(user_id: uuid.UUID, attachment_id) -> Attachment:
        """Личный документ только владельца — подмена ID даёт «не найдено»."""
        try:
            aid = uuid.UUID(str(attachment_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Документ не найден.") from exc
        attachment = db.session.scalar(
            select(Attachment).where(
                Attachment.id == aid,
                Attachment.entity_type == PERSONAL_ENTITY,
                Attachment.entity_id == user_id,
                Attachment.active_filter(),
            )
        )
        if attachment is None:
            raise NotFoundError("Документ не найден.")
        return attachment

    @classmethod
    def from_attachment(cls, user_id: uuid.UUID, attachment: Attachment) -> PrintFile:
        """Внутренний API для модулей CRM. Права на attachment проверяет вызывающий модуль.

        Документ не копируется и владелец не меняется. Готовый PDF переиспользуется,
        пока не истёк срок.
        """
        ext = Path(attachment.file_name or "").suffix.lower()
        if ext not in converter.SUPPORTED:
            raise ValidationError(
                f"Формат «{ext or 'без расширения'}» не поддерживается для печати. "
                f"Можно: {', '.join(e.lstrip('.').upper() for e in converter.supported_extensions())}."
            )
        cached = db.session.scalar(
            select(PrintFile)
            .where(
                PrintFile.owner_id == user_id,
                PrintFile.source_attachment_id == attachment.id,
                PrintFile.kind == FILE_KIND_DERIVED,
                PrintFile.status.in_((FILE_UPLOADED, FILE_CONVERTING, FILE_READY)),
                PrintFile.active_filter(),
            )
            .order_by(PrintFile.created_at.desc())
        )
        if cached is not None and (as_utc_aware(cached.expires_at) or utcnow()) > utcnow():
            cached.expires_at = utcnow() + cls.ttl()
            db.session.commit()
            return cached
        item = PrintFile(
            owner_id=user_id,
            kind=FILE_KIND_DERIVED,
            source_attachment_id=attachment.id,
            original_name=(attachment.file_name or "document")[:500],
            original_storage_key=None,
            original_mime=converter.SUPPORTED[ext][1],
            original_size=int(attachment.file_size or 0),
            status=FILE_UPLOADED,
            expires_at=utcnow() + cls.ttl(),
            decision=None,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(item)
        db.session.commit()
        cls._maybe_convert_inline(item)
        return item

    @classmethod
    def _maybe_convert_inline(cls, item: PrintFile) -> None:
        if current_app.config.get("PRINT_CONVERT_INLINE"):
            cls.claim_and_prepare(item.id)
            db.session.refresh(item)

    # —— Подготовка PDF (print-worker) ——
    @staticmethod
    def source_path(item: PrintFile) -> Path:
        if item.kind == FILE_KIND_DERIVED:
            attachment = item.source_attachment
            if attachment is None or attachment.deleted_at is not None:
                raise ConversionError("Исходный документ удалён.")
            return resolve_storage_path(attachment.storage_key)
        return resolve_storage_path(item.original_storage_key)

    @classmethod
    def claim_and_prepare(cls, file_id: uuid.UUID) -> bool:
        """Атомарно забирает файл (uploaded → converting) и готовит PDF.

        Возвращает False, если файл уже взят другим обработчиком.
        """
        claimed = db.session.execute(
            update(PrintFile)
            .where(PrintFile.id == file_id, PrintFile.status == FILE_UPLOADED)
            .values(status=FILE_CONVERTING, convert_started_at=utcnow(), updated_at=utcnow())
            .execution_options(synchronize_session=False)
        ).rowcount
        db.session.commit()
        if not claimed:
            return False
        item = db.session.get(PrintFile, file_id)
        db.session.refresh(item)
        cls._prepare(item)
        return True

    @classmethod
    def _prepare(cls, item: PrintFile) -> None:
        max_pages = int(current_app.config.get("PRINT_MAX_PAGES", 500))
        try:
            src = cls.source_path(item)
            if not src.exists():
                raise ConversionError("Исходный файл не найден на сервере.")
            detected = converter.detect(src, item.original_name if item.kind == FILE_KIND_UPLOAD else src.name)
            if detected.kind == converter.KIND_PDF and item.kind == FILE_KIND_UPLOAD:
                pdf_key = item.original_storage_key
            elif detected.kind == converter.KIND_PDF:
                pdf_key = item.source_attachment.storage_key
            else:
                pdf_key = f"{PRINT_PREFIX}derived/{item.owner_id}/{item.id}.pdf"
                converter.to_pdf(
                    src,
                    detected,
                    resolve_storage_path(pdf_key),
                    soffice_bin=current_app.config.get("PRINT_SOFFICE_BIN", "soffice"),
                    timeout=int(current_app.config.get("PRINT_CONVERT_TIMEOUT", 120)),
                )
            pdf_path = resolve_storage_path(pdf_key)
            pages = converter.inspect_pdf(pdf_path, max_pages)
        except ConversionError as exc:
            item.status = FILE_FAILED
            item.error = str(exc)[:500]
            db.session.commit()
            current_app.logger.info("print file %s: conversion failed: %s", item.id, exc)
            return
        except Exception:  # noqa: BLE001 — не показываем пользователю трассировку
            current_app.logger.exception("print file %s: unexpected conversion error", item.id)
            item.status = FILE_FAILED
            item.error = "Не удалось подготовить файл к печати."
            db.session.commit()
            return
        item.pdf_storage_key = pdf_key
        item.pdf_size = pdf_path.stat().st_size
        item.pdf_sha256 = _sha256(pdf_path)
        item.pages = pages
        item.status = FILE_READY
        item.error = None
        db.session.commit()

    @staticmethod
    def pdf_path(item: PrintFile) -> Path:
        if item.status != FILE_READY or not item.pdf_storage_key:
            raise NotFoundError("Файл ещё не готов.")
        return resolve_storage_path(item.pdf_storage_key)

    # —— Решение пользователя после печати ——
    @staticmethod
    def has_active_jobs(item: PrintFile) -> bool:
        return bool(
            db.session.scalar(
                select(func.count(PrintJob.id)).where(PrintJob.file_id == item.id, PrintJob.status.in_(JOB_ACTIVE))
            )
        )

    @classmethod
    def _check_decision_allowed(cls, item: PrintFile) -> None:
        if item.kind != FILE_KIND_UPLOAD or item.decision != DECISION_PENDING or item.status == FILE_DELETED:
            raise ValidationError("Для этого файла решение уже принято.")
        if cls.has_active_jobs(item):
            raise ValidationError("Файл ещё печатается — решите после завершения задания.")

    @classmethod
    def save_to_personal(cls, user_id: uuid.UUID, file_id) -> Attachment:
        item = cls.get_own(user_id, file_id)
        cls._check_decision_allowed(item)
        src = resolve_storage_path(item.original_storage_key)
        if not src.exists():
            raise ValidationError("Исходный файл уже удалён с сервера.")
        stored_name = safe_upload_filename(item.original_name, default_stem="document")
        new_key = f"personal/{user_id}/{uuid.uuid4()}_{stored_name}"
        dest = resolve_storage_path(new_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        attachment = Attachment(
            uploaded_by=user_id,
            entity_type=PERSONAL_ENTITY,
            entity_id=user_id,
            file_name=item.original_name,
            storage_key=new_key,
            mime_type=item.original_mime,
            file_size=dest.stat().st_size,
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(attachment)
        db.session.flush()
        cls._drop_disk(item)
        item.decision = DECISION_SAVED
        item.saved_attachment_id = attachment.id
        item.status = FILE_DELETED
        item.updated_by = user_id
        AuditService.log(
            user_id=user_id,
            action=AuditAction.CREATE.value,
            entity_type=PERSONAL_ENTITY,
            entity_id=attachment.id,
            description=f"Файл после печати сохранён в личные документы: {item.original_name}",
        )
        db.session.commit()
        return attachment

    @classmethod
    def discard(cls, user_id: uuid.UUID, file_id) -> None:
        item = cls.get_own(user_id, file_id)
        cls._check_decision_allowed(item)
        cls._drop_disk(item)
        item.decision = DECISION_DELETED
        item.status = FILE_DELETED
        item.updated_by = user_id
        db.session.commit()

    @staticmethod
    def _drop_disk(item: PrintFile) -> None:
        keys = {item.original_storage_key, item.pdf_storage_key}
        for key in keys:
            _remove_owned(key)
        item.original_storage_key = None if _owned_key(item.original_storage_key) else item.original_storage_key
        item.pdf_storage_key = None

    # —— Очистка ——
    @classmethod
    def cleanup_expired(cls, now=None) -> int:
        """Удаляет просроченные временные файлы, если они не нужны активным заданиям.

        Документы CRM не трогаются: удаляются только файлы под print/.
        """
        now = now or utcnow()
        rows = db.session.scalars(
            select(PrintFile).where(
                PrintFile.status != FILE_DELETED,
                PrintFile.expires_at.is_not(None),
                PrintFile.expires_at < now,
            )
        ).all()
        removed = 0
        for item in rows:
            if cls.has_active_jobs(item):
                continue
            cls._drop_disk(item)
            item.status = FILE_DELETED
            if item.decision == DECISION_PENDING:
                item.decision = DECISION_DELETED
            removed += 1
        if removed:
            db.session.commit()
        return removed

    @classmethod
    def recover_stuck(cls, now=None) -> int:
        """Файл «завис» в converting (упал воркер) — помечаем ошибкой, чтобы не висел вечно."""
        now = now or utcnow()
        limit = timedelta(seconds=int(current_app.config.get("PRINT_CONVERT_TIMEOUT", 120)) * 3)
        stuck = db.session.scalars(
            select(PrintFile).where(PrintFile.status == FILE_CONVERTING, PrintFile.convert_started_at < now - limit)
        ).all()
        for item in stuck:
            item.status = FILE_FAILED
            item.error = "Подготовка файла прервалась. Загрузите файл ещё раз."
        if stuck:
            db.session.commit()
        return len(stuck)

    @staticmethod
    def pending_ids(limit: int = 5) -> list[uuid.UUID]:
        return list(
            db.session.scalars(
                select(PrintFile.id)
                .where(PrintFile.status == FILE_UPLOADED, PrintFile.active_filter())
                .order_by(PrintFile.created_at)
                .limit(limit)
            )
        )


def describe_file_status(item: PrintFile) -> tuple[str, str]:
    """(код, подпись) для интерфейса."""
    labels = {
        FILE_UPLOADED: "Ожидает подготовки",
        FILE_CONVERTING: "Преобразуется в PDF",
        FILE_READY: "Готов к печати",
        FILE_FAILED: item.error or "Ошибка подготовки",
        FILE_DELETED: "Удалён",
    }
    return item.status, labels.get(item.status, item.status)


def file_extension_list() -> str:
    return ", ".join(e.lstrip(".").upper() for e in converter.supported_extensions())
