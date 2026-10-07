"""Смена идентификатора сессии при входе и полный сброс при выходе."""

from __future__ import annotations

import secrets

from flask import session
from flask_login import login_user, logout_user

from app.core.exceptions import AuthenticationError

LOGIN_SESSION_KEYS = ("_user_id", "_fresh", "_id", "_remember", "_remember_seconds")
BIND_KEY = "webauthn_bind"


def safe_relative_path(value: object) -> str | None:
    """Только путь этого сайта. Чужой адрес и обход через слэши отбрасываются."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if (
        not candidate.startswith("/")
        or candidate.startswith("//")
        or candidate.startswith("/\\")
        or "\\" in candidate
        or "\r" in candidate
        or "\n" in candidate
    ):
        return None
    return candidate


def begin_authenticated_session(user, *, remember: bool = False) -> None:
    """Удаляет анонимное состояние и выдаёт новую серверную сессию входа."""
    session.clear()
    if not login_user(user, remember=bool(remember), fresh=True):
        raise AuthenticationError("Учётная запись деактивирована.")
    session.modified = True


def end_authenticated_session() -> None:
    """Стирает сессию и помечает remember-cookie к удалению."""
    session.clear()
    logout_user()


def rotate_browser_binding(*, preserve_login: bool = True) -> None:
    """Новый binding для challenge. Старое анонимное содержимое сессии не переносится."""
    kept = {}
    if preserve_login:
        kept = {key: session[key] for key in LOGIN_SESSION_KEYS if key in session}
    session.clear()
    session.update(kept)
    session[BIND_KEY] = secrets.token_urlsafe(32)
    session.modified = True
