"""Интерфейс «Печать»: отправка документов, каталог, очередь, шлюзы."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from pathlib import Path

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.core.decorators import any_permission_required, permission_required
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.auth.user import User
from app.models.base import format_local_dt
from app.models.files.attachment import Attachment
from app.models.printing.print_hub import (
    CMD_CLAIMED,
    CMD_PENDING,
    CMD_PROBE,
    CONNECTION_TYPES,
    JOB_FINAL,
    JOB_STATUSES,
    SOURCE_DOCUMENT,
    SOURCE_UPLOAD,
    CMD_LOGS,
    PrintGatewayCommand,
    PrintJob,
    PrintJobEvent,
)
from app.modules.printing.blueprint import print_bp
from app.modules.printing.catalog import (
    CONNECTION_HINTS,
    CONNECTION_LABELS,
    DEFAULT_PORTS,
    NEEDS_HOST,
    NEEDS_QUEUE,
    PAPER_SIZES,
    DuplicatePrinterError,
    LocationService,
    PrinterService,
    gateway_online,
    gateway_status,
    printer_availability,
    printer_location,
    printer_networks_label,
)
from app.modules.printing.files import PrintFileService, describe_file_status, file_extension_list
from app.modules.printing.gateways import GatewayService
from app.modules.printing.jobs import SIDES, SOURCE_LABELS, STATUS_LABELS, PrintJobService, external_label, via_cups, via_label
from app.modules.printing.permissions import (
    PERM_MANAGE_GATEWAYS,
    PERM_MANAGE_PRINTERS,
    PERM_SUBMIT,
    PERM_VIEW,
    PERM_VIEW_ALL_JOBS,
)
from app.modules.printing.worker import create_test_job
from sqlalchemy import select


def _bad(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


# —— Представления для шаблонов и JSON ——
def printer_card(printer) -> dict:
    availability = printer_availability(printer)
    room = printer.room if printer.room and printer.room.deleted_at is None else None
    return {
        "id": str(printer.id),
        "name": printer.name,
        "model": " ".join(filter(None, [printer.manufacturer, printer.model])),
        "location": printer_location(printer),
        "floor_id": str(room.floor_id) if room else "",
        "room_id": str(room.id) if room else "",
        "connection": CONNECTION_LABELS.get(printer.connection_type, printer.connection_type),
        "color": printer.is_color,
        "duplex": bool(printer.duplex),
        "paper_sizes": list(printer.paper_sizes or []),
        "active": bool(printer.is_active),
        "status": availability.code,
        "status_label": availability.label,
        "status_tone": availability.tone,
        "status_detail": availability.detail,
    }


def _fmt_iso(value) -> str:
    """ISO-время от шлюза → «дд.мм чч:мм:сс» по Москве; некорректное — как есть."""
    if not value:
        return ""
    try:
        return format_local_dt(datetime.fromisoformat(str(value).replace("Z", "+00:00")), "%d.%m %H:%M:%S")
    except ValueError:
        return str(value)[:25]


def gateway_diag(gateway) -> dict:
    """Сводка для карточек: каждое значение со своим временем; «Нет данных» вместо выдумок."""
    if gateway is None:
        return {}
    link = gateway_status(gateway)
    diag = gateway.diagnostics or {}
    api_error = diag.get("api_error") or {}
    cups_error = diag.get("cups_error") or {}
    return {
        "link_code": link.code,
        "link_label": link.label,
        "link_tone": link.tone,
        "last_seen": format_local_dt(gateway.last_seen_at, "%d.%m %H:%M:%S") if gateway.last_seen_at else "",
        "api_ok_at": _fmt_iso(diag.get("api_ok_at")),
        "api_error": {
            "at": _fmt_iso(api_error.get("at")),
            "stage": API_STAGES.get(api_error.get("stage") or "", api_error.get("stage") or ""),
            "status": api_error.get("status") or "",
            "message": api_error.get("message") or "",
            "job": api_error.get("job") or "",
        }
        if api_error
        else None,
        "cups_ok_at": _fmt_iso(diag.get("cups_ok_at")),
        "cups_error": {"at": _fmt_iso(cups_error.get("at")), "message": cups_error.get("message") or ""} if cups_error else None,
        "version": gateway.agent_version or "",
    }


API_STAGES = {
    "poll": "опрос заданий",
    "ack": "подтверждение получения",
    "download": "скачивание файла",
    "status": "отправка статуса задания",
    "command": "ответ на команду",
}
CHECK_LABELS = {"ok": "Успешно", "error": "Ошибка", "timeout": "Таймаут", "unknown": "Не удалось определить"}


def printer_diag(printer) -> dict:
    diagnostics = printer.diagnostics or {}
    checks = [
        {**check, "status_label": CHECK_LABELS.get(check.get("status"), "Не удалось определить")}
        for check in diagnostics.get("checks") or []
    ]
    last_job = db.session.scalar(
        select(PrintJob).where(PrintJob.printer_id == printer.id).order_by(PrintJob.created_at.desc()).limit(1)
    )
    return {
        "checked_at": format_local_dt(printer.last_check_at, "%d.%m %H:%M:%S") if printer.last_check_at else "",
        "checks": checks,
        "queue": printer.cups_queue or "",
        "last_job": job_card(last_job) if last_job else None,
        "gateway": gateway_diag(printer.gateway),
    }


def job_card(job: PrintJob) -> dict:
    view = PrintJobService.view(job)
    file = job.file
    decision_pending = bool(
        file is not None
        and file.owner_id == current_user.id
        and file.decision == "pending"
        and job.status in JOB_FINAL
        and not PrintFileService.has_active_jobs(file)
    )
    options = job.options or {}
    return {
        "id": str(job.id),
        "title": job.title,
        "printer": job.printer.name if job.printer else "—",
        "printer_id": str(job.printer_id),
        "owner": job.owner.full_name if job.owner else "—",
        "copies": job.copies,
        "pages": job.pages,
        "page_ranges": options.get("page_ranges") or "",
        "media": options.get("media") or "",
        "sides": SIDES.get(options.get("sides") or "one-sided", ""),
        "source": SOURCE_LABELS.get(job.source, job.source),
        "status": view.status,
        "status_label": view.label,
        "status_tone": view.tone,
        "hint": view.hint,
        "can_cancel": view.can_cancel and (job.owner_id == current_user.id or PrintJobService.can_see_all(current_user)),
        "can_retry": view.can_retry and job.owner_id == current_user.id and current_user.has_permission(PERM_SUBMIT),
        "retry_needs_confirm": view.retry_needs_confirm,
        "created": format_local_dt(job.created_at),
        "finished": format_local_dt(job.finished_at) if job.finished_at else "",
        "file_id": str(file.id) if file else "",
        "decision_pending": decision_pending,
        "final": job.status in JOB_FINAL,
        "url": url_for("printing.job_detail", job_id=job.id),
        "external_job_id": job.external_job_id or "",
        "external_state": job.external_state or "",
        "external_label": external_label(job),
        "via": via_label(job),
        "accepted_label": "Принято CUPS" if via_cups(job) else "Принято принтером",
        "external_at": format_local_dt(job.external_state_at, "%d.%m %H:%M:%S") if job.external_state_at else "",
        "stage": view.stage,
        "can_refresh": view.can_refresh
        and (job.owner_id == current_user.id or PrintJobService.can_see_all(current_user)),
        "error": job.error or "",
    }


def file_card(item) -> dict:
    code, label = describe_file_status(item)
    return {
        "id": str(item.id),
        "name": item.original_name,
        "status": code,
        "status_label": label,
        "pages": item.pages,
        "ready": code == "ready",
        "failed": code == "failed",
        "preview_url": url_for("printing.file_pdf", file_id=item.id) if code == "ready" else "",
    }


def _printers_for_submit() -> list[dict]:
    return [printer_card(p) for p in PrinterService.list(include_inactive=False)]


def _personal_documents() -> list[Attachment]:
    if not current_user.has_permission("documents.use"):
        return []
    from app.modules.documents.services import PersonalDocumentService

    return PersonalDocumentService.list_for(current_user.id)


# —— Отправка на печать ——
@print_bp.route("/")
@login_required
@permission_required(PERM_VIEW)
def index():
    can_submit = current_user.has_permission(PERM_SUBMIT)
    printers = _printers_for_submit()
    floors = LocationService.floors()
    gateways = GatewayService.list() if current_user.has_permission(PERM_MANAGE_GATEWAYS) else []
    my_jobs = PrintJobService.list(current_user, owner_id=current_user.id, limit=8) if can_submit else []
    preselect_doc = request.args.get("document")
    return render_template(
        "printing/index.html",
        can_submit=can_submit,
        printers=printers,
        floors=floors,
        sides=SIDES,
        extensions=file_extension_list(),
        max_mb=PrintFileService.max_upload_bytes() // (1024 * 1024),
        personal_docs=_personal_documents() if can_submit else [],
        preselect_doc=preselect_doc,
        recent_jobs=[job_card(j) for j in my_jobs],
        has_any_gateway=bool(gateways) or any(p["status"] != "no_gateway" for p in printers),
        can_manage_printers=current_user.has_permission(PERM_MANAGE_PRINTERS),
        can_manage_gateways=current_user.has_permission(PERM_MANAGE_GATEWAYS),
    )


@print_bp.post("/files")
@login_required
@permission_required(PERM_SUBMIT)
def upload_file():
    try:
        item = PrintFileService.upload(current_user.id, request.files.get("file"))
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "file": file_card(item)})


@print_bp.post("/files/from-document/<uuid:attachment_id>")
@login_required
@permission_required(PERM_SUBMIT)
def file_from_document(attachment_id: uuid.UUID):
    if not current_user.has_permission("documents.use"):
        abort(403)
    try:
        attachment = PrintFileService.own_personal_document(current_user.id, attachment_id)
        item = PrintFileService.from_attachment(current_user.id, attachment)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "file": file_card(item), "source": SOURCE_DOCUMENT})


@print_bp.get("/files/<uuid:file_id>")
@login_required
@permission_required(PERM_SUBMIT)
def file_status(file_id: uuid.UUID):
    try:
        item = PrintFileService.get_own(current_user.id, file_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    return jsonify({"ok": True, "file": file_card(item)})


@print_bp.get("/files/<uuid:file_id>/pdf")
@login_required
@permission_required(PERM_SUBMIT)
def file_pdf(file_id: uuid.UUID):
    try:
        item = PrintFileService.get_own(current_user.id, file_id)
        path = PrintFileService.pdf_path(item)
    except NotFoundError:
        abort(404)
    if not path.exists():
        abort(404)
    response = send_file(path, mimetype="application/pdf", download_name="preview.pdf")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Disposition"] = "inline; filename=preview.pdf"
    return response


@print_bp.post("/files/<uuid:file_id>/save")
@login_required
@permission_required(PERM_SUBMIT)
def file_save(file_id: uuid.UUID):
    if not current_user.has_permission("documents.use"):
        return _bad("Нет доступа к разделу «Личные документы».", 403)
    try:
        attachment = PrintFileService.save_to_personal(current_user.id, file_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "message": f"«{attachment.file_name}» сохранён в личные документы."})


@print_bp.post("/files/<uuid:file_id>/discard")
@login_required
@permission_required(PERM_SUBMIT)
def file_discard(file_id: uuid.UUID):
    try:
        PrintFileService.discard(current_user.id, file_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "message": "Загруженный файл удалён."})


@print_bp.post("/jobs")
@login_required
@permission_required(PERM_SUBMIT)
def create_job():
    form = request.form
    try:
        printer = PrinterService.get(form.get("printer_id"))
        item = PrintFileService.get_own(current_user.id, form.get("file_id"))
        source = SOURCE_DOCUMENT if item.kind == "derived" else SOURCE_UPLOAD
        job, created = PrintJobService.create(
            current_user,
            printer=printer,
            file=item,
            form=form,
            source=source,
            idempotency_key=form.get("idempotency_key"),
        )
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "created": created, "job": job_card(job)})


# —— Очередь ——
def _parse_date(raw: str | None) -> datetime | None:
    try:
        return datetime.strptime(str(raw), "%Y-%m-%d") if raw else None
    except ValueError:
        return None


@print_bp.route("/jobs")
@login_required
@any_permission_required(PERM_SUBMIT, PERM_VIEW_ALL_JOBS)
def jobs():
    args = request.args
    date_from = _parse_date(args.get("date_from"))
    date_to = _parse_date(args.get("date_to"))
    rows = PrintJobService.list(
        current_user,
        status=args.get("status") or None,
        owner_id=args.get("owner_id"),
        printer_id=args.get("printer_id"),
        date_from=date_from,
        date_to=date_to + timedelta(days=1) if date_to else None,
    )
    see_all = PrintJobService.can_see_all(current_user)
    owners = []
    if see_all:
        owners = list(
            db.session.scalars(
                select(User).where(User.id.in_(select(PrintJob.owner_id).distinct())).order_by(User.full_name)
            )
        )
    return render_template(
        "printing/jobs.html",
        jobs=[job_card(j) for j in rows],
        statuses=[(s, STATUS_LABELS[s]) for s in JOB_STATUSES],
        printers=PrinterService.list(),
        owners=owners,
        see_all=see_all,
        filters=args,
    )


@print_bp.get("/jobs/<uuid:job_id>")
@login_required
@any_permission_required(PERM_SUBMIT, PERM_VIEW_ALL_JOBS)
def job_detail(job_id: uuid.UUID):
    try:
        job = PrintJobService.get_visible(current_user, job_id)
    except NotFoundError:
        abort(404)
    if request.args.get("format") == "json":
        return jsonify({"ok": True, "job": job_card(job)})
    return render_template(
        "printing/job.html",
        job=job,
        card=job_card(job),
        events=PrintJobService.events(job),
        printers=_printers_for_submit(),
        status_labels=STATUS_LABELS,
    )


@print_bp.post("/jobs/<uuid:job_id>/cancel")
@login_required
@any_permission_required(PERM_SUBMIT, PERM_VIEW_ALL_JOBS)
def job_cancel(job_id: uuid.UUID):
    try:
        job = PrintJobService.cancel(current_user, job_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "job": job_card(job)})


@print_bp.post("/jobs/<uuid:job_id>/refresh")
@login_required
@any_permission_required(PERM_SUBMIT, PERM_VIEW_ALL_JOBS)
def job_refresh(job_id: uuid.UUID):
    """Перепроверить статус в CUPS через шлюз. Не создаёт задание и не печатает повторно."""
    try:
        job = PrintJobService.get_visible(current_user, job_id)
        GatewayService.request_job_refresh(current_user.id, job)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "message": "Шлюз проверяет задание в CUPS…", "job": job_card(job)})


@print_bp.post("/jobs/<uuid:job_id>/retry")
@login_required
@permission_required(PERM_SUBMIT)
def job_retry(job_id: uuid.UUID):
    """Повтор — всегда явное действие пользователя и новое задание."""
    try:
        original = PrintJobService.get_visible(current_user, job_id)
        if original.owner_id != current_user.id:
            raise NotFoundError("Задание не найдено.")
        view = PrintJobService.view(original)
        if not view.can_retry:
            raise ValidationError("Это задание сейчас нельзя повторить.")
        if view.retry_needs_confirm and request.form.get("confirm") != "1":
            return _bad(
                "Шлюз уже получал это задание — лист мог напечататься. Проверьте принтер и подтвердите повтор.",
                409,
            )
        printer = PrinterService.get(request.form.get("printer_id") or original.printer_id)
        if original.file is None:
            raise ValidationError("Файл задания уже удалён — загрузите документ заново.")
        form = dict(original.options or {})
        form.update({k: v for k, v in request.form.items() if k in {"copies", "page_ranges", "media", "sides"}})
        if printer.id != original.printer_id:
            # Новый принтер может не уметь прежний формат/дуплекс — берём его значения по умолчанию.
            if form.get("media") not in (printer.paper_sizes or []):
                form.pop("media", None)
            if not printer.duplex:
                form["sides"] = "one-sided"
        job, _ = PrintJobService.create(
            current_user,
            printer=printer,
            file=original.file,
            form=form,
            source=original.source,
            idempotency_key=request.form.get("idempotency_key"),
            retry_of=original,
        )
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    except ValidationError as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "job": job_card(job)})


# —— Каталог принтеров ——
@print_bp.route("/printers")
@login_required
@permission_required(PERM_VIEW)
def printers():
    manage = current_user.has_permission(PERM_MANAGE_PRINTERS)
    items = PrinterService.list(include_inactive=manage)
    cards = [printer_card(p) for p in items]
    floors = LocationService.floors()
    grouped: list[dict] = []
    by_room: dict[str, list[dict]] = {}
    for card in cards:
        by_room.setdefault(card["room_id"], []).append(card)
    for floor in floors:
        rooms = []
        for room in floor.rooms:
            rooms.append({"room": room, "printers": by_room.pop(str(room.id), [])})
        grouped.append({"floor": floor, "rooms": rooms})
    unplaced = by_room.pop("", [])
    for leftover in by_room.values():  # кабинет удалён
        unplaced.extend(leftover)
    return render_template(
        "printing/printers.html",
        grouped=grouped,
        unplaced=unplaced,
        total=len(cards),
        manage=manage,
        floors=floors,
        gateways_exist=bool(GatewayService.list()),
    )


def _printer_form_context(printer=None, form=None, duplicate_warning=None) -> dict:
    gateways = [g for g in GatewayService.list() if g.revoked_at is None]
    return {
        "printer": printer,
        "form": form,
        "duplicate_warning": duplicate_warning,
        "connection_types": [(c, CONNECTION_LABELS[c], CONNECTION_HINTS[c]) for c in CONNECTION_TYPES],
        "needs_host": sorted(NEEDS_HOST),
        "needs_queue": sorted(NEEDS_QUEUE),
        "default_ports": DEFAULT_PORTS,
        "paper_sizes": PAPER_SIZES,
        "rooms": LocationService.rooms(),
        "gateways": [{"gateway": g, "online": gateway_online(g)} for g in gateways],
        "printer_networks": printer_networks_label(),
    }


@print_bp.route("/printers/new", methods=["GET", "POST"])
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_new():
    if request.method == "POST":
        try:
            printer = PrinterService.save(
                current_user.id, request.form, allow_duplicate=request.form.get("confirm_duplicate") == "1"
            )
        except DuplicatePrinterError as exc:
            return render_template(
                "printing/printer_form.html", **_printer_form_context(form=request.form, duplicate_warning=exc.message)
            )
        except (ValidationError, NotFoundError) as exc:
            flash(exc.message, "danger")
            return render_template("printing/printer_form.html", **_printer_form_context(form=request.form)), 400
        flash(f"Принтер «{printer.name}» добавлен. Проверьте подключение и напечатайте тестовую страницу.", "success")
        return redirect(url_for("printing.printer_detail", printer_id=printer.id))
    return render_template("printing/printer_form.html", **_printer_form_context())


@print_bp.route("/printers/<uuid:printer_id>", methods=["GET", "POST"])
@login_required
@permission_required(PERM_VIEW)
def printer_detail(printer_id: uuid.UUID):
    try:
        printer = PrinterService.get(printer_id)
    except NotFoundError:
        abort(404)
    manage = current_user.has_permission(PERM_MANAGE_PRINTERS)
    if request.method == "POST":
        if not manage:
            abort(403)
        try:
            printer = PrinterService.save(
                current_user.id,
                request.form,
                printer_id=printer.id,
                allow_duplicate=request.form.get("confirm_duplicate") == "1",
            )
        except DuplicatePrinterError as exc:
            return render_template(
                "printing/printer_form.html",
                **_printer_form_context(printer=printer, form=request.form, duplicate_warning=exc.message),
            )
        except (ValidationError, NotFoundError) as exc:
            flash(exc.message, "danger")
            return (
                render_template("printing/printer_form.html", **_printer_form_context(printer=printer, form=request.form)),
                400,
            )
        flash("Настройки принтера сохранены.", "success")
        return redirect(url_for("printing.printer_detail", printer_id=printer.id))
    if request.args.get("edit") == "1" and manage:
        return render_template("printing/printer_form.html", **_printer_form_context(printer=printer))
    jobs_rows = PrintJobService.list(current_user, printer_id=printer.id, limit=30)
    return render_template(
        "printing/printer.html",
        printer=printer,
        card=printer_card(printer),
        manage=manage,
        jobs=[job_card(j) for j in jobs_rows],
        connection_hint=CONNECTION_HINTS.get(printer.connection_type, ""),
        probe_pending=_probe_pending(printer.id),
        diag=printer_diag(printer),
    )


def _probe_pending(printer_id) -> bool:
    return bool(
        db.session.scalar(
            select(PrintGatewayCommand.id).where(
                PrintGatewayCommand.printer_id == printer_id,
                PrintGatewayCommand.kind == CMD_PROBE,
                PrintGatewayCommand.status.in_((CMD_PENDING, CMD_CLAIMED)),
            )
        )
    )


@print_bp.get("/printers/<uuid:printer_id>/state")
@login_required
@permission_required(PERM_VIEW)
def printer_state(printer_id: uuid.UUID):
    try:
        printer = PrinterService.get(printer_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    return jsonify(
        {
            "ok": True,
            "printer": printer_card(printer),
            "probe_pending": _probe_pending(printer.id),
            "diag": printer_diag(printer),
        }
    )


@print_bp.post("/printers/<uuid:printer_id>/probe")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_probe(printer_id: uuid.UUID):
    try:
        PrinterService.request_probe(current_user.id, printer_id)
    except (NotFoundError, ValidationError) as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "message": "Шлюз проверяет принтер…"})


@print_bp.post("/printers/<uuid:printer_id>/test")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_test(printer_id: uuid.UUID):
    try:
        printer = PrinterService.get(printer_id)
        job, _ = create_test_job(current_user, printer, request.form.get("idempotency_key"))
    except (NotFoundError, ValidationError) as exc:
        return _bad(exc.message)
    return jsonify({"ok": True, "job": job_card(job)})


@print_bp.post("/printers/<uuid:printer_id>/apply-detected")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_apply_detected(printer_id: uuid.UUID):
    try:
        printer = PrinterService.get(printer_id)
    except NotFoundError:
        abort(404)
    detected = printer.detected or {}
    form = {
        "name": printer.name,
        "manufacturer": printer.manufacturer or "",
        "model": printer.model or detected.get("make_and_model") or "",
        "connection_type": printer.connection_type,
        "host": printer.host or "",
        "port": printer.port or "",
        "resource_path": printer.resource_path or "",
        "use_tls": "1" if printer.use_tls else "",
        "cups_queue": printer.cups_queue or "",
        "gateway_id": str(printer.gateway_id or ""),
        "room_id": str(printer.room_id or ""),
        "note": printer.note or "",
        "is_active": "1" if printer.is_active else "",
        "is_color": {True: "1", False: "0"}.get(
            detected.get("color") if detected.get("color") is not None else printer.is_color, ""
        ),
        "duplex": "1" if (detected.get("duplex") if detected.get("duplex") is not None else printer.duplex) else "",
    }
    sizes = detected.get("paper_sizes") or printer.paper_sizes or ["A4"]

    class _Form(dict):
        def getlist(self, key):
            return sizes if key == "paper_sizes" else []

    try:
        PrinterService.save(current_user.id, _Form(form), printer_id=printer.id, allow_duplicate=True)
    except (ValidationError, NotFoundError) as exc:
        flash(exc.message, "danger")
    else:
        flash("Обнаруженные возможности применены к принтеру.", "success")
    return redirect(url_for("printing.printer_detail", printer_id=printer.id))


@print_bp.post("/printers/<uuid:printer_id>/toggle")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_toggle(printer_id: uuid.UUID):
    try:
        printer = PrinterService.get(printer_id)
        PrinterService.set_active(current_user.id, printer.id, not printer.is_active)
    except NotFoundError:
        abort(404)
    flash("Принтер включён в каталог." if printer.is_active else "Принтер отключён и скрыт из выбора.", "success")
    return redirect(url_for("printing.printer_detail", printer_id=printer_id))


@print_bp.post("/printers/<uuid:printer_id>/delete")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def printer_delete(printer_id: uuid.UUID):
    try:
        PrinterService.delete(current_user.id, printer_id)
    except NotFoundError:
        abort(404)
    except ValidationError as exc:
        flash(exc.message, "danger")
        return redirect(url_for("printing.printer_detail", printer_id=printer_id))
    flash("Принтер удалён из каталога. История заданий сохранена.", "success")
    return redirect(url_for("printing.printers"))


# —— Этажи и кабинеты ——
@print_bp.post("/locations/floors")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def floor_save():
    try:
        LocationService.save_floor(
            current_user.id, request.form.get("name"), request.form.get("sort_order"), request.form.get("floor_id")
        )
        flash("Этаж сохранён.", "success")
    except (ValidationError, NotFoundError) as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.printers"))


@print_bp.post("/locations/floors/<uuid:floor_id>/delete")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def floor_delete(floor_id: uuid.UUID):
    try:
        LocationService.delete_floor(current_user.id, floor_id)
        flash("Этаж удалён.", "success")
    except (ValidationError, NotFoundError) as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.printers"))


@print_bp.post("/locations/rooms")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def room_save():
    try:
        LocationService.save_room(
            current_user.id,
            request.form.get("floor_id"),
            request.form.get("name"),
            request.form.get("sort_order"),
            request.form.get("room_id"),
        )
        flash("Кабинет сохранён.", "success")
    except (ValidationError, NotFoundError) as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.printers"))


@print_bp.post("/locations/rooms/<uuid:room_id>/delete")
@login_required
@permission_required(PERM_MANAGE_PRINTERS)
def room_delete(room_id: uuid.UUID):
    try:
        LocationService.delete_room(current_user.id, room_id)
        flash("Кабинет удалён.", "success")
    except (ValidationError, NotFoundError) as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.printers"))


# —— Шлюзы ——
def _gateway_rows() -> list[dict]:
    rows = []
    for gateway in GatewayService.list():
        printers = [p for p in PrinterService.list() if p.gateway_id == gateway.id]
        rows.append(
            {"gateway": gateway, "online": gateway_online(gateway), "printers": printers, "diag": gateway_diag(gateway)}
        )
    return rows


@print_bp.route("/gateways", methods=["GET", "POST"])
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateways():
    issued = None
    if request.method == "POST":
        try:
            gateway, token = GatewayService.create(current_user.id, request.form.get("name"), request.form.get("note"))
            issued = {"gateway": gateway, "token": token}
        except ValidationError as exc:
            flash(exc.message, "danger")
    response = render_template(
        "printing/gateways.html",
        rows=_gateway_rows(),
        issued=issued,
        server_url=request.url_root.rstrip("/"),
    )
    if issued:
        # Страница с токеном не должна оседать в кэше браузера или прокси.
        return response, 200, {"Cache-Control": "no-store"}
    return response


@print_bp.post("/gateways/<uuid:gateway_id>/token")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_token(gateway_id: uuid.UUID):
    try:
        gateway, token = GatewayService.reissue_token(current_user.id, gateway_id)
    except (NotFoundError, ValidationError) as exc:
        flash(exc.message, "danger")
        return redirect(url_for("printing.gateways"))
    return (
        render_template(
            "printing/gateways.html",
            rows=_gateway_rows(),
            issued={"gateway": gateway, "token": token},
            server_url=request.url_root.rstrip("/"),
        ),
        200,
        {"Cache-Control": "no-store"},
    )


@print_bp.post("/gateways/<uuid:gateway_id>/revoke")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_revoke(gateway_id: uuid.UUID):
    try:
        gateway = GatewayService.revoke(current_user.id, gateway_id)
        flash(f"Доступ шлюза «{gateway.name}» отозван.", "success")
    except NotFoundError as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.gateways"))


@print_bp.post("/gateways/<uuid:gateway_id>/discover")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_discover(gateway_id: uuid.UUID):
    try:
        GatewayService.request_discover(current_user.id, gateway_id)
        flash("Шлюз пришлёт список очередей CUPS при следующем опросе (несколько секунд).", "info")
    except (NotFoundError, ValidationError) as exc:
        flash(exc.message, "danger")
    return redirect(url_for("printing.gateways"))


@print_bp.post("/gateways/<uuid:gateway_id>/logs")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_logs_request(gateway_id: uuid.UUID):
    """Запросить журналы у шлюза. Только число строк, уровни и источники из белого списка."""
    try:
        command = GatewayService.request_logs(
            current_user.id,
            gateway_id,
            lines=request.form.get("lines"),
            levels=request.form.getlist("levels"),
            sources=request.form.getlist("sources"),
        )
    except (NotFoundError, ValidationError) as exc:
        return _bad(exc.message, 404 if isinstance(exc, NotFoundError) else 400)
    gateway = GatewayService.get(gateway_id)
    return jsonify(
        {
            "ok": True,
            "command_id": str(command.id),
            "online": gateway_online(gateway),
            "message": "Шлюз пришлёт журналы при следующем опросе (до 5 секунд)."
            if gateway_online(gateway)
            else "Шлюз сейчас не на связи — журналы придут, когда он подключится (ждём до 10 минут).",
        }
    )


@print_bp.get("/gateways/<uuid:gateway_id>/logs/<uuid:command_id>")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_logs_result(gateway_id: uuid.UUID, command_id: uuid.UUID):
    try:
        command = GatewayService.get_command(gateway_id, command_id)
    except NotFoundError as exc:
        return _bad(exc.message, 404)
    if command.kind != CMD_LOGS:
        return _bad("Это не запрос журналов.", 404)
    result = command.result or {}
    events = [
        {
            "ts": format_local_dt(event.created_at, "%Y-%m-%d %H:%M:%S"),
            "level": "ERROR" if event.status == "failed" else ("WARNING" if event.status == "unconfirmed" else "INFO"),
            "source": "crm",
            "stage": event.actor,
            "job": str(job_id),
            "cups_job": cups_job or "",
            "message": f"{STATUS_LABELS.get(event.status, event.status)}: {event.message}".strip(": "),
        }
        for event, job_id, cups_job in db.session.execute(
            select(PrintJobEvent, PrintJob.id, PrintJob.external_job_id)
            .join(PrintJob, PrintJob.id == PrintJobEvent.job_id)
            .where(PrintJob.gateway_id == gateway_id)
            .order_by(PrintJobEvent.created_at.desc())
            .limit(200)
        ).all()
    ][::-1]
    return jsonify(
        {
            "ok": True,
            "status": command.status,
            "done": command.status in ("done", "failed", "expired"),
            "logs": result.get("logs") or [],
            "notes": result.get("notes") or [],
            "error": result.get("error") or ("Шлюз не ответил за 10 минут." if command.status == "expired" else ""),
            "crm_events": events,
        }
    )


_AGENT_FILES = {
    "opora_print_gateway.py": "text/x-python",
    "opora-print-gateway.service": "text/plain",
    "README.md": "text/markdown",
}


@print_bp.get("/gateways/files/<name>")
@login_required
@permission_required(PERM_MANAGE_GATEWAYS)
def gateway_agent_file(name: str):
    """Файлы шлюза для установки в офисе (только из фиксированного списка)."""
    if name not in _AGENT_FILES:
        abort(404)
    path = Path(current_app.root_path).parent / "print_gateway" / name
    if not path.is_file():
        abort(404)
    return send_file(path, mimetype=_AGENT_FILES[name], as_attachment=True, download_name=name)


# —— API для других модулей CRM ——
@print_bp.get("/api/printers")
@login_required
@permission_required(PERM_VIEW)
def api_printers():
    """Список принтеров, доступных для выбора. Без адресов и внутренних URI."""
    return jsonify({"ok": True, "printers": _printers_for_submit()})

