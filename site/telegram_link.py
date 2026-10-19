"""Ссылка, по которой заявитель открывает бота и привязывает телефон.

Подпись совпадает с watch/logic.py: бот проверяет её тем же SECRET_KEY.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re


def normalize_phone(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    if len(digits) != 11 or not digits.startswith("7"):
        return None
    return digits


def phone_payload(phone: str, secret: str) -> str:
    sig = hmac.new(secret.encode("utf-8"), f"tg-phone:{phone}".encode("utf-8"), hashlib.sha256).hexdigest()[:10]
    return f"p{phone}{sig}"


def bot_username() -> str:
    env = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    if env:
        return env
    path = os.environ.get("TELEGRAM_BOT_META", "/telegram-meta/bot.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError):
        return ""
    return str(data.get("username") or "").strip().lstrip("@")


def start_url(phone: str | None) -> str | None:
    number = normalize_phone(phone)
    secret = os.environ.get("SECRET_KEY", "")
    username = bot_username()
    if number is None or len(secret) < 8 or not username:
        return None
    return f"https://t.me/{username}?start={phone_payload(number, secret)}"
