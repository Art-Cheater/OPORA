"""Очередь заданий печати: создание, отмена, повтор, список и статусы."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.auth.user import User
from app.models.base import as_utc_aware, utcnow
from app.models.enums import AuditAction, EntityType
from app.models.printing.print_hub import (
    FILE_CONVERTING,
    FILE_FAILED,
    FILE_READY,
    FILE_UPLOADED,
    JOB_ACTIVE,
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_DISPATCHED,
    JOB_FAILED,
    JOB_FINAL,
    JOB_PREPARING,
    JOB_PRINTING,
    JOB_QUEUED,
    JOB_STATUSES,
    JOB_UNCLAIMED,
    JOB_UNCONFIRMED,
    JOB_WAITING_GATEWAY,
    SOURCE_DOCUMENT,
    SOURCE_TEST,
    SOURCE_UPLOAD,
    PrintFile,
    Printer,
    PrintJob,
    PrintJobEvent,
)
from app.modules.printing.catalog import gateway_online

STATUS_LABELS = {
    JOB_PREPARING: "Подготовка документа",
    JOB_QUEUED: "В очереди",
    JOB_WAITING_GATEWAY: "Ждёт шлюз печати",
    JOB_DISPATCHED: "Передано шлюзу",
    JOB_PRINTING: "Печатается",
    JOB_COMPLETED: "Выполнено",
    JOB_FAILED: "Ошибка",
    JOB_CANCELLED: "Отменено",
    JOB_UNCONFIRMED: "Принято, результат не подтверждён",
}
STATUS_TONES = {
    JOB_PREPARING: "muted",
    JOB_QUEUED: "muted",
    JOB_WAITING_GATEWAY: "warn",
    JOB_DISPATCHED: "warn",
    JOB_PRINTING: "warn",
    JOB_COMPLETED: "ok",
    JOB_FAILED: "bad",
    JOB_CANCELLED: "muted",
    JOB_UNCONFIRMED: "warn",
}
SOURCE_LABELS = {SOURCE_UPLOAD: "Загрузка", SOURCE_DOCUMENT: "Документ CRM", SOURCE_TEST: "Тестовая страница"}
SIDES = {
    "one-sided": "Односторонняя",
    "two-sided-long-edge": "Двусторонняя (переплёт по длинному краю)",
    "two-sided-short-edge": "Двусторонняя (переплёт по короткому краю)",
}
MAX_COPIES = 50
# После подтверждения получения шлюз молчит дольше этого — показываем «нет подтверждения».
SILENT_AFTER = timedelta(minutes=10)
_RANGES_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")


def _uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def parse_page_ranges(raw: str | None, pages: int | None) -> str | None:
    """«1-3,5» → нормализованная строка; проверка границ, если число страниц известно."""
    text = re.sub(r"\s+", "", str(raw or ""))
    if not text:
        return None
    if not _RANGES_RE.match(text):
        raise ValidationError("Диапазон страниц: например 1-3,5,8-10.")
    parts = []
    for chunk in text.split(","):
        a, _, b = chunk.partition("-")
        start, end = int(a), int(b or a)
        if start < 1 or end < start:
            raise ValidationError(f"Неверный диапазон «{chunk}».")
        if pages and end > pages:
            raise ValidationError(f"В документе {pages} стр. — диапазон «{chunk}» выходит за его пределы.")
        parts.append(f"{start}-{end}" if end != start else str(start))
    return ",".join(parts)


def build_options(printer: Printer, form, pages: int | None) -> dict:
    """Параметры только из того, что принтер действительно умеет."""
    try:
        copies = int(form.get("copies") or 1)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Количество копий — число.") from exc
    if not 1 <= copies <= MAX_COPIES:
        raise ValidationError(f"Количество копий: от 1 до {MAX_COPIES}.")
    options: dict = {"copies": copies}
    ranges = parse_page_ranges(form.get("page_ranges"), pages)
    if ranges:
        options["page_ranges"] = ranges
    sizes = list(printer.paper_sizes or [])
    media = str(form.get("media") or "").strip()
    if media:
        if media not in sizes:
            raise ValidationError(f"Принтер «{printer.name}» не печатает на формате {media}.")
        options["media"] = media
    elif sizes:
        options["media"] = sizes[0]
    sides = str(form.get("sides") or "one-sided").strip()
    if sides not in SIDES:
        raise ValidationError("Неизвестный режим двусторонней печати.")
    if sides != "one-sided" and not printer.duplex:
        raise ValidationError(f"Принтер «{printer.name}» не печатает с двух сторон.")
    options["sides"] = sides
    return options


@dataclass(frozen=True)
class JobView:
    status: str
    label: str
    tone: str
    hint: str
    can_cancel: bool
    can_retry: bool
    retry_needs_confirm: bool
    can_refresh: bool = False
    stage: int = 0  # этап для шкалы: 1 принято CRM … 5 итог


def via_cups(job: PrintJob) -> bool:
    """Печать через очередь CUPS шлюза (а не напрямую по IPP на принтер)."""
    return bool(job.printer and job.printer.cups_queue)


def via_label(job: PrintJob) -> str:
    return "CUPS" if via_cups(job) else "принтер"


# Состояние задания (присылает шлюз) — отдельно от статуса в «Опоре». «{via}» — CUPS или принтер.
EXTERNAL_LABELS = {
    "queued": "в очереди",
    "held": "задержано",
    "processing": "обрабатывается",
    "stopped": "ждёт: очередь CUPS остановлена",
    "completed": "завершено",
    "failed": "прервано",
    "cancelled": "отменено",
    "unknown": "статус не получен",
}


def external_label(job: PrintJob) -> str:
    return EXTERNAL_LABELS.get(job.external_state or "", "")


def _audit(user_id, job: PrintJob, description: str, action: AuditAction = AuditAction.STATUS_CHANGE) -> None:
    AuditService.log(
        user_id=user_id,
        action=action.value,
        entity_type=EntityType.PRINT_JOB.value,
        entity_id=job.id,
        description=description,
    )


def add_event(job: PrintJob, status: str, message: str = "", actor: str = "system", user_id=None) -> None:
    db.session.add(
        PrintJobEvent(job_id=job.id, status=status, message=(message or "")[:1000], actor=actor, created_by=user_id)
    )


class PrintJobService:
    @staticmethod
    def can_see_all(user: User) -> bool:
        return user.has_permission("print.view_all_jobs")

    @classmethod
    def get_visible(cls, user: User, job_id) -> PrintJob:
        jid = _uuid(job_id)
        job = db.session.get(PrintJob, jid) if jid else None
        if job is None or job.deleted_at is not None:
            raise NotFoundError("Задание не найдено.")
        if job.owner_id != user.id and not cls.can_see_all(user):
            raise NotFoundError("Задание не найдено.")  # не раскрываем существование чужих заданий
        return job

    @staticmethod
    def initial_status(printer: Printer, file: PrintFile | None) -> str:
        if file is not None and file.status in (FILE_UPLOADED, FILE_CONVERTING):
            return JOB_PREPARING
        if not gateway_online(printer.gateway):
            return JOB_WAITING_GATEWAY
        return JOB_QUEUED

    @classmethod
    def create(
        cls,
        user: User,
        *,
        printer: Printer,
        file: PrintFile,
        form,
        source: str,
        idempotency_key: str | None = None,
        retry_of: PrintJob | None = None,
        allow_inactive: bool = False,
    ) -> tuple[PrintJob, bool]:
        """Создаёт задание. Повтор того же ключа (двойной клик, обрыв сети) вернёт уже созданное.

        Возвращает (задание, создано_ли_новое).
        """
        key = re.sub(r"[^A-Za-z0-9-]", "", str(idempotency_key or ""))[:64] or None
        if key:
            existing = db.session.scalar(
                select(PrintJob).where(PrintJob.owner_id == user.id, PrintJob.idempotency_key == key)
            )
            if existing is not None:
                return existing, False
        if printer.deleted_at is not None:
            raise ValidationError("Принтер удалён — выберите другой.")
        if not printer.is_active and not allow_inactive:
            raise ValidationError("Принтер отключён — выберите другой.")
        if file.owner_id != user.id:
            raise NotFoundError("Файл не найден.")
        if file.status == FILE_FAILED:
            raise ValidationError(file.error or "Файл не удалось подготовить к печати.")
        if file.status not in (FILE_UPLOADED, FILE_CONVERTING, FILE_READY):
            raise ValidationError("Файл больше недоступен — загрузите его снова.")
        options = build_options(printer, form, file.pages if file.status == FILE_READY else None)
        status = cls.initial_status(printer, file)
        job = PrintJob(
            owner_id=user.id,
            printer_id=printer.id,
            gateway_id=printer.gateway_id,
            file_id=file.id,
            source=source,
            source_attachment_id=file.source_attachment_id,
            title=file.original_name[:500],
            options=options,
            copies=options["copies"],
            pages=file.pages,
            status=status,
            idempotency_key=key,
            retry_of_id=retry_of.id if retry_of else None,
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(job)
        db.session.flush()
        add_event(job, status, "Задание создано" + (" (повтор)" if retry_of else ""), "user", user.id)
        _audit(user.id, job, f"Печать «{job.title}» на «{printer.name}»: {options['copies']} коп.", AuditAction.CREATE)
        # Пока задание живо, файл не должен истечь.
        file.expires_at = max(as_utc_aware(file.expires_at) or utcnow(), utcnow() + timedelta(hours=24))
        db.session.commit()
        return job, True

    @classmethod
    def cancel(cls, user: User, job_id) -> PrintJob:
        job = cls.get_visible(user, job_id)
        if job.status in JOB_FINAL:
            raise ValidationError("Задание уже завершено.")
        if job.acked_at is not None:
            raise ValidationError(
                "Шлюз уже получил задание и мог отправить его на принтер. Отменить можно только на самом принтере."
            )
        # Условное обновление: если шлюз успел подтвердить получение, отмена не пройдёт.
        changed = db.session.execute(
            update(PrintJob)
            .where(
                PrintJob.id == job.id,
                PrintJob.acked_at.is_(None),
                PrintJob.status.in_((JOB_PREPARING, JOB_QUEUED, JOB_WAITING_GATEWAY, JOB_DISPATCHED)),
            )
            .values(
                status=JOB_CANCELLED,
                finished_at=utcnow(),
                lease_token_hash=None,
                lease_until=None,
                updated_at=utcnow(),
                updated_by=user.id,
            )
            .execution_options(synchronize_session=False)
        ).rowcount
        if not changed:
            db.session.rollback()
            raise ValidationError("Задание уже передано на принтер — отменить его нельзя.")
        db.session.refresh(job)
        add_event(job, JOB_CANCELLED, "Отменено пользователем", "user", user.id)
        _audit(user.id, job, f"Отменено задание печати «{job.title}»")
        db.session.commit()
        return job

    @classmethod
    def view(cls, job: PrintJob, now: datetime | None = None) -> JobView:
        now = now or utcnow()
        status = job.status
        label = STATUS_LABELS.get(status, status)
        hint = ""
        silent = False
        if status == JOB_WAITING_GATEWAY:
            gateway = job.printer.gateway if job.printer else None
            hint = (
                f"Шлюз «{gateway.name}» не на связи — задание уйдёт, когда он подключится."
                if gateway
                else "Принтер не привязан к шлюзу печати."
            )
        elif status == JOB_DISPATCHED and job.acked_at is None:
            hint = "Шлюз забирает задание."
        elif status in (JOB_DISPATCHED, JOB_PRINTING):
            last = as_utc_aware(job.external_state_at or job.printing_at or job.acked_at)
            external = external_label(job)
            accepted = "Принято CUPS" if via_cups(job) else "Принято принтером"
            if job.external_job_id:
                label = f"{accepted} · {external}" if external else accepted
            if last and now - last > SILENT_AFTER:
                silent = True
                hint = (
                    f"Задание № {job.external_job_id} принято ({via_label(job)}), но шлюз давно не сообщал о нём. "
                    "Нажмите «Обновить статус» — повторной печати не будет."
                    if job.external_job_id
                    else "Шлюз давно не сообщал о задании — проверьте принтер, прежде чем повторять."
                )
            elif status == JOB_DISPATCHED:
                hint = "Шлюз получил задание и отправляет его на печать."
            elif job.external_state == "stopped":
                hint = f"Очередь CUPS остановлена — задание {job.external_job_id} ждёт. {job.external_message or ''}".strip()
            else:
                hint = f"Задание № {job.external_job_id or '—'} ({via_label(job)}): {external or 'принято'}."
        elif status == JOB_COMPLETED:
            hint = (
                f"{'CUPS' if via_cups(job) else 'Принтер'} сообщил о завершении задания. "
                "Физический выход листа это не подтверждает."
                if job.external_job_id
                else "Принтер сообщил о завершении задания."
            )
        elif status == JOB_FAILED:
            hint = job.error or "Причина не указана."
        elif status == JOB_UNCONFIRMED:
            hint = (
                f"Задание № {job.external_job_id or '—'} принято ({via_label(job)}), но итог подтвердить не удалось"
                f"{': ' + job.external_message if job.external_message else '.'} Это не ошибка печати — "
                "проверьте лоток или нажмите «Обновить статус»."
            )
        can_cancel = status in (JOB_PREPARING, JOB_QUEUED, JOB_WAITING_GATEWAY) or (
            status == JOB_DISPATCHED and job.acked_at is None
        )
        can_retry = status in (JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED) or silent
        # Подтверждение нужно, если печать могла пройти (шлюз получил задание).
        needs_confirm = silent or status == JOB_UNCONFIRMED or (status == JOB_FAILED and job.acked_at is not None)
        can_refresh = bool(job.external_job_id) and status in (JOB_PRINTING, JOB_UNCONFIRMED, JOB_DISPATCHED)
        if status in (JOB_PREPARING, JOB_QUEUED, JOB_WAITING_GATEWAY):
            stage = 1
        elif status == JOB_DISPATCHED and not job.external_job_id:
            stage = 2
        elif status in (JOB_DISPATCHED, JOB_PRINTING) and job.external_state in (None, "queued", "held", "stopped", "unknown"):
            stage = 3
        elif status == JOB_PRINTING:
            stage = 4
        else:
            stage = 5
        return JobView(
            status, label, STATUS_TONES.get(status, "muted"), hint, can_cancel, can_retry, needs_confirm, can_refresh, stage
        )

    @classmethod
    def list(
        cls,
        user: User,
        *,
        status: str | None = None,
        owner_id=None,
        printer_id=None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 200,
    ) -> list[PrintJob]:
        stmt = select(PrintJob).where(PrintJob.active_filter())
        if not cls.can_see_all(user):
            stmt = stmt.where(PrintJob.owner_id == user.id)
        elif _uuid(owner_id):
            stmt = stmt.where(PrintJob.owner_id == _uuid(owner_id))
        if status == "active":
            stmt = stmt.where(PrintJob.status.in_(JOB_ACTIVE))
        elif status in JOB_STATUSES:
            stmt = stmt.where(PrintJob.status == status)
        if _uuid(printer_id):
            stmt = stmt.where(PrintJob.printer_id == _uuid(printer_id))
        if date_from:
            stmt = stmt.where(PrintJob.created_at >= date_from)
        if date_to:
            stmt = stmt.where(PrintJob.created_at < date_to)
        return list(db.session.scalars(stmt.order_by(PrintJob.created_at.desc()).limit(limit)))

    @staticmethod
    def events(job: PrintJob) -> list[PrintJobEvent]:
        return list(
            db.session.scalars(
                select(PrintJobEvent).where(PrintJobEvent.job_id == job.id).order_by(PrintJobEvent.created_at)
            )
        )

    # —— Фоновые переходы (print-worker и опрос шлюза) ——
    @staticmethod
    def promote_prepared() -> int:
        """preparing → queued/waiting, когда файл готов; → failed, если подготовка не удалась."""
        jobs = db.session.scalars(select(PrintJob).where(PrintJob.status == JOB_PREPARING)).all()
        changed = 0
        for job in jobs:
            file = job.file
            if file is None:
                job.status = JOB_FAILED
                job.error = "Файл задания удалён."
            elif file.status == FILE_READY:
                job.pages = file.pages
                ranges = (job.options or {}).get("page_ranges")
                try:
                    parse_page_ranges(ranges, file.pages)
                except ValidationError as exc:
                    job.status = JOB_FAILED
                    job.error = str(exc)
                    job.finished_at = utcnow()
                    add_event(job, JOB_FAILED, job.error)
                    changed += 1
                    continue
                job.status = JOB_QUEUED if gateway_online(job.printer.gateway) else JOB_WAITING_GATEWAY
            elif file.status == FILE_FAILED:
                job.status = JOB_FAILED
                job.error = file.error or "Файл не удалось подготовить к печати."
                job.error_code = "conversion"
                job.finished_at = utcnow()
            else:
                continue
            add_event(job, job.status, job.error or "Документ подготовлен")
            changed += 1
        if changed:
            db.session.commit()
        return changed

    @staticmethod
    def sync_gateway_waiting() -> int:
        """queued ↔ waiting_for_gateway по фактическому состоянию шлюза."""
        jobs = db.session.scalars(select(PrintJob).where(PrintJob.status.in_(JOB_UNCLAIMED))).all()
        changed = 0
        for job in jobs:
            online = gateway_online(job.printer.gateway) if job.printer else False
            target = JOB_QUEUED if online else JOB_WAITING_GATEWAY
            if job.printer and job.gateway_id != job.printer.gateway_id:
                job.gateway_id = job.printer.gateway_id  # принтер перепривязали к другому шлюзу
            if job.status != target:
                job.status = target
                add_event(job, target, "Шлюз на связи" if online else "Шлюз печати не на связи")
                changed += 1
        if changed or jobs:
            db.session.commit()
        return changed

    @staticmethod
    def release_expired_leases(now: datetime | None = None) -> int:
        """Шлюз взял задание, но не подтвердил получение — возвращаем в очередь.

        До подтверждения шлюз ничего не печатает, поэтому повторная выдача безопасна.
        """
        now = now or utcnow()
        jobs = db.session.scalars(
            select(PrintJob).where(
                PrintJob.status == JOB_DISPATCHED,
                PrintJob.acked_at.is_(None),
                or_(PrintJob.lease_until.is_(None), PrintJob.lease_until < now),
            )
        ).all()
        for job in jobs:
            job.status = JOB_QUEUED
            job.lease_token_hash = None
            job.lease_until = None
            add_event(job, JOB_QUEUED, "Шлюз не подтвердил получение — задание возвращено в очередь")
        if jobs:
            db.session.commit()
        return len(jobs)


def recent_for_file(file: PrintFile) -> list[PrintJob]:
    return list(
        db.session.scalars(select(PrintJob).where(PrintJob.file_id == file.id).order_by(PrintJob.created_at.desc()))
    )
