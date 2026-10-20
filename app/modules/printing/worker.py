"""Фоновый обработчик Print Hub (сайдкар print-worker).

Один цикл: подготовить загруженные файлы → перевести готовые задания в очередь →
вернуть в очередь задания, которые шлюз взял и не подтвердил → синхронизировать
ожидание шлюза → просрочить команды → удалить просроченные временные файлы.
Состояние целиком в БД, поэтому перезапуск контейнера ничего не теряет.
"""

from __future__ import annotations

import html
import os
import time
import uuid
from pathlib import Path

from flask import current_app

from app.core.upload_utils import resolve_storage_path
from app.extensions import db
from app.models.auth.user import User
from app.models.base import format_local_dt, utcnow
from app.models.printing.print_hub import FILE_KIND_UPLOAD, FILE_UPLOADED, SOURCE_TEST, Printer, PrintFile
from app.modules.printing import converter
from app.modules.printing.catalog import CONNECTION_LABELS, printer_location
from app.modules.printing.files import PRINT_PREFIX, PrintFileService
from app.modules.printing.gateways import GatewayService
from app.modules.printing.jobs import PrintJobService

HEARTBEAT_FILE = Path(os.getenv("PRINT_WORKER_HEARTBEAT", "/tmp/opora-print-worker.alive"))


def run_once() -> dict:
    stats = {"converted": 0}
    for file_id in PrintFileService.pending_ids(limit=5):
        if PrintFileService.claim_and_prepare(file_id):
            stats["converted"] += 1
    stats["stuck"] = PrintFileService.recover_stuck()
    stats["promoted"] = PrintJobService.promote_prepared()
    stats["released"] = PrintJobService.release_expired_leases()
    stats["waiting"] = PrintJobService.sync_gateway_waiting()
    stats["commands_expired"] = GatewayService.expire_commands()
    stats["cleaned"] = PrintFileService.cleanup_expired()
    return stats


def run_loop(interval: float = 3.0) -> None:  # pragma: no cover — бесконечный цикл сайдкара
    log = current_app.logger
    log.info("print-worker: старт, soffice=%s", converter.soffice_available(current_app.config["PRINT_SOFFICE_BIN"]))
    while True:
        try:
            stats = run_once()
            if any(stats.values()):
                log.info("print-worker: %s", stats)
        except Exception:  # noqa: BLE001 — цикл не должен падать из-за одного сбоя
            db.session.rollback()
            log.exception("print-worker: ошибка цикла")
        finally:
            db.session.remove()
        try:
            HEARTBEAT_FILE.write_text(str(int(time.time())))
        except OSError:
            pass
        time.sleep(interval)


def heartbeat_ok(max_age: int = 60) -> bool:
    try:
        return time.time() - int(HEARTBEAT_FILE.read_text().strip()) <= max_age
    except (OSError, ValueError):
        return False


def create_test_job(user: User, printer: Printer, idempotency_key: str | None = None):
    """Тестовая страница: PDF создаёт сервер, печатает реальный шлюз."""
    if printer.deleted_at is not None:
        raise ValueError("printer deleted")
    file_id = uuid.uuid4()
    key = f"{PRINT_PREFIX}uploads/{user.id}/{file_id}_test-page.pdf"
    path = resolve_storage_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        ("Принтер", printer.name),
        ("Модель", " ".join(filter(None, [printer.manufacturer, printer.model])) or "—"),
        ("Расположение", printer_location(printer)),
        ("Подключение", CONNECTION_LABELS.get(printer.connection_type, printer.connection_type)),
        ("Шлюз", printer.gateway.name if printer.gateway else "—"),
        ("Отправил", user.full_name),
        ("Время", format_local_dt(utcnow())),
    ]
    table = "".join(
        f"<tr><td style='color:#666;padding:4px 16px 4px 0'>{html.escape(k)}</td>"
        f"<td style='padding:4px 0'><b>{html.escape(str(v))}</b></td></tr>"
        for k, v in rows
    )
    converter.write_story_pdf(
        "<h1 style='font-family:sans-serif'>Опора · тестовая страница</h1>"
        "<p style='font-family:sans-serif'>Если вы держите этот лист, путь «Опора → шлюз → принтер» работает.</p>"
        f"<table style='font-family:sans-serif;font-size:11pt'>{table}</table>",
        path,
    )
    item = PrintFile(
        id=file_id,
        owner_id=user.id,
        kind=FILE_KIND_UPLOAD,
        original_name=f"Тестовая страница — {printer.name}"[:490] + ".pdf",
        original_storage_key=key,
        original_mime="application/pdf",
        original_size=path.stat().st_size,
        status=FILE_UPLOADED,
        expires_at=utcnow() + PrintFileService.ttl(),
        decision=None,  # служебный файл: вопрос «сохранить?» не задаём
        created_by=user.id,
        updated_by=user.id,
    )
    db.session.add(item)
    db.session.commit()
    # Тестовый PDF маленький и создан сервером — готовим сразу, без ожидания воркера.
    PrintFileService.claim_and_prepare(item.id)
    db.session.refresh(item)
    return PrintJobService.create(
        user,
        printer=printer,
        file=item,
        form={"copies": 1},
        source=SOURCE_TEST,
        idempotency_key=idempotency_key,
        allow_inactive=True,  # тест — до включения принтера в каталог
    )
