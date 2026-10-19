"""Маршруты рабочего места «Работа по заявкам»."""

from __future__ import annotations

import uuid
from io import BytesIO

from flask import abort, jsonify, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from werkzeug.datastructures import FileStorage

from app.core.decorators import any_permission_required, permission_required, role_required
from app.core.exceptions import NotFoundError, ValidationError
from app.core.http import ajax_error, ajax_ok
from app.extensions import db
from app.models.auth.constants import (
    PERM_DEFECTS_EDIT,
    PERM_DEFECTS_STATUS_CHANGE,
    PERM_DEFECTS_VIEW,
    PERM_MESSENGER_USE,
    PERM_REQUESTS_APPROVE,
    PERM_REQUESTS_DISPATCH,
    PERM_REQUESTS_EDIT,
    PERM_REQUESTS_VIEW,
    PERM_WAYBILLS_EDIT,
    PERM_WAYBILLS_STATUS_CHANGE,
    PERM_WAYBILLS_VIEW,
    ROLE_ADMIN,
    ROLE_DIRECTOR,
)
from app.models.enums import EntityType
from app.models.files.attachment import Attachment
from app.models.maps.work_map_point import WorkMapPoint
from app.models.work_plans.work_plan import WorkPlan
from app.models.work_plans.work_plan_item import WorkPlanItem
from app.modules.defects.services import DefectService
from app.modules.requests.repositories import RequestRepository
from app.modules.requests.services import RequestService
from app.modules.waybills.services import WaybillService
from app.modules.work_orders.blueprint import work_orders_bp
from app.modules.work_orders.plan_service import EXCLUDE_REASONS, PLAN_COMPLETED, WorkPlanService
from app.modules.work_orders.report_service import DOCX_MIME, build_work_plan_report, report_filename
from app.modules.work_orders.blank_service import ORDER_FIELDS, OrderBlankService
from app.modules.work_orders.order_service import XLSX_MIME, master_initials, order_filename
from app.modules.work_orders.services import WorkOrderFilter, WorkOrderService


def _uuid_or_none(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _filters_from_request() -> WorkOrderFilter:
    raw_kind = (request.args.get("kind") or request.args.get("work_type") or "all").strip().lower()
    kind_map = {
        "all": "all",
        "request": "request",
        "requests": "request",
        "defect": "defect",
        "defects": "defect",
        "task": "task",
        "tasks": "task",
        "villages": "villages",
        "village": "villages",
    }
    kind = kind_map.get(raw_kind, "all")
    active_raw = (request.args.get("active_only") or "1").strip().lower()
    return WorkOrderFilter(
        kind=kind,
        q=request.args.get("q") or "",
        pp=request.args.get("pp") or "",
        district=request.args.get("district") or "",
        journal_id=request.args.get("journal_id") or "",
        status_id=request.args.get("status_id") or "",
        responsible_id=(
            str(current_user.id)
            if (request.args.get("mine") or "").strip().lower() in {"1", "true", "yes"}
            else (request.args.get("responsible_id") or "")
        ),
        work_date=request.args.get("date") or "",
        active_only=active_raw not in {"0", "false", "no"},
        repeats_only=(request.args.get("repeats_only") or "").strip().lower() in {"1", "true", "on", "yes", "y"},
        sort_by="repeats" if (request.args.get("sort") or "").strip().lower() == "repeats" else "number",
    )


def _current_plan():
    return WorkOrderService.today_plan(current_user.id)


def _can_track_plans() -> bool:
    return current_user.has_any_role(ROLE_DIRECTOR, ROLE_ADMIN)


def _entity_scope() -> dict[str, bool]:
    return {
        "include_requests": current_user.has_permission(PERM_REQUESTS_VIEW),
        "include_defects": current_user.has_permission(PERM_DEFECTS_VIEW),
    }


def _plural(value: int, one: str, few: str, many: str) -> str:
    tail = value % 100
    if 11 <= tail <= 14:
        word = many
    elif value % 10 == 1:
        word = one
    elif 2 <= value % 10 <= 4:
        word = few
    else:
        word = many
    return f"{value} {word}"


def _selection_related(entity_type: str, entity_id: uuid.UUID, selection) -> dict:
    """Единый nearby: точный ПП либо дорожное расстояние, без broad районов."""
    geo_hits, _ = WorkOrderService.nearby_for(entity_type, entity_id, selection)
    hits = [WorkOrderService.hit_to_dict(hit) for hit in geo_hits]
    if not current_user.has_permission(PERM_REQUESTS_VIEW):
        hits = [row for row in hits if row.get("entity_type") != "request"]
    if not current_user.has_permission(PERM_DEFECTS_VIEW):
        hits = [row for row in hits if row.get("entity_type") != "defect"]
    request_count = sum(1 for row in hits if row.get("entity_type") == "request")
    defect_count = sum(1 for row in hits if row.get("entity_type") == "defect")
    parts = []
    if request_count:
        parts.append(_plural(request_count, "открытая заявка", "открытые заявки", "открытых заявок"))
    if defect_count:
        parts.append(_plural(defect_count, "дефект", "дефекта", "дефектов"))
    return {
        "summary": "Рядом есть ещё " + " и ".join(parts) + "." if parts else "",
        "hits": hits,
    }


@work_orders_bp.route("/")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def index():
    from app.modules.requests.districts import district_choices

    can_complete = (
        current_user.has_permission(PERM_REQUESTS_EDIT)
        or current_user.has_permission(PERM_REQUESTS_APPROVE)
        or current_user.has_permission(PERM_REQUESTS_DISPATCH)
    )
    can_complete_defect = (
        current_user.has_permission(PERM_DEFECTS_EDIT)
        or current_user.has_permission(PERM_DEFECTS_STATUS_CHANGE)
    )
    can_edit_plan = current_user.has_permission(PERM_WAYBILLS_EDIT)
    return render_template(
        "work_orders/index.html",
        can_complete=can_complete,
        can_complete_defect=can_complete_defect,
        can_manage_plans=can_edit_plan,
        can_edit_plan=can_edit_plan,
        can_complete_waybill=current_user.has_permission(PERM_WAYBILLS_STATUS_CHANGE),
        can_track_plans=_can_track_plans(),
        journals=RequestRepository.get_journals(),
        districts=district_choices(empty_label="Все районы"),
    )


@work_orders_bp.route("/queue.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def queue_json():
    preset = (request.args.get("preset") or "all").strip().lower()
    if preset not in WorkOrderService.QUEUE_PRESETS:
        preset = "all"
    page = request.args.get("page", 1, type=int)
    return jsonify(
        WorkOrderService.queue(
            preset=preset,
            q=request.args.get("q") or "",
            page=page,
            user=current_user,
            journal=request.args.get("journal") or "all",
            open_only=(request.args.get("open_only") or "").strip().lower() in {"1", "true", "yes"},
        )
    )


@work_orders_bp.route("/requests/<uuid:request_id>.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def request_card_json(request_id: uuid.UUID):
    card = WorkOrderService.card(request_id, current_user)
    if card is None:
        return ajax_error("Заявка не найдена.", status=404)
    return jsonify(card)


@work_orders_bp.route("/requests/<uuid:request_id>/complete", methods=["POST"])
@login_required
@any_permission_required(PERM_REQUESTS_EDIT, PERM_REQUESTS_APPROVE, PERM_REQUESTS_DISPATCH)
def complete_request(request_id: uuid.UUID):
    try:
        # Это прежний быстрый workflow рабочей очереди. Карточка заявки всегда
        # использует полную форму выполнения; здесь сохраняем осмысленный
        # служебный комментарий, чтобы не ломать закрытие из WorkPlan.
        req = RequestService.complete_request(
            request_id,
            current_user.id,
            comment="Выполнено через рабочую очередь.",
        )
        return ajax_ok(
            "Заявка отмечена выполненной.",
            item=WorkOrderService.serialize_queue_item(req, current_user),
            card=WorkOrderService.card(req.id, current_user),
        )
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/defects/<uuid:defect_id>.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def defect_card_json(defect_id: uuid.UUID):
    card = WorkOrderService.defect_card(defect_id, current_user)
    if card is None:
        return ajax_error("Дефект не найден.", status=404)
    return jsonify(card)


@work_orders_bp.route("/defects/<uuid:defect_id>/complete", methods=["POST"])
@login_required
@any_permission_required(PERM_DEFECTS_EDIT, PERM_DEFECTS_STATUS_CHANGE)
def complete_defect(defect_id: uuid.UUID):
    from app.extensions import db
    from app.models.defects.defect import Defect

    item = db.session.get(Defect, defect_id)
    if item is None or item.deleted_at is not None:
        return ajax_error("Дефект не найден.", status=404)
    try:
        DefectService.complete_defect(item, current_user.id, comment="Дефект отмечен выполненным")
        return ajax_ok(
            "Дефект отмечен выполненным.",
            item=WorkOrderService.serialize_defect_queue_item(item, current_user),
            card=WorkOrderService.defect_card(item.id, current_user),
        )
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans/")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plans_index():
    sees_all_plans = WorkPlanService.can_view_others(current_user)
    return render_template(
        "work_orders/plans_index.html",
        plans=WorkPlanService.my_plans(current_user, include_others=sees_all_plans),
        can_manage_plans=current_user.has_permission(PERM_WAYBILLS_EDIT),
        can_track_plans=_can_track_plans(),
        sees_all_plans=sees_all_plans,
    )


@work_orders_bp.route("/tracking/")
@login_required
@role_required(ROLE_DIRECTOR, ROLE_ADMIN)
def tracking():
    status = (request.args.get("status") or "").strip()
    if status not in {"", "draft", "in_progress", "completed"}:
        status = ""
    master_id = _uuid_or_none(request.args.get("master_id"))
    date_from = WorkPlanService.parse_filter_date(request.args.get("date_from"))
    date_to = WorkPlanService.parse_filter_date(request.args.get("date_to"))
    work_type = (request.args.get("work_type") or "").strip()
    district = (request.args.get("district") or "").strip()
    data = WorkPlanService.tracking(
        status=status,
        master_id=master_id,
        date_from=date_from,
        date_to=date_to,
        work_type=work_type,
        district=district,
    )
    return render_template(
        "work_orders/tracking.html",
        **data,
        filters={
            "status": status,
            "master_id": str(master_id) if master_id else "",
            "date_from": date_from.isoformat() if date_from else "",
            "date_to": date_to.isoformat() if date_to else "",
            "work_type": work_type,
            "district": district,
        },
    )


@work_orders_bp.route("/plans/new")
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plans_new():
    from app.models.base import format_local_dt, utcnow
    from app.modules.requests.districts import district_choices

    return render_template(
        "work_orders/plans_new.html",
        master_name=current_user.full_name,
        created_label=format_local_dt(utcnow(), "%d.%m.%Y"),
        districts=district_choices(empty_label="Все районы"),
    )


@work_orders_bp.route("/plans/", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plans_create():
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    try:
        plan = WorkPlanService.create_and_start(current_user, items)
        return ajax_ok(
            f"План {plan.number} сохранён. Работы переведены «В работе».",
            plan=WorkPlanService.serialize_plan(plan, current_user),
            redirect=url_for("work_orders.plan_page", plan_id=plan.id, fill_order=1),
        )
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plans_json():
    return jsonify({
        "plans": WorkPlanService.my_plans(
            current_user,
            include_others=WorkPlanService.can_view_others(current_user),
        )
    })


@work_orders_bp.route("/plans/draft", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plans_draft():
    return ajax_ok(
        "Создание плана перенесено на отдельную страницу.",
        redirect=url_for("work_orders.plans_new"),
    )


@work_orders_bp.route("/plans/<uuid:plan_id>.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plan_detail_json(plan_id: uuid.UUID):
    try:
        plan = WorkPlanService.get_readable(plan_id, current_user)
        return jsonify(WorkPlanService.serialize_plan(plan, current_user))
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc), status=403)


def _entity_page_url(entity_type: str | None, entity_id: str | None) -> str:
    if not entity_id:
        return ""
    if entity_type == "defect":
        return f"/defects/{entity_id}"
    if entity_type == "task":
        return f"/tasks/{entity_id}"
    return f"/requests/{entity_id}"


@work_orders_bp.route("/plans/<uuid:plan_id>/map.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plan_map_json(plan_id: uuid.UUID):
    """Точки сохранённого плана в совместимом map JSON."""
    try:
        plan = WorkPlanService.get_readable(plan_id, current_user)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc), status=403)
    payload = WorkPlanService.serialize_plan(plan, current_user)
    points = [
        {
            "id": item["entity_id"], "type": item["entity_type"], "number": item["number"],
            "address": item.get("address"), "lat": item.get("lat"), "lng": item.get("lng"),
            "status": item.get("status"), "status_code": item.get("status_code"), "pp": item.get("pp"),
            "in_plan": True, "result": item.get("result"),
            "url": _entity_page_url(item.get("entity_type"), item.get("entity_id")),
            "routable": item.get("result") != "excluded",
        }
        for item in payload["items"] if item.get("lat") is not None and item.get("lng") is not None
    ]
    body = {"points": points, "without_coordinates": payload["total"] - len(points)}
    routable = [point for point in points if point.get("routable") is not False]
    if len(routable) >= 2:
        from app.core.routing import RoutingError, RoutingService

        try:
            route = RoutingService.build_route([(point["lat"], point["lng"]) for point in routable])
        except RoutingError as exc:
            body["route_error"] = exc.message
        else:
            body["geometry"] = route["geometry"]
            body["distance_m"] = route["distance_m"]
            body["duration_s"] = route["duration_s"]
    return jsonify(body)


@work_orders_bp.route("/plans/<uuid:plan_id>")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plan_page(plan_id: uuid.UUID):
    from app.modules.requests.districts import district_choices

    try:
        plan = WorkPlanService.get_readable(plan_id, current_user)
    except NotFoundError:
        abort(404)
    except ValidationError:
        abort(403)
    owns_plan = plan.master_id == current_user.id
    payload = WorkPlanService.serialize_plan(plan, current_user)
    order_blank = OrderBlankService.for_plan(plan.id)
    percent = int(round((payload["done"] + payload["excluded"]) * 100 / payload["total"])) if payload["total"] else 0
    report_recipients = []
    can_use_report = owns_plan and current_user.has_permission(PERM_MESSENGER_USE)
    if can_use_report:
        from app.modules.messenger.repositories import MessengerRepository

        report_recipients = [
            user
            for user in MessengerRepository.list_users(current_user.id, limit=100)
            if user.can_login and user.has_permission(PERM_MESSENGER_USE)
        ]
    return render_template(
        "work_orders/plan_detail.html",
        plan=payload,
        works=payload["items"],
        percent=percent,
        exclude_reasons=EXCLUDE_REASONS,
        can_manage_plans=owns_plan and current_user.has_permission(PERM_WAYBILLS_EDIT) and payload["status"] == "in_progress",
        can_create_order=owns_plan and current_user.has_permission(PERM_WAYBILLS_EDIT) and payload["status"] in {"in_progress", "completed"},
        can_use_report=can_use_report,
        order_blank=order_blank,
        order_fields=OrderBlankService.fields_of(order_blank),
        order_issued_on=(order_blank.issued_on if order_blank else OrderBlankService.today()).isoformat(),
        fill_order=request.args.get("fill_order") == "1",
        master_initials=master_initials(current_user.full_name),
        report_recipients=report_recipients,
        districts=district_choices(empty_label="Все районы"),
    )


@work_orders_bp.route("/plans/<uuid:plan_id>/order", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def save_plan_order(plan_id: uuid.UUID):
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc), status=403)
    if plan.status not in {"in_progress", PLAN_COMPLETED}:
        return ajax_error("Бланк доступен после формирования плана.", status=400)
    payload = request.get_json(silent=True) or request.form
    fields = {key: (payload.get(key) or "") for key in ORDER_FIELDS}
    issued_on = OrderBlankService.parse_issued_on(payload.get("issued_on"))
    if not (fields.get("producer") or "").strip():
        fields["producer"] = plan.master.full_name if plan.master else ""
    blank = OrderBlankService.save_plan(plan, current_user, fields, issued_on=issued_on)
    plan = WorkPlanService.get_owned(plan_id, current_user)
    return ajax_ok(
        "Бланк-распоряжение сохранён.",
        order=OrderBlankService.summary(blank),
        plan=WorkPlanService.serialize_plan(plan, current_user),
        download_url=url_for("work_orders.download_saved_order", blank_id=blank.id),
    )


@work_orders_bp.route("/orders/<uuid:blank_id>.xlsx")
@login_required
@any_permission_required(PERM_WAYBILLS_VIEW, PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def download_saved_order(blank_id: uuid.UUID):
    from app.models.work_plans.work_order_blank import WorkOrderBlank

    blank = db.session.scalar(
        db.select(WorkOrderBlank).where(WorkOrderBlank.id == blank_id, WorkOrderBlank.active_filter())
    )
    if blank is None:
        abort(404)
    try:
        if blank.plan_id:
            plan = db.session.get(WorkPlan, blank.plan_id)
            if plan is None or plan.deleted_at is not None:
                abort(404)
            payload = WorkPlanService.serialize_plan(plan, current_user)
            content = OrderBlankService.workbook_for_plan(plan, blank, payload["items"])
        elif blank.request_id:
            req = RequestRepository.get_by_id(blank.request_id)
            if req is None:
                abort(404)
            content = OrderBlankService.workbook_for_request(blank, req)
        elif blank.defect_id:
            from app.modules.defects.repositories import DefectRepository

            defect = DefectRepository.get_by_id(blank.defect_id)
            if defect is None:
                abort(404)
            content = OrderBlankService.workbook_for_defect(blank, defect)
        else:
            abort(404)
    except ValueError as exc:
        abort(500, str(exc))
    except ValidationError:
        abort(403)
    return send_file(
        BytesIO(content),
        mimetype=XLSX_MIME,
        as_attachment=True,
        download_name=order_filename(blank.order_number),
    )


@work_orders_bp.route("/plans/<uuid:plan_id>/available.json")
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_available_items(plan_id: uuid.UUID):
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        if plan.status != "in_progress":
            return ajax_error("Добавлять работы можно только в незавершённый план.")
        rows = WorkOrderService.list_items(_filters_from_request(), None)
        return jsonify({"items": WorkPlanService.available_rows(plan, rows)})
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc), status=403)


@work_orders_bp.route("/plans/<uuid:plan_id>/report", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
@permission_required(PERM_MESSENGER_USE)
def send_plan_report(plan_id: uuid.UUID):
    from app.modules.auth.repositories import UserRepository
    from app.modules.messenger.repositories import MessengerRepository
    from app.modules.messenger.services import MessengerService

    payload = request.get_json(silent=True) or request.form
    recipient_id = _uuid_or_none(payload.get("recipient_id"))
    if recipient_id is None or recipient_id == current_user.id:
        return ajax_error("Выберите адресата отчёта.")
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc), status=403)
    if plan.status != PLAN_COMPLETED:
        return ajax_error("Отчёт можно сформировать только по завершённому плану.")

    recipient = UserRepository.get_by_id(recipient_id)
    if recipient is None or not recipient.can_login or not recipient.has_permission(PERM_MESSENGER_USE):
        return ajax_error("Адресат не найден или не имеет доступа к мессенджеру.")

    try:
        content = build_work_plan_report(plan)
        conversation = MessengerRepository.get_or_create_conversation(
            current_user.id,
            recipient.id,
            created_by=current_user.id,
        )
        message = MessengerService.send_file(
            conversation,
            sender_id=current_user.id,
            file_storage=FileStorage(
                stream=BytesIO(content),
                filename=report_filename(plan),
                content_type=DOCX_MIME,
            ),
        )
        WorkPlanService.record_report_sent(plan, current_user, recipient.full_name)
    except (ValueError, ValidationError) as exc:
        return ajax_error(str(exc))
    return ajax_ok(
        f"Отчёт сформирован и отправлен сотруднику {recipient.full_name}.",
        message_id=str(message.id),
        messenger_url=url_for("messenger.index"),
    )


@work_orders_bp.route("/plans/<uuid:plan_id>/items", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_add_item(plan_id: uuid.UUID):
    payload = request.get_json(silent=True) or request.form
    entity_type = (payload.get("entity_type") or "").strip()
    entity_id = _uuid_or_none(payload.get("entity_id"))
    if entity_id is None or entity_type not in {"request", "defect", "task"}:
        return ajax_error("Выберите заявку, дефект или задачу.")
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        WorkPlanService.add_item(plan, entity_type=entity_type, entity_id=entity_id, user=current_user)
        plan = WorkPlanService.get_owned(plan_id, current_user)
        related = WorkPlanService.related_works(
            entity_type=entity_type, entity_id=entity_id, plan=plan, user=current_user
        )
        return ajax_ok(
            "Добавлено в план.",
            plan=WorkPlanService.serialize_plan(plan, current_user),
            related=related,
        )
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans/<uuid:plan_id>/items/<uuid:item_id>", methods=["DELETE", "POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_remove_draft_item(plan_id: uuid.UUID, item_id: uuid.UUID):
    payload = request.get_json(silent=True) or request.form or {}
    if request.method == "POST" and (payload.get("action") or request.args.get("action") or "") != "remove":
        return ajax_error("Некорректное действие.")
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        WorkPlanService.remove_draft_item(plan, item_id, current_user)
        plan = WorkPlanService.get_owned(plan_id, current_user)
        return ajax_ok("Удалено из черновика.", plan=WorkPlanService.serialize_plan(plan, current_user))
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans/<uuid:plan_id>/save", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def work_plan_save(plan_id: uuid.UUID):
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        plan = WorkPlanService.save_plan(plan, current_user)
        return ajax_ok(
            f"План {plan.number} сохранён. Работы переведены «В работе».",
            plan=WorkPlanService.serialize_plan(plan, current_user),
        )
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans/<uuid:plan_id>/items/<uuid:item_id>/complete", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def work_plan_complete_item(plan_id: uuid.UUID, item_id: uuid.UUID):
    payload = request.get_json(silent=True) or {}
    comment = request.form.get("comment") if request.form else None
    if comment is None:
        comment = payload.get("comment") or ""
    files = request.files.getlist("files") if request.files else []
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        plan = WorkPlanService.complete_item(
            plan,
            item_id,
            current_user,
            comment=comment or "",
            files=files,
        )
        return ajax_ok("Работа выполнена.", plan=WorkPlanService.serialize_plan(plan, current_user))
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plans/<uuid:plan_id>/items/<uuid:item_id>/exclude", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def work_plan_exclude_item(plan_id: uuid.UUID, item_id: uuid.UUID):
    payload = request.get_json(silent=True) or request.form
    try:
        plan = WorkPlanService.get_owned(plan_id, current_user)
        plan = WorkPlanService.exclude_item(
            plan,
            item_id,
            current_user,
            reason=payload.get("reason") or "",
            comment=payload.get("comment") or "",
            files=request.files.getlist("files") if request.files else [],
        )
        return ajax_ok("Работа исключена из плана.", plan=WorkPlanService.serialize_plan(plan, current_user))
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plan-items/<uuid:item_id>/attachments/<uuid:attachment_id>/download")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def download_exclusion_attachment(item_id: uuid.UUID, attachment_id: uuid.UUID):
    """Файл исключения доступен только пользователю, который видит его план."""
    from flask import send_file
    from app.core.upload_utils import resolve_download_filename, resolve_storage_path

    item = db.session.get(WorkPlanItem, item_id)
    if item is None or item.deleted_at is not None:
        abort(404)
    try:
        WorkPlanService.get_readable(item.plan_id, current_user)
    except NotFoundError:
        abort(404)
    except ValidationError:
        abort(403)
    attachment = db.session.get(Attachment, attachment_id)
    if (
        attachment is None
        or attachment.deleted_at is not None
        or attachment.entity_type != EntityType.WORK_PLAN_ITEM.value
        or attachment.entity_id != item.id
    ):
        abort(404)
    return send_file(
        resolve_storage_path(attachment.storage_key),
        download_name=resolve_download_filename(attachment.file_name),
        as_attachment=request.args.get("inline") != "1",
    )


@work_orders_bp.route("/related.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def related_json():
    entity_type = (request.args.get("entity_type") or "").strip()
    entity_id = _uuid_or_none(request.args.get("entity_id"))
    plan_id = _uuid_or_none(request.args.get("plan_id"))
    empty = {"pp": "", "by_pp": [], "by_address": [], "by_district": []}
    if entity_id is None or entity_type not in {"request", "defect"}:
        return jsonify(empty)
    plan = None
    if plan_id is not None:
        try:
            plan = WorkPlanService.get_owned(plan_id, current_user)
        except (NotFoundError, ValidationError):
            plan = None
    extra_skip_requests = {_uuid_or_none(value) for value in request.args.getlist("skip_request")}
    extra_skip_defects = {_uuid_or_none(value) for value in request.args.getlist("skip_defect")}
    extra_skip_requests.discard(None)
    extra_skip_defects.discard(None)
    try:
        return jsonify(
            WorkPlanService.related_works(
                entity_type=entity_type,
                entity_id=entity_id,
                plan=plan,
                extra_skip_requests=extra_skip_requests,
                extra_skip_defects=extra_skip_defects,
                user=current_user,
            )
        )
    except (NotFoundError, ValidationError):
        return jsonify(empty)


@work_orders_bp.route("/map.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def map_json():
    plan = _current_plan()
    points = WorkOrderService.map_points(_filters_from_request(), plan, **_entity_scope())
    from app.core.geo.payload import map_payload
    return jsonify(map_payload(points))


@work_orders_bp.route("/items.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def items_json():
    plan = _current_plan()
    return jsonify({"items": WorkOrderService.list_items(_filters_from_request(), plan, **_entity_scope())})


@work_orders_bp.route("/plan.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def plan_json():
    return jsonify(WorkOrderService.serialize_plan(_current_plan()))


@work_orders_bp.route("/route.json", methods=["GET", "POST"])
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def route_json():
    plan = _current_plan()
    payload = WorkOrderService.serialize_plan(plan)
    raw_payload = request.get_json(silent=True) or {}
    raw = raw_payload.get("points")
    excluded = []
    points = []
    if isinstance(raw, list):
        if not 2 <= len(raw) <= 50:
            return jsonify({"ok": False, "error": "invalid_points", "message": "Передайте от 2 до 50 точек маршрута."}), 400
        points = []
        for index, item in enumerate(raw, 1):
            try:
                lat, lng = float(item["lat"]), float(item["lng"])
            except (KeyError, TypeError, ValueError):
                return jsonify({"ok": False, "error": "invalid_coordinates", "message": "Координаты маршрута указаны неверно."}), 400
            if not -90 <= lat <= 90 or not -180 <= lng <= 180:
                return jsonify({"ok": False, "error": "invalid_coordinates", "message": "Координаты маршрута вне допустимого диапазона."}), 400
            points.append({"id": str(index), "order": index, "lat": lat, "lng": lng, "type": "point", "number": "", "address": ""})
    else:
        keys = [(stop["entity_type"], _uuid_or_none(stop["entity_id"])) for stop in payload["stops"]]
        map_rows = list(db.session.scalars(
            db.select(WorkMapPoint)
            .where(
                db.or_(
                    *[db.and_(WorkMapPoint.entity_type == entity_type, WorkMapPoint.entity_id == entity_id) for entity_type, entity_id in keys if entity_id]
                ),
                WorkMapPoint.active_filter(),
            )
            .order_by(WorkMapPoint.entity_type, WorkMapPoint.entity_id, WorkMapPoint.is_primary.desc(), WorkMapPoint.sequence)
        )) if keys else []
        primary = {}
        for row in map_rows:
            primary.setdefault((row.entity_type, str(row.entity_id)), row)
        for stop in payload["stops"]:
            row = primary.get((stop["entity_type"], stop["entity_id"]))
            lat = float(row.latitude) if row else stop["lat"]
            lng = float(row.longitude) if row else stop["lng"]
            if lat is None or lng is None:
                excluded.append({"entity_type": stop["entity_type"], "entity_id": stop["entity_id"], "number": stop["number"], "address": stop["address"], "reason": "missing_coordinates"})
                continue
            points.append({"id": stop["id"], "order": stop["order"], "address": stop["address"], "lat": lat, "lng": lng, "type": stop["entity_type"], "number": stop["number"], "quality": stop.get("quality") or ""})
    if len(points) < 2:
        return jsonify({"ok": False, "code": "invalid_points", "error": "not_enough_points", "message": "Для маршрута нужно минимум две точки с координатами.", "points": points, "excluded": excluded, "missing": len(excluded)}), 400
    from app.core.routing import RoutingError, RoutingService

    try:
        route = RoutingService.build_route([(point["lat"], point["lng"]) for point in points])
    except RoutingError as exc:
        return jsonify({"ok": False, "code": exc.code, "error": exc.code, "message": exc.message, "points": points, "excluded": excluded, "missing": len(excluded), "route": None})
    return jsonify({"ok": True, "provider": route["provider"], "points": points, "excluded": excluded, "missing": len(excluded), "route": route, "geometry": route["geometry"], "distance_m": route["distance_m"], "duration_s": route["duration_s"], "legs": route.get("legs") or []})


@work_orders_bp.route("/nearby.json")
@login_required
@permission_required(PERM_WAYBILLS_VIEW)
def nearby_json():
    entity_type = (request.args.get("entity_type") or "").strip()
    entity_id = _uuid_or_none(request.args.get("entity_id"))
    if entity_id is None or entity_type not in {"request", "defect"}:
        return jsonify({"hits": [], "summary": ""})
    return jsonify(_selection_related(entity_type, entity_id, _current_plan()))


@work_orders_bp.route("/plan/add", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_add():
    payload = request.get_json(silent=True) or request.form
    entity_type = (payload.get("entity_type") or "").strip()
    entity_id = _uuid_or_none(payload.get("entity_id"))
    if entity_id is None or entity_type not in {"request", "defect"}:
        return ajax_error("Выберите заявку или дефект.")
    try:
        plan = WorkOrderService.get_or_create_today_draft(current_user)
        WaybillService.add_stop(plan, entity_type=entity_type, entity_id=entity_id, user_id=current_user.id)
        plan = WorkOrderService.today_plan(current_user.id)
        nearby = _selection_related(entity_type, entity_id, plan)
        return ajax_ok(
            "Добавлено в план.",
            plan=WorkOrderService.serialize_plan(plan),
            nearby=nearby,
        )
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plan/remove", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_remove():
    payload = request.get_json(silent=True) or request.form
    stop_id = _uuid_or_none(payload.get("stop_id"))
    plan = _current_plan()
    if plan is None or stop_id is None:
        return ajax_error("Точка не найдена.", status=404)
    try:
        WaybillService.remove_stop(plan, stop_id, current_user.id)
        plan = WorkOrderService.today_plan(current_user.id)
        return ajax_ok("Удалено из плана.", plan=WorkOrderService.serialize_plan(plan))
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plan/reorder", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_reorder():
    payload = request.get_json(silent=True) or request.form
    ids = payload.get("stop_ids") or payload.getlist("stop_ids[]") or payload.getlist("stop_ids")
    parsed = [_uuid_or_none(v) for v in ids]
    plan = _current_plan()
    if plan is None:
        return ajax_error("План ещё не создан.", status=404)
    if any(v is None for v in parsed):
        return ajax_error("Некорректный список.")
    try:
        WaybillService.reorder_stops(plan, parsed, current_user.id)
        plan = WorkOrderService.today_plan(current_user.id)
        return ajax_ok("Порядок сохранён.", plan=WorkOrderService.serialize_plan(plan))
    except ValidationError as exc:
        return ajax_error(str(exc))


@work_orders_bp.route("/plan/save", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_EDIT)
def plan_save():
    selection = _current_plan()
    active_stops = [stop for stop in (selection.stops if selection else []) if stop.deleted_at is None]
    if selection is None or not active_stops:
        return ajax_error("Добавьте хотя бы одну работу в план.")
    items = [
        {
            "entity_type": "request" if stop.request_id else "defect",
            "entity_id": str(stop.request_id or stop.defect_id),
        }
        for stop in active_stops
    ]
    try:
        plan = WorkPlanService.create_and_start(current_user, items)
        # Старый Waybill здесь служил только временной подборкой на рабочем экране.
        # После создания настоящего WorkPlan он больше не должен появляться в журналах.
        WaybillService.delete(selection, current_user.id)
    except (NotFoundError, ValidationError) as exc:
        return ajax_error(str(exc))
    return ajax_ok(
        f"План {plan.number} создан.",
        plan=WorkPlanService.serialize_plan(plan, current_user),
        redirect=url_for("work_orders.plan_page", plan_id=plan.id),
    )


@work_orders_bp.route("/plan/complete", methods=["POST"])
@login_required
@permission_required(PERM_WAYBILLS_STATUS_CHANGE)
def plan_complete():
    plan = _current_plan()
    if plan is None or not any(s.deleted_at is None for s in plan.stops):
        return ajax_error("Нет активного плана для завершения.")
    try:
        WaybillService.complete(plan, current_user.id)
    except ValidationError as exc:
        return ajax_error(str(exc))
    closed = WorkOrderService.serialize_plan(None)
    return ajax_ok(
        "Путевой лист завершён. Входящие дефекты отмечены как выполненные.",
        plan=closed,
        completed=True,
    )
