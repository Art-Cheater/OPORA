"""Маршруты проектов сторонних организаций."""

from __future__ import annotations

import uuid
from functools import wraps

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.core.decorators import permission_required
from app.core.exceptions import ValidationError
from app.core.forms_utils import form_errors_message
from app.core.upload_utils import (
    UploadValidationError,
    resolve_download_filename,
    resolve_storage_path,
)
from app.extensions import db
from app.models.auth.constants import (
    PERM_EXTERNAL_PROJECTS_CREATE,
    PERM_EXTERNAL_PROJECTS_DELETE,
    PERM_EXTERNAL_PROJECTS_EDIT,
    PERM_EXTERNAL_PROJECTS_FILE_DELETE,
    PERM_EXTERNAL_PROJECTS_FILE_UPLOAD,
)
from app.models.files.attachment import Attachment
from app.modules.external_projects.blueprint import external_projects_bp
from app.modules.external_projects.eligibility import (
    list_approver_choices,
    missing_named_approver_labels,
    user_can_view_external_projects,
)
from app.modules.external_projects.forms import ExternalProjectFilterForm, ExternalProjectForm
from app.modules.external_projects.repositories import ExternalProjectFilter, ExternalProjectRepository
from app.modules.external_projects.services import ExternalProjectPayload, ExternalProjectService


def external_projects_view_required(view_func):
    """Просмотр раздела: право модуля или именное согласующее лицо."""

    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401)
        if not current_user.can_login or not user_can_view_external_projects(current_user):
            abort(403)
        return view_func(*args, **kwargs)

    return wrapper


def _bind_contractors(form: ExternalProjectForm, project=None) -> list:
    contractors = ExternalProjectRepository.list_contractors()
    choices = [("", "Выберите подрядчика")] + [
        (str(item.id), f"{item.name} (ИНН {item.inn})" if item.inn else item.name) for item in contractors
    ]
    known = {value for value, _label in choices}
    if project is not None and project.contractor is not None and str(project.contractor.id) not in known:
        choices.append((str(project.contractor.id), project.contractor.name))
    form.contractor_id.choices = choices
    return contractors


def _approvers_from_request() -> dict[uuid.UUID, str]:
    result: dict[uuid.UUID, str] = {}
    for raw in request.form.getlist("approver_ids"):
        try:
            user_id = uuid.UUID(str(raw))
        except ValueError as exc:
            raise ValidationError("Некорректный согласующий.") from exc
        result[user_id] = request.form.get(f"comment_{user_id}", "")
    return result


def _contractor_id_from_form(form: ExternalProjectForm) -> uuid.UUID | None:
    raw = (form.contractor_id.data or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise ValidationError("Некорректный подрядчик.") from exc


def _payload(form: ExternalProjectForm) -> ExternalProjectPayload:
    new_name = request.form.get("new_contractor_name") if request.form.get("new_contractor") == "1" else None
    return ExternalProjectPayload(
        name=form.name.data or "",
        organization_name=form.organization_name.data or "",
        work_type=form.work_type.data or "",
        contractor_id=_contractor_id_from_form(form),
        new_contractor_name=new_name,
        new_contractor_inn=request.form.get("new_contractor_inn"),
        approvers=_approvers_from_request(),
        files=list(request.files.getlist("files")),
    )


def _form_context(form: ExternalProjectForm, approvers: dict[uuid.UUID, str]):
    choices = list_approver_choices(approvers)
    return {
        "form": form,
        "approver_choices": choices,
        "selected_ids": {str(item) for item in approvers},
        "comments": {str(key): value or "" for key, value in approvers.items()},
        "missing_named": missing_named_approver_labels(choices),
    }


def _approvers_of(project) -> dict[uuid.UUID, str]:
    return {
        row.user_id: row.comment or ""
        for row in project.approvers
        if row.deleted_at is None
    }


def _visible_approvers(project):
    rows = [row for row in project.approvers if row.deleted_at is None]
    rows.sort(key=lambda row: ((row.user.full_name if row.user else "") or "").lower())
    return rows


def _per_page() -> int:
    per_page = request.args.get("per_page", 20, type=int) or 20
    return per_page if per_page in (10, 20, 50) else 20


@external_projects_bp.route("/")
@login_required
@external_projects_view_required
def index():
    return render_template(
        "external_projects/index.html",
        filter_form=ExternalProjectFilterForm(request.args),
    )


@external_projects_bp.route("/table")
@login_required
@external_projects_view_required
def table():
    pagination = ExternalProjectRepository.paginated_list(
        ExternalProjectFilter(q=request.args.get("q", "")),
        page=request.args.get("page", 1, type=int) or 1,
        per_page=_per_page(),
    )
    return jsonify(
        {
            "table_html": render_template(
                "external_projects/partials/table.html",
                pagination=pagination,
            ),
            "pagination_html": render_template(
                "external_projects/partials/pagination.html",
                pagination=pagination,
            ),
        }
    )


@external_projects_bp.route("/new", methods=["GET", "POST"])
@login_required
@permission_required(PERM_EXTERNAL_PROJECTS_CREATE)
def create():
    form = ExternalProjectForm()
    _bind_contractors(form)
    approvers: dict[uuid.UUID, str] = {}
    if request.method == "POST":
        try:
            approvers = _approvers_from_request()
        except ValidationError as exc:
            flash(str(exc), "danger")
        else:
            if form.validate_on_submit():
                try:
                    project = ExternalProjectService.create(_payload(form), current_user)
                except (ValidationError, UploadValidationError) as exc:
                    db.session.rollback()
                    _bind_contractors(form)
                    flash(str(exc), "danger")
                else:
                    flash("Проект сторонней организации создан.", "success")
                    return redirect(url_for("external_projects.detail", project_id=project.id))
            else:
                flash(form_errors_message(form), "danger")
    return render_template(
        "external_projects/form.html",
        project=None,
        files=[],
        **_form_context(form, approvers),
    )


@external_projects_bp.route("/<uuid:project_id>")
@login_required
@external_projects_view_required
def detail(project_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    if project is None:
        abort(404)
    return render_template(
        "external_projects/detail.html",
        project=project,
        approvers=_visible_approvers(project),
        files=ExternalProjectRepository.list_files(project.id),
    )


@external_projects_bp.route("/<uuid:project_id>/edit", methods=["GET", "POST"])
@login_required
@permission_required(PERM_EXTERNAL_PROJECTS_EDIT)
def edit(project_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    if project is None:
        abort(404)
    form = ExternalProjectForm(obj=project)
    _bind_contractors(form, project)
    if request.method == "GET" and project.contractor_id:
        form.contractor_id.data = str(project.contractor_id)
    approvers = _approvers_of(project)
    if request.method == "POST":
        try:
            approvers = _approvers_from_request()
        except ValidationError as exc:
            flash(str(exc), "danger")
        else:
            if form.validate_on_submit():
                try:
                    ExternalProjectService.update(project, _payload(form), current_user)
                except (ValidationError, UploadValidationError) as exc:
                    db.session.rollback()
                    project = ExternalProjectRepository.get(project_id) or project
                    _bind_contractors(form, project)
                    flash(str(exc), "danger")
                else:
                    flash("Проект обновлён.", "success")
                    return redirect(url_for("external_projects.detail", project_id=project.id))
            else:
                flash(form_errors_message(form), "danger")
    return render_template(
        "external_projects/form.html",
        project=project,
        files=ExternalProjectRepository.list_files(project.id),
        **_form_context(form, approvers),
    )


@external_projects_bp.route("/<uuid:project_id>/comment", methods=["POST"])
@login_required
@external_projects_view_required
def save_comment(project_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    if project is None:
        abort(404)
    try:
        ExternalProjectService.update_own_comment(project, current_user, request.form.get("comment", ""))
    except (ValidationError, UploadValidationError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    else:
        flash("Комментарий сохранён.", "success")
    return redirect(url_for("external_projects.detail", project_id=project_id))


@external_projects_bp.route("/<uuid:project_id>/files", methods=["POST"])
@login_required
@permission_required(PERM_EXTERNAL_PROJECTS_FILE_UPLOAD)
def upload_files(project_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    if project is None:
        abort(404)
    try:
        ExternalProjectService.add_files(project, list(request.files.getlist("files")), current_user)
    except (ValidationError, UploadValidationError) as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    else:
        flash("Файлы прикреплены.", "success")
    return redirect(url_for("external_projects.detail", project_id=project.id))


@external_projects_bp.route("/<uuid:project_id>/files/<uuid:attachment_id>/download")
@login_required
@external_projects_view_required
def download_file(project_id: uuid.UUID, attachment_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    attachment = db.session.get(Attachment, attachment_id)
    if (
        project is None
        or attachment is None
        or attachment.deleted_at is not None
        or attachment.entity_id != project.id
    ):
        abort(404)
    try:
        path = resolve_storage_path(attachment.storage_key)
    except FileNotFoundError:
        abort(404)
    if not path.is_file():
        abort(404)
    return send_file(
        path,
        download_name=resolve_download_filename(
            attachment.file_name,
            storage_key=attachment.storage_key,
            mime_type=attachment.mime_type,
        ),
        as_attachment=request.args.get("inline") != "1",
    )


@external_projects_bp.route("/<uuid:project_id>/files/<uuid:attachment_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_EXTERNAL_PROJECTS_FILE_DELETE)
def delete_file(project_id: uuid.UUID, attachment_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    attachment = db.session.get(Attachment, attachment_id)
    if project is None or attachment is None:
        abort(404)
    try:
        ExternalProjectService.delete_file(project, attachment, current_user)
    except ValidationError as exc:
        db.session.rollback()
        flash(str(exc), "danger")
    else:
        flash("Файл удалён.", "success")
    return redirect(url_for("external_projects.detail", project_id=project_id))


@external_projects_bp.route("/<uuid:project_id>/delete", methods=["POST"])
@login_required
@permission_required(PERM_EXTERNAL_PROJECTS_DELETE)
def delete(project_id: uuid.UUID):
    project = ExternalProjectRepository.get(project_id)
    if project is None:
        abort(404)
    ExternalProjectService.soft_delete(project, current_user)
    flash("Проект удалён.", "success")
    return redirect(url_for("external_projects.index"))
