"""Доставка ответа диспетчера в контейнер telegram-watch."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from app.core.exceptions import ValidationError


def outcome_message(result: dict, *, with_files: bool = False) -> str:
    if result.get("delivered"):
        return "Сообщение ушло в Telegram на этот номер."
    if result.get("queued") and result.get("linked"):
        return "Сообщение принято. До Telegram сейчас долго, оно уйдёт само в ближайшие минуты."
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


class _ReplyBody:
    def __init__(self, raw: bytes):
        self.raw = raw

    def read(self) -> bytes:
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False


def _open_ipv4(request: urllib.request.Request, timeout: int = 15):
    """Связь с ботом только по IPv4: в Docker имя сервиса часто сначала отдаёт IPv6, и сайт ждёт впустую."""
    parsed = urllib.parse.urlsplit(request.full_url)
    host = parsed.hostname or ""
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise OSError(f"dns {host}") from exc
    ip = infos[0][4][0]
    headers = {key: value for key, value in request.header_items()}
    headers["Host"] = host if port == 80 else f"{host}:{port}"
    connection = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        connection.request(request.get_method(), path, body=request.data, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
        reason = response.reason
        hdrs = response.headers
    finally:
        connection.close()
    if status >= 400:
        raise urllib.error.HTTPError(request.full_url, status, reason, hdrs, io.BytesIO(raw))
    return _ReplyBody(raw)


def post_reply(
    phone: str,
    text: str,
    number: str,
    *,
    secret: str,
    url: str,
    opener=None,
    files: list[dict] | None = None,
) -> dict:
    if opener is None:
        opener = _open_ipv4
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
        with opener(request, timeout=60 if files else 20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as parse_error:
            raise ValidationError("Бот не принял ответ.") from parse_error
        raise ValidationError(str(payload.get("error") or "Бот не принял ответ.")) from exc
    except TimeoutError as exc:
        raise ValidationError(
            "Контейнер бота слишком долго не ответил. Токен в .env тут ни при чём: "
            "сайт не дождался opora_telegram_watch."
        ) from exc
    except urllib.error.URLError as exc:
        raise ValidationError(
            "Сайт не достучался до контейнера бота opora_telegram_watch. "
            "Токен в .env на это не влияет: контейнер не запущен или не в сети Docker. "
            "Пересоберите ещё раз и в конце лога найдите строку про telegram-бот."
        ) from exc
    except OSError as exc:
        raise ValidationError(
            "Сайт не достучался до контейнера бота opora_telegram_watch. "
            "Токен в .env на это не влияет: контейнер не запущен или не в сети Docker. "
            "Пересоберите ещё раз и в конце лога найдите строку про telegram-бот."
        ) from exc
    if not isinstance(payload, dict):
        raise ValidationError("Бот ответил не тем форматом.")
    return payload
