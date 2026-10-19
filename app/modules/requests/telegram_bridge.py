"""Доставка ответа диспетчера в контейнер telegram-watch."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

from app.core.exceptions import ValidationError


def outcome_message(result: dict, *, with_files: bool = False) -> str:
    if result.get("delivered"):
        return "Сообщение ушло в Telegram на этот номер."
    if result.get("queued") and with_files:
        return (
            "Номер ещё не открыл бота. Текст и файлы сохранены и уйдут сразу, "
            "как человек нажмёт «Получать ответ в Telegram» после заявки."
        )
    if result.get("queued"):
        return (
            "Номер ещё не открыл бота. Текст сохранён и уйдёт сразу, "
            "как человек нажмёт «Получать ответ в Telegram» после заявки."
        )
    raise ValidationError(str(result.get("error") or "Не удалось отправить ответ в Telegram."))


def post_reply(
    phone: str,
    text: str,
    number: str,
    *,
    secret: str,
    url: str,
    opener=urllib.request.urlopen,
    files: list[dict] | None = None,
) -> dict:
    if len(secret or "") < 8:
        raise ValidationError("Не настроен SECRET_KEY, ответ в Telegram не отправить.")
    payload = {"phone": phone, "text": text, "number": number, "ts": int(time.time())}
    if files:
        payload["files"] = files
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sign = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-Opora-Sign": sign},
    )
    try:
        with opener(request, timeout=60 if files else 8) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as parse_error:
            raise ValidationError("Бот не принял ответ.") from parse_error
        raise ValidationError(str(payload.get("error") or "Бот не принял ответ.")) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValidationError(
            "Контейнер Telegram-бота не отвечает. Вставьте токен в .env и выполните deploy."
        ) from exc
    if not isinstance(payload, dict):
        raise ValidationError("Бот ответил не тем форматом.")
    return payload
