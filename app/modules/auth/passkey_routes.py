"""HTTP-церемонии Passkey. CSRF остаётся на всех POST."""

from __future__ import annotations

import uuid

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.core.exceptions import ValidationError
from app.extensions import db
from app.models.auth.webauthn import UserWebAuthnCredential
from app.modules.auth.blueprint import auth_bp
from app.modules.auth.passkey_service import MAX_BODY, PasskeyError, PasskeyService
from app.modules.auth.session_security import safe_relative_path


def _safe_next(value: object) -> str:
    return safe_relative_path(value) or url_for("main.index")


def _json_error(exc: PasskeyError):
    return jsonify({"ok": False, "error": exc.message}), exc.status


def _body() -> dict:
    raw = request.get_data(cache=True) or b""
    if len(raw) > MAX_BODY:
        raise PasskeyError("Слишком большой запрос.")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise PasskeyError("Некорректный запрос.")
    return data


def _credential(data: dict) -> dict:
    nested = data.get("credential")
    if isinstance(nested, dict):
        return nested
    if "response" in data and "id" in data:
        return data
    raise PasskeyError("Некорректный запрос.")


@auth_bp.route("/webauthn/register/options", methods=["POST"])
@login_required
def webauthn_register_options():
    try:
        data = _body()
        public_key = PasskeyService.begin_registration(current_user, name=data.get("name"))
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "publicKey": public_key})


@auth_bp.route("/webauthn/register/verify", methods=["POST"])
@login_required
def webauthn_register_verify():
    try:
        data = _body()
        PasskeyService.finish_registration(
            current_user,
            _credential(data),
            name=data.get("name"),
        )
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "redirect": url_for("auth.profile") + "#passkeys"})


@auth_bp.route("/webauthn/login/options", methods=["POST"])
def webauthn_login_options():
    if current_user.is_authenticated:
        return jsonify({"ok": True, "redirect": url_for("main.index")})
    try:
        public_key = PasskeyService.begin_login()
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "publicKey": public_key})


@auth_bp.route("/webauthn/login/verify", methods=["POST"])
def webauthn_login_verify():
    if current_user.is_authenticated:
        return jsonify({"ok": True, "redirect": url_for("main.index")})
    try:
        data = _body()
        PasskeyService.finish_login(
            _credential(data),
            remember=data.get("remember") is True,
        )
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "redirect": _safe_next(data.get("next") or request.args.get("next"))})


@auth_bp.route("/webauthn/step-up/options", methods=["POST"])
@login_required
def webauthn_step_up_options():
    try:
        public_key = PasskeyService.begin_step_up(current_user)
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "publicKey": public_key})


@auth_bp.route("/webauthn/step-up/verify", methods=["POST"])
@login_required
def webauthn_step_up_verify():
    try:
        data = _body()
        PasskeyService.finish_step_up(current_user, _credential(data))
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True})


@auth_bp.route("/passkeys/<uuid:credential_id>/revoke", methods=["POST"])
@login_required
def passkey_revoke(credential_id: uuid.UUID):
    credential = db.session.get(UserWebAuthnCredential, credential_id)
    if credential is None or credential.deleted_at is not None or credential.user_id != current_user.id:
        flash("Passkey не найден.", "danger")
        return redirect(url_for("auth.profile"))
    try:
        PasskeyService.revoke(current_user, credential, as_admin=False)
        flash("Passkey отключён.", "success")
    except ValidationError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.profile") + "#passkeys")


@auth_bp.route("/passkey/enroll", methods=["GET", "POST"])
def passkey_enroll():
    error = None
    if request.method == "POST" and not PasskeyService.recovery_is_open():
        try:
            PasskeyService.accept_recovery_token(request.form.get("token") or "")
            return redirect(url_for("auth.passkey_enroll"))
        except ValidationError as exc:
            error = exc.message
    return render_template(
        "auth/passkey_enroll.html",
        recovery_open=PasskeyService.recovery_is_open(),
        error=error,
    )


@auth_bp.route("/webauthn/recover/options", methods=["POST"])
def webauthn_recover_options():
    try:
        public_key = PasskeyService.begin_recovery()
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "publicKey": public_key})


@auth_bp.route("/webauthn/recover/verify", methods=["POST"])
def webauthn_recover_verify():
    try:
        data = _body()
        PasskeyService.finish_recovery(_credential(data), name=data.get("name"))
    except PasskeyError as exc:
        return _json_error(exc)
    return jsonify({"ok": True, "redirect": url_for("auth.login")})


@auth_bp.route("/passkey-hint/dismiss", methods=["POST"])
@login_required
def passkey_hint_dismiss():
    from flask import session

    session["passkey_hint_hidden"] = True
    session.modified = True
    next_url = _safe_next(request.form.get("next") or request.referrer or "/")
    if next_url.startswith("http"):
        next_url = url_for("main.index")
    return redirect(next_url)
