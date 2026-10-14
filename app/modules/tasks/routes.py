"""Маршруты раздела «Задачи» / «Постановка задач»."""

from __future__ import annotations

import uuid

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app.core.decorators import permission_required
from app.core.exceptions import NotFoundError, ValidationError
from app.core.upload_utils import resolve_download_filename, resolve_storage_path
from app.extensions import db
from app.models.enums import EntityType
from app.models.files.attachment import Attachment
from app.modules.tasks.blueprint import tasks_bp
from app.modules.tasks.services import LINK_TYPES, TaskService, parse_due_at
from app.modules.tasks.workflow import PRIORITY_LABELS, PRIORITY_NORMAL, STATUS_LABELS


def _uuid_or_none(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _links_from_request() -> list[dict]:
    types = request.form.getlist("link_type")
    ids = request.form.getlist("link_id")
    labels = request.form.getlist("link_label")
    rows = []
    for entity_type, entity_id, label in zip(types, ids, labels):
        if not entity_id:
            continue
        rows.append({"entity_type": entity_type, "entity_id": entity_id, "label": label})
    return rows


def _page_title() -> str:
    if current_user.has_permission("tasks.create"):
        return "Постановка задач"
    return "Задачи"


@tasks_bp.route("/")
@login_required
@permission_required("tasks.view")
def index():
    scope = (request.args.get("scope") or "open").strip().lower()
    if scope not in {"open", "overdue", "done", "cancelled", "all"}:
        scope = "open"
    tasks = TaskService.list_for(current_user, scope=scope)
    return render_template(
        "tasks/index.html",
        page_title=_page_title(),
        can_create=current_user.has_permission("tasks.create"),
        can_plan=current_user.has_permission("waybills.edit"),
        tasks=tasks,
        cards=[(task, TaskService.present(task), TaskService.link_cards(task)) for task in tasks],
        scope=scope,
        employees=TaskService.employees() if current_user.has_permission("tasks.create") else [],
        link_types=LINK_TYPES,
        priorities=PRIORITY_LABELS,
        default_priority=PRIORITY_NORMAL,
    )


@tasks_bp.route("/api/open-count")
@login_required
@permission_required("tasks.view")
def open_count():
    return jsonify({"total": TaskService.open_count_for(current_user)})


@tasks_bp.route("/lookup.json")
@login_required
@permission_required("tasks.create")
def lookup():
    from flask import jsonify

    return jsonify({"items": TaskService.lookup(request.args.get("type") or "", request.args.get("q") or "")})


@tasks_bp.route("/new", methods=["POST"])
@login_required
@permission_required("tasks.create")
def create():
    assignee_id = _uuid_or_none(request.form.get("assignee_id"))
    try:
        if assignee_id is None:
            raise ValidationError("Выберите сотрудника.")
        task = TaskService.create(
            user=current_user,
            title=request.form.get("title") or "",
            description=request.form.get("description") or "",
            assignee_id=assignee_id,
            due_at=parse_due_at(request.form.get("due_at")),
            priority=request.form.get("priority") or PRIORITY_NORMAL,
            links=_links_from_request(),
            files=request.files.getlist("files"),
        )
    except ValidationError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("tasks.index"))
    flash(f"Задача {task.number} поставлена.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id))


@tasks_bp.route("/<uuid:task_id>")
@login_required
@permission_required("tasks.view")
def detail(task_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None or not TaskService.can_view(current_user, task):
        abort(404)
    task = TaskService.mark_viewed(task, current_user)
    files = TaskService.attachments(task.id)
    return render_template(
        "tasks/detail.html",
        page_title=_page_title(),
        task=task,
        card=TaskService.present(task),
        links=TaskService.link_cards(task),
        files=files,
        plans=TaskService.plan_links(task),
        can_status=task.assignee_id == current_user.id or current_user.has_permission("tasks.status_change"),
        can_plan=current_user.has_permission("waybills.edit") and task.status in {"assigned", "viewed", "in_progress"},
        can_files=current_user.has_permission("tasks.file_upload") or task.assignee_id == current_user.id or current_user.has_permission("tasks.create"),
        can_link=current_user.has_permission("tasks.create"),
        statuses=STATUS_LABELS,
        link_types=LINK_TYPES,
    )


@tasks_bp.route("/<uuid:task_id>/status", methods=["POST"])
@login_required
@permission_required("tasks.view")
def change_status(task_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None or not TaskService.can_view(current_user, task):
        abort(404)
    try:
        TaskService.change_status(
            task,
            (request.form.get("status") or "").strip(),
            current_user,
            note=request.form.get("completion_note") or "",
            files=request.files.getlist("files"),
        )
    except ValidationError as exc:
        flash(str(exc), "danger")
    else:
        if (request.form.get("status") or "").strip() == "done":
            flash("Задача выполнена. Отчёт отправлен директору и администратору.", "success")
        else:
            flash("Статус задачи обновлён.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id))


@tasks_bp.route("/<uuid:task_id>/files", methods=["POST"])
@login_required
@permission_required("tasks.view")
def add_files(task_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None or not TaskService.can_view(current_user, task):
        abort(404)
    if not (
        current_user.has_permission("tasks.file_upload")
        or current_user.has_permission("tasks.create")
        or task.assignee_id == current_user.id
    ):
        abort(403)
    try:
        TaskService.add_files(task, request.files.getlist("files"), current_user.id)
    except ValidationError as exc:
        flash(str(exc), "danger")
    else:
        flash("Файлы прикреплены.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id))


@tasks_bp.route("/<uuid:task_id>/links", methods=["POST"])
@login_required
@permission_required("tasks.create")
def add_links(task_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None:
        abort(404)
    try:
        TaskService.add_links(task, _links_from_request(), current_user.id)
    except ValidationError as exc:
        flash(str(exc), "danger")
    else:
        flash("Связь добавлена.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id))


@tasks_bp.route("/<uuid:task_id>/plan", methods=["POST"])
@login_required
@permission_required("waybills.edit")
def add_to_plan(task_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None or not TaskService.can_view(current_user, task):
        abort(404)
    try:
        plan = TaskService.add_to_plan(task, current_user)
    except (ValidationError, NotFoundError) as exc:
        flash(str(exc), "danger")
        return redirect(url_for("tasks.detail", task_id=task.id))
    flash("Задача добавлена в план работ.", "success")
    return redirect(url_for("work_orders.plan_page", plan_id=plan.id))


@tasks_bp.route("/<uuid:task_id>/files/<uuid:attachment_id>")
@login_required
@permission_required("tasks.view")
def download(task_id: uuid.UUID, attachment_id: uuid.UUID):
    task = TaskService.get(task_id)
    if task is None or not TaskService.can_view(current_user, task):
        abort(404)
    attachment = db.session.get(Attachment, attachment_id)
    if (
        attachment is None
        or attachment.deleted_at is not None
        or attachment.entity_type != EntityType.ASSIGNED_TASK.value
        or attachment.entity_id != task.id
    ):
        abort(404)
    return send_file(
        resolve_storage_path(attachment.storage_key),
        download_name=resolve_download_filename(attachment.file_name),
        as_attachment=request.args.get("inline") != "1",
        mimetype=attachment.mime_type,
    )
