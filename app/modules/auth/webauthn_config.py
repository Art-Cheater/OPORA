"""Проверка RP ID и origin. Production не принимает произвольный адрес."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from flask import current_app

PRODUCTION_RP_ID = "opora.truthqwark.ru"
PRODUCTION_ORIGIN = "https://opora.truthqwark.ru"
LEGACY_DOMAIN_MARK = "zheleznogame.ru"


class WebAuthnConfigError(RuntimeError):
    """Конфигурация WebAuthn небезопасна для запуска."""


@dataclass(frozen=True)
class WebAuthnSettings:
    rp_id: str
    rp_name: str
    origin: str

    @classmethod
    def current(cls) -> WebAuthnSettings:
        return cls(
            rp_id=str(current_app.config["WEBAUTHN_RP_ID"]).strip(),
            rp_name=str(current_app.config["WEBAUTHN_RP_NAME"]).strip() or "ОПОРА",
            origin=str(current_app.config["WEBAUTHN_ORIGIN"]).strip().rstrip("/"),
        )


def validate_webauthn_settings(rp_id: str, origin: str, *, enforce_production: bool) -> None:
    """Один явный origin. Заголовок Origin из браузера сюда не подставляется."""
    rp = (rp_id or "").strip().lower()
    raw_origin = (origin or "").strip().rstrip("/")
    if not rp or not raw_origin:
        raise WebAuthnConfigError("WebAuthn: задайте WEBAUTHN_RP_ID и WEBAUTHN_ORIGIN.")
    if any(mark in value for value in (rp, raw_origin) for mark in (",", " ", "\n", "\r")):
        raise WebAuthnConfigError("WebAuthn: допускается только один origin и один RP ID.")
    if LEGACY_DOMAIN_MARK in rp or LEGACY_DOMAIN_MARK in raw_origin.lower():
        raise WebAuthnConfigError(
            "WebAuthn: старый домен opora.zheleznogame.ru нельзя использовать для Passkey."
        )
    parsed = urlsplit(raw_origin)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"https", "http"} or not host or parsed.username or parsed.password:
        raise WebAuthnConfigError("WebAuthn: WEBAUTHN_ORIGIN должен быть абсолютным URL.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise WebAuthnConfigError("WebAuthn: WEBAUTHN_ORIGIN не должен содержать путь или параметры.")
    if host != rp:
        raise WebAuthnConfigError("WebAuthn: WEBAUTHN_RP_ID должен совпадать с хостом WEBAUTHN_ORIGIN.")
    if enforce_production:
        if rp != PRODUCTION_RP_ID or raw_origin != PRODUCTION_ORIGIN or parsed.scheme != "https":
            raise WebAuthnConfigError(
                "Production WebAuthn привязан только к https://opora.truthqwark.ru."
            )
        return
    if parsed.scheme != "https" and host not in {"localhost", "127.0.0.1"}:
        raise WebAuthnConfigError("WebAuthn вне production требует HTTPS, кроме localhost.")
