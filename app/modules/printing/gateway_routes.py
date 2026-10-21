"""HTTP API локального шлюза печати. Без cookie-сессии: только токен устройства."""

from __future__ import annotations

from functools import wraps

from flask import current_app, g, jsonify, request, send_file

from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.printing.print_hub import JOB_CANCELLED, JOB_COMPLETED, JOB_FAILED, JOB_PRINTING, JOB_UNCONFIRMED
from app.modules.printing.blueprint import print_gateway_api_bp as api
from app.modules.printing.gateways import GatewayAuthError, GatewayService

_MAX_BODY = 256 * 1024


def _client_ip() -> str | None:
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() if forwarded else request.remote_addr


def _json() -> dict:
    if request.content_length and request.content_length > _MAX_BODY:
        return {}
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _error(message: str, status: int):
    return jsonify({"ok": False, "error": message}), status


def gateway_auth(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            g.print_gateway = GatewayService.authenticate(request.headers.get("Authorization"))
        except GatewayAuthError as exc:
            db.session.rollback()
            return _error(str(exc), 401)
        try:
            return view(*args, **kwargs)
        except NotFoundError as exc:
            db.session.rollback()
            return _error(exc.message, 404)
        except ValidationError as exc:
            db.session.rollback()
            return _error(exc.message, 409)

    return wrapper


@api.post("/register")
def register():
    data = _json()
    try:
        gateway, secret = GatewayService.register(data.get("registration_token"), data, _client_ip())
    except GatewayAuthError as exc:
        db.session.rollback()
        current_app.logger.warning("print gateway: отклонена регистрация с %s", _client_ip())
        return _error(str(exc), 401)
    # Секрет показывается один раз — в ответе на регистрацию. В журналы не пишется.
    return jsonify({"ok": True, "gateway_id": str(gateway.id), "secret": secret, "name": gateway.name})


@api.post("/poll")
@gateway_auth
def poll():
    payload = GatewayService.poll(g.print_gateway, _json(), _client_ip())
    return jsonify({"ok": True, **payload})


@api.post("/jobs/<job_id>/ack")
@gateway_auth
def ack(job_id):
    job = GatewayService.ack(g.print_gateway, job_id, _json().get("lease_token"))
    return jsonify({"ok": True, "status": job.status})


@api.get("/jobs/<job_id>/file")
@gateway_auth
def job_file(job_id):
    job, path = GatewayService.file_for(g.print_gateway, job_id)
    if not path.exists():
        return _error("Файл задания не найден на сервере.", 410)
    response = send_file(path, mimetype="application/pdf", as_attachment=True, download_name=f"{job.id}.pdf")
    response.headers["Cache-Control"] = "no-store"
    if job.file and job.file.pdf_sha256:
        response.headers["X-Content-SHA256"] = job.file.pdf_sha256
    return response


@api.post("/jobs/<job_id>/status")
@gateway_auth
def job_status(job_id):
    data = _json()
    status = str(data.get("status") or "")
    if status not in (JOB_PRINTING, JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED):
        return _error("Неизвестный статус.", 400)
    job = GatewayService.report(
        g.print_gateway,
        job_id,
        status,
        message=str(data.get("message") or "")[:1000],
        external_id=data.get("external_job_id"),
        code=data.get("code"),
        external_state=data.get("external_state"),
    )
    return jsonify({"ok": True, "status": job.status})


@api.post("/commands/<command_id>/result")
@gateway_auth
def command_result(command_id):
    data = _json()
    command = GatewayService.command_result(
        g.print_gateway, command_id, bool(data.get("ok")), data.get("result") or {}
    )
    return jsonify({"ok": True, "status": command.status})
