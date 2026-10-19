"""Маршруты дефектов."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.core.address import load_address_selection_token
from app.core.decorators import permission_required, request_or_legacy_defect_permission_required
from app.core.geo import BboxError, map_payload, parse_bbox
from app.core.exceptions import NotFoundError, ValidationError
from app.core.navigation import back_navigation
from app.core.field_permissions import FieldPermissionService
from app.core.forms_utils import form_errors_message
from app.core.http import ajax_error, ajax_ok, is_ajax
from app.core.upload_utils import resolve_download_filename, resolve_storage_path
from app.extensions import db
from app.models.auth.constants import (
    PERM_DEFECTS_CREATE,
    PERM_DEFECTS_DELETE,
    PERM_DEFECTS_EDIT,
    PERM_DEFECTS_FILE_DELETE,
    PERM_DEFECTS_FILE_UPLOAD,
    PERM_DEFECTS_STATUS_CHANGE,
    PERM_DEFECTS_VIEW,
    PERM_REQUESTS_CREATE,
    PERM_REQUESTS_DELETE,
    PERM_REQUESTS_EDIT,
    PERM_REQUESTS_VIEW,
)
from app.models.communication.comment import Comment
from app.models.enums import EntityType
from app.models.maps.work_map_point import WorkMapPoint
from app.models.files.attachment import Attachment
from app.modules.defects.blueprint import defects_bp
from app.modules.defects.forms import (
    DefectAttachmentForm,
    DefectCommentForm,
    DefectCompletionForm,
    DefectFilterForm,
    DefectForm,
    DefectStatusForm,
)
from app.modules.defects.repositories import DefectFilter, DefectRepository
from app.modules.defects.services import DefectPayload, DefectService
from app.modules.tasks.services import TaskService, parse_due_at
from app.modules.defects.workflow import (
    STATUS_FIXED,
    STATUS_IN_PROGRESS,
    STATUS_OPEN,
    ALLOWED_TRANSITIONS,
    can_transition,
)
from app.modules.requests.districts import normalize_request_district
from app.modules.requests.repositories import RequestRepository
from app.modules.requests.services import RequestService


def _status_choices(*, current: str = "") -> list[tuple[str, str]]:
    return [
        (status.code, status.name)
        for status in DefectRepository.get_statuses()
        if status.code != STATUS_FIXED or status.code == current
    ]


def _prepare_completion_form(form: DefectCompletionForm, item: Defect | None = None) -> None:
    from app.modules.work_orders.blank_service import OrderBlankService

    users = RequestRepository.get_users()
    form.completion_by_id.choices = [("", "Выберите исполнителя")] + [
        (str(user.id), user.full_name) for user in users
    ]
    if request.method == "GET":
        if item and item.completion_at:
            value = item.completion_at
            if value.tzinfo is None:
                value = value.replace(tzinfo=ZoneInfo("UTC"))
            local_value = value.astimezone(ZoneInfo("Europe/Moscow"))
            form.completion_date.data = local_value.date()
            form.completion_time.data = local_value.time().replace(second=0, microsecond=0, tzinfo=None)
        else:
            local_now = datetime.now(ZoneInfo("Europe/Moscow")).replace(second=0, microsecond=0)
            form.completion_date.data = local_now.date()
            form.completion_time.data = local_now.time().replace(tzinfo=None)
        form.completion_by_id.data = (
            str(item.completion_by_id) if item and item.completion_by_id else str(current_user.id)
        )
        form.completion_form_number.data = item.completion_form_number if item else ""
        form.completion_description.data = item.completion_description if item else ""
        fields = OrderBlankService.fields_of(
            OrderBlankService.for_defect_direct(item.id) if item is not None else None
        )
        form.order_producer.data = fields["producer"]
        form.order_crew_count.data = fields["crew_count"]
        form.order_crew_lead.data = fields["crew_lead"]
        form.order_crew_members.data = fields["crew_members"]
        form.order_lift_responsible.data = fields["lift_responsible"]
        form.order_issuer.data = fields["issuer"]
        form.order_briefing.data = fields["briefing_conductor"]


def _uuid_or_none(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _payload_from_form(form: DefectForm, entity=None) -> DefectPayload:
    fp = FieldPermissionService.resolve_field
    u, m = current_user, "defects"

    def field(code, submitted, default=None):
        raw = fp(u, m, code, submitted, entity)
        return default if raw is None and entity is None else raw

    address = field("address", form.address.data, default="") or ""
    signed = load_address_selection_token(form.address_selection_token.data)
    signed_normalized = str((signed or {}).get("normalized_address") or "").strip()
    signed_ok = bool(signed_normalized) and address.strip() in {signed_normalized, signed_normalized[:500]}

    def machine(code, default=None):
        if entity is not None and not FieldPermissionService.can_edit_field(u, m, "address"):
            return getattr(entity, code, default)
        if signed_ok:
            return signed.get(code, default)
        if entity is not None and address.strip() == (entity.address or "").strip():
            return getattr(entity, code, default)
        return default

    def coord(code):
        if (form.coordinates_source.data or "").strip() in {"manual", "cleared"}:
            value = getattr(form, code).data
            try:
                return Decimal(str(value)) if value not in (None, "") else None
            except (InvalidOperation, TypeError, ValueError):
                return None
        value = machine(code)
        if value in (None, ""):
            return None
        try:
            return Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None

    return DefectPayload(
        number=field("number", form.number.data, default=DefectRepository.next_number()) or DefectRepository.next_number(),
        description=field("description", form.description.data, default="") or "",
        category_id=_uuid_or_none(str(field("category_id", form.category_id.data, default="") or "")),
        address=address,
        original_address=machine("original_address", default=address),
        normalized_address=machine("normalized_address"),
        region=machine("region"),
        district=normalize_request_district(field("district", form.district.data, default=None)),
        settlement=machine("settlement"),
        street=machine("street"),
        house=machine("house"),
        address_source=machine("address_source"),
        address_external_id=machine("address_external_id"),
        latitude=coord("latitude"),
        longitude=coord("longitude"),
        responsible_id=_uuid_or_none(str(field("responsible_id", form.responsible_id.data, default="") or "")),
        executor_id=_uuid_or_none(str(field("executor_id", form.executor_id.data, default="") or "")),
        due_at=parse_due_at(form.due_at.data),
        pp=(field("pp", form.pp.data, default="") or "").strip() or None,
        reported_date=form.reported_date.data,
        reported_time=form.reported_time.data,
        coordinates_source=(form.coordinates_source.data or "").strip() or (getattr(entity, "coordinates_source", None) if entity else None),
    )


def _prepare_form(form: DefectForm, *, current_status: str = "") -> None:
    form.category_id.choices = [(str(c.id), c.name) for c in DefectRepository.get_categories()]
    form.responsible_id.choices = [("", "Не назначен")] + [
        (str(u.id), u.full_name) for u in DefectRepository.get_masters()
    ]
    form.executor_id.choices = [("", "Не назначен")] + [
        (str(u.id), u.full_name) for u in TaskService.executors()
    ]
    form.status_code.choices = _status_choices(current=current_status)


def _defect_save_error(form: DefectForm, action: str, mode: str, message: str, item: Defect | None = None):
    """Показывает причину, почему дефект не сохранился."""
    if is_ajax():
        return ajax_error(
            message,
            html=render_template(
                "defects/partials/form_modal.html",
                form=form,
                form_action=action,
                mode=mode,
                item=item,
                error_message=message,
            ),
        )
    flash(message, "danger")
    return render_template("defects/form.html", form=form, mode=mode, item=item, error_message=message)


def _prepare_filter(form: DefectFilterForm) -> None:
    form.status_id.choices = [("", "Все статусы")] + [(str(s.id), s.name) for s in DefectRepository.get_statuses()]
    form.category_id.choices = [("", "Все категории")] + [(str(c.id), c.name) for c in DefectRepository.get_categories()]


@defects_bp.route("/")
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def index():
    filter_form = DefectFilterForm(request.args)
    _prepare_filter(filter_form)
    return render_template(
        "defects/index.html",
        filter_form=filter_form,
        journals=RequestRepository.get_journals(),
        tab="defects",
    )


@defects_bp.route("/table")
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def table():
    filters = DefectFilter(
        q=request.args.get("q", ""),
        number=request.args.get("number", ""),
        district=request.args.get("district", ""),
        status_id=request.args.get("status_id", ""),
        category_id=request.args.get("category_id", ""),
        sort_by=request.args.get("sort_by", "reported_date"),
        sort_dir=request.args.get("sort_dir", "desc"),
    )
    per_page = request.args.get("per_page", 10, type=int)
    if per_page not in {10, 25, 50, 100}:
        per_page = 10
    pagination = DefectRepository.paginated_list(
        filters,
        page=request.args.get("page", 1, type=int),
        per_page=per_page,
    )
    return jsonify(
        {
            "entity": "defect",
            "table_html": render_template("defects/partials/table.html", pagination=pagination),
            "pagination_html": render_template("defects/partials/pagination.html", pagination=pagination),
        }
    )


@defects_bp.route("/map.json")
@login_required
@permission_required(PERM_DEFECTS_VIEW)
def map_json():
    try:
        bbox = parse_bbox(request.args)
    except BboxError as exc:
        return jsonify({"ok": False, "message": str(exc), "points": [], "geojson": {"type": "FeatureCollection", "features": []}}), 400
    points = DefectRepository.map_points(
        DefectFilter(
            q=request.args.get("q", ""),
            number=request.args.get("number", ""),
            district=request.args.get("district", ""),
            status_id=request.args.get("status_id", ""),
            category_id=request.args.get("category_id", ""),
        ),
        bbox=bbox,
    )
    return jsonify(map_payload(points))


@defects_bp.route("/new", methods=["GET", "POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_CREATE, PERM_DEFECTS_CREATE)
def create():
    form = DefectForm()
    _prepare_form(form)
    if request.method == "GET":
        form.number.data = DefectRepository.next_number()
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Europe/Moscow"))
        form.reported_date.data, form.reported_time.data = now.date(), now.time().replace(second=0, microsecond=0)
    if form.validate_on_submit():
        try:
            item = DefectService.create(_payload_from_form(form), current_user.id)
            if is_ajax():
                return ajax_ok("Дефект создан.", id=str(item.id), redirect=url_for("defects.detail", defect_id=item.id))
            flash("Дефект создан.", "success")
            return redirect(url_for("defects.detail", defect_id=item.id))
        except ValidationError as exc:
            return _defect_save_error(form, url_for("defects.create"), "create", str(exc))
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Не удалось создать дефект")
            return _defect_save_error(
                form,
                url_for("defects.create"),
                "create",
                "Не удалось сохранить дефект. Проверьте номер, дату, время, категорию и адрес.",
            )
    elif is_ajax() and request.method == "POST":
        return ajax_error(form_errors_message(form), html=render_template(
            "defects/partials/form_modal.html",
            form=form,
            form_action=url_for("defects.create"),
            mode="create",
            error_message=form_errors_message(form),
        ))
    if is_ajax():
        return render_template("defects/partials/form_modal.html", form=form, form_action=url_for("defects.create"), mode="create")
    return render_template("defects/form.html", form=form, mode="create")


@defects_bp.route("/<uuid:defect_id>")
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def detail(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    comments = list(
        Comment.query.filter_by(entity_type=EntityType.DEFECT.value, entity_id=item.id, deleted_at=None)
        .order_by(Comment.created_at.desc())
        .all()
    )
    attachments = list(
        Attachment.query.filter_by(entity_type=EntityType.DEFECT.value, entity_id=item.id, deleted_at=None)
        .order_by(Attachment.created_at.desc())
        .all()
    )
    status_form = DefectStatusForm()
    current_code = item.status.code if item.status else ""
    status_form.status_code.choices = [
        (s.code, s.name)
        for s in DefectRepository.get_statuses()
        if can_transition(current_code, s.code) and s.code != STATUS_FIXED
    ]
    completion_form = DefectCompletionForm()
    _prepare_completion_form(completion_form, item)
    can_complete = bool(
        item.status
        and item.status.code in {STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_FIXED}
        and DefectService.can_change_status(item, current_user.id)
    )
    history = list(item.history)[:50]
    back_url, back_label = back_navigation(fallback="/requests/?tab=defects")
    from app.modules.work_orders.blank_service import OrderBlankService
    from app.modules.work_orders.plan_service import ENTITY_DEFECT, WorkPlanService
    active_assignments = WorkPlanService.active_assignments(ENTITY_DEFECT, item.id)
    completion_blank = OrderBlankService.citation_for_defect(item.id)
    map_points = list(
        db.session.scalars(
            db.select(WorkMapPoint)
            .where(
                WorkMapPoint.entity_type == "defect",
                WorkMapPoint.entity_id == item.id,
                WorkMapPoint.active_filter(),
            )
            .order_by(WorkMapPoint.sequence)
        )
    )
    return render_template(
        "defects/detail.html",
        item=item,
        comments=comments,
        attachments=attachments,
        comment_form=DefectCommentForm(),
        attachment_form=DefectAttachmentForm(),
        status_form=status_form,
        completion_form=completion_form,
        can_complete=can_complete,
        history=history,
        back_url=back_url,
        back_label=back_label,
        active_assignments=active_assignments,
        completion_blank=completion_blank,
        map_points=map_points,
        linked_task=TaskService.for_defect(item.id),
    )


@defects_bp.route("/<uuid:defect_id>/edit", methods=["GET", "POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_EDIT, PERM_DEFECTS_EDIT)
def edit(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    form = DefectForm(obj=item)
    _prepare_form(form, current_status=item.status.code if item.status else "")
    if request.method == "GET":
        form.category_id.data = str(item.category_id)
        form.responsible_id.data = str(item.responsible_id) if item.responsible_id else ""
        form.executor_id.data = str(item.executor_id) if item.executor_id else ""
        linked = TaskService.for_defect(item.id)
        if linked is not None and linked.due_at is not None:
            from zoneinfo import ZoneInfo

            from app.models.base import as_utc_aware

            local_due = as_utc_aware(linked.due_at).astimezone(ZoneInfo("Europe/Moscow"))
            form.due_at.data = local_due.replace(tzinfo=None)
        form.district.data = normalize_request_district(item.district) or ""
        form.status_code.data = item.status.code if item.status else ""
    if form.validate_on_submit():
        try:
            previous_status = item.status.code if item.status else ""
            DefectService.update(item, _payload_from_form(form, item), current_user.id)
            requested_status = (form.status_code.data or "").strip()
            if (
                requested_status
                and requested_status != previous_status
                and current_user.has_any_permission(PERM_REQUESTS_EDIT, PERM_DEFECTS_STATUS_CHANGE)
                and current_user.can_edit_field("defects", "status_id")
            ):
                DefectService.change_status(
                    item,
                    requested_status,
                    current_user.id,
                    comment="Статус изменён при редактировании дефекта",
                    enforce_transition=False,
                )
            if is_ajax():
                return ajax_ok("Дефект обновлён.", id=str(item.id))
            flash("Дефект обновлён.", "success")
            return redirect(url_for("defects.detail", defect_id=item.id))
        except ValidationError as exc:
            return _defect_save_error(
                form,
                url_for("defects.edit", defect_id=item.id),
                "edit",
                str(exc),
                item,
            )
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Не удалось обновить дефект")
            return _defect_save_error(
                form,
                url_for("defects.edit", defect_id=item.id),
                "edit",
                "Не удалось сохранить дефект. Проверьте номер, дату, время, категорию и адрес.",
                item,
            )
    elif is_ajax() and request.method == "POST":
        message = form_errors_message(form)
        return ajax_error(
            message,
            html=render_template(
                "defects/partials/form_modal.html",
                form=form,
                form_action=url_for("defects.edit", defect_id=item.id),
                mode="edit",
                item=item,
                error_message=message,
            ),
        )
    if is_ajax():
        return render_template(
            "defects/partials/form_modal.html",
            form=form,
            form_action=url_for("defects.edit", defect_id=item.id),
            mode="edit",
            item=item,
        )
    return render_template("defects/form.html", form=form, mode="edit", item=item)


@defects_bp.route("/<uuid:defect_id>/delete", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_DELETE, PERM_DEFECTS_DELETE)
def delete(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    try:
        if current_user.is_admin:
            DefectService.purge(item, current_user.id)
            message = "Дефект удалён полностью."
        else:
            DefectService.delete(item, current_user.id)
            message = "Дефект удалён."
    except ValidationError as exc:
        if is_ajax():
            return ajax_error(str(exc))
        flash(str(exc), "danger")
        return redirect(url_for("defects.detail", defect_id=item.id))
    flash(message, "success")
    if is_ajax():
        return ajax_ok(message)
    return redirect(url_for("defects.index"))


@defects_bp.route("/<uuid:defect_id>/status", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def change_status(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    form = DefectStatusForm()
    form.status_code.choices = [(s.code, s.name) for s in DefectRepository.get_statuses()]
    payload = request.get_json(silent=True) or {}
    status_code = (form.status_code.data or payload.get("status_code") or request.form.get("status_code") or "").strip()
    comment = form.comment.data or payload.get("comment")
    if not status_code:
        if is_ajax():
            return ajax_error("Укажите статус.")
        flash("Укажите статус.", "danger")
        return redirect(url_for("defects.detail", defect_id=item.id))
    try:
        DefectService.change_status(item, status_code, current_user.id, comment)
        if is_ajax():
            return ajax_ok("Статус обновлён.")
        flash("Статус обновлён.", "success")
    except ValidationError as exc:
        if is_ajax():
            return ajax_error(str(exc))
        flash(str(exc), "danger")
    return redirect(url_for("defects.detail", defect_id=item.id))


@defects_bp.route("/<uuid:defect_id>/complete", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def complete_defect(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        if is_ajax():
            return ajax_error("Дефект не найден.", status=404)
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    form = DefectCompletionForm()
    _prepare_completion_form(form, item)
    if not form.validate_on_submit():
        message = form_errors_message(form)
        if is_ajax():
            return ajax_error(message, status=400)
        flash(message, "danger")
        return redirect(url_for("defects.detail", defect_id=item.id))
    try:
        item = DefectService.complete_defect(
            item,
            current_user.id,
            completion_at=datetime.combine(form.completion_date.data, form.completion_time.data),
            completion_by_id=_uuid_or_none(form.completion_by_id.data),
            completion_form_number=form.completion_form_number.data,
            completion_description=form.completion_description.data,
        )
        from app.models.auth.user import User
        from app.modules.work_orders.blank_service import OrderBlankService

        performer_id = _uuid_or_none(form.completion_by_id.data)
        performer = db.session.get(User, performer_id) if performer_id else None
        OrderBlankService.save_defect(
            item.id,
            current_user.id,
            {
                "order_number": form.completion_form_number.data or "",
                "producer": (form.order_producer.data or "") or (performer.full_name if performer else ""),
                "crew_count": form.order_crew_count.data or "",
                "crew_lead": form.order_crew_lead.data or "",
                "crew_members": form.order_crew_members.data or "",
                "lift_responsible": form.order_lift_responsible.data or "",
                "issuer": form.order_issuer.data or "",
                "briefing_conductor": form.order_briefing.data or "",
            },
            issued_on=form.completion_date.data,
            closed_by_id=performer_id,
        )
        if is_ajax():
            return ajax_ok("Дефект выполнен.", id=str(item.id))
        flash("Дефект выполнен.", "success")
    except ValidationError as exc:
        if is_ajax():
            return ajax_error(str(exc), status=400)
        flash(str(exc), "danger")
    return redirect(url_for("defects.detail", defect_id=item.id))


@defects_bp.route("/<uuid:defect_id>/comment", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def add_comment(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    form = DefectCommentForm()
    if form.validate_on_submit():
        DefectService.add_comment(item, form.body.data or "", current_user.id)
        flash("Комментарий добавлен.", "success")
    return redirect(url_for("defects.detail", defect_id=item.id))


@defects_bp.route("/<uuid:defect_id>/attachment", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_EDIT, PERM_DEFECTS_FILE_UPLOAD)
def add_attachment(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        flash("Дефект не найден.", "danger")
        return redirect(url_for("defects.index"))
    form = DefectAttachmentForm()
    if form.validate_on_submit():
        try:
            DefectService.add_attachments(item, request.files.getlist(form.files.name), current_user.id)
            flash("Файлы загружены.", "success")
        except ValidationError as exc:
            flash(str(exc), "danger")
    return redirect(url_for("defects.detail", defect_id=item.id))


@defects_bp.route("/<uuid:defect_id>/attachment/<uuid:attachment_id>/download")
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def download_attachment(defect_id: uuid.UUID, attachment_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    attachment = db.session.get(Attachment, attachment_id)
    if item is None or attachment is None or attachment.entity_id != item.id:
        flash("Файл не найден.", "danger")
        return redirect(url_for("defects.index"))
    path = resolve_storage_path(attachment.storage_key)
    return send_file(path, download_name=resolve_download_filename(attachment.file_name), as_attachment=request.args.get("inline") != "1")


@defects_bp.route("/<uuid:defect_id>/attachment/<uuid:attachment_id>/delete", methods=["POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_EDIT, PERM_DEFECTS_FILE_DELETE)
def delete_attachment(defect_id: uuid.UUID, attachment_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    attachment = db.session.get(Attachment, attachment_id)
    if item is None or attachment is None:
        flash("Файл не найден.", "danger")
        return redirect(url_for("defects.index"))
    try:
        DefectService.delete_attachment(item, attachment, current_user.id)
        flash("Файл удалён.", "success")
    except (NotFoundError, ValidationError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("defects.detail", defect_id=item.id))


@defects_bp.route("/<uuid:defect_id>/coords", methods=["GET", "POST"])
@login_required
@request_or_legacy_defect_permission_required(PERM_REQUESTS_VIEW, PERM_DEFECTS_VIEW)
def ensure_coords(defect_id: uuid.UUID):
    item = DefectRepository.get_by_id(defect_id)
    if item is None:
        return jsonify({"success": False, "message": "Не найден"}), 404
    if item.latitude is not None and item.longitude is not None:
        return jsonify({"success": True, "latitude": float(item.latitude), "longitude": float(item.longitude), "address": item.address})
    persist = current_user.has_any_permission(PERM_REQUESTS_EDIT, PERM_DEFECTS_EDIT)
    dummy = type("P", (), {})()
    dummy.address = item.address
    dummy.normalized_address = item.normalized_address
    dummy.original_address = item.original_address
    dummy.region = item.region
    dummy.district = item.district
    dummy.settlement = item.settlement
    dummy.street = item.street
    dummy.house = item.house
    dummy.address_source = item.address_source
    dummy.address_external_id = item.address_external_id
    dummy.latitude = item.latitude
    dummy.longitude = item.longitude
    RequestService._prepare_address(dummy)
    if dummy.latitude is None or dummy.longitude is None:
        return jsonify({"success": False, "message": "Координаты не заданы. Укажите точку на карте: неточный адрес не ставится автоматически."})
    if persist:
        item.latitude = dummy.latitude
        item.longitude = dummy.longitude
        item.coordinates_source = "geocoder"
        item.geocode_quality = "EXACT" if item.house else "STREET"
        db.session.commit()
    return jsonify({"success": True, "latitude": float(dummy.latitude), "longitude": float(dummy.longitude), "address": item.address})
