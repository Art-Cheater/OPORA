"""Маршруты модуля объектов."""

from __future__ import annotations

import uuid
from pathlib import Path

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from app.core.decorators import admin_required, permission_required
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.core.field_permissions import FieldPermissionService
from app.core.forms_utils import form_errors_message
from app.core.http import ajax_error, ajax_ok, is_ajax
from app.models.auth.constants import (
    PERM_OBJECTS_CREATE,
    PERM_OBJECTS_DELETE,
    PERM_OBJECTS_EDIT,
    PERM_OBJECTS_VIEW,
)
from app.modules.objects.blueprint import objects_bp
from app.models.base import format_local_dt
from app.modules.objects.forms import (
    OBJECT_KIND_LABELS,
    OBJECT_STATUS_LABELS,
    ObjectFilterForm,
    ObjectForm,
    ObjectImportForm,
    ObjectPhotoForm,
)
from app.modules.objects.repositories import ObjectFilter, ObjectRepository
from app.modules.objects.services import ObjectPayload, ObjectService
from app.modules.objects.survey_service import FLAG_LABELS, KIND_LABELS, TYPE_LABELS, ObjectSurveyService


def _photo_items(obj, *, can_delete: bool) -> list[dict]:
    return [
        {
            "name": photo.file_name,
            "mime": photo.mime_type,
            "preview_url": url_for(
                "objects.download_photo",
                object_id=obj.id,
                attachment_id=photo.id,
                inline=1,
            ),
            "download_url": url_for("objects.download_photo", object_id=obj.id, attachment_id=photo.id),
            "delete_url": url_for("objects.delete_photo", object_id=obj.id, attachment_id=photo.id),
            "can_delete": can_delete,
            "created_at": format_local_dt(photo.created_at),
        }
        for photo in ObjectService.list_photos(obj.id)
    ]


def _payload(form: ObjectForm, obj=None) -> ObjectPayload:
    from app.core.builtin_field_service import BuiltinFieldService as BFS

    fp = FieldPermissionService.resolve_field
    user, module = current_user, "objects"

    def field(code, submitted, default=None, attr=None):
        raw = fp(user, module, code, submitted, obj)
        return BFS.value_or_default(
            module,
            code,
            raw,
            default=default,
            entity=obj,
            attr=attr,
        )

    return ObjectPayload(
        name=field("name", form.full_name.data or "", default="", attr="name"),
        work_type=field("work_type", form.work_type.data, default=None),
        object_kind=field("object_kind", form.object_kind.data, default="planned"),
        address=field("address", form.address.data, default=""),
        plan_year=field("plan_year", form.plan_year.data, default=None),
        work_deadline=field("work_deadline", form.work_deadline.data, default=None),
        contract_number=field("contract_number", form.contract_number.data, default=None),
        contract_date=field("contract_date", form.contract_date.data, default=None),
        contractor_name=field("contractor_name", form.contractor_name.data, default=None),
        contract_amount=field("contract_amount", form.contract_amount.data, default=None),
        budget_amount=field("budget_amount", form.budget_amount.data, default=None),
        court_decision_number=field(
            "court_decision_number",
            form.court_decision_number.data,
            default=None,
        ),
        kind_comment=field("kind_comment", form.kind_comment.data, default=None),
        result_text=field("result_text", form.result_text.data, default=None),
        source_sheet=obj.source_sheet if obj is not None else None,
        notes=field("notes", form.notes.data, default=None),
        status=field("status", form.status.data or "free", default="free"),
        create_draft_project=bool(getattr(form, "create_draft_project", None) and form.create_draft_project.data),
        latitude=form.latitude.data,
        longitude=form.longitude.data,
    )


def _prepare_object_form(form: ObjectForm) -> None:
    from app.core.builtin_field_service import BuiltinFieldService

    BuiltinFieldService.apply_to_form(form, "objects")
    form.notes.label.text = "Основание для проведения работ"


def _object_filters_from_request() -> ObjectFilter:
    return ObjectFilter(
        q=request.args.get("q", ""),
        statuses=[item for item in request.args.getlist("status") if item],
        object_kinds=[item for item in request.args.getlist("object_kind") if item],
        plan_year=request.args.get("plan_year", ""),
        contractor_name=request.args.get("contractor_name", ""),
        deadline_from=request.args.get("deadline_from", ""),
        deadline_to=request.args.get("deadline_to", ""),
        sort_by=request.args.get("sort_by", "created_at"),
        sort_dir=request.args.get("sort_dir", "desc"),
    )


def _uuid_or_none(value: str) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


@objects_bp.route("/api/choices")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def api_choices():
    extra_ids = []
    for raw in request.args.getlist("id"):
        parsed = _uuid_or_none(raw)
        if parsed is not None:
            extra_ids.append(parsed)
    free_only = request.args.get("free_only", "").strip().lower() in {"1", "true", "yes"}
    try:
        limit = min(max(int(request.args.get("limit", 20)), 1), 20)
    except (TypeError, ValueError):
        limit = 20
    items = ObjectRepository.list_choices(
        q=request.args.get("q", ""),
        limit=limit,
        extra_ids=extra_ids,
        free_only=free_only,
    )
    return jsonify(
        {
            "items": [
                {"id": str(item.id), "label": ObjectRepository.label_for_select(item)}
                for item in items
            ]
        }
    )


@objects_bp.route("/search")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def search():
    """Autocomplete объектов: q >= 2, limit <= 20."""
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"items": []})
    try:
        limit = min(max(int(request.args.get("limit", 20)), 1), 20)
    except (TypeError, ValueError):
        limit = 20
    items = ObjectRepository.list_choices(q=q, limit=limit, free_only=False)
    return jsonify(
        {
            "items": [
                {"id": str(item.id), "label": ObjectRepository.label_for_select(item)}
                for item in items
            ]
        }
    )


def _render_form_modal(form: ObjectForm, form_action: str, modal_title: str, *, mode: str = "create"):
    return render_template(
        "objects/partials/form_modal.html",
        form=form,
        form_action=form_action,
        modal_title=modal_title,
        mode=mode,
    )


@objects_bp.route("/")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def index():
    filter_form = ObjectFilterForm(request.args)
    import_form = ObjectImportForm()
    return render_template(
        "objects/index.html",
        filter_form=filter_form,
        import_form=import_form,
        status_labels=OBJECT_STATUS_LABELS,
        kind_labels=OBJECT_KIND_LABELS,
    )


@objects_bp.route("/map.json")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def map_json():
    from sqlalchemy import select

    from app.core.geo import BboxError, map_payload, parse_bbox
    from app.models.work_objects.work_object import WorkObject

    try:
        bbox = parse_bbox(request.args)
    except BboxError as exc:
        return jsonify({"ok": False, "message": str(exc), "points": [], "geojson": {"type": "FeatureCollection", "features": []}}), 400
    stmt = select(WorkObject).where(
        WorkObject.active_filter(),
        WorkObject.latitude.isnot(None),
        WorkObject.longitude.isnot(None),
    )
    if bbox:
        min_lat, max_lat, min_lon, max_lon = bbox
        stmt = stmt.where(
            WorkObject.latitude >= min_lat,
            WorkObject.latitude <= max_lat,
            WorkObject.longitude >= min_lon,
            WorkObject.longitude <= max_lon,
        )
    points = []
    for item in db.session.scalars(stmt.limit(500)):
        points.append(
            {
                "id": str(item.id),
                "type": "object",
                "entity_type": "object",
                "number": item.contract_number or "",
                "address": item.display_address,
                "lat": float(item.latitude),
                "lng": float(item.longitude),
                "url": url_for("objects.detail", object_id=item.id),
            }
        )
    return jsonify(map_payload(points))


@objects_bp.route("/table")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def table():
    filters = _object_filters_from_request()
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 20, type=int)
    pagination = ObjectRepository.paginated_list(filters, page=page, per_page=per_page)
    html = render_template(
        "objects/partials/table.html",
        pagination=pagination,
        items=pagination.items,
        status_labels=OBJECT_STATUS_LABELS,
        kind_labels=OBJECT_KIND_LABELS,
    )
    pager = render_template(
        "objects/partials/pagination.html",
        pagination=pagination,
    )
    return jsonify({"table_html": html, "pagination_html": pager})


@objects_bp.route("/new", methods=["GET", "POST"])
@objects_bp.route("/create", methods=["GET", "POST"])
@login_required
@permission_required(PERM_OBJECTS_CREATE)
def create():
    form = ObjectForm()
    _prepare_object_form(form)
    if request.method == "GET":
        form.status.data = "free"
        form.work_type.data = "Устройство наружного освещения"
        form.create_draft_project.data = True
    if form.validate_on_submit():
        try:
            obj = ObjectService.create(_payload(form), current_user.id)
            flash("Объект создан.", "success")
            if is_ajax():
                return ajax_ok("Объект создан.", redirect_url=url_for("objects.detail", object_id=obj.id))
            return redirect(url_for("objects.detail", object_id=obj.id))
        except ValidationError as exc:
            if is_ajax():
                return ajax_error(
                    str(exc),
                    html=_render_form_modal(form, url_for("objects.create"), "Новый объект"),
                )
            flash(str(exc), "danger")
    elif request.method == "POST" and is_ajax():
        return ajax_error(
            form_errors_message(form),
            html=_render_form_modal(form, url_for("objects.create"), "Новый объект"),
        )
    if is_ajax() and request.method == "GET":
        return _render_form_modal(form, url_for("objects.create"), "Новый объект")
    return render_template("objects/form.html", form=form, mode="create")


@objects_bp.route("/import", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_CREATE)
def import_plan():
    form = ObjectImportForm()
    if not form.validate_on_submit():
        flash(form_errors_message(form) or "Выберите файл Excel (.xlsx).", "danger")
        return redirect(url_for("objects.index"))

    upload = form.file.data
    filename = secure_filename(upload.filename or "plan.xlsx")
    if not filename.lower().endswith(".xlsx"):
        flash("Нужен файл формата .xlsx.", "danger")
        return redirect(url_for("objects.index"))

    upload_dir = Path(current_app.instance_path) / "imports"
    upload_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = upload_dir / f"{uuid.uuid4().hex}_{filename}"
    try:
        upload.save(tmp_path)
        result = ObjectService.import_from_lighting_plan(tmp_path, current_user.id)
        flash(
            f"Импорт завершён: создано {result.created}, обновлено {result.updated}, "
            f"пропущено {result.skipped} (всего строк с названиями: {result.total}).",
            "success",
        )
    except ValidationError as exc:
        flash(str(exc), "danger")
    except Exception as exc:  # noqa: BLE001 — показать пользователю понятную ошибку файла
        current_app.logger.exception("Ошибка импорта объектов")
        flash(f"Не удалось импортировать файл: {exc}", "danger")
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return redirect(url_for("objects.index"))


@objects_bp.route("/wipe", methods=["POST"])
@login_required
@admin_required
def wipe():
    """Мягко удалить свободные объекты — перед повторным импортом из Excel (только admin)."""
    count, skipped = ObjectService.wipe_all(current_user.id)
    if skipped:
        flash(
            f"Удалено объектов: {count}. Пропущено занятых (проект/торги/контракт): {skipped}.",
            "warning",
        )
    else:
        flash(f"Удалено объектов: {count}. Можно заново импортировать файл.", "success")
    return redirect(url_for("objects.index"))


@objects_bp.route("/<uuid:object_id>")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def detail(object_id: uuid.UUID):
    from app.extensions import db
    from app.models.enums import ProjectStatus
    from app.models.projects.project import Project

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        flash("Объект не найден.", "danger")
        return redirect(url_for("objects.index"))

    has_active_project = (
        db.session.scalar(
            db.select(Project.id).where(
                Project.object_id == obj.id,
                Project.active_filter(),
                Project.status.notin_(
                    [
                        ProjectStatus.COMPLETED.value,
                        ProjectStatus.CANCELLED.value,
                        ProjectStatus.ARCHIVED.value,
                    ]
                ),
            ).limit(1)
        )
        is not None
    )
    suggested = ObjectService.suggested_project_status(obj.result_text)
    chain = ObjectService.related_chain(obj)
    linked_project = chain["project"]
    linked_tender = chain["tender"]
    linked_contract = chain["contract"]
    linked_contracts = chain.get("contracts") or []
    linked_projects = chain.get("projects") or []
    can_create_project = (not has_active_project) and obj.status not in (
        "in_tender",
        "completed",
        "archived",
    )
    can_create_contract = ObjectService.can_create_contract_from_plan(obj) and linked_contract is None
    survey_summary = ObjectSurveyService.summary(obj.id)
    can_edit_photos = current_user.has_permission(PERM_OBJECTS_EDIT)
    ctx = {
        "obj": obj,
        "status_labels": OBJECT_STATUS_LABELS,
        "kind_labels": OBJECT_KIND_LABELS,
        "suggested_project_status": suggested,
        "can_create_project": can_create_project,
        "can_create_contract": can_create_contract,
        "can_edit_survey": current_user.has_permission(PERM_OBJECTS_EDIT),
        "survey_summary": survey_summary,
        "survey_kind_labels": KIND_LABELS,
        "survey_type_labels": TYPE_LABELS,
        "linked_project": linked_project,
        "linked_projects": linked_projects,
        "linked_tender": linked_tender,
        "linked_contract": linked_contract,
        "linked_contracts": linked_contracts,
        "photo_form": ObjectPhotoForm(),
        "photo_items": _photo_items(obj, can_delete=can_edit_photos),
        "can_edit_photos": can_edit_photos,
    }
    if is_ajax() and not request.args.get("full"):
        return render_template("objects/partials/detail_modal.html", **ctx)
    return render_template("objects/detail.html", **ctx)


@objects_bp.route("/<uuid:object_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def edit(object_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        flash("Объект не найден.", "danger")
        return redirect(url_for("objects.index"))
    form = ObjectForm(obj=obj)
    _prepare_object_form(form)
    if request.method == "GET":
        form.work_type.data = obj.work_type or "Устройство наружного освещения"
        form.object_kind.data = obj.object_kind or "planned"
        form.address.data = obj.address or obj.name
        form.full_name.data = obj.name
        form.plan_year.data = obj.plan_year
        form.work_deadline.data = obj.work_deadline
        form.contract_number.data = obj.contract_number
        form.contract_date.data = obj.contract_date
        form.contractor_name.data = obj.contractor_name
        form.contract_amount.data = obj.contract_amount
        form.budget_amount.data = obj.budget_amount
        form.court_decision_number.data = obj.court_decision_number
        form.kind_comment.data = obj.kind_comment
        form.result_text.data = obj.result_text
        form.notes.data = obj.notes
        form.status.data = obj.status
        form.latitude.data = obj.latitude
        form.longitude.data = obj.longitude
    if form.validate_on_submit():
        try:
            ObjectService.update(obj, _payload(form, obj), current_user.id)
            flash("Объект сохранён.", "success")
            if is_ajax():
                return ajax_ok(
                    "Объект сохранён.",
                    redirect_url=url_for("objects.detail", object_id=obj.id),
                )
            return redirect(url_for("objects.detail", object_id=obj.id))
        except ValidationError as exc:
            if is_ajax():
                return ajax_error(
                    str(exc),
                    html=_render_form_modal(
                        form, url_for("objects.edit", object_id=obj.id), "Редактирование объекта", mode="edit"
                    ),
                )
            flash(str(exc), "danger")
    elif request.method == "POST" and is_ajax():
        return ajax_error(
            form_errors_message(form),
            html=_render_form_modal(
                form, url_for("objects.edit", object_id=obj.id), "Редактирование объекта", mode="edit"
            ),
        )
    if is_ajax() and request.method == "GET":
        return _render_form_modal(
            form, url_for("objects.edit", object_id=obj.id), "Редактирование объекта", mode="edit"
        )
    return render_template("objects/form.html", form=form, mode="edit", obj=obj)


@objects_bp.route("/<uuid:object_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_DELETE)
def delete(object_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        flash("Объект не найден.", "danger")
        return redirect(url_for("objects.index"))
    try:
        ObjectService.soft_delete(obj, current_user.id)
        flash("Объект удалён.", "success")
        if is_ajax():
            return ajax_ok("Объект удалён.")
    except ValidationError as exc:
        if is_ajax():
            return ajax_error(str(exc))
        flash(str(exc), "danger")
        return redirect(url_for("objects.detail", object_id=object_id))
    return redirect(url_for("objects.index"))


def _survey_payload():
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


@objects_bp.route("/<uuid:object_id>/survey/poles.json")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def survey_poles(object_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    payload = ObjectSurveyService.payload_for(obj)
    return ajax_ok(
        poles=payload["poles"],
        photos=payload["photos"],
        summary=payload["summary"],
        kinds=KIND_LABELS,
        types=TYPE_LABELS,
        flags=FLAG_LABELS,
        can_edit=current_user.has_permission(PERM_OBJECTS_EDIT),
    )


@objects_bp.route("/<uuid:object_id>/survey/poles.json", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_create_pole(object_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    try:
        pole = ObjectSurveyService.create_pole(obj, _survey_payload(), current_user.id)
    except ValidationError as exc:
        return ajax_error(str(exc))
    return ajax_ok(
        "Опора добавлена.",
        pole=ObjectSurveyService.to_dict(pole),
        summary=ObjectSurveyService.summary(obj.id),
    )


@objects_bp.route("/<uuid:object_id>/survey/poles/<uuid:pole_id>.json", methods=["PATCH", "POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_update_pole(object_id: uuid.UUID, pole_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    try:
        pole = ObjectSurveyService.get_pole(obj, pole_id)
        pole = ObjectSurveyService.update_pole(obj, pole, _survey_payload(), current_user.id)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))
    return ajax_ok(
        "Опора обновлена.",
        pole=ObjectSurveyService.to_dict(pole),
        summary=ObjectSurveyService.summary(obj.id),
    )


@objects_bp.route("/<uuid:object_id>/survey/poles/<uuid:pole_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_delete_pole(object_id: uuid.UUID, pole_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    try:
        pole = ObjectSurveyService.get_pole(obj, pole_id)
        ObjectSurveyService.delete_pole(obj, pole, current_user.id)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    return ajax_ok("Опора удалена.", summary=ObjectSurveyService.summary(obj.id))


@objects_bp.route("/<uuid:object_id>/survey/city-poles.json")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def survey_city_poles(object_id: uuid.UUID):
    """Подложка городских опор мониторинга. Точки объекта сюда не пишутся."""
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    from app.core.geo.bbox import BboxError
    from app.modules.irz import poles

    try:
        bbox = poles.parse_map_bbox(request.args)
    except BboxError as exc:
        return jsonify({"ok": False, "message": str(exc), "type": "FeatureCollection", "features": []}), 400
    payload = poles.poles_geojson(bbox, limit=min(poles.MAP_LIMIT, 1500))
    payload["ok"] = True
    return jsonify(payload)


@objects_bp.route("/<uuid:object_id>/survey/photos", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_add_photos(object_id: uuid.UUID):
    from app.core.upload_utils import collect_upload_files

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    files = collect_upload_files(None, request.files.getlist("files"))
    try:
        ObjectSurveyService.add_photos(obj, files, current_user.id)
    except ValidationError as exc:
        return ajax_error(str(exc))
    payload = ObjectSurveyService.payload_for(obj)
    return ajax_ok("Фотографии добавлены.", **payload)


@objects_bp.route("/<uuid:object_id>/survey/poles/<uuid:pole_id>/photos", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_add_pole_photos(object_id: uuid.UUID, pole_id: uuid.UUID):
    from app.core.upload_utils import collect_upload_files

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    files = collect_upload_files(None, request.files.getlist("files"))
    try:
        pole = ObjectSurveyService.get_pole(obj, pole_id)
        ObjectSurveyService.add_photos(obj, files, current_user.id, pole=pole)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    except ValidationError as exc:
        return ajax_error(str(exc))
    payload = ObjectSurveyService.payload_for(obj)
    pole_data = next((item for item in payload["poles"] if item["id"] == str(pole_id)), None)
    return ajax_ok("Фотографии добавлены.", pole=pole_data, **payload)


@objects_bp.route("/<uuid:object_id>/survey/photos/<uuid:attachment_id>")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def survey_download_photo(object_id: uuid.UUID, attachment_id: uuid.UUID):
    from app.core.upload_utils import resolve_download_filename, resolve_storage_path

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        abort(404)
    try:
        attachment = ObjectSurveyService.get_survey_photo(obj, attachment_id)
        path = resolve_storage_path(attachment.storage_key)
    except (NotFoundError, FileNotFoundError):
        abort(404)
    if not path.is_file():
        abort(404)
    download_name = resolve_download_filename(
        attachment.file_name,
        storage_key=attachment.storage_key,
        mime_type=attachment.mime_type,
    )
    inline = request.args.get("inline") == "1"
    return send_file(
        path,
        mimetype=attachment.mime_type or "application/octet-stream",
        as_attachment=not inline,
        download_name=download_name,
    )


@objects_bp.route("/<uuid:object_id>/survey/photos/<uuid:attachment_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def survey_delete_photo(object_id: uuid.UUID, attachment_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        return ajax_error("Объект не найден.", status=404)
    try:
        ObjectSurveyService.delete_photo(obj, attachment_id, current_user.id)
    except NotFoundError as exc:
        return ajax_error(str(exc), status=404)
    payload = ObjectSurveyService.payload_for(obj)
    return ajax_ok("Фотография удалена.", **payload)


@objects_bp.route("/<uuid:object_id>/photos", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def add_photos(object_id: uuid.UUID):
    from app.core.upload_utils import collect_upload_files

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        flash("Объект не найден.", "danger")
        return redirect(url_for("objects.index"))
    form = ObjectPhotoForm()
    files = collect_upload_files(form.files.data, request.files.getlist("files"))
    if form.validate_on_submit() or files:
        try:
            created = ObjectService.add_photos(obj, files, current_user.id)
            flash(f"В фотоотчёт загружено: {len(created)}.", "success")
        except ValidationError as exc:
            flash(str(exc), "danger")
    else:
        flash("Выберите фотографии для загрузки.", "danger")
    return redirect(url_for("objects.detail", object_id=obj.id, full=1))


@objects_bp.route("/<uuid:object_id>/photos/<uuid:attachment_id>")
@login_required
@permission_required(PERM_OBJECTS_VIEW)
def download_photo(object_id: uuid.UUID, attachment_id: uuid.UUID):
    from app.core.upload_utils import resolve_download_filename, resolve_storage_path

    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        abort(404)
    try:
        attachment = ObjectService.get_photo(obj, attachment_id)
        path = resolve_storage_path(attachment.storage_key)
    except (NotFoundError, FileNotFoundError):
        abort(404)
    if not path.is_file():
        abort(404)
    download_name = resolve_download_filename(
        attachment.file_name,
        storage_key=attachment.storage_key,
        mime_type=attachment.mime_type,
    )
    inline = request.args.get("inline") == "1"
    return send_file(
        path,
        mimetype=attachment.mime_type or "application/octet-stream",
        as_attachment=not inline,
        download_name=download_name,
    )


@objects_bp.route("/<uuid:object_id>/photos/<uuid:attachment_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_OBJECTS_EDIT)
def delete_photo(object_id: uuid.UUID, attachment_id: uuid.UUID):
    obj = ObjectRepository.get_by_id(object_id)
    if obj is None:
        flash("Объект не найден.", "danger")
        return redirect(url_for("objects.index"))
    try:
        ObjectService.delete_photo(obj, attachment_id, current_user.id)
        flash("Фотография удалена.", "success")
    except (ValidationError, NotFoundError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("objects.detail", object_id=obj.id, full=1))
