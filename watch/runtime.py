"""Цикл пульта: Telegram, пинг, статистика, атаки и команды на сервере."""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from watch.logic import (
    cert_deadline,
    claims_admin,
    delivery_note,
    format_day_stats,
    format_reply,
    format_ticket,
    media_kind,
    fresh,
    ignore_ips,
    minutes_down,
    normalize_phone,
    phone_from_start,
    probe_hits,
    recent_pages,
    redact,
    signature_ok,
    tick,
)
from watch.store import Store

log = logging.getLogger("watch")
ZONE = ZoneInfo("Europe/Moscow")
HOST = os.environ.get("OPORA_HOST_MOUNT", "/opt/opora")
WANTED = (
    ("opora_web", "Опора"),
    ("opora_nginx", "Nginx"),
    ("opora_db", "База"),
    ("opora_public_site", "Кировсвет"),
)
RESTARTS = {
    "web": ("opora_web", "Опору"),
    "site": ("opora_public_site", "Кировсвет"),
    "nginx": ("opora_nginx", "nginx"),
}
ACK_INLINE = [[{"text": "Я увидел проблему", "callback_data": "ack"}]]
WELCOME = (
    "Пульт сервера подключён. Кнопки внизу — только в этом чате.\n\n"
    "«Пересобрать всё» запускает штатный deploy. "
    "Пока он идёт, тревогу о недоступности сайта не шлю.\n\n"
    "Заявки с сайта приходят сюда. Ответ на номер уходит в Telegram, "
    "если человек открыл бота по ссылке после заявки. Иначе текст ждёт и уходит сразу после этого.\n\n"
    "Если сайт не ответит, сообщения будут повторяться, пока не нажмёте «Я увидел проблему»."
)
DEPLOY_SCRIPT = """#!/bin/bash
set -euo pipefail
mkdir -p /opt/opora/data/telegram
pidfile=/opt/opora/data/telegram/deploy.pid
if [[ -f "$pidfile" ]]; then
  old=$(cat "$pidfile" || true)
  if [[ -n "$old" ]] && kill -0 "$old" 2>/dev/null; then
    echo ALREADY
    exit 0
  fi
fi
nohup bash /opt/opora/scripts/deploy.sh > /opt/opora/data/telegram/deploy.log 2>&1 &
echo $! > "$pidfile"
echo STARTED
"""
DISTRICTS_SCRIPT = """#!/bin/bash
set -euo pipefail
mkdir -p /opt/opora/data/telegram
pidfile=/opt/opora/data/telegram/districts.pid
if [[ -f "$pidfile" ]]; then
  old=$(cat "$pidfile" || true)
  if [[ -n "$old" ]] && kill -0 "$old" 2>/dev/null; then
    echo ALREADY
    exit 0
  fi
fi
nohup docker exec -T opora_web flask repair-request-districts > /opt/opora/data/telegram/districts.log 2>&1 &
echo $! > "$pidfile"
echo STARTED
"""


class Tg:
    def __init__(self, token: str):
        self.token = token
        self._lock = threading.Lock()

    def call(self, method: str, payload: dict, timeout: int = 40, lock: bool = True) -> dict:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})

        def _read() -> dict:
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                return {"ok": False, "description": redact(str(exc), secret_values())}

        if lock:
            with self._lock:
                return _read()
        return _read()

    def send(self, chat_id: int, text: str, keyboard: dict | None = None, inline: list | None = None) -> dict:
        payload: dict = {"chat_id": int(chat_id), "text": (text or "")[:4000]}
        if inline is not None:
            payload["reply_markup"] = {"inline_keyboard": inline}
        elif keyboard is not None:
            payload["reply_markup"] = keyboard
        return self.call("sendMessage", payload, timeout=12)

    def send_media(self, chat_id: int, path: Path, filename: str, kind: str, mime: str) -> dict:
        method = "sendPhoto" if kind == "photo" else "sendDocument"
        field = "photo" if kind == "photo" else "document"
        try:
            content = Path(path).read_bytes()
        except OSError as exc:
            return {"ok": False, "description": redact(str(exc), secret_values())}
        safe_name = (filename or "file").replace('"', "").replace("\r", "").replace("\n", "") or "file"
        boundary = f"----opora{os.urandom(8).hex()}"
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{int(chat_id)}\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {mime or 'application/octet-stream'}\r\n\r\n"
        ).encode("utf-8")
        body = head + content + f"\r\n--{boundary}--\r\n".encode("ascii")
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )

        def _read() -> dict:
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                return {"ok": False, "description": redact(str(exc), secret_values())}

        with self._lock:
            return _read()


def secret_values() -> list[str]:
    values = []
    for key in ("TELEGRAM_BOT_TOKEN", "OPORA_SUDO_PASSWORD", "SECRET_KEY", "POSTGRES_PASSWORD"):
        value = os.environ.get(key, "").strip()
        if value:
            values.append(value)
    return values


def reply_keyboard() -> dict:
    rows = [
        ["Пересобрать всё", "Ход пересборки"],
        ["Пересчитать районы"],
        ["Статус", "Пинг"],
        ["Статистика", "Куда заходили"],
        ["Атаки", "Диск и сертификаты"],
        ["Своя команда", "Я увидел проблему"],
    ]
    return {
        "keyboard": [[{"text": item} for item in row] for row in rows],
        "resize_keyboard": True,
    }


def owner_id(store: Store) -> int | None:
    pinned = os.environ.get("TELEGRAM_ADMIN_ID", "").strip()
    if pinned.isdigit():
        return int(pinned)
    saved = store.get_meta("owner")
    if saved and str(saved).isdigit():
        return int(saved)
    return None


def is_owner(store: Store, chat_id: int) -> bool:
    owner = owner_id(store)
    return owner is not None and int(chat_id) == owner


def watch_urls() -> list[str]:
    raw = os.environ.get(
        "WATCH_URLS",
        "https://opora.truthqwark.ru/health,https://kirovsvet.truthqwark.ru/health",
    )
    return [item.strip() for item in raw.split(",") if item.strip()]


def docker_client():
    import docker

    return docker.DockerClient(base_url="unix://var/run/docker.sock", timeout=8)


def check_url(url: str) -> tuple[bool, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "opora-watch"})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return response.status < 400, f"{url} — {response.status}"
    except Exception as exc:
        return False, f"{url} — {exc.__class__.__name__}"


def disk_report() -> tuple[int, float, bool]:
    path = HOST if os.path.isdir(HOST) else "/"
    usage = shutil.disk_usage(path)
    pct = int(100 * usage.used / usage.total) if usage.total else 0
    free = usage.free / (1024 ** 3)
    return pct, free, pct < 90


def cert_files() -> list[tuple[str, str]]:
    root = os.environ.get("TLS_CERTS_DIR", "/etc/letsencrypt").rstrip("/") or "/etc/letsencrypt"
    return [
        ("Опора", f"{root}/live/opora.truthqwark.ru/fullchain.pem"),
        ("Кировсвет", f"{root}/live/kirovsvet.truthqwark.ru/fullchain.pem"),
    ]


def read_host_file(path: str) -> bytes | None:
    try:
        proc = subprocess.run(
            ["nsenter", "-t", "1", "-m", "--", "/usr/bin/env", "cat", path],
            capture_output=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def openssl_end(pem: bytes) -> str:
    try:
        proc = subprocess.run(
            ["openssl", "x509", "-enddate", "-noout"],
            input=pem,
            capture_output=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.decode("utf-8", "replace").strip()


def run_host_script(script: str, timeout: int = 90) -> tuple[int, str]:
    folder = Path(HOST) / "data" / "telegram"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "job.sh"
        path.write_text(script.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8")
        path.chmod(0o700)
    except OSError as exc:
        return 1, f"Не удалось записать команду: {exc}"
    try:
        proc = subprocess.run(
            ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "--", "/usr/bin/env", "bash", f"{HOST}/data/telegram/job.sh"],
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return 127, "В контейнере нет nsenter."
    except subprocess.TimeoutExpired:
        return 124, "Команда не успела завершиться."
    text = (proc.stdout + b"\n" + proc.stderr).decode("utf-8", "replace")
    return proc.returncode, redact(text, secret_values())[-3500:]


def connect_db():
    import psycopg

    schema = os.environ.get("POSTGRES_SCHEMA", "opora").strip() or "opora"
    if not schema.replace("_", "").isalnum():
        schema = "opora"
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST") or os.environ.get("DB_HOST") or "db",
        port=int(os.environ.get("POSTGRES_PORT") or os.environ.get("DB_PORT") or "5432"),
        dbname=os.environ.get("POSTGRES_DB", "opora"),
        user=os.environ.get("POSTGRES_USER", "opora_user"),
        password=os.environ.get("POSTGRES_PASSWORD", ""),
        connect_timeout=5,
        options=f"-c search_path={schema},public -c statement_timeout=8000",
    )


def today_start() -> datetime:
    now = datetime.now(ZONE)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def load_stats() -> str:
    ips = sorted(ignore_ips(os.environ.get("WATCH_IGNORE_IPS", "")))
    start = today_start()
    with connect_db() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT
                  count(*) FILTER (WHERE action = 'page'),
                  count(DISTINCT ip) FILTER (WHERE action = 'page')
                FROM kirovsvet_visits
                WHERE created_at >= %s AND NOT (ip = ANY(%s))
                """,
                (start, ips),
            )
            views, people = cursor.fetchone()
            cursor.execute(
                """
                SELECT path, count(*)
                FROM kirovsvet_visits
                WHERE action = 'page' AND created_at >= %s AND NOT (ip = ANY(%s))
                GROUP BY path
                ORDER BY count(*) DESC
                LIMIT 12
                """,
                (start, ips),
            )
            pages = [(str(path), int(count)) for path, count in cursor.fetchall()]
            cursor.execute(
                """
                SELECT
                  count(*) FILTER (WHERE kind = 'new'),
                  count(*) FILTER (WHERE kind = 'repeat'),
                  count(*) FILTER (WHERE kind = 'blocked')
                FROM kirovsvet_ticket_hits
                WHERE created_at >= %s AND NOT (ip = ANY(%s))
                """,
                (start, ips),
            )
            new, repeat, blocked = cursor.fetchone()
    return format_day_stats(
        views=int(views or 0),
        people=int(people or 0),
        pages=pages,
        tickets={"new": int(new or 0), "repeat": int(repeat or 0), "blocked": int(blocked or 0)},
    )


def blocked_ips() -> list[tuple[str, int]]:
    ips = sorted(ignore_ips(os.environ.get("WATCH_IGNORE_IPS", "")))
    with connect_db() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT ip, count(*)
                FROM kirovsvet_ticket_hits
                WHERE kind = 'blocked'
                  AND created_at > now() - interval '1 day'
                  AND NOT (ip = ANY(%s))
                GROUP BY ip
                ORDER BY count(*) DESC
                LIMIT 10
                """,
                (ips,),
            )
            return [(str(ip), int(count)) for ip, count in cursor.fetchall()]


def nginx_lines() -> list[str]:
    try:
        client = docker_client()
        try:
            raw = client.containers.get("opora_nginx").logs(tail=400, stdout=True, stderr=False)
        finally:
            client.close()
    except Exception:
        return []
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace").splitlines()
    return []


def _upload_limits() -> tuple[int, int]:
    try:
        per_mb = int(os.environ.get("MAX_UPLOAD_FILE_MB", "32") or "32")
    except ValueError:
        per_mb = 32
    try:
        total_mb = int(os.environ.get("MAX_UPLOAD_MB", "64") or "64")
    except ValueError:
        total_mb = 64
    return max(1, per_mb) * 1024 * 1024, max(1, total_mb) * 1024 * 1024


def _decode_files(raw) -> tuple[list[dict], str | None]:
    if not raw:
        return [], None
    if not isinstance(raw, list):
        return [], "Файлы переданы не списком."
    per_file, total_limit = _upload_limits()
    try:
        max_files = int(os.environ.get("MAX_UPLOAD_FILES", "20") or "20")
    except ValueError:
        max_files = 20
    if len(raw) > max(1, max_files):
        return [], "Слишком много файлов."
    decoded: list[dict] = []
    total = 0
    for item in raw:
        if not isinstance(item, dict):
            return [], "Файл передан не тем форматом."
        try:
            blob = base64.b64decode(str(item.get("data") or ""), validate=True)
        except Exception:
            return [], "Файл повреждён."
        if not blob:
            continue
        if len(blob) > per_file:
            return [], "Файл больше лимита вложений заявки."
        total += len(blob)
        if total > total_limit:
            return [], "Файлы вместе больше лимита вложений заявки."
        mime = str(item.get("mime") or "application/octet-stream").split(";")[0].strip().lower()
        decoded.append(
            {
                "name": str(item.get("name") or "file"),
                "mime": mime or "application/octet-stream",
                "kind": media_kind(mime),
                "data": blob,
            }
        )
    return decoded, None


_FLUSH = threading.Lock()


def deliver_text(
    store: Store,
    tg: Tg | None,
    phone_raw: str,
    text: str,
    number: str,
    files: list[dict] | None = None,
) -> dict:
    phone = normalize_phone(phone_raw)
    if phone is None:
        return {"ok": False, "error": "Номер не похож на мобильный. Нужен формат +7…"}
    if tg is None:
        return {"ok": False, "error": "В .env нет TELEGRAM_BOT_TOKEN."}
    if not " ".join((text or "").split()):
        return {"ok": False, "error": "Пустой текст."}
    body = format_reply(number, text)
    meta_json = store.stash_files(files) if files else None
    chat = store.chat_for_phone(phone)
    store.enqueue(phone, body, datetime.now(timezone.utc).isoformat(), files=meta_json)
    if not chat:
        return {"ok": True, "delivered": False, "queued": True}
    # Не держим HTTP сайта на вызове api.telegram.org: иначе Опора обрывает
    # запрос и пишет «бот не отвечает», хотя токен и контейнер в порядке.
    threading.Thread(
        target=flush_phone,
        args=(store, tg, chat, phone),
        kwargs={"wait": True},
        name="tg-flush",
        daemon=True,
    ).start()
    deadline = time.time() + 1.5
    while time.time() < deadline:
        if not store.pending(phone):
            return {"ok": True, "delivered": True, "queued": False}
        time.sleep(0.1)
    return {"ok": True, "delivered": False, "queued": True, "linked": True}


def flush_phone(store: Store, tg: Tg, chat_id: int, phone: str, *, wait: bool = True) -> int:
    locked = _FLUSH.acquire(blocking=wait)
    if not locked:
        return 0
    try:
        return _flush_locked(store, tg, chat_id, phone)
    finally:
        _FLUSH.release()


def _flush_locked(store: Store, tg: Tg, chat_id: int, phone: str) -> int:
    sent = 0
    for item_id, body in store.pending(phone):
        if not store.text_sent(item_id):
            result = tg.send(chat_id, body)
            if not result.get("ok"):
                break
            store.mark_text_sent(item_id)
        remaining = store.file_meta(item_id)
        failed = False
        while remaining:
            item = remaining[0]
            path = store.resolve_file(str(item.get("rel") or ""))
            if path is None or not path.is_file():
                failed = True
                break
            result = tg.send_media(
                chat_id,
                path,
                str(item.get("name") or "file"),
                str(item.get("kind") or "document"),
                str(item.get("mime") or "application/octet-stream"),
            )
            if not result.get("ok"):
                failed = True
                break
            path.unlink(missing_ok=True)
            parent = path.parent
            remaining = remaining[1:]
            store.save_file_meta(item_id, remaining)
            try:
                parent.rmdir()
            except OSError:
                pass
        if failed:
            break
        store.mark_sent(item_id, datetime.now(timezone.utc).isoformat())
        sent += 1
    return sent


def outbox_loop(store: Store, tg: Tg) -> None:
    while True:
        time.sleep(30)
        try:
            for phone in store.pending_phones():
                chat = store.chat_for_phone(phone)
                if chat:
                    flush_phone(store, tg, chat, phone, wait=False)
        except Exception:
            log.exception("outbox")


def send_owner(store: Store, tg: Tg, text: str, inline: list | None = None) -> None:
    owner = owner_id(store)
    if owner is None:
        return
    tg.send(owner, text, inline=inline)


def apply_probe(store: Store, key: str, ok: bool, label: str, tg: Tg, remind_every: float) -> None:
    now = time.time()
    state, kind = tick(store.incident(key), ok, now, remind_every)
    store.save_incident(key, state)
    if kind is None:
        return
    if kind == "up":
        send_owner(store, tg, f"{label} снова в порядке.")
        return
    mins = minutes_down(state.get("since"), now)
    text = f"{label}\nУже {mins} мин. Проверка {state.get('count')}. Пишу, пока не нажмёте «Я увидел проблему»."
    send_owner(store, tg, text, inline=ACK_INLINE)


def monitor_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            muted = time.time() < float(store.get_meta("mute_until") or 0)
            if not muted:
                for url in watch_urls():
                    ok, text = check_url(url)
                    apply_probe(store, f"url:{url}", ok, text, tg, 40)
                _containers(store, tg)
            pct, free, disk_ok = disk_report()
            apply_probe(store, "disk", disk_ok, f"Диск занят на {pct}%, свободно {free:.1f} ГБ", tg, 6 * 3600)
            for label, path in cert_files():
                pem = read_host_file(path)
                if not pem:
                    continue
                days = cert_deadline(openssl_end(pem))
                if days is None:
                    continue
                apply_probe(store, f"cert:{label}", days >= 14, f"Сертификат {label}: осталось {days} дн.", tg, 12 * 3600)
        except Exception:
            log.exception("monitor")
        time.sleep(20)


def _containers(store: Store, tg: Tg) -> None:
    try:
        client = docker_client()
        try:
            listed = {item.name: item for item in client.containers.list(all=True)}
        finally:
            client.close()
    except Exception:
        log.exception("docker status")
        return
    for name, label in WANTED:
        item = listed.get(name)
        if item is None:
            apply_probe(store, f"box:{name}", False, f"{label}: контейнер не найден", tg, 40)
            continue
        health = ((item.attrs.get("State") or {}).get("Health") or {}).get("Status")
        ok = item.status == "running" and health in (None, "healthy", "starting")
        text = f"{label}: {item.status}" + (f"/{health}" if health else "")
        apply_probe(store, f"box:{name}", ok, text, tg, 40)


def _cursor(store: Store, name: str) -> datetime | None:
    raw = store.get_meta(name)
    if raw is None:
        store.set_meta(name, datetime.now(timezone.utc).isoformat())
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        store.set_meta(name, datetime.now(timezone.utc).isoformat())
        return None


def requests_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            _pull_requests(store, tg)
        except Exception:
            log.exception("requests")
        time.sleep(15)


def _pull_requests(store: Store, tg: Tg) -> None:
    created_after = _cursor(store, "req_cursor")
    repeat_after = _cursor(store, "repeat_cursor")
    if created_after is None or repeat_after is None:
        return
    with connect_db() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT number, coalesce(title, ''), coalesce(address, ''), coalesce(phone, ''),
                       coalesce(applicant_name, ''), coalesce(priority, ''), created_at
                FROM requests
                WHERE deleted_at IS NULL AND dispatcher_name = 'Сайт' AND created_at > %s
                ORDER BY created_at ASC
                LIMIT 20
                """,
                (created_after,),
            )
            fresh_rows = cursor.fetchall()
            cursor.execute(
                """
                SELECT r.number, coalesce(r.title, ''), coalesce(r.address, ''), coalesce(r.phone, ''),
                       coalesce(r.applicant_name, ''), coalesce(r.priority, ''), h.created_at
                FROM request_history h
                JOIN requests r ON r.id = h.request_id
                WHERE h.deleted_at IS NULL
                  AND r.deleted_at IS NULL
                  AND h.created_at > %s
                  AND h.comment LIKE 'Повторное обращение%%'
                ORDER BY h.created_at ASC
                LIMIT 20
                """,
                (repeat_after,),
            )
            repeats = cursor.fetchall()
    _emit_rows(store, tg, fresh_rows, False, "req_cursor")
    _emit_rows(store, tg, repeats, True, "repeat_cursor")


def _emit_rows(store: Store, tg: Tg, rows: list, repeat: bool, cursor_name: str) -> None:
    if owner_id(store) is None:
        return
    latest = None
    for number, title, address, phone, name, priority, created_at in rows:
        latest = created_at
        text = format_ticket(str(number), str(title), str(address), str(phone), str(name), str(priority), repeat)
        phone_digits = normalize_phone(str(phone))
        inline = None
        if phone_digits:
            store.set_meta(f"num:{phone_digits}", str(number))
            inline = [[{"text": "Ответить", "callback_data": f"re:{phone_digits}"}]]
        send_owner(store, tg, text, inline=inline)
    if latest is not None:
        moment = latest if getattr(latest, "tzinfo", None) else latest.replace(tzinfo=timezone.utc)
        store.set_meta(cursor_name, moment.astimezone(timezone.utc).isoformat())


def attack_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            _attacks(store, tg)
        except Exception:
            log.exception("attacks")
        time.sleep(60)


def _attacks(store: Store, tg: Tg) -> None:
    ignored = ignore_ips(os.environ.get("WATCH_IGNORE_IPS", ""))
    day = datetime.now(ZONE).date().isoformat()
    for ip, paths in probe_hits(nginx_lines(), ignored).items():
        key = f"{day}:{ip}"
        if store.seen_attack(key):
            continue
        store.mark_attack(key, day)
        send_owner(store, tg, f"Похоже на прощупывание\nIP {ip}\nПути: {', '.join(paths)}")
    try:
        blocked = blocked_ips()
    except Exception:
        log.exception("blocked stats")
        return
    for ip, count in blocked:
        key = f"{day}:block:{ip}"
        if store.seen_attack(key):
            continue
        store.mark_attack(key, day)
        send_owner(store, tg, f"Сайт отклонил заявки с IP {ip}: {count} за сутки.")


def digest_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            now = datetime.now(ZONE)
            day = now.date().isoformat()
            if now.hour == 21 and store.get_meta("digest") != day:
                send_owner(store, tg, "Сводка за день\n\n" + load_stats())
                store.set_meta("digest", day)
        except Exception:
            log.exception("digest")
        time.sleep(60)


def deploy_watch_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            _deploy_result(store, tg)
            _districts_result(store, tg)
        except Exception:
            log.exception("deploy watch")
        time.sleep(20)


def _deploy_result(store: Store, tg: Tg) -> None:
    log_path = Path(HOST) / "data" / "telegram" / "deploy.log"
    pid_path = Path(HOST) / "data" / "telegram" / "deploy.pid"
    if not log_path.is_file():
        return
    if time.time() - log_path.stat().st_mtime > 6 * 3600:
        return
    pid = pid_path.read_text(encoding="utf-8").strip() if pid_path.is_file() else ""
    if pid.isdigit():
        try:
            os.kill(int(pid), 0)
            return
        except OSError:
            pass
    text = log_path.read_text(encoding="utf-8", errors="replace")
    if "DEPLOY SUCCESS" in text:
        head = "Пересборка завершилась."
    elif "FAIL:" in text:
        head = "Пересборка остановилась с ошибкой."
    else:
        return
    marker = f"{pid}:{log_path.stat().st_mtime_ns}"
    if store.get_meta("deploy_notified") == marker:
        return
    store.set_meta("deploy_notified", marker)
    tail = "\n".join(text.splitlines()[-25:])
    send_owner(store, tg, head + "\n\n" + redact(tail, secret_values())[-3000:])


def _districts_result(store: Store, tg: Tg) -> None:
    log_path = Path(HOST) / "data" / "telegram" / "districts.log"
    pid_path = Path(HOST) / "data" / "telegram" / "districts.pid"
    if not log_path.is_file():
        return
    if time.time() - log_path.stat().st_mtime > 24 * 3600:
        return
    pid = pid_path.read_text(encoding="utf-8").strip() if pid_path.is_file() else ""
    if pid.isdigit():
        try:
            os.kill(int(pid), 0)
            return
        except OSError:
            pass
    text = log_path.read_text(encoding="utf-8", errors="replace")
    if "Готово:" in text:
        head = "Пересчёт районов закончился."
    elif text.strip():
        head = "Пересчёт районов остановился."
    else:
        return
    marker = f"{pid}:{log_path.stat().st_mtime_ns}"
    if store.get_meta("districts_notified") == marker:
        return
    store.set_meta("districts_notified", marker)
    tail = "\n".join(text.splitlines()[-25:])
    send_owner(store, tg, head + "\n\n" + redact(tail, secret_values())[-3000:])


def do_districts(store: Store, tg: Tg, chat_id: int) -> None:
    _code, output = run_host_script(DISTRICTS_SCRIPT, timeout=30)
    if "ALREADY" in output:
        tg.send(chat_id, "Пересчёт районов уже идёт.\n\n" + _districts_tail())
        return
    if "STARTED" in output:
        tg.send(
            chat_id,
            "Пересчёт районов запущен. Сайт работает. "
            "К адресам с домом пауза около секунды, поэтому это может занять долго. Когда закончится — напишу.",
        )
        return
    tg.send(chat_id, "Не удалось запустить пересчёт районов.\n" + output[-1500:])


def do_ack(store: Store, tg: Tg, chat_id: int) -> None:
    count = store.ack_open()
    if count:
        tg.send(chat_id, "Тревогу остановил. Если проблема повторится, напишу снова.", keyboard=reply_keyboard())
    else:
        tg.send(chat_id, "Сейчас тревоги нет.", keyboard=reply_keyboard())


def do_deploy(store: Store, tg: Tg, chat_id: int) -> None:
    _code, output = run_host_script(DEPLOY_SCRIPT, timeout=30)
    if "ALREADY" in output:
        tg.send(chat_id, "Пересборка уже идёт. Кнопка «Ход пересборки» покажет журнал.")
        return
    if "STARTED" in output:
        store.set_meta("mute_until", str(time.time() + 30 * 60))
        tg.send(
            chat_id,
            "Пересборка запущена. Сайт может не открываться несколько минут, "
            "на это время тревогу выключаю. Когда закончится — напишу.",
        )
        return
    tg.send(chat_id, "Не удалось запустить пересборку.\n" + output[-1500:])


def do_command(store: Store, tg: Tg, chat_id: int) -> None:
    command = (store.get_meta("pending_cmd") or "").strip()
    store.set_meta("pending_cmd", "")
    if not command:
        tg.send(chat_id, "Команда уже не ждала подтверждения.")
        return
    script = "#!/bin/bash\nset -o pipefail\n" + command + "\n"
    _code, output = run_host_script(script, timeout=60)
    tg.send(chat_id, output.strip() or "Команда завершилась без текста.")


def do_restart(tg: Tg, chat_id: int, key: str) -> None:
    name, label = RESTARTS[key]
    try:
        client = docker_client()
        try:
            client.containers.get(name).restart(timeout=20)
        finally:
            client.close()
    except Exception as exc:
        tg.send(chat_id, "Не перезапустилось: " + redact(str(exc), secret_values())[:500])
        return
    tg.send(chat_id, f"Перезапускаю {label}.")


def status_text() -> str:
    lines = []
    try:
        client = docker_client()
        try:
            listed = {item.name: item for item in client.containers.list(all=True)}
        finally:
            client.close()
    except Exception as exc:
        return "Docker недоступен: " + redact(str(exc), secret_values())[:400]
    for name, label in WANTED:
        item = listed.get(name)
        if item is None:
            lines.append(f"{label}: нет контейнера")
            continue
        health = ((item.attrs.get("State") or {}).get("Health") or {}).get("Status")
        lines.append(f"{label}: {item.status}" + (f"/{health}" if health else ""))
    return "\n".join(lines)


def disk_text() -> str:
    pct, free, _ok = disk_report()
    lines = [f"Диск: занято {pct}%, свободно {free:.1f} ГБ"]
    for label, path in cert_files():
        pem = read_host_file(path)
        if not pem:
            lines.append(f"{label}: сертификат не прочитан")
            continue
        days = cert_deadline(openssl_end(pem))
        lines.append(f"{label}: сертификат ещё {days} дн." if days is not None else f"{label}: срок не разобрал")
    return "\n".join(lines)


def pages_text() -> str:
    try:
        base = load_stats()
    except Exception:
        base = "Журнал Кировсвета сейчас не открылся."
    extra = recent_pages(nginx_lines(), ignore_ips(os.environ.get("WATCH_IGNORE_IPS", "")))
    if not extra:
        return base
    tail = "\n".join(f"{path} — {count}" for path, count in extra)
    return base + "\n\nСвежие заходы по nginx, без рабочего IP:\n" + tail


def attacks_text() -> str:
    ignored = ignore_ips(os.environ.get("WATCH_IGNORE_IPS", ""))
    probes = probe_hits(nginx_lines(), ignored)
    lines = ["Прощупывание в последних логах nginx:"]
    if not probes:
        lines.append("не видно")
    else:
        lines.extend(f"{ip}: {', '.join(paths)}" for ip, paths in list(probes.items())[:8])
    try:
        blocked = blocked_ips()
    except Exception:
        blocked = []
    lines.append("")
    lines.append("Отклонённые заявки за сутки:")
    if not blocked:
        lines.append("нет")
    else:
        lines.extend(f"{ip} — {count}" for ip, count in blocked)
    return "\n".join(lines)


def on_admin_text(store: Store, tg: Tg, chat_id: int, text: str) -> None:
    mode = store.get_meta("mode") or ""
    actions = {
        "Пересобрать всё": lambda: tg.send(
            chat_id,
            "Пересобрать сервер? Это штатный deploy, сайт может не открываться несколько минут.",
            inline=[[
                {"text": "Да, пересобрать", "callback_data": "go:deploy"},
                {"text": "Отмена", "callback_data": "no"},
            ]],
        ),
        "Ход пересборки": lambda: tg.send(chat_id, _deploy_tail()),
        "Пересчитать районы": lambda: tg.send(
            chat_id,
            "Пересчитать районы заявок по адресу? Это не часть пересборки. "
            "К картам идёт пауза, поэтому команда долгая, сайт при этом открыт.",
            inline=[[
                {"text": "Да, пересчитать", "callback_data": "go:districts"},
                {"text": "Отмена", "callback_data": "no"},
            ]],
        ),
        "Статус": lambda: tg.send(
            chat_id,
            status_text(),
            inline=[
                [
                    {"text": "Перезапустить Опору", "callback_data": "ask:web"},
                    {"text": "Перезапустить Кировсвет", "callback_data": "ask:site"},
                ],
                [{"text": "Перезапустить nginx", "callback_data": "ask:nginx"}],
            ],
        ),
        "Пинг": lambda: tg.send(chat_id, "\n".join(
            ("отвечает — " if ok else "нет ответа — ") + detail for ok, detail in (check_url(url) for url in watch_urls())
        )),
        "Статистика": lambda: _send_stats(tg, chat_id),
        "Куда заходили": lambda: tg.send(chat_id, pages_text()[:4000]),
        "Атаки": lambda: tg.send(chat_id, attacks_text()[:4000]),
        "Диск и сертификаты": lambda: tg.send(chat_id, disk_text()),
        "Своя команда": lambda: _arm_command(store, tg, chat_id),
        "Я увидел проблему": lambda: do_ack(store, tg, chat_id),
    }
    if text in actions:
        store.set_meta("mode", "")
        actions[text]()
        return
    if mode == "cmd":
        store.set_meta("pending_cmd", text[:500])
        store.set_meta("mode", "")
        tg.send(
            chat_id,
            "Выполнить на сервере?\n\n" + text[:500],
            inline=[[
                {"text": "Выполнить", "callback_data": "go:cmd"},
                {"text": "Отмена", "callback_data": "no"},
            ]],
        )
        return
    if mode == "reply":
        phone = store.get_meta("reply_phone") or ""
        number = store.get_meta("reply_number") or ""
        store.set_meta("mode", "")
        tg.send(chat_id, delivery_note(deliver_text(store, tg, phone, text, number)), keyboard=reply_keyboard())
        return
    if text.startswith("/start") or text.startswith("/menu"):
        tg.send(chat_id, "Пульт на связи.", keyboard=reply_keyboard())
        return
    tg.send(chat_id, "Нажмите кнопку внизу. Своя команда выполняется только после подтверждения.")


def _send_stats(tg: Tg, chat_id: int) -> None:
    try:
        tg.send(chat_id, load_stats())
    except Exception:
        log.exception("stats")
        tg.send(chat_id, "Журнал посещений сейчас не открылся.")


def _arm_command(store: Store, tg: Tg, chat_id: int) -> None:
    store.set_meta("mode", "cmd")
    tg.send(chat_id, "Напишите команду одним сообщением. Она выполнится на сервере после подтверждения.")


def _districts_tail() -> str:
    path = Path(HOST) / "data" / "telegram" / "districts.log"
    if not path.is_file():
        return "Журнала ещё нет."
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    body = "\n".join(lines[-30:])
    return redact(body, secret_values())[-3500:] or "Журнал пуст."


def _deploy_tail() -> str:
    path = Path(HOST) / "data" / "telegram" / "deploy.log"
    if not path.is_file():
        return "Из бота пересборку ещё не запускали."
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    body = "\n".join(lines[-30:])
    return redact(body, secret_values())[-3500:] or "Журнал пуст."


def on_callback(store: Store, tg: Tg, query: dict) -> None:
    tg.call("answerCallbackQuery", {"callback_query_id": query.get("id")}, lock=False)
    message = query.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") != "private":
        return
    chat_id = int(chat.get("id") or 0)
    if not is_owner(store, chat_id):
        return
    data = str(query.get("data") or "")
    if data == "ack":
        do_ack(store, tg, chat_id)
    elif data == "no":
        store.set_meta("pending_cmd", "")
        store.set_meta("mode", "")
        tg.send(chat_id, "Отменил.")
    elif data == "go:deploy":
        do_deploy(store, tg, chat_id)
    elif data == "go:districts":
        do_districts(store, tg, chat_id)
    elif data == "go:cmd":
        do_command(store, tg, chat_id)
    elif data.startswith("ask:") and data[4:] in RESTARTS:
        label = RESTARTS[data[4:]][1]
        tg.send(
            chat_id,
            f"Перезапустить {label}?",
            inline=[[
                {"text": "Да", "callback_data": "go:" + data[4:]},
                {"text": "Отмена", "callback_data": "no"},
            ]],
        )
    elif data.startswith("go:") and data[3:] in RESTARTS:
        do_restart(tg, chat_id, data[3:])
    elif data.startswith("re:"):
        phone = data[3:]
        if normalize_phone(phone) != phone:
            return
        store.set_meta("mode", "reply")
        store.set_meta("reply_phone", phone)
        store.set_meta("reply_number", store.get_meta(f"num:{phone}") or "")
        tg.send(chat_id, "Напишите ответ. Он уйдёт на этот номер в Telegram.")


def link_and_flush(store: Store, tg: Tg, chat_id: int, phone: str) -> None:
    if is_owner(store, chat_id):
        tg.send(chat_id, "Это ссылка заявителя. Пульт сервера остаётся в этом чате.")
        return
    store.link_phone(phone, chat_id, datetime.now(timezone.utc).isoformat())
    sent = flush_phone(store, tg, chat_id, phone)
    if sent:
        tg.send(chat_id, "Ответ диспетчера пришёл. Следующие тоже будут здесь.")
    else:
        tg.send(chat_id, "Сюда придёт ответ диспетчера по заявке.")
    send_owner(store, tg, f"Номер {phone} открыл бота. Ответы на него теперь доходят сразу.")


def handle(store: Store, tg: Tg, update: dict) -> None:
    if "callback_query" in update:
        on_callback(store, tg, update["callback_query"])
        return
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") != "private":
        return
    chat_id = int(chat["id"])
    text = (message.get("text") or "").strip()
    if not text:
        return
    param = text.split(maxsplit=1)[1] if text.startswith("/start") and " " in text else ""
    phone = phone_from_start(param, os.environ.get("SECRET_KEY", ""))
    if phone:
        link_and_flush(store, tg, chat_id, phone)
        return
    if is_owner(store, chat_id):
        on_admin_text(store, tg, chat_id, text)
        return
    pinned = os.environ.get("TELEGRAM_ADMIN_ID", "").strip()
    if owner_id(store) is None and claims_admin(param or text, tg.token) and (not pinned.isdigit() or int(pinned) == chat_id):
        store.set_meta("owner", str(chat_id))
        tg.call(
            "deleteMessage",
            {"chat_id": chat_id, "message_id": message.get("message_id")},
            lock=False,
        )
        tg.send(chat_id, WELCOME, keyboard=reply_keyboard())
        return
    if owner_id(store) is None and text.startswith("/start"):
        tg.send(chat_id, "Пульт ещё не привязан. Пришлите последние 8 символов токена от BotFather.")
        return
    known = store.phone_for_chat(chat_id)
    if known and not text.startswith("/"):
        owner = owner_id(store)
        if owner:
            tg.send(
                owner,
                f"Сообщение с номера {known}:\n{text[:1000]}",
                inline=[[{"text": "Ответить", "callback_data": f"re:{known}"}]],
            )
        tg.send(chat_id, "Передал диспетчеру.")
        return
    if text.startswith("/start"):
        tg.send(chat_id, "Откройте ссылку «Получать ответ в Telegram» со страницы после заявки.")


def poll_loop(store: Store, tg: Tg) -> None:
    while True:
        try:
            offset = int(store.get_meta("offset") or "0")
            data = tg.call(
                "getUpdates",
                {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                timeout=40,
                lock=False,
            )
            if not data.get("ok"):
                log.warning("getUpdates: %s", data.get("description"))
                time.sleep(5)
                continue
            for update in data.get("result") or []:
                offset = int(update["update_id"]) + 1
                try:
                    handle(store, tg, update)
                except Exception:
                    log.exception("update")
                store.set_meta("offset", str(offset))
        except Exception:
            log.exception("poll")
            time.sleep(5)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self._json(404, {"ok": False, "error": "not found"})
            return
        self._json(200, {"ok": True})

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/reply":
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        total_limit = _upload_limits()[1]
        if length <= 0 or length > max(total_limit * 2, 1024 * 1024):
            self._json(400, {"ok": False, "error": "Пустое тело."})
            return
        body = self.rfile.read(length)
        secret = os.environ.get("SECRET_KEY", "")
        if not signature_ok(secret, body, self.headers.get("X-Opora-Sign", "")):
            self._json(403, {"ok": False, "error": "Бот не принял подпись запроса."})
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            self._json(400, {"ok": False, "error": "Не JSON."})
            return
        if not fresh(payload.get("ts"), int(time.time())):
            self._json(400, {"ok": False, "error": "Запрос устарел."})
            return
        files, file_error = _decode_files(payload.get("files"))
        if file_error:
            self._json(400, {"ok": False, "error": file_error})
            return
        try:
            result = deliver_text(
                self.server.store,  # type: ignore[attr-defined]
                self.server.tg,  # type: ignore[attr-defined]
                str(payload.get("phone") or ""),
                str(payload.get("text") or ""),
                str(payload.get("number") or ""),
                files or None,
            )
        except Exception:
            log.exception("reply")
            self._json(500, {"ok": False, "error": "Бот не смог сохранить ответ."})
            return
        self._json(200 if result.get("ok") else 400, result)

    def log_message(self, fmt: str, *args) -> None:
        log.info("http " + fmt, *args)

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _V6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def serve(store: Store, tg: Tg | None) -> None:
    port = int(os.environ.get("WATCH_HTTP_PORT", "8091"))
    try:
        server = _V6Server(("::", port), _Handler)
    except OSError:
        server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    server.store = store  # type: ignore[attr-defined]
    server.tg = tg  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, name="watch-http", daemon=True).start()
    log.info("http %s", port)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state_dir = os.environ.get("WATCH_STATE_DIR", "/var/lib/opora-watch")
    os.makedirs(state_dir, exist_ok=True)
    store = Store(str(Path(state_dir) / "state.sqlite"))
    store.init()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg = Tg(token) if token else None
    serve(store, tg)
    if tg is None:
        log.warning("TELEGRAM_BOT_TOKEN пуст, жду настройки")
        while True:
            time.sleep(3600)
    while True:
        me = tg.call("getMe", {}, lock=False)
        if me.get("ok"):
            break
        log.error("getMe: %s", me.get("description"))
        time.sleep(30)
    username = str((me.get("result") or {}).get("username") or "")
    Path(state_dir, "bot.json").write_text(
        json.dumps({"username": username}, ensure_ascii=False),
        encoding="utf-8",
    )
    log.info("бот @%s", username)
    for target in (monitor_loop, requests_loop, attack_loop, digest_loop, deploy_watch_loop, outbox_loop):
        threading.Thread(target=target, args=(store, tg), daemon=True).start()
    poll_loop(store, tg)
