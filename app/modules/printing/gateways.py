"""Шлюзы печати: регистрация, аутентификация, выдача заданий и приём статусов.

Протокол (только исходящие HTTPS-запросы шлюза):
1. Администратор создаёт шлюз → одноразовый токен регистрации (24 ч), в БД — SHA-256.
2. Шлюз обменивает токен на собственный секрет (POST /register); токен гасится.
3. Каждый запрос: «Authorization: Bearer <gateway_id>.<секрет>».
4. POST /poll — пульс шлюза + выдача заданий и команд. Задание закрепляется за шлюзом
   атомарно (UPDATE … WHERE status IN (queued, waiting)), с арендой и токеном аренды.
5. POST /jobs/<id>/ack — подтверждение получения. Только после ack шлюз печатает;
   после ack сервер никогда не выдаёт задание повторно сам.
6. GET /jobs/<id>/file — PDF задания (только своему шлюзу и только после ack).
7. POST /jobs/<id>/status — printing / completed / failed.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.base import as_utc_aware, utcnow
from app.models.enums import AuditAction, EntityType
from app.models.printing.print_hub import (
    CMD_CLAIMED,
    CMD_DISCOVER,
    CMD_JOB_STATUS,
    CMD_LOGS,
    CMD_DONE,
    CMD_EXPIRED,
    CMD_FAILED,
    CMD_PENDING,
    CMD_PROBE,
    FILE_READY,
    JOB_COMPLETED,
    JOB_CANCELLED,
    JOB_DISPATCHED,
    JOB_FAILED,
    JOB_PRINTING,
    JOB_QUEUED,
    JOB_UNCONFIRMED,
    JOB_WAITING_GATEWAY,
    PrintGateway,
    PrintGatewayCommand,
    Printer,
    PrintJob,
)
from app.modules.printing.catalog import printer_networks
from app.modules.printing.jobs import add_event

REGISTRATION_TTL = timedelta(hours=24)
LEASE_TTL = timedelta(minutes=2)
COMMAND_TTL = timedelta(minutes=10)
MAX_JOBS_PER_POLL = 5
TOKEN_PREFIX_REG = "oprreg_"
TOKEN_PREFIX_GW = "oprgw_"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clip(value, length: int) -> str | None:
    text = str(value or "").strip()
    return text[:length] or None


class GatewayAuthError(Exception):
    """Шлюз не аутентифицирован или отозван."""


class GatewayService:
    # —— Администрирование ——
    @staticmethod
    def list() -> list[PrintGateway]:
        return list(
            db.session.scalars(
                select(PrintGateway).where(PrintGateway.active_filter()).order_by(PrintGateway.created_at)
            )
        )

    @staticmethod
    def get(gateway_id) -> PrintGateway:
        try:
            gid = uuid.UUID(str(gateway_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Шлюз не найден.") from exc
        gateway = db.session.get(PrintGateway, gid)
        if gateway is None or gateway.deleted_at is not None:
            raise NotFoundError("Шлюз не найден.")
        return gateway

    @staticmethod
    def _new_registration(gateway: PrintGateway) -> str:
        token = TOKEN_PREFIX_REG + secrets.token_urlsafe(32)
        gateway.registration_token_hash = _hash(token)
        gateway.registration_expires_at = utcnow() + REGISTRATION_TTL
        return token

    @classmethod
    def create(cls, user_id: uuid.UUID, name: str, note: str | None = None) -> tuple[PrintGateway, str]:
        name = str(name or "").strip()[:200]
        if not name:
            raise ValidationError("Название шлюза обязательно, например «Шлюз 2 этаж».")
        gateway = PrintGateway(name=name, note=_clip(note, 2000), created_by=user_id, updated_by=user_id)
        token = cls._new_registration(gateway)
        db.session.add(gateway)
        db.session.flush()
        AuditService.log(
            user_id=user_id,
            action=AuditAction.CREATE.value,
            entity_type=EntityType.PRINT_GATEWAY.value,
            entity_id=gateway.id,
            description=f"Создан шлюз печати «{name}» (выдан токен регистрации)",
        )
        db.session.commit()
        return gateway, token

    @classmethod
    def reissue_token(cls, user_id: uuid.UUID, gateway_id) -> tuple[PrintGateway, str]:
        """Новый токен для переустановки. Текущий секрет действует до новой регистрации."""
        gateway = cls.get(gateway_id)
        if gateway.revoked_at is not None:
            raise ValidationError("Шлюз отозван — создайте новый.")
        token = cls._new_registration(gateway)
        gateway.updated_by = user_id
        AuditService.log(
            user_id=user_id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.PRINT_GATEWAY.value,
            entity_id=gateway.id,
            description=f"Выдан новый токен регистрации шлюза «{gateway.name}»",
        )
        db.session.commit()
        return gateway, token

    @classmethod
    def revoke(cls, user_id: uuid.UUID, gateway_id) -> PrintGateway:
        gateway = cls.get(gateway_id)
        gateway.revoked_at = utcnow()
        gateway.secret_hash = None
        gateway.registration_token_hash = None
        gateway.registration_expires_at = None
        gateway.updated_by = user_id
        # Задания, которые шлюз ещё не получил, возвращаем ожидать (принтер можно перепривязать).
        jobs = db.session.scalars(
            select(PrintJob).where(
                PrintJob.gateway_id == gateway.id, PrintJob.status == JOB_DISPATCHED, PrintJob.acked_at.is_(None)
            )
        ).all()
        for job in jobs:
            job.status = JOB_WAITING_GATEWAY
            job.lease_token_hash = None
            job.lease_until = None
            add_event(job, JOB_WAITING_GATEWAY, "Шлюз отозван администратором")
        AuditService.log(
            user_id=user_id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.PRINT_GATEWAY.value,
            entity_id=gateway.id,
            description=f"Отозван доступ шлюза печати «{gateway.name}»",
        )
        db.session.commit()
        return gateway

    @classmethod
    def request_discover(cls, user_id: uuid.UUID, gateway_id) -> PrintGatewayCommand:
        gateway = cls.get(gateway_id)
        if gateway.revoked_at is not None:
            raise ValidationError("Шлюз отозван.")
        command = PrintGatewayCommand(
            gateway_id=gateway.id, kind=CMD_DISCOVER, status=CMD_PENDING, payload={}, created_by=user_id
        )
        db.session.add(command)
        db.session.commit()
        return command

    # —— Протокол шлюза ——
    @classmethod
    def register(cls, token: str, info: dict, ip: str | None) -> tuple[PrintGateway, str]:
        token = str(token or "").strip()
        if not token.startswith(TOKEN_PREFIX_REG) or len(token) > 200:
            raise GatewayAuthError("Неверный токен регистрации.")
        gateway = db.session.scalar(
            select(PrintGateway).where(
                PrintGateway.registration_token_hash == _hash(token), PrintGateway.active_filter()
            )
        )
        if gateway is None or gateway.revoked_at is not None:
            raise GatewayAuthError("Неверный токен регистрации.")
        expires = as_utc_aware(gateway.registration_expires_at)
        if expires is None or expires < utcnow():
            raise GatewayAuthError("Срок токена регистрации истёк — выпустите новый в «Опоре».")
        secret = TOKEN_PREFIX_GW + secrets.token_urlsafe(48)
        gateway.secret_hash = _hash(secret)
        gateway.registration_token_hash = None  # одноразовый
        gateway.registration_expires_at = None
        gateway.registered_at = utcnow()
        cls._touch(gateway, info, ip)
        AuditService.log(
            user_id=None,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.PRINT_GATEWAY.value,
            entity_id=gateway.id,
            description=f"Шлюз печати «{gateway.name}» зарегистрирован ({gateway.hostname or 'без имени'})",
            ip_address=ip,
        )
        db.session.commit()
        return gateway, secret

    @staticmethod
    def authenticate(header: str | None) -> PrintGateway:
        raw = str(header or "")
        if not raw.startswith("Bearer "):
            raise GatewayAuthError("Нет учётных данных шлюза.")
        gateway_part, _, secret = raw[len("Bearer "):].strip().partition(".")
        try:
            gateway_id = uuid.UUID(gateway_part)
        except ValueError as exc:
            raise GatewayAuthError("Неверные учётные данные шлюза.") from exc
        gateway = db.session.get(PrintGateway, gateway_id)
        if (
            gateway is None
            or gateway.deleted_at is not None
            or gateway.revoked_at is not None
            or not gateway.secret_hash
            or not hmac.compare_digest(gateway.secret_hash, _hash(secret))
        ):
            raise GatewayAuthError("Неверные учётные данные шлюза.")
        return gateway

    @staticmethod
    def _touch(gateway: PrintGateway, info: dict, ip: str | None) -> None:
        gateway.last_seen_at = utcnow()
        gateway.last_ip = _clip(ip, 64)
        if info:
            gateway.agent_version = _clip(info.get("version"), 50) or gateway.agent_version
            gateway.hostname = _clip(info.get("hostname"), 255) or gateway.hostname
            gateway.platform = _clip(info.get("platform"), 120) or gateway.platform
            backends = info.get("backends")
            if isinstance(backends, list):
                gateway.backends = [str(b)[:30] for b in backends[:10]]
            queues = info.get("queues")
            if isinstance(queues, list):
                gateway.reported_queues = [
                    {
                        "name": str(q.get("name", ""))[:127],
                        "state": str(q.get("state", ""))[:40],
                        "device": str(q.get("device", ""))[:40],
                    }
                    for q in queues[:100]
                    if isinstance(q, dict) and q.get("name")
                ]
            error = info.get("last_error")
            if error:
                gateway.last_error = redact(error)[:2000]
                gateway.last_error_at = utcnow()
            diag = _sanitize_diag(info.get("diag"))
            if diag:
                gateway.diagnostics = {**(gateway.diagnostics or {}), **diag}

    @classmethod
    def poll(cls, gateway: PrintGateway, info: dict, ip: str | None) -> dict:
        cls._touch(gateway, info, ip)
        # Шлюз снова на связи — его ожидавшие задания становятся в очередь.
        db.session.execute(
            update(PrintJob)
            .where(PrintJob.gateway_id == gateway.id, PrintJob.status == JOB_WAITING_GATEWAY)
            .values(status=JOB_QUEUED, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        db.session.commit()
        return {
            "jobs": cls._claim_jobs(gateway),
            "commands": cls._claim_commands(gateway),
            "poll_interval": 5,
            # Единая политика сетей принтеров: шлюз проверяет адреса по тому же списку, что и сервер.
            "allowed_networks": [str(net) for net in printer_networks()],
        }

    @classmethod
    def _claim_jobs(cls, gateway: PrintGateway) -> list[dict]:
        candidates = db.session.scalars(
            select(PrintJob.id)
            .join(Printer, Printer.id == PrintJob.printer_id)
            .where(
                PrintJob.status.in_((JOB_QUEUED, JOB_WAITING_GATEWAY)),
                Printer.gateway_id == gateway.id,
                Printer.active_filter(),
            )
            .order_by(PrintJob.created_at)
            .limit(MAX_JOBS_PER_POLL)
            .with_for_update(skip_locked=True, of=PrintJob)
        ).all()
        claimed: list[dict] = []
        for job_id in candidates:
            lease_token = secrets.token_urlsafe(24)
            now = utcnow()
            # Сравнение-и-замена: два параллельных опроса не получат одно задание.
            won = db.session.execute(
                update(PrintJob)
                .where(PrintJob.id == job_id, PrintJob.status.in_((JOB_QUEUED, JOB_WAITING_GATEWAY)))
                .values(
                    status=JOB_DISPATCHED,
                    gateway_id=gateway.id,
                    lease_token_hash=_hash(lease_token),
                    lease_until=now + LEASE_TTL,
                    dispatched_at=now,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            ).rowcount
            if not won:
                continue
            job = db.session.get(PrintJob, job_id)
            db.session.refresh(job)
            file = job.file
            if file is None or file.status != FILE_READY or not file.pdf_storage_key:
                job.status = JOB_FAILED
                job.error = "Файл задания недоступен."
                job.finished_at = now
                add_event(job, JOB_FAILED, job.error)
                continue
            add_event(job, JOB_DISPATCHED, f"Передано шлюзу «{gateway.name}»", "gateway")
            claimed.append(cls._job_payload(job, lease_token))
        db.session.commit()
        return claimed

    @staticmethod
    def printer_payload(printer: Printer) -> dict:
        """Только то, что нужно шлюзу для подключения. Не уходит во frontend."""
        return {
            "id": str(printer.id),
            "name": printer.name,
            "connection_type": printer.connection_type,
            "host": printer.host,
            "port": printer.port,
            "resource_path": printer.resource_path,
            "use_tls": bool(printer.use_tls),
            "cups_queue": printer.cups_queue,
        }

    @classmethod
    def _job_payload(cls, job: PrintJob, lease_token: str) -> dict:
        return {
            "id": str(job.id),
            "lease_token": lease_token,
            "title": job.title,
            "printer": cls.printer_payload(job.printer),
            "options": job.options or {},
            "file": {"sha256": job.file.pdf_sha256, "size": job.file.pdf_size, "pages": job.file.pages},
        }

    @staticmethod
    def _claim_commands(gateway: PrintGateway) -> list[dict]:
        rows = db.session.scalars(
            select(PrintGatewayCommand)
            .where(PrintGatewayCommand.gateway_id == gateway.id, PrintGatewayCommand.status == CMD_PENDING)
            .order_by(PrintGatewayCommand.created_at)
            .limit(10)
        ).all()
        out = []
        for command in rows:
            command.status = CMD_CLAIMED
            command.claimed_at = utcnow()
            item = {"id": str(command.id), "kind": command.kind}
            if command.kind == CMD_PROBE:
                printer = db.session.get(Printer, command.printer_id) if command.printer_id else None
                if printer is None or printer.deleted_at is not None or printer.gateway_id != gateway.id:
                    command.status = CMD_FAILED
                    command.result = {"error": "Принтер больше не привязан к этому шлюзу."}
                    continue
                item["printer"] = GatewayService.printer_payload(printer)
            elif command.kind == CMD_LOGS:
                item["payload"] = command.payload or {}
            elif command.kind == CMD_JOB_STATUS:
                job = db.session.get(PrintJob, uuid.UUID(str((command.payload or {}).get("job_id"))))
                if job is None or job.gateway_id != gateway.id or job.printer is None:
                    command.status = CMD_FAILED
                    command.result = {"error": "Задание не относится к этому шлюзу."}
                    continue
                item["payload"] = {
                    "job_id": str(job.id),
                    "external_job_id": job.external_job_id,
                    "printer": GatewayService.printer_payload(job.printer),
                }
            out.append(item)
        db.session.commit()
        return out

    @staticmethod
    def _own_job(gateway: PrintGateway, job_id) -> PrintJob:
        try:
            jid = uuid.UUID(str(job_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Задание не найдено.") from exc
        job = db.session.get(PrintJob, jid)
        # Чужое задание неотличимо от несуществующего.
        if job is None or job.gateway_id != gateway.id or job.deleted_at is not None:
            raise NotFoundError("Задание не найдено.")
        return job

    @classmethod
    def ack(cls, gateway: PrintGateway, job_id, lease_token: str) -> PrintJob:
        job = cls._own_job(gateway, job_id)
        if job.acked_at is not None and job.status in (JOB_DISPATCHED, JOB_PRINTING):
            return job  # повтор после обрыва сети — идемпотентно
        token_hash = _hash(str(lease_token or ""))
        now = utcnow()
        won = db.session.execute(
            update(PrintJob)
            .where(
                PrintJob.id == job.id,
                PrintJob.status == JOB_DISPATCHED,
                PrintJob.acked_at.is_(None),
                PrintJob.lease_token_hash == token_hash,
                PrintJob.lease_until >= now,
            )
            .values(acked_at=now, lease_until=None, updated_at=now)
            .execution_options(synchronize_session=False)
        ).rowcount
        if not won:
            db.session.rollback()
            raise ValidationError("Аренда задания истекла или задание отменено — не печатать.")
        db.session.refresh(job)
        add_event(job, JOB_DISPATCHED, "Шлюз подтвердил получение", "gateway")
        db.session.commit()
        return job

    @classmethod
    def file_for(cls, gateway: PrintGateway, job_id):
        job = cls._own_job(gateway, job_id)
        if job.acked_at is None or job.status not in (JOB_DISPATCHED, JOB_PRINTING):
            raise NotFoundError("Задание не найдено.")
        from app.modules.printing.files import PrintFileService

        return job, PrintFileService.pdf_path(job.file)

    # Переходы по отчётам шлюза. «unconfirmed» не окончателен: ручная проверка или
    # поздний ответ CUPS может уточнить итог. Повтор того же отчёта — идемпотентен.
    REPORT_TRANSITIONS = {
        JOB_DISPATCHED: {JOB_PRINTING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED},
        JOB_PRINTING: {JOB_PRINTING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED},
        JOB_UNCONFIRMED: {JOB_PRINTING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED},
    }
    EXTERNAL_STATES = {"queued", "held", "processing", "stopped", "completed", "failed", "cancelled", "unknown"}

    @classmethod
    def report(
        cls,
        gateway: PrintGateway,
        job_id,
        status: str,
        message: str = "",
        external_id=None,
        code=None,
        external_state=None,
    ) -> PrintJob:
        job = cls._own_job(gateway, job_id)
        if job.acked_at is None:
            raise ValidationError("Сначала подтвердите получение задания.")
        message = redact(message or "")[:1000]
        if job.status in (JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED) and status == job.status:
            return job  # повтор отчёта после обрыва связи
        if status not in cls.REPORT_TRANSITIONS.get(job.status, set()):
            raise ValidationError(f"Переход {job.status} → {status} недопустим.")
        now = utcnow()
        changed = job.status != status
        state_changed = False
        job.status = status
        if external_id:
            job.external_job_id = str(external_id)[:100]
        state = str(external_state or "").strip()
        if state in cls.EXTERNAL_STATES and state != job.external_state:
            job.external_state = state
            state_changed = True
        if state in cls.EXTERNAL_STATES:
            job.external_state_at = now
            job.external_message = message[:500] or None
        if status == JOB_PRINTING and job.printing_at is None:
            job.printing_at = now
        if status in (JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED):
            job.finished_at = now
        if status == JOB_FAILED:
            job.error = message or "Принтер сообщил об ошибке."
            job.error_code = _clip(code, 50)
        elif status == JOB_UNCONFIRMED:
            job.error = None  # не ошибка печати: итог просто не подтверждён
            job.error_code = _clip(code, 50)
        else:
            job.error = None
            job.error_code = None
        if changed or state_changed or message:
            add_event(job, status, message, "gateway")
        db.session.commit()
        return job

    @classmethod
    def command_result(cls, gateway: PrintGateway, command_id, ok: bool, result: dict) -> PrintGatewayCommand:
        try:
            cid = uuid.UUID(str(command_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Команда не найдена.") from exc
        command = db.session.get(PrintGatewayCommand, cid)
        if command is None or command.gateway_id != gateway.id:
            raise NotFoundError("Команда не найдена.")
        if command.status not in (CMD_CLAIMED, CMD_PENDING):
            return command
        result = result if isinstance(result, dict) else {}
        command.status = CMD_DONE if ok else CMD_FAILED
        command.finished_at = utcnow()
        command.result = _sanitize_result(result)
        if command.kind == CMD_PROBE and command.printer_id:
            printer = db.session.get(Printer, command.printer_id)
            if printer is not None and printer.gateway_id == gateway.id:
                apply_probe(printer, ok, command.result)
        if command.kind == CMD_DISCOVER and ok and isinstance(result.get("queues"), list):
            cls._touch(gateway, {"queues": result["queues"]}, gateway.last_ip)
        db.session.commit()
        return command

    # —— диагностика по запросу администратора ——
    LOG_LEVELS = ("INFO", "WARNING", "ERROR")
    LOG_SOURCES = ("gateway", "cups", "systemd")

    @classmethod
    def request_logs(cls, user_id: uuid.UUID, gateway_id, lines=200, levels=None, sources=None) -> PrintGatewayCommand:
        """Журналы шлюза. Параметры — только из белого списка: путей и команд нет."""
        gateway = cls.get(gateway_id)
        if gateway.revoked_at is not None or not gateway.registered_at:
            raise ValidationError("Шлюз не зарегистрирован или отозван.")
        try:
            lines = max(1, min(int(lines or 200), 500))
        except (TypeError, ValueError):
            lines = 200
        levels = [lvl for lvl in (levels or cls.LOG_LEVELS) if lvl in cls.LOG_LEVELS] or list(cls.LOG_LEVELS)
        sources = [src for src in (sources or ("gateway", "cups")) if src in cls.LOG_SOURCES] or ["gateway"]
        command = PrintGatewayCommand(
            gateway_id=gateway.id,
            kind=CMD_LOGS,
            status=CMD_PENDING,
            payload={"lines": lines, "levels": levels, "sources": sources},
            created_by=user_id,
        )
        db.session.add(command)
        db.session.commit()
        return command

    @classmethod
    def request_job_refresh(cls, user_id: uuid.UUID, job: PrintJob) -> PrintGatewayCommand:
        """Перепроверить статус уже отправленного задания. Никогда не печатает повторно."""
        if not job.external_job_id or job.acked_at is None or job.gateway_id is None:
            raise ValidationError("Задание ещё не принято CUPS — проверять нечего.")
        if job.status not in (JOB_PRINTING, JOB_UNCONFIRMED, JOB_DISPATCHED):
            raise ValidationError("Итог задания уже известен.")
        existing = db.session.scalar(
            select(PrintGatewayCommand).where(
                PrintGatewayCommand.kind == CMD_JOB_STATUS,
                PrintGatewayCommand.status.in_((CMD_PENDING, CMD_CLAIMED)),
                PrintGatewayCommand.gateway_id == job.gateway_id,
            )
        )
        if existing is not None and (existing.payload or {}).get("job_id") == str(job.id):
            return existing
        command = PrintGatewayCommand(
            gateway_id=job.gateway_id,
            kind=CMD_JOB_STATUS,
            status=CMD_PENDING,
            payload={"job_id": str(job.id)},
            created_by=user_id,
        )
        db.session.add(command)
        db.session.commit()
        return command

    @staticmethod
    def get_command(gateway_id, command_id) -> PrintGatewayCommand:
        try:
            cid = uuid.UUID(str(command_id))
            gid = uuid.UUID(str(gateway_id))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("Команда не найдена.") from exc
        command = db.session.get(PrintGatewayCommand, cid)
        if command is None or command.gateway_id != gid:
            raise NotFoundError("Команда не найдена.")
        return command

    @staticmethod
    def expire_commands(now: datetime | None = None) -> int:
        now = now or utcnow()
        rows = db.session.scalars(
            select(PrintGatewayCommand).where(
                PrintGatewayCommand.status.in_((CMD_PENDING, CMD_CLAIMED)),
                PrintGatewayCommand.created_at < now - COMMAND_TTL,
            )
        ).all()
        for command in rows:
            command.status = CMD_EXPIRED
            command.finished_at = now
            if command.kind == CMD_PROBE and command.printer_id:
                printer = db.session.get(Printer, command.printer_id)
                if printer is not None:
                    # Нет ответа шлюза — это «не удалось проверить», а не «принтер недоступен».
                    apply_probe(printer, False, {"error": "Шлюз не выполнил проверку за 10 минут.", "error_code": "timeout"})
        if rows:
            db.session.commit()
        return len(rows)


_SAFE_KEYS = {
    "state",
    "state_message",
    "state_reasons",
    "make_and_model",
    "color_supported",
    "sides_supported",
    "media_supported",
    "document_formats",
    "error",
    "error_code",
    "reachable",
    "method",
    "uri_checked",
    "external_job_id",
}
_SECRET_RE = re.compile(r"(oprgw_|oprreg_)[A-Za-z0-9_\-]+|(Bearer\s+)\S+|(\"secret\"\s*:\s*\")[^\"]*", re.I)


def redact(text) -> str:
    """Вычищает токены шлюзов и заголовки авторизации из текста, пришедшего извне."""
    return _SECRET_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3) or "") + "***", str(text or ""))


def _clean_entry(entry, fields: dict) -> dict | None:
    """Словарь только с разрешёнными полями: строки обрезаются и вычищаются от секретов."""
    if not isinstance(entry, dict):
        return None
    out = {}
    for key, limit in fields.items():
        value = entry.get(key)
        if isinstance(value, bool) or isinstance(value, (int, float)) and limit == 0:
            out[key] = value
        elif value is not None:
            out[key] = redact(value)[:limit] if limit else value
    return out


_CHECK_FIELDS = {"id": 30, "label": 80, "status": 20, "message": 300, "ms": 0}
_LOG_FIELDS = {"ts": 40, "level": 10, "source": 20, "stage": 30, "job": 60, "cups_job": 140, "message": 1000}
_QUEUE_FIELDS = {"name": 127, "state": 40, "device": 40}
CHECK_STATUSES = {"ok", "error", "timeout", "unknown"}


def _sanitize_result(result: dict) -> dict:
    clean: dict = {}
    for key in _SAFE_KEYS:
        if key not in result:
            continue
        value = result[key]
        if isinstance(value, str):
            clean[key] = redact(value)[:500]
        elif isinstance(value, bool) or value is None or isinstance(value, (int, float)):
            clean[key] = value
        elif isinstance(value, list):
            clean[key] = [redact(v)[:200] for v in value[:100] if isinstance(v, str)]
    if isinstance(result.get("queues"), list):
        clean["queues"] = [q for q in (_clean_entry(q, _QUEUE_FIELDS) for q in result["queues"][:100]) if q and q.get("name")]
    if isinstance(result.get("checks"), list):
        checks = []
        for item in result["checks"][:20]:
            row = _clean_entry(item, _CHECK_FIELDS)
            if row and row.get("status") in CHECK_STATUSES:
                checks.append(row)
        clean["checks"] = checks
    if isinstance(result.get("logs"), list):
        logs = []
        for item in result["logs"][-1500:]:
            row = _clean_entry(item, _LOG_FIELDS)
            if row and row.get("level") in ("DEBUG", "INFO", "WARNING", "ERROR"):
                logs.append(row)
        clean["logs"] = logs
    if isinstance(result.get("notes"), list):
        clean["notes"] = [redact(n)[:300] for n in result["notes"][:10] if isinstance(n, str)]
    return clean


def _sanitize_diag(diag) -> dict:
    """Что шлюз сообщает о связи с «Опорой» и CUPS — только известные поля."""
    if not isinstance(diag, dict):
        return {}
    out: dict = {}
    for key in ("api_ok_at", "cups_ok_at"):
        if isinstance(diag.get(key), str):
            out[key] = diag[key][:40]
    api_error = _clean_entry(diag.get("api_error"), {"at": 40, "stage": 30, "message": 300, "job": 60, "status": 0})
    if api_error:
        out["api_error"] = api_error
    cups_error = _clean_entry(diag.get("cups_error"), {"at": 40, "stage": 30, "message": 300})
    if cups_error:
        out["cups_error"] = cups_error
    return out


_MEDIA_MAP = {
    "iso_a4_210x297mm": "A4",
    "iso_a3_297x420mm": "A3",
    "iso_a5_148x210mm": "A5",
    "na_letter_8.5x11in": "Letter",
    "na_legal_8.5x14in": "Legal",
}


QUEUE_STATES = {"idle", "printing", "pending", "stopped", "unavailable", "unknown"}
_UNCERTAIN_CODES = {"timeout", "cups_unknown", "uncertain"}
_CONFIRMED_DOWN = {"offline", "queue_missing", "address", "dns"}


def apply_probe(printer: Printer, ok: bool, result: dict) -> None:
    """Результат «Проверить подключение».

    last_check_ok: True — очередь/принтер ответили (даже если очередь остановлена);
    False — недоступность подтверждена (очереди нет, соединение отклонено);
    None — проверить не удалось (тайм-аут, нет ответа) — это не «отключён».
    """
    printer.last_check_at = utcnow()
    state = str(result.get("state") or "unknown")
    state = {"processing": "printing"}.get(state, state)
    if state not in QUEUE_STATES:
        state = "unknown"
    checks = result.get("checks") or []
    key = next((c for c in checks if c.get("id") == "queue"), None) or next(
        (c for c in checks if c.get("id") == "printer"), None
    )
    code = result.get("error_code")
    if result.get("reachable"):
        printer.last_check_ok = True
    elif (key and key.get("status") in ("timeout", "unknown")) or code in _UNCERTAIN_CODES:
        printer.last_check_ok = None
        state = "unknown"
    elif (key and key.get("status") == "error") or code in _CONFIRMED_DOWN or state == "unavailable":
        printer.last_check_ok = False
        state = "unavailable" if state in ("unknown", "idle") else state
    else:
        printer.last_check_ok = None if checks else bool(ok)
        if not ok and not checks:
            state = "unavailable" if code in _CONFIRMED_DOWN or not code else "unknown"
    printer.last_state = state
    message = result.get("state_message") or result.get("error") or (key or {}).get("message") or ""
    reasons = [r for r in result.get("state_reasons") or [] if isinstance(r, str) and r != "none"]
    if reasons and not message:
        message = ", ".join(reasons[:5])
    printer.last_state_message = str(message)[:500] or None
    printer.diagnostics = {"at": utcnow().isoformat(), "checks": checks, "ok": bool(ok)}
    if ok and (result.get("media_supported") or result.get("make_and_model")):
        media = [_MEDIA_MAP[m] for m in result.get("media_supported") or [] if isinstance(m, str) and m in _MEDIA_MAP]
        sides = [s for s in result.get("sides_supported") or [] if isinstance(s, str)]
        printer.detected = {
            "make_and_model": result.get("make_and_model"),
            "color": result.get("color_supported"),
            "duplex": any(s.startswith("two-sided") for s in sides) if sides else None,
            "paper_sizes": sorted(set(media), key=["A4", "A3", "A5", "Letter", "Legal"].index) if media else None,
            "pdf": "application/pdf" in (result.get("document_formats") or []) if result.get("document_formats") else None,
            "method": result.get("method"),
        }
