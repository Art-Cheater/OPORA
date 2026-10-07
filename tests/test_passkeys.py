"""Passkey: режимы входа, церемонии, администрирование и аудит."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest
from webauthn.helpers import base64url_to_bytes

from app.extensions import db
from app.models.audit.audit_log import AuditLog
from app.models.auth.role import Role
from app.models.auth.user import User
from app.models.auth.webauthn import UserWebAuthnCredential, WebAuthnChallenge, WebAuthnRecoveryToken
from app.models.base import utcnow
from app.models.enums import AuditAction
from app.modules.auth.passkey_service import PASSWORD_DISABLED, hash_token
from app.modules.auth.webauthn_config import WebAuthnConfigError, validate_webauthn_settings
from tests.passkey_client import SoftPasskey

ADMIN = ("admin@opora.ru", "admin123")
DISPATCHER = ("dispatcher@test.local", "pass12345")
EXECUTOR = ("executor@test.local", "pass12345")


def _login(client, email, password):
    return client.post(
        "/auth/login",
        data={"email": email, "password": password, "submit": "Войти"},
        follow_redirects=True,
    )


def _logout(client):
    return client.post("/auth/logout", follow_redirects=True)


def _user(email: str) -> User:
    user = db.session.scalar(db.select(User).where(User.email == email))
    assert user is not None
    return user


def _challenge_bytes(payload: dict) -> bytes:
    return base64url_to_bytes(payload["publicKey"]["challenge"])


def _register(client, key: SoftPasskey, name: str = "Рабочий компьютер"):
    options = client.post("/auth/webauthn/register/options", json={"name": name})
    assert options.status_code == 200, options.get_json()
    finished = client.post(
        "/auth/webauthn/register/verify",
        json={"name": name, "credential": key.registration(_challenge_bytes(options.get_json()))},
    )
    return finished


def _assert_login(client, key: SoftPasskey, *, user_handle: bytes | None = None, bump: bool = True, credential=None):
    options = client.post("/auth/webauthn/login/options", json={})
    assert options.status_code == 200, options.get_json()
    assertion = credential or key.authentication(
        _challenge_bytes(options.get_json()),
        user_handle=user_handle,
        bump=bump,
    )
    return client.post("/auth/webauthn/login/verify", json={"credential": assertion, "remember": False})


def _step_up(client, key: SoftPasskey):
    options = client.post("/auth/webauthn/step-up/options", json={})
    assert options.status_code == 200, options.get_json()
    assertion = key.authentication(_challenge_bytes(options.get_json()), bump=True)
    finished = client.post("/auth/webauthn/step-up/verify", json={"credential": assertion})
    assert finished.status_code == 200, finished.get_json()
    return finished


def _audit_blob() -> str:
    rows = db.session.scalars(db.select(AuditLog)).all()
    parts = []
    for row in rows:
        parts.append(row.action or "")
        parts.append(row.description or "")
        parts.append(json.dumps(row.new_values or {}, ensure_ascii=False))
    return "\n".join(parts)


def test_production_and_local_webauthn_config_are_separate():
    validate_webauthn_settings(
        "opora.truthqwark.ru",
        "https://opora.truthqwark.ru",
        enforce_production=True,
    )
    validate_webauthn_settings("localhost", "http://localhost", enforce_production=False)
    for rp_id, origin, enforce in (
        ("opora.zheleznogame.ru", "https://opora.zheleznogame.ru", False),
        ("evil.example", "http://evil.example", False),
        ("localhost", "http://localhost/opora", False),
        ("opora.truthqwark.ru,evil.example", "https://opora.truthqwark.ru", True),
        ("localhost", "http://localhost", True),
    ):
        with pytest.raises(WebAuthnConfigError):
            validate_webauthn_settings(rp_id, origin, enforce_production=enforce)


def test_existing_user_stays_on_password_and_login_page_offers_passkey(client, app):
    with app.app_context():
        assert _user(DISPATCHER[0]).auth_mode == "password"
    page = client.get("/auth/login")
    body = page.get_data(as_text=True)
    assert "Войти с Passkey" in body
    assert "remember" in body
    logged = _login(client, *DISPATCHER)
    assert logged.status_code == 200
    with app.app_context():
        assert _user(DISPATCHER[0]).auth_mode == "password"
        success = db.session.scalar(
            db.select(AuditLog).where(AuditLog.action == AuditAction.LOGIN_PASSWORD_SUCCESS.value)
        )
        assert success is not None
        assert success.ip_address
        assert "pass12345" not in _audit_blob()


def test_password_only_rejects_passkey_and_hybrid_accepts_both(client, app):
    key = SoftPasskey()
    _login(client, *DISPATCHER)
    registered = _register(client, key)
    assert registered.status_code == 200, registered.get_json()
    with app.app_context():
        user = _user(DISPATCHER[0])
        assert user.auth_mode == "password_or_passkey"
        user.auth_mode = "password"
        db.session.commit()
    _logout(client)
    rejected = _assert_login(client, key, user_handle=_user_id(app, DISPATCHER[0]))
    assert rejected.status_code == 400
    assert "ещё не включён" in rejected.get_json()["error"]
    with app.app_context():
        user = _user(DISPATCHER[0])
        user.auth_mode = "password_or_passkey"
        db.session.commit()
    password = _login(client, *DISPATCHER)
    assert password.status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("_user_id")
    _logout(client)
    accepted = _assert_login(client, key, user_handle=_user_id(app, DISPATCHER[0]))
    assert accepted.status_code == 200, accepted.get_json()
    assert accepted.get_json()["redirect"].startswith("/")


def test_passkey_only_rejects_password_and_accepts_passkey(client, app):
    key = SoftPasskey()
    _login(client, *DISPATCHER)
    assert _register(client, key).status_code == 200
    with app.app_context():
        user = _user(DISPATCHER[0])
        user.auth_mode = "passkey_only"
        db.session.commit()
    _logout(client)
    denied = _login(client, DISPATCHER[0], "pass12345")
    assert PASSWORD_DISABLED in denied.get_data(as_text=True)
    denied_wrong = _login(client, DISPATCHER[0], "not-the-password")
    assert PASSWORD_DISABLED in denied_wrong.get_data(as_text=True)
    accepted = _assert_login(client, key)
    assert accepted.status_code == 200, accepted.get_json()


def test_registration_rejects_expired_reused_origin_rp_user_and_duplicate(client, app):
    _login(client, *DISPATCHER)
    key = SoftPasskey()
    options = client.post("/auth/webauthn/register/options", json={})
    challenge = _challenge_bytes(options.get_json())
    credential = key.registration(challenge)
    with app.app_context():
        row = db.session.scalar(db.select(WebAuthnChallenge).where(WebAuthnChallenge.consumed_at.is_(None)))
        row.expires_at = utcnow() - timedelta(seconds=5)
        db.session.commit()
    expired = client.post("/auth/webauthn/register/verify", json={"credential": credential})
    assert expired.status_code == 400
    assert "истекло" in expired.get_json()["error"]

    replay = client.post("/auth/webauthn/register/verify", json={"credential": credential})
    assert replay.status_code == 400

    bad_origin = SoftPasskey(origin="https://evil.example")
    options = client.post("/auth/webauthn/register/options", json={})
    origin_resp = client.post(
        "/auth/webauthn/register/verify",
        json={"credential": bad_origin.registration(_challenge_bytes(options.get_json()))},
    )
    assert origin_resp.status_code == 400
    assert "evil.example" not in origin_resp.get_json()["error"]

    bad_rp = SoftPasskey(rp_id="evil.example")
    options = client.post("/auth/webauthn/register/options", json={})
    rp_resp = client.post(
        "/auth/webauthn/register/verify",
        json={"credential": bad_rp.registration(_challenge_bytes(options.get_json()))},
    )
    assert rp_resp.status_code == 400

    options = client.post("/auth/webauthn/register/options", json={})
    with app.app_context():
        row = db.session.scalar(
            db.select(WebAuthnChallenge)
            .where(WebAuthnChallenge.consumed_at.is_(None))
            .order_by(WebAuthnChallenge.created_at.desc())
        )
        row.user_id = _user(ADMIN[0]).id
        db.session.commit()
        credential = key.registration(_challenge_bytes(options.get_json()))
    wrong_user = client.post("/auth/webauthn/register/verify", json={"credential": credential})
    assert wrong_user.status_code == 400

    fresh = SoftPasskey()
    assert _register(client, fresh).status_code == 200
    again = _register(client, fresh, name="Второй")
    assert again.status_code == 400
    assert "уже добавлен" in again.get_json()["error"]
    with app.app_context():
        used = db.session.scalars(db.select(WebAuthnChallenge).where(WebAuthnChallenge.consumed_at.is_not(None))).all()
        assert used
        assert all(item.challenge is None for item in used)


def test_login_rejects_bad_signature_revoked_blocked_inactive_and_replay(client, app, caplog):
    caplog.set_level(logging.INFO)
    key = SoftPasskey()
    _login(client, *DISPATCHER)
    assert _register(client, key).status_code == 200
    handle = _user_id(app, DISPATCHER[0])
    _logout(client)

    options = client.post("/auth/webauthn/login/options", json={})
    challenge = _challenge_bytes(options.get_json())
    bad = key.corrupt_signature(key.authentication(challenge, user_handle=handle))
    failed = client.post("/auth/webauthn/login/verify", json={"credential": bad})
    assert failed.status_code == 400
    assert failed.get_json()["error"] == "Не удалось подтвердить вход. Попробуйте ещё раз или войдите с паролем."
    assert "evil.example" not in caplog.text

    unverified = SoftPasskey(user_verified=False)
    _login(client, *DISPATCHER)
    uv = _register(client, unverified)
    assert uv.status_code == 400
    _logout(client)

    _logout(client)
    options = client.post("/auth/webauthn/login/options", json={})
    challenge = _challenge_bytes(options.get_json())
    assertion = key.authentication(challenge, user_handle=handle)
    accepted = client.post("/auth/webauthn/login/verify", json={"credential": assertion, "remember": False})
    assert accepted.status_code == 200, accepted.get_json()
    _logout(client)
    replayed = client.post("/auth/webauthn/login/verify", json={"credential": assertion, "remember": False})
    assert replayed.status_code == 400
    assert "использовано" in replayed.get_json()["error"]

    stale = _assert_login(client, key, bump=False)
    assert stale.status_code == 400

    with app.app_context():
        credential = db.session.scalar(
            db.select(UserWebAuthnCredential).where(UserWebAuthnCredential.user_id == _user(DISPATCHER[0]).id)
        )
        credential.revoked_at = utcnow()
        db.session.commit()
    revoked = _assert_login(client, key)
    assert revoked.status_code == 400
    assert revoked.get_json()["error"] == "Не удалось подтвердить вход. Попробуйте ещё раз или войдите с паролем."

    with app.app_context():
        user = _user(DISPATCHER[0])
        row = db.session.scalar(
            db.select(UserWebAuthnCredential).where(UserWebAuthnCredential.user_id == user.id)
        )
        row.revoked_at = None
        user.is_blocked = True
        db.session.commit()
    blocked = _assert_login(client, key)
    assert blocked.status_code == 400
    assert "заблокирована" in blocked.get_json()["error"]

    with app.app_context():
        user = _user(DISPATCHER[0])
        user.is_blocked = False
        user.is_active = False
        db.session.commit()
    inactive = _assert_login(client, key)
    assert inactive.status_code == 400
    assert "деактивирована" in inactive.get_json()["error"]


def test_login_options_require_user_verification_without_attachment(client, app):
    _login(client, *DISPATCHER)
    options = client.post("/auth/webauthn/register/options", json={})
    public_key = options.get_json()["publicKey"]
    selection = public_key["authenticatorSelection"]
    assert selection["userVerification"] == "required"
    assert selection["residentKey"] == "required"
    assert "authenticatorAttachment" not in selection
    assert "client-device" in public_key["hints"]
    assert "security-key" in public_key["hints"]
    _logout(client)
    login_options = client.post("/auth/webauthn/login/options", json={})
    login_key = login_options.get_json()["publicKey"]
    assert login_key["userVerification"] == "required"
    assert login_key["allowCredentials"] == []


def test_session_is_rotated_on_login_and_cleared_on_logout(client):
    with client.session_transaction() as sess:
        sess["planted"] = "marker"
    _login(client, *DISPATCHER)
    with client.session_transaction() as sess:
        assert "planted" not in sess
        assert sess.get("_user_id")
    _logout(client)
    with client.session_transaction() as sess:
        assert "_user_id" not in sess
        assert "planted" not in sess


def test_admin_cannot_enable_passkey_only_without_credential_and_revoke_is_guarded(client, app):
    _login(client, *ADMIN)
    with app.app_context():
        target = _user(DISPATCHER[0])
        target_id = target.id
    denied = client.post(f"/employees/{target_id}/auth-mode", data={"mode": "passkey_only"}, follow_redirects=True)
    assert "Сначала зарегистрируйте хотя бы один Passkey." in denied.get_data(as_text=True)
    allowed = client.post(
        f"/employees/{target_id}/auth-mode",
        data={"mode": "password_or_passkey"},
        follow_redirects=True,
    )
    assert allowed.status_code == 200
    with app.app_context():
        assert _user(DISPATCHER[0]).auth_mode == "password_or_passkey"

    _logout(client)
    _login(client, *DISPATCHER)
    first = SoftPasskey()
    second = SoftPasskey(attachment="cross-platform")
    assert _register(client, first, "Рабочий компьютер").status_code == 200
    assert _register(client, second, "Ключ безопасности").status_code == 200
    _logout(client)
    _login(client, *ADMIN)
    with app.app_context():
        rows = list(
            db.session.scalars(
                db.select(UserWebAuthnCredential).where(UserWebAuthnCredential.user_id == target_id)
            )
        )
        assert len(rows) == 2
        first_id = rows[0].id
    client.post(f"/employees/{target_id}/auth-mode", data={"mode": "passkey_only"}, follow_redirects=True)
    kept = client.post(
        f"/employees/{target_id}/passkeys/{first_id}/revoke",
        follow_redirects=True,
    )
    assert kept.status_code == 200
    with app.app_context():
        user = _user(DISPATCHER[0])
        user.auth_mode = "passkey_only"
        active = [
            item
            for item in db.session.scalars(
                db.select(UserWebAuthnCredential).where(UserWebAuthnCredential.user_id == user.id)
            )
            if item.revoked_at is None
        ]
        assert len(active) == 1
        last_id = active[0].id
        db.session.commit()
    blocked = client.post(f"/employees/{target_id}/passkeys/{last_id}/revoke", follow_redirects=True)
    assert "последний Passkey" in blocked.get_data(as_text=True)
    with app.app_context():
        last = db.session.get(UserWebAuthnCredential, last_id)
        assert last.revoked_at is None

    _logout(client)
    _login(client, *EXECUTOR)
    forbidden = client.post(f"/employees/{target_id}/auth-mode", data={"mode": "password"})
    assert forbidden.status_code == 403


def test_migration_counts_and_filter(client, app):
    _login(client, *ADMIN)
    with app.app_context():
        _user(DISPATCHER[0]).auth_mode = "passkey_only"
        db.session.commit()
    page = client.get("/employees/?auth_mode=passkey_only")
    text = page.get_data(as_text=True)
    assert "Только Passkey:" in text
    table = client.get("/employees/table?auth_mode=passkey_only")
    html = table.get_json()["table_html"]
    assert DISPATCHER[0] in html
    others = client.get("/employees/table?auth_mode=password")
    assert DISPATCHER[0] not in others.get_json()["table_html"]
    assert ADMIN[0] in others.get_json()["table_html"]


def test_recovery_is_one_time_expiring_and_bound_to_user(client, app):
    _login(client, *ADMIN)
    with app.app_context():
        target_id = _user(DISPATCHER[0]).id
    created = client.post(f"/employees/{target_id}/passkey-recovery", follow_redirects=True)
    html = created.get_data(as_text=True)
    start = html.find("<code>")
    end = html.find("</code>")
    raw = html[start + 6 : end].strip()
    assert len(raw) > 20
    again = client.get(f"/employees/{target_id}")
    assert raw not in again.get_data(as_text=True)
    with app.app_context():
        stored = db.session.scalar(db.select(WebAuthnRecoveryToken).where(WebAuthnRecoveryToken.user_id == target_id))
        assert stored.token_hash == hash_token(raw)
        assert raw not in _audit_blob()
        stored.expires_at = utcnow() - timedelta(seconds=5)
        db.session.commit()
    _logout(client)
    expired = client.post("/auth/passkey/enroll", data={"token": raw})
    assert "истёк" in expired.get_data(as_text=True)
    with app.app_context():
        assert db.session.scalar(
            db.select(AuditLog).where(AuditLog.action == AuditAction.RECOVERY_EXPIRED.value)
        )

    _login(client, *ADMIN)
    created = client.post(f"/employees/{target_id}/passkey-recovery", follow_redirects=True)
    html = created.get_data(as_text=True)
    raw = html[html.find("<code>") + 6 : html.find("</code>")].strip()
    _logout(client)
    with client.session_transaction() as sess:
        sess["planted"] = "marker"
    opened = client.post("/auth/passkey/enroll", data={"token": raw}, follow_redirects=True)
    assert opened.status_code == 200
    with client.session_transaction() as sess:
        assert "planted" not in sess
    key = SoftPasskey()
    options = client.post("/auth/webauthn/recover/options", json={})
    assert options.status_code == 200, options.get_json()
    with app.app_context():
        row = db.session.scalar(
            db.select(WebAuthnChallenge)
            .where(WebAuthnChallenge.purpose == "recovery", WebAuthnChallenge.consumed_at.is_(None))
        )
        row.user_id = _user(ADMIN[0]).id
        db.session.commit()
    mismatched = client.post(
        "/auth/webauthn/recover/verify",
        json={"credential": key.registration(_challenge_bytes(options.get_json())), "name": "Новый компьютер"},
    )
    assert mismatched.status_code == 400

    options = client.post("/auth/webauthn/recover/options", json={})
    finished = client.post(
        "/auth/webauthn/recover/verify",
        json={"credential": key.registration(_challenge_bytes(options.get_json())), "name": "Новый компьютер"},
    )
    assert finished.status_code == 200, finished.get_json()
    with app.app_context():
        owner = _user(DISPATCHER[0])
        saved = db.session.scalar(
            db.select(UserWebAuthnCredential).where(UserWebAuthnCredential.user_id == owner.id)
        )
        assert saved is not None
        assert saved.name == "Новый компьютер"
        token = db.session.scalar(db.select(WebAuthnRecoveryToken).where(WebAuthnRecoveryToken.token_hash == hash_token(raw)))
        assert token.used_at is not None
    reused = client.post("/auth/passkey/enroll", data={"token": raw})
    assert "истёк" in reused.get_data(as_text=True) or "недействителен" in reused.get_data(as_text=True)


def test_step_up_protects_admin_with_passkey_and_skips_admin_without_one(client, app):
    _login(client, *ADMIN)
    with app.app_context():
        target_id = _user(EXECUTOR[0]).id
        admin_role = db.session.scalar(db.select(Role).where(Role.code == "admin"))
        admin_role_id = str(admin_role.id)
    changed = client.post(
        f"/employees/{target_id}/auth-mode",
        data={"mode": "password_or_passkey"},
        follow_redirects=True,
    )
    assert "Подтвердите действие" not in changed.get_data(as_text=True)
    key = SoftPasskey()
    assert _register(client, key, "Администратор").status_code == 200
    options = client.post("/auth/webauthn/step-up/options", json={})
    allowed = options.get_json()["publicKey"]["allowCredentials"]
    assert allowed
    assert all("transports" not in item for item in allowed)
    blocked = client.post(
        f"/employees/{target_id}/edit",
        data={
            "email": EXECUTOR[0],
            "full_name": "Исполнитель QA",
            "role_ids": [admin_role_id],
            "password": "",
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert "Подтвердите действие своим Passkey" in blocked.get_data(as_text=True)
    with app.app_context():
        assert not _user(EXECUTOR[0]).is_admin
    _step_up(client, key)
    updated = client.post(
        f"/employees/{target_id}/edit",
        data={
            "email": EXECUTOR[0],
            "full_name": "Исполнитель QA",
            "role_ids": [admin_role_id],
            "password": "",
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert updated.status_code == 200
    with app.app_context():
        assert _user(EXECUTOR[0]).is_admin
        assert db.session.scalar(
            db.select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_STEP_UP_SUCCESS.value)
        )


def test_csrf_protects_webauthn_posts(client, app):
    _login(client, *ADMIN)
    app.config["WTF_CSRF_ENABLED"] = True
    response = client.post("/auth/webauthn/register/options", json={"name": "Рабочий компьютер"})
    assert response.status_code == 400


def test_passkey_login_rotates_anonymous_session(client, app):
    key = SoftPasskey()
    _login(client, *DISPATCHER)
    assert _register(client, key).status_code == 200
    _logout(client)
    with client.session_transaction() as sess:
        sess["planted"] = "marker"
    accepted = _assert_login(client, key)
    assert accepted.status_code == 200
    with client.session_transaction() as sess:
        assert "planted" not in sess
        assert sess.get("_user_id")


def test_security_events_do_not_store_secrets(client, app, caplog):
    caplog.set_level(logging.INFO)
    secret = "plain-password-should-not-leak"
    _login(client, DISPATCHER[0], secret)
    _login(client, *DISPATCHER)
    key = SoftPasskey()
    options = client.post("/auth/webauthn/register/options", json={})
    challenge = options.get_json()["publicKey"]["challenge"]
    assert _register(client, key).status_code == 200
    with app.app_context():
        blob = _audit_blob()
        assert secret not in blob
        assert challenge not in blob
        assert secret not in caplog.text
        assert challenge not in caplog.text
        actions = {row.action for row in db.session.scalars(db.select(AuditLog)).all()}
    assert AuditAction.LOGIN_PASSWORD_FAILED.value in actions
    assert AuditAction.PASSKEY_REGISTERED.value in actions


def _user_id(app, email: str) -> bytes:
    with app.app_context():
        return _user(email).id.bytes
