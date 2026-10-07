"""Режим входа пользователя. Пароль остаётся, пока администратор не переведёт учётную запись."""

from __future__ import annotations

from enum import Enum


class AuthMode(str, Enum):
    PASSWORD = "password"
    PASSWORD_OR_PASSKEY = "password_or_passkey"
    PASSKEY_ONLY = "passkey_only"


AUTH_MODE_LABELS: dict[str, str] = {
    AuthMode.PASSWORD.value: "Только пароль",
    AuthMode.PASSWORD_OR_PASSKEY.value: "Пароль или Passkey",
    AuthMode.PASSKEY_ONLY.value: "Только Passkey",
}

PASSWORD_LOGIN_MODES = frozenset({AuthMode.PASSWORD.value, AuthMode.PASSWORD_OR_PASSKEY.value})
PASSKEY_LOGIN_MODES = frozenset({AuthMode.PASSWORD_OR_PASSKEY.value, AuthMode.PASSKEY_ONLY.value})


def password_login_allowed(mode: str | None) -> bool:
    return mode in PASSWORD_LOGIN_MODES


def passkey_login_allowed(mode: str | None) -> bool:
    return mode in PASSKEY_LOGIN_MODES
