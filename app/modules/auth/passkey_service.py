"""Церемонии WebAuthn. Подпись проверяет библиотека py_webauthn, не этот модуль."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta

from flask import current_app, request, session
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    options_to_json_dict,
    parse_authentication_credential_json,
)
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidJSONStructure,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    CredentialDeviceType,
    PublicKeyCredentialDescriptor,
    PublicKeyCredentialHint,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.core.exceptions import AuthenticationError, AuthorizationError, ValidationError
from app.extensions import db
from app.models.auth.auth_mode import (
    AUTH_MODE_LABELS,
    AuthMode,
    passkey_login_allowed,
)
from app.models.auth.user import User
from app.models.auth.webauthn import (
    UserWebAuthnCredential,
    WebAuthnChallenge,
    WebAuthnRecoveryToken,
)
from app.models.base import as_utc_aware, utcnow
from app.models.enums import AuditAction
from app.modules.auth.login_log_service import LoginLogService
from app.modules.auth.login_throttle import LoginThrottle
from app.modules.auth.security_events import log_security_event
from app.modules.auth.session_security import (
    BIND_KEY,
    begin_authenticated_session,
    rotate_browser_binding,
)
from app.modules.auth.step_up import StepUpService
from app.modules.auth.webauthn_config import WebAuthnSettings

PURPOSE_REGISTER = "register"
PURPOSE_LOGIN = "login"
PURPOSE_STEP_UP = "step_up"
PURPOSE_RECOVERY = "recovery"
MAX_CREDENTIALS = 10
MAX_BODY = 100_000

LOGIN_GENERIC = "Не удалось подтвердить вход. Попробуйте ещё раз или войдите с паролем."
REGISTER_GENERIC = "Не удалось добавить Passkey. Повторите."
STEP_GENERIC = "Не удалось подтвердить вашим Passkey. Повторите на этом компьютере."
STEP_WRONG_KEY = "Это не ваш Passkey. Нужен ключ, которым входите в свою учётную запись."
RECOVERY_GENERIC = "Не удалось добавить Passkey. Попросите администратора выдать новый код."
PASSWORD_DISABLED = "Для этой учётной записи вход по паролю отключён. Используйте Passkey."
BLOCKED = "Учётная запись заблокирована. Обратитесь к администратору."
INACTIVE = "Учётная запись деактивирована."
MODE_REJECT = "Вход с Passkey для этой учётной записи ещё не включён."
THROTTLED = "Слишком много попыток входа. Подождите несколько минут и повторите."
EXPIRED = "Время подтверждения истекло. Повторите."
REPLAY = "Подтверждение уже использовано. Повторите."
NEED_PASSKEY = "Сначала зарегистрируйте хотя бы один Passkey."
LAST_CREDENTIAL = (
    "Нельзя отозвать последний Passkey. Сначала зарегистрируйте новый или смените способ входа."
)
RECOVERY_BAD = "Код недействителен или срок его действия истёк."
ORIGIN_REJECT = "Passkey отклонён. Откройте ОПОРУ по адресу, который указан администратором."


class PasskeyError(AuthenticationError):
    def __init__(self, message: str, *, code: str = "invalid", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class TakenChallenge:
    user_id: uuid.UUID | None
    recovery_token_id: uuid.UUID | None
    challenge: bytes


def clean_passkey_name(value: str | None) -> str:
    text = "".join(ch for ch in (value or "") if ch >= " " and ch != "\x7f")
    text = " ".join(text.split()).strip()
    return (text or "Рабочий компьютер")[:80]


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _failure_code(exc: Exception) -> str:
    text = str(exc).lower()
    if "origin" in text:
        return "origin"
    if "rp id" in text:
        return "rp_id"
    if "user verification" in text or "not verified" in text:
        return "user_verification"
    if "sign count" in text:
        return "sign_count"
    if "signature" in text:
        return "signature"
    if "challenge" in text:
        return "challenge"
    return "invalid"


def _public_message(purpose: str, code: str) -> str:
    if code == "throttled":
        return THROTTLED
    if code == "expired":
        return EXPIRED
    if code == "replay":
        return REPLAY
    if purpose == PURPOSE_LOGIN:
        return LOGIN_GENERIC
    if purpose == PURPOSE_STEP_UP:
        if code in {"unknown_credential", "wrong_user"}:
            return STEP_WRONG_KEY
        return STEP_GENERIC
    if purpose == PURPOSE_RECOVERY:
        return RECOVERY_GENERIC
    if code in {"origin", "rp_id"}:
        return ORIGIN_REJECT
    return REGISTER_GENERIC


def _passkey_scope(ip: str) -> str:
    return f"passkey:{ip or 'unknown'}"


def _client_ip() -> str:
    return request.remote_addr or ""


class PasskeyService:
    @staticmethod
    def active_count(user_id: uuid.UUID) -> int:
        value = db.session.scalar(
            select(func.count())
            .select_from(UserWebAuthnCredential)
            .where(
                UserWebAuthnCredential.user_id == user_id,
                UserWebAuthnCredential.revoked_at.is_(None),
                UserWebAuthnCredential.deleted_at.is_(None),
            )
        )
        return int(value or 0)

    @staticmethod
    def migration_counts() -> dict[str, int]:
        counts = {mode.value: 0 for mode in AuthMode}
        rows = db.session.execute(
            select(User.auth_mode, func.count())
            .where(User.deleted_at.is_(None))
            .group_by(User.auth_mode)
        ).all()
        for mode, count in rows:
            counts[str(mode)] = int(count)
        return counts

    @staticmethod
    def list_credentials(user_id: uuid.UUID) -> list[UserWebAuthnCredential]:
        return list(
            db.session.scalars(
                select(UserWebAuthnCredential)
                .where(
                    UserWebAuthnCredential.user_id == user_id,
                    UserWebAuthnCredential.deleted_at.is_(None),
                )
                .order_by(UserWebAuthnCredential.created_at.desc())
            )
        )

    @staticmethod
    def take_displayed_recovery_token(user_id: uuid.UUID) -> str | None:
        raw = session.pop("passkey_recovery_token", None)
        bound = session.pop("passkey_recovery_user", None)
        session.modified = True
        if isinstance(raw, str) and bound == str(user_id):
            return raw
        return None

    @staticmethod
    def begin_registration(user: User, *, name: str | None = None) -> dict:
        if not user.can_login:
            raise PasskeyError("Учётная запись недоступна.")
        if PasskeyService.active_count(user.id) >= MAX_CREDENTIALS:
            raise PasskeyError("Уже добавлено 10 Passkey. Отключите неиспользуемый.")
        challenge = secrets.token_bytes(32)
        options = generate_registration_options(
            rp_id=WebAuthnSettings.current().rp_id,
            rp_name=WebAuthnSettings.current().rp_name,
            user_name=user.email,
            user_id=user.id.bytes,
            user_display_name=(user.full_name or user.email)[:64],
            challenge=challenge,
            timeout=120_000,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=_exclude_credentials(user.id),
            hints=[PublicKeyCredentialHint.CLIENT_DEVICE, PublicKeyCredentialHint.SECURITY_KEY],
        )
        _store_challenge(purpose=PURPOSE_REGISTER, challenge=challenge, user_id=user.id)
        return options_to_json_dict(options)

    @staticmethod
    def finish_registration(user: User, credential: dict, *, name: str | None = None) -> None:
        taken = _take_challenge(PURPOSE_REGISTER)
        if taken.user_id != user.id:
            _audit_registration_failure(user, "wrong_user")
            raise PasskeyError(_public_message(PURPOSE_REGISTER, "invalid"), code="wrong_user")
        try:
            verified = _verify_registration(credential, taken.challenge, PURPOSE_REGISTER)
        except PasskeyError as exc:
            _audit_registration_failure(user, exc.code)
            raise
        cred_id = bytes_to_base64url(verified.credential_id)
        if _credential_by_id(cred_id) is not None:
            _audit_registration_failure(user, "duplicate")
            raise PasskeyError("Этот Passkey уже добавлен.", code="duplicate")
        row = UserWebAuthnCredential(
            user_id=user.id,
            credential_id=cred_id,
            public_key=verified.credential_public_key,
            sign_count=int(verified.sign_count),
            name=clean_passkey_name(name),
            transports=_transports(credential),
            aaguid=(verified.aaguid or "")[:36] or None,
            attachment=_attachment(credential),
            backup_eligible=verified.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
            backup_state=bool(verified.credential_backed_up),
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(row)
        _promote_to_hybrid(user, user.id)
        log_security_event(
            event=AuditAction.PASSKEY_REGISTERED.value,
            success=True,
            actor_id=user.id,
            target_user_id=user.id,
            description="Passkey добавлен",
            reason=row.name,
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise PasskeyError("Этот Passkey уже добавлен.", code="duplicate") from None

    @staticmethod
    def begin_login() -> dict:
        _throttle_check()
        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=WebAuthnSettings.current().rp_id,
            challenge=challenge,
            timeout=120_000,
            allow_credentials=[],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        _store_challenge(purpose=PURPOSE_LOGIN, challenge=challenge)
        return options_to_json_dict(options)

    @staticmethod
    def finish_login(credential: dict, *, remember: bool = False) -> User:
        _throttle_check()
        try:
            user = _authenticate(credential)
        except PasskeyError:
            _throttle_fail()
            raise
        _throttle_ok()
        begin_authenticated_session(user, remember=remember)
        return user

    @staticmethod
    def begin_step_up(user: User) -> dict:
        descriptors = _allow_credentials(user.id)
        if not descriptors:
            raise PasskeyError("Сначала добавьте Passkey в свою учётную запись.")
        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=WebAuthnSettings.current().rp_id,
            challenge=challenge,
            timeout=120_000,
            allow_credentials=descriptors,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        _store_challenge(purpose=PURPOSE_STEP_UP, challenge=challenge, user_id=user.id)
        return options_to_json_dict(options)

    @staticmethod
    def finish_step_up(user: User, credential: dict) -> None:
        taken = _take_challenge(PURPOSE_STEP_UP)
        if taken.user_id != user.id:
            _audit_step_up(user, success=False, reason="wrong_user")
            raise PasskeyError(STEP_GENERIC, code="wrong_user")
        try:
            verified, row = _verify_owned_assertion(user, credential, taken.challenge, PURPOSE_STEP_UP)
        except PasskeyError as exc:
            _audit_step_up(user, success=False, reason=exc.code)
            raise
        _apply_assertion_metadata(row, verified, credential)
        _audit_step_up(user, success=True, reason=None)
        db.session.commit()
        StepUpService.grant(user.id)

    @staticmethod
    def begin_recovery() -> dict:
        token = _current_recovery()
        if token is None:
            raise PasskeyError(RECOVERY_BAD)
        user = _load_user(token.user_id)
        if user is None or not user.can_login:
            raise PasskeyError(RECOVERY_BAD)
        if PasskeyService.active_count(user.id) >= MAX_CREDENTIALS:
            raise PasskeyError("Уже добавлено 10 Passkey. Отключите неиспользуемый.")
        challenge = secrets.token_bytes(32)
        options = generate_registration_options(
            rp_id=WebAuthnSettings.current().rp_id,
            rp_name=WebAuthnSettings.current().rp_name,
            user_name=user.email,
            user_id=user.id.bytes,
            user_display_name=(user.full_name or user.email)[:64],
            challenge=challenge,
            timeout=120_000,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=_exclude_credentials(user.id),
            hints=[PublicKeyCredentialHint.CLIENT_DEVICE, PublicKeyCredentialHint.SECURITY_KEY],
        )
        _store_challenge(
            purpose=PURPOSE_RECOVERY,
            challenge=challenge,
            user_id=user.id,
            recovery_token_id=token.id,
        )
        return options_to_json_dict(options)

    @staticmethod
    def finish_recovery(credential: dict, *, name: str | None = None) -> None:
        token = _current_recovery()
        if token is None:
            raise PasskeyError(RECOVERY_BAD)
        taken = _take_challenge(PURPOSE_RECOVERY)
        if taken.recovery_token_id != token.id or taken.user_id != token.user_id:
            raise PasskeyError(RECOVERY_GENERIC, code="wrong_user")
        user = _load_user(token.user_id)
        if user is None or not user.can_login:
            raise PasskeyError(RECOVERY_BAD)
        verified = _verify_registration(credential, taken.challenge, PURPOSE_RECOVERY)
        cred_id = bytes_to_base64url(verified.credential_id)
        if _credential_by_id(cred_id) is not None:
            raise PasskeyError("Этот Passkey уже добавлен.", code="duplicate")
        consumed = db.session.execute(
            update(WebAuthnRecoveryToken)
            .where(
                WebAuthnRecoveryToken.id == token.id,
                WebAuthnRecoveryToken.used_at.is_(None),
            )
            .values(used_at=utcnow())
        )
        if consumed.rowcount != 1:
            db.session.rollback()
            raise PasskeyError(RECOVERY_BAD, code="replay")
        row = UserWebAuthnCredential(
            user_id=user.id,
            credential_id=cred_id,
            public_key=verified.credential_public_key,
            sign_count=int(verified.sign_count),
            name=clean_passkey_name(name),
            transports=_transports(credential),
            aaguid=(verified.aaguid or "")[:36] or None,
            attachment=_attachment(credential),
            backup_eligible=verified.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
            backup_state=bool(verified.credential_backed_up),
            created_by=user.id,
            updated_by=user.id,
        )
        db.session.add(row)
        _promote_to_hybrid(user, user.id)
        log_security_event(
            event=AuditAction.RECOVERY_USED.value,
            success=True,
            target_user_id=user.id,
            description="Восстановление Passkey использовано",
            reason=row.name,
        )
        log_security_event(
            event=AuditAction.PASSKEY_REGISTERED.value,
            success=True,
            target_user_id=user.id,
            description="Passkey добавлен",
            reason=row.name,
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise PasskeyError("Этот Passkey уже добавлен.", code="duplicate") from None
        session.pop("webauthn_recovery_id", None)
        session.modified = True

    @staticmethod
    def accept_recovery_token(raw: str) -> None:
        if not isinstance(raw, str):
            raise ValidationError(RECOVERY_BAD)
        token_text = raw.strip()
        if len(token_text) < 20 or len(token_text) > 200:
            raise ValidationError(RECOVERY_BAD)
        token = db.session.scalar(
            select(WebAuthnRecoveryToken).where(
                WebAuthnRecoveryToken.token_hash == hash_token(token_text),
                WebAuthnRecoveryToken.deleted_at.is_(None),
            )
        )
        if token is None or token.used_at is not None:
            raise ValidationError(RECOVERY_BAD)
        if as_utc_aware(token.expires_at) <= utcnow():
            log_security_event(
                event=AuditAction.RECOVERY_EXPIRED.value,
                success=False,
                target_user_id=token.user_id,
                description="Восстановление Passkey истекло",
                reason="expired",
                commit=True,
            )
            raise ValidationError(RECOVERY_BAD)
        user = _load_user(token.user_id)
        if user is None or not user.can_login:
            raise ValidationError(RECOVERY_BAD)
        rotate_browser_binding(preserve_login=True)
        session["webauthn_recovery_id"] = str(token.id)
        session.modified = True

    @staticmethod
    def recovery_is_open() -> bool:
        return _current_recovery() is not None

    @staticmethod
    def set_auth_mode(actor: User, user: User, mode: str) -> None:
        if not actor.is_admin:
            raise AuthorizationError("Менять способ входа может только администратор.")
        if mode not in AUTH_MODE_LABELS:
            raise ValidationError("Неизвестный способ входа.")
        StepUpService.require(actor)
        if mode == user.auth_mode:
            return
        if mode == AuthMode.PASSKEY_ONLY.value and PasskeyService.active_count(user.id) < 1:
            raise ValidationError(NEED_PASSKEY)
        old = user.auth_mode
        user.auth_mode = mode
        user.updated_by = actor.id
        log_security_event(
            event=AuditAction.AUTH_MODE_CHANGED.value,
            success=True,
            actor_id=actor.id,
            target_user_id=user.id,
            description="Изменён способ входа",
            reason=f"{old}->{mode}",
        )
        db.session.commit()

    @staticmethod
    def revoke(actor: User, credential: UserWebAuthnCredential, *, as_admin: bool) -> None:
        if credential.is_revoked:
            raise ValidationError("Passkey уже отключён.")
        owner = _load_user(credential.user_id)
        if owner is None:
            raise ValidationError("Сотрудник не найден.")
        if as_admin:
            if not actor.is_admin:
                raise AuthorizationError("Отзывать Passkey может только администратор.")
            StepUpService.require(actor)
        elif actor.id != owner.id:
            raise AuthorizationError("Нельзя отключить чужой Passkey.")
        if owner.auth_mode == AuthMode.PASSKEY_ONLY.value and PasskeyService.active_count(owner.id) <= 1:
            raise ValidationError(LAST_CREDENTIAL)
        credential.revoked_at = utcnow()
        credential.updated_by = actor.id
        log_security_event(
            event=AuditAction.PASSKEY_REVOKED.value,
            success=True,
            actor_id=actor.id,
            target_user_id=owner.id,
            description="Passkey отозван",
            reason=credential.name,
        )
        db.session.commit()

    @staticmethod
    def create_recovery(actor: User, user: User) -> str:
        if not actor.is_admin:
            raise AuthorizationError("Выдавать код восстановления может только администратор.")
        StepUpService.require(actor)
        if not user.can_login:
            raise ValidationError("Сначала разблокируйте учётную запись.")
        now = utcnow()
        db.session.execute(
            update(WebAuthnRecoveryToken)
            .where(
                WebAuthnRecoveryToken.user_id == user.id,
                WebAuthnRecoveryToken.used_at.is_(None),
                WebAuthnRecoveryToken.deleted_at.is_(None),
            )
            .values(expires_at=now)
        )
        raw = secrets.token_urlsafe(32)
        db.session.add(
            WebAuthnRecoveryToken(
                user_id=user.id,
                token_hash=hash_token(raw),
                expires_at=now + timedelta(seconds=int(current_app.config["WEBAUTHN_RECOVERY_TTL_SECONDS"])),
                created_by=actor.id,
                updated_by=actor.id,
            )
        )
        log_security_event(
            event=AuditAction.RECOVERY_CREATED.value,
            success=True,
            actor_id=actor.id,
            target_user_id=user.id,
            description="Создано восстановление Passkey",
        )
        db.session.commit()
        session["passkey_recovery_token"] = raw
        session["passkey_recovery_user"] = str(user.id)
        session.modified = True
        return raw


def _binding_hash() -> str:
    token = session.get(BIND_KEY)
    if not isinstance(token, str) or len(token) < 16:
        token = secrets.token_urlsafe(32)
        session[BIND_KEY] = token
        session.modified = True
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _store_challenge(
    *,
    purpose: str,
    challenge: bytes,
    user_id: uuid.UUID | None = None,
    recovery_token_id: uuid.UUID | None = None,
) -> None:
    cutoff = utcnow() - timedelta(days=1)
    db.session.execute(delete(WebAuthnChallenge).where(WebAuthnChallenge.expires_at < cutoff))
    digest = _binding_hash()
    now = utcnow()
    db.session.execute(
        update(WebAuthnChallenge)
        .where(
            WebAuthnChallenge.session_hash == digest,
            WebAuthnChallenge.purpose == purpose,
            WebAuthnChallenge.consumed_at.is_(None),
        )
        .values(consumed_at=now, challenge=None)
    )
    db.session.add(
        WebAuthnChallenge(
            purpose=purpose,
            challenge=challenge,
            session_hash=digest,
            user_id=user_id,
            recovery_token_id=recovery_token_id,
            expires_at=now + timedelta(seconds=int(current_app.config["WEBAUTHN_CHALLENGE_TTL_SECONDS"])),
        )
    )
    db.session.commit()


def _take_challenge(purpose: str) -> TakenChallenge:
    token = session.get(BIND_KEY)
    if not isinstance(token, str):
        raise PasskeyError(REPLAY, code="replay")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = db.session.scalar(
        select(WebAuthnChallenge)
        .where(
            WebAuthnChallenge.session_hash == digest,
            WebAuthnChallenge.purpose == purpose,
            WebAuthnChallenge.consumed_at.is_(None),
        )
        .order_by(WebAuthnChallenge.created_at.desc())
    )
    if row is None:
        raise PasskeyError(REPLAY, code="replay")
    raw = bytes(row.challenge) if row.challenge else b""
    user_id = row.user_id
    recovery_id = row.recovery_token_id
    expired = not raw or as_utc_aware(row.expires_at) is None or as_utc_aware(row.expires_at) <= utcnow()
    result = db.session.execute(
        update(WebAuthnChallenge)
        .where(WebAuthnChallenge.id == row.id, WebAuthnChallenge.consumed_at.is_(None))
        .values(consumed_at=utcnow(), challenge=None)
    )
    if result.rowcount != 1:
        db.session.rollback()
        raise PasskeyError(REPLAY, code="replay")
    db.session.commit()
    if expired:
        raise PasskeyError(EXPIRED, code="expired")
    return TakenChallenge(user_id=user_id, recovery_token_id=recovery_id, challenge=raw)


def _reject_cross_origin(credential: dict) -> None:
    response = credential.get("response") if isinstance(credential, dict) else None
    raw = response.get("clientDataJSON") if isinstance(response, dict) else None
    if not isinstance(raw, str) or not raw or len(raw) > 8000:
        raise PasskeyError(REGISTER_GENERIC, code="invalid")
    try:
        parsed = json.loads(base64url_to_bytes(raw))
    except Exception:
        raise PasskeyError(REGISTER_GENERIC, code="invalid") from None
    if not isinstance(parsed, dict) or parsed.get("crossOrigin") is True:
        raise PasskeyError(REGISTER_GENERIC, code="cross_origin")


def _verify_registration(credential: dict, challenge: bytes, purpose: str):
    if not isinstance(credential, dict):
        raise PasskeyError(_public_message(purpose, "invalid"), code="invalid")
    _reject_cross_origin(credential)
    settings = WebAuthnSettings.current()
    try:
        return verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_origin=settings.origin,
            expected_rp_id=settings.rp_id,
            require_user_presence=True,
            require_user_verification=True,
        )
    except (InvalidRegistrationResponse, InvalidJSONStructure) as exc:
        code = _failure_code(exc)
        current_app.logger.info("webauthn registration rejected code=%s", code)
        raise PasskeyError(_public_message(purpose, code), code=code) from None


def _verify_authentication(credential: dict, challenge: bytes, row: UserWebAuthnCredential, purpose: str):
    if not isinstance(credential, dict):
        raise PasskeyError(_public_message(purpose, "invalid"), code="invalid")
    _reject_cross_origin(credential)
    settings = WebAuthnSettings.current()
    try:
        return verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_origin=settings.origin,
            expected_rp_id=settings.rp_id,
            credential_public_key=bytes(row.public_key),
            credential_current_sign_count=int(row.sign_count or 0),
            require_user_verification=True,
        )
    except (InvalidAuthenticationResponse, InvalidJSONStructure) as exc:
        code = _failure_code(exc)
        current_app.logger.info("webauthn authentication rejected code=%s", code)
        raise PasskeyError(_public_message(purpose, code), code=code) from None


def _authenticate(credential: dict) -> User:
    taken = _take_challenge(PURPOSE_LOGIN)
    cred_id = _posted_credential_id(credential)
    row = _credential_by_id(cred_id) if cred_id else None
    if row is None:
        _audit_login_failure(None, "unknown_credential")
        raise PasskeyError(LOGIN_GENERIC, code="unknown_credential")
    user = _load_user(row.user_id)
    try:
        verified = _verify_authentication(credential, taken.challenge, row, PURPOSE_LOGIN)
    except PasskeyError as exc:
        _audit_login_failure(user, exc.code)
        raise PasskeyError(LOGIN_GENERIC, code=exc.code) from None
    if not _user_handle_matches(credential, user):
        _audit_login_failure(user, "wrong_user")
        raise PasskeyError(LOGIN_GENERIC, code="wrong_user")
    _apply_assertion_metadata(row, verified, credential)
    if row.revoked_at is not None or row.deleted_at is not None:
        _audit_login_failure(user, "revoked")
        db.session.commit()
        raise PasskeyError(LOGIN_GENERIC, code="revoked")
    if user is None:
        _audit_login_failure(None, "missing_user")
        db.session.commit()
        raise PasskeyError(LOGIN_GENERIC, code="missing_user")
    if user.is_blocked or user.deleted_at is not None:
        _audit_login_failure(user, "blocked")
        db.session.commit()
        raise PasskeyError(BLOCKED, code="blocked")
    if not user.is_active:
        _audit_login_failure(user, "inactive")
        db.session.commit()
        raise PasskeyError(INACTIVE, code="inactive")
    if not passkey_login_allowed(user.auth_mode):
        _audit_login_failure(user, "mode")
        db.session.commit()
        raise PasskeyError(MODE_REJECT, code="mode")
    user.last_login_at = utcnow()
    row.last_used_at = utcnow()
    LoginLogService.log_attempt(user.email, success=True, user=user)
    log_security_event(
        event=AuditAction.LOGIN_WEBAUTHN_SUCCESS.value,
        success=True,
        actor_id=user.id,
        target_user_id=user.id,
        description="Вход с Passkey",
    )
    db.session.commit()
    return user


def _verify_owned_assertion(user: User, credential: dict, challenge: bytes, purpose: str):
    cred_id = _posted_credential_id(credential)
    row = _credential_by_id(cred_id) if cred_id else None
    if row is None or row.user_id != user.id or row.revoked_at is not None or row.deleted_at is not None:
        raise PasskeyError(_public_message(purpose, "invalid"), code="unknown_credential")
    verified = _verify_authentication(credential, challenge, row, purpose)
    if not _user_handle_matches(credential, user):
        raise PasskeyError(_public_message(purpose, "invalid"), code="wrong_user")
    return verified, row


def _apply_assertion_metadata(row: UserWebAuthnCredential, verified, credential: dict) -> None:
    row.sign_count = int(verified.new_sign_count)
    row.backup_state = bool(verified.credential_backed_up)
    row.backup_eligible = verified.credential_device_type == CredentialDeviceType.MULTI_DEVICE
    attachment = _attachment(credential)
    if attachment:
        row.attachment = attachment


def _user_handle_matches(credential: dict, user: User | None) -> bool:
    if user is None:
        return False
    try:
        parsed = parse_authentication_credential_json(credential)
    except (InvalidAuthenticationResponse, InvalidJSONStructure, ValueError):
        return False
    handle = parsed.response.user_handle
    if not handle:
        return True
    return handle == user.id.bytes


def _posted_credential_id(credential: dict) -> str | None:
    if not isinstance(credential, dict):
        return None
    cred_id = credential.get("id")
    if not isinstance(cred_id, str) or not cred_id or len(cred_id) > 512:
        return None
    return cred_id


def _credential_by_id(credential_id: str) -> UserWebAuthnCredential | None:
    return db.session.scalar(
        select(UserWebAuthnCredential).where(
            UserWebAuthnCredential.credential_id == credential_id,
            UserWebAuthnCredential.deleted_at.is_(None),
        )
    )


def _load_user(user_id: uuid.UUID | None) -> User | None:
    if user_id is None:
        return None
    return db.session.scalar(select(User).where(User.id == user_id, User.deleted_at.is_(None)))


def _credential_descriptors(user_id: uuid.UUID, *, include_transports: bool) -> list[PublicKeyCredentialDescriptor]:
    rows = PasskeyService.list_credentials(user_id)
    descriptors: list[PublicKeyCredentialDescriptor] = []
    for row in rows:
        if row.revoked_at is not None:
            continue
        transports: list[AuthenticatorTransport] = []
        if include_transports:
            for item in row.transports or []:
                try:
                    transports.append(AuthenticatorTransport(item))
                except ValueError:
                    continue
        descriptors.append(
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(row.credential_id),
                transports=transports or None,
            )
        )
    return descriptors


def _exclude_credentials(user_id: uuid.UUID) -> list[PublicKeyCredentialDescriptor]:
    return _credential_descriptors(user_id, include_transports=True)


def _allow_credentials(user_id: uuid.UUID) -> list[PublicKeyCredentialDescriptor]:
    """Без transports: иначе Windows ищет телефон или USB и не берёт местный Passkey."""
    return _credential_descriptors(user_id, include_transports=False)


def _attachment(credential: dict) -> str | None:
    value = credential.get("authenticatorAttachment") if isinstance(credential, dict) else None
    if value in {"platform", "cross-platform"}:
        return value
    return None


def _transports(credential: dict) -> list[str] | None:
    response = credential.get("response") if isinstance(credential, dict) else None
    raw = response.get("transports") if isinstance(response, dict) else None
    if not isinstance(raw, list):
        return None
    allowed = {"usb", "nfc", "ble", "smart-card", "internal", "hybrid", "cable"}
    values = [item for item in raw if isinstance(item, str) and item in allowed]
    return values or None


def _promote_to_hybrid(user: User, actor_id: uuid.UUID) -> None:
    if user.auth_mode != AuthMode.PASSWORD.value:
        return
    user.auth_mode = AuthMode.PASSWORD_OR_PASSKEY.value
    log_security_event(
        event=AuditAction.AUTH_MODE_CHANGED.value,
        success=True,
        actor_id=actor_id,
        target_user_id=user.id,
        description="Изменён способ входа",
        reason="password->password_or_passkey",
    )


def _audit_login_failure(user: User | None, reason: str) -> None:
    email = user.email if user is not None else "passkey"
    LoginLogService.log_attempt(email, success=False, user=user, failure_reason=reason[:100])
    log_security_event(
        event=AuditAction.LOGIN_WEBAUTHN_FAILED.value,
        success=False,
        target_user_id=user.id if user is not None else None,
        description="Неудачный вход с Passkey",
        reason=reason,
    )
    db.session.commit()


def _audit_registration_failure(user: User, reason: str) -> None:
    log_security_event(
        event=AuditAction.PASSKEY_REGISTERED.value,
        success=False,
        actor_id=user.id,
        target_user_id=user.id,
        description="Passkey не добавлен",
        reason=reason,
        commit=True,
    )


def _audit_step_up(user: User, *, success: bool, reason: str | None) -> None:
    log_security_event(
        event=AuditAction.ADMIN_STEP_UP_SUCCESS.value if success else AuditAction.ADMIN_STEP_UP_FAILED.value,
        success=success,
        actor_id=user.id,
        target_user_id=user.id,
        description="Подтверждение администратора выполнено" if success else "Подтверждение администратора отклонено",
        reason=reason,
    )


def _throttle_check() -> None:
    ip = _client_ip()
    if LoginThrottle.retry_after(ip, _passkey_scope(ip)):
        raise PasskeyError(THROTTLED, code="throttled", status=429)


def _throttle_fail() -> None:
    ip = _client_ip()
    LoginThrottle.record_failure(ip, _passkey_scope(ip))


def _throttle_ok() -> None:
    ip = _client_ip()
    LoginThrottle.clear_success(ip, _passkey_scope(ip))


def _current_recovery() -> WebAuthnRecoveryToken | None:
    raw_id = session.get("webauthn_recovery_id")
    if not raw_id:
        return None
    try:
        token_id = uuid.UUID(str(raw_id))
    except ValueError:
        session.pop("webauthn_recovery_id", None)
        return None
    token = db.session.get(WebAuthnRecoveryToken, token_id)
    if (
        token is None
        or token.used_at is not None
        or token.deleted_at is not None
        or as_utc_aware(token.expires_at) is None
        or as_utc_aware(token.expires_at) <= utcnow()
    ):
        session.pop("webauthn_recovery_id", None)
        session.modified = True
        return None
    user = _load_user(token.user_id)
    if user is None or not user.can_login:
        session.pop("webauthn_recovery_id", None)
        session.modified = True
        return None
    return token
