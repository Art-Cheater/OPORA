"""Лимиты заявок и журнал посещений публичного сайта.

С одного IP нельзя отправить пачку заявок, а на весь сайт — тысячи за сутки.
В журнал пишутся IP, страница и действие. Текст заявки, телефон и имя туда не попадают.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time

IP_HOUR = 4
IP_DAY = 8
GLOBAL_MINUTE = 25
GLOBAL_HOUR = 200
GLOBAL_DAY = 1200
TOKEN_MIN_AGE = 2
TOKEN_MAX_AGE = 2 * 60 * 60

_LOCK = threading.Lock()
_QUEUE: list[tuple[str, str, str]] = []
_READY = False
_PURGED_AT = 0.0
_USED: dict[str, int] = {}
_IP_HITS: dict[str, list[float]] = {}
_GLOBAL_HITS: list[float] = []

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS kirovsvet_visits (
        id bigserial PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now(),
        ip varchar(64) NOT NULL,
        path varchar(200) NOT NULL,
        action varchar(24) NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_visits_created ON kirovsvet_visits (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_visits_ip ON kirovsvet_visits (ip, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS kirovsvet_ticket_hits (
        id bigserial PRIMARY KEY,
        created_at timestamptz NOT NULL DEFAULT now(),
        ip varchar(64) NOT NULL,
        kind varchar(16) NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_ticket_hits_created ON kirovsvet_ticket_hits (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_ticket_hits_ip ON kirovsvet_ticket_hits (ip, created_at DESC)",
)

ACTIONS = {
    "page": "открыл страницу",
    "map": "открыл карту",
    "lookup": "проверил номер",
    "similar": "проверил, есть ли заявка",
    "new": "отправил новую заявку",
    "repeat": "дописал обращение",
    "blocked": "отклонено",
}


def verdict_from_counts(*, ip_hour: int, ip_day: int, all_minute: int, all_hour: int, all_day: int) -> str | None:
    if ip_hour >= IP_HOUR or ip_day >= IP_DAY:
        return "limit"
    if all_minute >= GLOBAL_MINUTE or all_hour >= GLOBAL_HOUR or all_day >= GLOBAL_DAY:
        return "busy"
    return None


def client_ip(handler) -> str:
    raw = handler.headers.get("X-Real-IP") or (handler.client_address[0] if handler.client_address else "")
    return str(raw).split(",")[0].strip()[:64]


def issue_token(ip: str, now: int | None = None) -> str:
    issued = int(now if now is not None else time.time())
    nonce = secrets.token_hex(8)
    return _pack(issued, nonce, ip)


def token_ok(token: str, ip: str, now: int | None = None) -> bool:
    current = int(now if now is not None else time.time())
    parts = str(token or "").split(".")
    if len(parts) != 3:
        return False
    issued_raw, nonce, sig = parts
    if not issued_raw.isdigit() or len(nonce) != 16:
        return False
    issued = int(issued_raw)
    age = current - issued
    if age < TOKEN_MIN_AGE or age > TOKEN_MAX_AGE:
        return False
    expected = hmac.new(_secret(), f"{issued}.{nonce}.{ip}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False
    with _LOCK:
        expired = [key for key, until in _USED.items() if until < current]
        for key in expired:
            _USED.pop(key, None)
        if nonce in _USED:
            return False
        _USED[nonce] = issued + TOKEN_MAX_AGE
    return True


def memory_blocked(ip: str) -> str | None:
    now = time.monotonic()
    with _LOCK:
        hits = [stamp for stamp in _IP_HITS.get(ip, []) if now - stamp < 86400]
        _IP_HITS[ip] = hits
        hour = sum(1 for stamp in hits if now - stamp < 3600)
        minute = sum(1 for stamp in _GLOBAL_HITS if now - stamp < 60)
        all_hour = sum(1 for stamp in _GLOBAL_HITS if now - stamp < 3600)
        all_day = sum(1 for stamp in _GLOBAL_HITS if now - stamp < 86400)
        if len(_GLOBAL_HITS) > 5000:
            del _GLOBAL_HITS[:-2000]
        if len(_IP_HITS) > 5000:
            for key in list(_IP_HITS)[:1000]:
                _IP_HITS.pop(key, None)
    return verdict_from_counts(
        ip_hour=hour, ip_day=len(hits), all_minute=minute, all_hour=all_hour, all_day=all_day
    )


def remember(ip: str, kind: str) -> None:
    now = time.monotonic()
    with _LOCK:
        _IP_HITS.setdefault(ip, []).append(now)
        if kind in ("new", "repeat"):
            _GLOBAL_HITS.append(now)


def verdict(connection, ip: str) -> str | None:
    fast = memory_blocked(ip)
    if fast:
        return fast
    counts = _counts(connection, ip)
    return verdict_from_counts(**counts)


def mark(connection, ip: str, kind: str) -> None:
    ensure(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO kirovsvet_ticket_hits (ip, kind) VALUES (%s, %s)",
            (ip[:64], kind[:16]),
        )
    connection.commit()
    remember(ip, kind)


def note(ip: str, path: str, action: str) -> None:
    item = ((ip or "")[:64], " ".join((path or "/").split())[:200], (action or "page")[:24])
    if not item[0]:
        return
    with _LOCK:
        _QUEUE.append(item)
        if len(_QUEUE) > 500:
            del _QUEUE[: len(_QUEUE) - 500]


def start() -> None:
    threading.Thread(target=_loop, name="kirovsvet-visits", daemon=True).start()


def ensure(connection) -> None:
    global _READY
    if _READY:
        return
    with connection.cursor() as cursor:
        for statement in _SCHEMA:
            cursor.execute(statement)
    connection.commit()
    _READY = True


def summary(connection) -> dict:
    ensure(connection)
    today = "created_at >= date_trunc('day', now() AT TIME ZONE 'Europe/Kirov') AT TIME ZONE 'Europe/Kirov'"
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT
              count(*) FILTER (WHERE action = 'page' AND {today}),
              count(DISTINCT ip) FILTER (WHERE action = 'page' AND {today}),
              count(*) FILTER (WHERE action = 'page' AND created_at > now() - interval '7 days'),
              count(DISTINCT ip) FILTER (WHERE action = 'page' AND created_at > now() - interval '7 days'),
              count(*) FILTER (WHERE action = 'page' AND created_at > now() - interval '30 days'),
              count(DISTINCT ip) FILTER (WHERE action = 'page' AND created_at > now() - interval '30 days')
            FROM kirovsvet_visits
            """
        )
        views = cursor.fetchone()
        cursor.execute(
            f"""
            SELECT
              count(*) FILTER (WHERE kind = 'new' AND {today}),
              count(*) FILTER (WHERE kind = 'repeat' AND {today}),
              count(*) FILTER (WHERE kind = 'blocked' AND {today}),
              count(*) FILTER (WHERE kind = 'new' AND created_at > now() - interval '7 days'),
              count(*) FILTER (WHERE kind = 'repeat' AND created_at > now() - interval '7 days'),
              count(*) FILTER (WHERE kind = 'blocked' AND created_at > now() - interval '7 days'),
              count(*) FILTER (WHERE kind = 'new' AND created_at > now() - interval '30 days'),
              count(*) FILTER (WHERE kind = 'repeat' AND created_at > now() - interval '30 days'),
              count(*) FILTER (WHERE kind = 'blocked' AND created_at > now() - interval '30 days')
            FROM kirovsvet_ticket_hits
            """
        )
        tickets = cursor.fetchone()
        cursor.execute(
            f"""
            SELECT path, count(*)
            FROM kirovsvet_visits
            WHERE action = 'page' AND created_at > now() - interval '7 days'
            GROUP BY path
            ORDER BY count(*) DESC
            LIMIT 8
            """
        )
        pages = cursor.fetchall()
        cursor.execute(
            f"""
            SELECT ip, count(*), max(created_at),
                   (array_agg(path ORDER BY created_at DESC))[1]
            FROM kirovsvet_visits
            WHERE {today}
            GROUP BY ip
            ORDER BY count(*) DESC
            LIMIT 25
            """
        )
        ips = cursor.fetchall()
        cursor.execute(
            """
            SELECT created_at, ip, action, path
            FROM kirovsvet_visits
            ORDER BY created_at DESC
            LIMIT 60
            """
        )
        recent = cursor.fetchall()
    return {"views": views, "tickets": tickets, "pages": pages, "ips": ips, "recent": recent}


def flush() -> None:
    global _PURGED_AT
    with _LOCK:
        batch = list(_QUEUE)
        _QUEUE.clear()
    if not batch:
        return
    import dbmap

    try:
        connection = dbmap.connect()
    except Exception:
        return
    try:
        ensure(connection)
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO kirovsvet_visits (ip, path, action) VALUES (%s, %s, %s)",
                batch,
            )
            if time.time() - _PURGED_AT > 3600:
                cursor.execute("DELETE FROM kirovsvet_visits WHERE created_at < now() - interval '90 days'")
                cursor.execute("DELETE FROM kirovsvet_ticket_hits WHERE created_at < now() - interval '90 days'")
                _PURGED_AT = time.time()
        connection.commit()
    except Exception:
        connection.rollback()
    finally:
        connection.close()


def _counts(connection, ip: str) -> dict:
    ensure(connection)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT
              (SELECT count(*) FROM kirovsvet_ticket_hits WHERE ip = %s AND created_at > now() - interval '1 hour'),
              (SELECT count(*) FROM kirovsvet_ticket_hits WHERE ip = %s AND created_at > now() - interval '1 day'),
              (SELECT count(*) FROM kirovsvet_ticket_hits WHERE kind IN ('new', 'repeat') AND created_at > now() - interval '1 minute'),
              (SELECT count(*) FROM kirovsvet_ticket_hits WHERE kind IN ('new', 'repeat') AND created_at > now() - interval '1 hour'),
              (SELECT count(*) FROM kirovsvet_ticket_hits WHERE kind IN ('new', 'repeat') AND created_at > now() - interval '1 day')
            """,
            (ip, ip),
        )
        ip_hour, ip_day, all_minute, all_hour, all_day = cursor.fetchone()
    return {
        "ip_hour": int(ip_hour or 0),
        "ip_day": int(ip_day or 0),
        "all_minute": int(all_minute or 0),
        "all_hour": int(all_hour or 0),
        "all_day": int(all_day or 0),
    }


def _pack(issued: int, nonce: str, ip: str) -> str:
    sig = hmac.new(_secret(), f"{issued}.{nonce}.{ip}".encode(), hashlib.sha256).hexdigest()
    return f"{issued}.{nonce}.{sig}"


def _secret() -> bytes:
    return (os.environ.get("POSTGRES_PASSWORD") or "kirovsvet-dev").encode("utf-8")


def _loop() -> None:
    while True:
        time.sleep(5)
        try:
            flush()
        except Exception:
            continue
