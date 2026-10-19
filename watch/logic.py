"""Чистые правила пульта: телефон, тревога, журнал, атаки.

Рабочий IP не попадает ни в статистику, ни в список атак.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timezone

# Офисный адрес. Его визиты и запросы не считаются посещениями и атаками.
OFFICE_IPS = frozenset({"92.39.73.254"})
LOCAL_IPS = frozenset({"127.0.0.1", "::1"})

PROBE = re.compile(
    r"(?i)(?:\.env|wp-login|wp-admin|phpmyadmin|xmlrpc|\.git/|/\.aws|boaform|"
    r"shell\.php|phpunit|cgi-bin|\+CSCOE\+|/\.vscode|/actuator|/\.ds_store|"
    r"/\.svn|wlwmanifest|/HNAP1|/\.htaccess|/vendor/phpunit)"
)
_WATCH_LOG = re.compile(
    r'^(?P<ts>\d{4}-\d{2}-\d{2}T\S+) (?P<host>\S+) (?P<ip>\S+) '
    r'"(?P<method>[A-Z]+) (?P<target>\S+) [^"]*" (?P<status>\d{3})'
)
_COMBINED_LOG = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[[^\]]+\] "(?P<method>[A-Z]+) (?P<target>\S+) [^"]*" (?P<status>\d{3})'
)
_SKIP_PREFIXES = ("/static/", "/_astro/", "/favicon")


def ignore_ips(extra: str = "") -> set[str]:
    found = set(OFFICE_IPS) | set(LOCAL_IPS)
    for item in (extra or "").split(","):
        item = item.strip()
        if item:
            found.add(item)
    return found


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


def phone_from_start(param: str, secret: str) -> str | None:
    raw = (param or "").strip()
    if len(raw) != 22 or not raw.startswith("p") or len(secret) < 8:
        return None
    phone, sig = raw[1:12], raw[12:]
    if not phone.isdigit() or not phone.startswith("7"):
        return None
    expected = phone_payload(phone, secret)[12:]
    if not hmac.compare_digest(expected, sig):
        return None
    return phone


def claims_admin(text: str, token: str) -> bool:
    given = (text or "").strip()
    secret = (token or "").strip()
    if not given or len(secret) < 8:
        return False
    if len(given) == len(secret) and hmac.compare_digest(given, secret):
        return True
    suffix = secret[-8:]
    return len(given) == 8 and hmac.compare_digest(given, suffix)


def sign_body(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def signature_ok(secret: str, body: bytes, header: str) -> bool:
    given = (header or "").strip().lower()
    if not secret or not given:
        return False
    expected = sign_body(secret, body)
    return len(given) == len(expected) and hmac.compare_digest(expected, given)


def fresh(ts: int, now: int, skew: int = 180) -> bool:
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return False
    return abs(int(now) - value) <= skew


def redact(text: str, secrets: list[str]) -> str:
    cleaned = text or ""
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


def tick(prev: dict | None, ok: bool, now: float, remind_every: float) -> tuple[dict, str | None]:
    """Состояние одной проверки. kind: down, remind, up или None."""
    state = prev or {"ok": True, "since": None, "last": 0.0, "acked": False, "count": 0}
    if ok:
        kind = "up" if not state["ok"] else None
        return {"ok": True, "since": None, "last": 0.0, "acked": False, "count": 0}, kind
    if state["ok"]:
        return {"ok": False, "since": now, "last": now, "acked": False, "count": 1}, "down"
    since = state["since"] if state["since"] is not None else now
    if state["acked"]:
        return {"ok": False, "since": since, "last": state["last"], "acked": True, "count": state["count"]}, None
    if now - float(state["last"]) >= remind_every:
        return {
            "ok": False,
            "since": since,
            "last": now,
            "acked": False,
            "count": int(state["count"]) + 1,
            }, "remind"
    return {
        "ok": False,
        "since": since,
        "last": state["last"],
        "acked": False,
        "count": int(state["count"]),
    }, None


def ack_state(state: dict | None) -> dict | None:
    if not state or state.get("ok"):
        return state
    return {**state, "acked": True}


def parse_access(line: str) -> dict | None:
    text = (line or "").strip()
    matched = _WATCH_LOG.match(text)
    if matched:
        return matched.groupdict()
    combined = _COMBINED_LOG.match(text)
    if not combined:
        return None
    data = combined.groupdict()
    data["host"] = ""
    data["ts"] = ""
    return data


def classify_line(line: str, ignore: set[str]) -> dict | None:
    parsed = parse_access(line)
    if parsed is None:
        return None
    ip = parsed["ip"]
    if ip in ignore:
        return None
    path = parsed["target"].split("?", 1)[0]
    if path == "/health" or path.startswith(_SKIP_PREFIXES):
        return None
    try:
        status = int(parsed["status"])
    except ValueError:
        return None
    return {
        "ip": ip,
        "path": path[:180],
        "host": parsed.get("host") or "",
        "probe": bool(PROBE.search(path)),
        "status": status,
    }


def probe_hits(lines: list[str], ignore: set[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in lines:
        item = classify_line(line, ignore)
        if item is None or not item["probe"]:
            continue
        bucket = found.setdefault(item["ip"], [])
        if item["path"] not in bucket and len(bucket) < 5:
            bucket.append(item["path"])
    return found


def recent_pages(lines: list[str], ignore: set[str]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for line in lines:
        item = classify_line(line, ignore)
        if item is None or item["probe"]:
            continue
        host = item["host"]
        key = f"{host} {item['path']}".strip() if host else item["path"]
        counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:12]


def format_day_stats(*, views: int, people: int, pages: list[tuple[str, int]], tickets: dict) -> str:
    lines = [
        "Сегодня на Кировсвете, без рабочего IP",
        f"Заходы: {views}, люди: {people}",
        "Заявки: новых {new}, повторов {repeat}, отклонённых {blocked}".format(
            new=int(tickets.get("new") or 0),
            repeat=int(tickets.get("repeat") or 0),
            blocked=int(tickets.get("blocked") or 0),
        ),
        "",
        "Куда заходили:",
    ]
    if not pages:
        lines.append("пока пусто")
    else:
        lines.extend(f"{path} — {count}" for path, count in pages)
    return "\n".join(lines)


def delivery_note(result: dict) -> str:
    if result.get("delivered"):
        return "Сообщение ушло в Telegram на этот номер."
    if result.get("queued"):
        return (
            "Номер ещё не открыл бота. Текст сохранён и уйдёт сразу, "
            "как человек нажмёт «Получать ответ в Telegram» после заявки."
        )
    return str(result.get("error") or "Не удалось отправить ответ в Telegram.")


def media_kind(mime: str) -> str:
    """Картинки уходят фотографией, остальные вложения — документом."""
    kind = (mime or "").split(";")[0].strip().lower()
    if kind in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
        return "photo"
    return "document"


def format_reply(number: str, text: str) -> str:
    body = " ".join((text or "").split())
    head = f"Кировсвет, заявка {number}" if number else "Кировсвет"
    return f"{head}\n\n{body}"[:4000]


def format_ticket(number: str, title: str, address: str, phone: str, name: str, priority: str, repeat: bool) -> str:
    head = "Повтор с сайта" if repeat else "Новая заявка с сайта"
    alarm = "Аварийная. " if priority in ("high", "critical") else ""
    who = name.strip()
    lines = [f"{alarm}{head} {number}", title.strip(), address.strip(), f"Телефон: {phone or '—'}"]
    if who and who != "—":
        lines.append(who)
    return "\n".join(line for line in lines if line)


def minutes_down(since: float | None, now: float) -> int:
    if not since:
        return 0
    return max(0, int((now - since) // 60))


def cert_deadline(openssl_line: str, now: datetime | None = None) -> int | None:
    """Сколько дней осталось по строке openssl `notAfter=... GMT`."""
    raw = (openssl_line or "").strip()
    if raw.lower().startswith("notafter="):
        raw = raw.split("=", 1)[1].strip()
    raw = raw.replace(" GMT", "").replace(" UTC", "")
    try:
        moment = datetime.strptime(raw, "%b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    current = now or datetime.now(timezone.utc)
    return (moment - current).days
