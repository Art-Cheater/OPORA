"""Заявки с сайта: номер Э-26-1, фото и комментарий в той же базе, что у Опоры.

Обычные номера 25-114 этот счётчик не занимает. Проверка по номеру отдаёт
только статус и адрес, без телефона, имени и текста обращения.
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import content
import dbmap

JOURNAL_CODE = "electronic"
JOURNAL_NAME = "Электронные заявки"
MAX_PHOTOS = 3
MAX_PHOTO_BYTES = 4 * 1024 * 1024

_FAULTS = {
    "off": ("Не горит", False, "3 рабочих дня"),
    "day": ("Горит днём", False, "1 рабочий день"),
    "blink": ("Мигает", False, "5 рабочих дней"),
    "street": ("Нет света на всей улице", False, "1 сутки"),
    "pole": ("Повреждена или наклонилась опора", False, "10 рабочих дней"),
    "wire": ("Висит или оборван провод", True, "Выезд в течение 2 часов"),
    "cabinet": ("Открыт щит", True, "Выезд в течение 4 часов"),
    "other": ("Другое", False, "Срок назовёт диспетчер"),
}
_COUNTS = {"one": "один фонарь", "several": "несколько подряд", "street": "вся улица"}
_ELECTRONIC = re.compile(r"^Э-(\d{2})-(\d{1,6})$")
_INTERNAL = re.compile(r"^(\d{2})-(\d{1,6})$")


def format_electronic(year: int, seq: int) -> str:
    return f"Э-{year % 100}-{seq}"


def canonical_number(raw: str) -> str | None:
    """Э-26-1, e-26-1 и внутренний 25-114. Голый набор цифр не угадываем."""
    text = "".join(str(raw or "").split()).upper().replace("E", "Э").replace("Е", "Э").replace("Ё", "Э")
    electronic = _ELECTRONIC.fullmatch(text)
    if electronic:
        return f"Э-{electronic.group(1)}-{int(electronic.group(2))}"
    internal = _INTERNAL.fullmatch(text)
    if internal:
        return f"{internal.group(1)}-{int(internal.group(2))}"
    return None


def lookup(connection, raw: str) -> dict | None:
    number = canonical_number(raw)
    if number is None:
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT r.id::text, r.number, r.title, r.address, r.street, r.house,
                   s.code, s.name, s.is_final, r.priority, r.received_at
            FROM requests r
            JOIN request_statuses s ON s.id = r.status_id
            WHERE r.deleted_at IS NULL AND r.number = %s
            ORDER BY r.created_at DESC
            LIMIT 1
            """,
            (number,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        request_id, number, title, address, street, house, code, status_name, is_final, priority, received_at = row
        cursor.execute(
            """
            SELECT h.created_at, s.name
            FROM request_history h
            JOIN request_statuses s ON s.id = h.status_id
            WHERE h.request_id = %s AND h.deleted_at IS NULL
            ORDER BY h.created_at
            """,
            (request_id,),
        )
        history = cursor.fetchall()
    public_address = dbmap._public_address(street, house, address)
    when = received_at.isoformat() if received_at is not None else None
    return {
        "ok": True,
        "number": number,
        "what": dbmap._scrub(title, 160),
        "address": public_address,
        "status": dbmap._scrub(status_name, 80),
        "step": _step(code, bool(is_final)),
        "final": bool(is_final),
        "cancelled": code == "cancelled",
        "emergency": priority in ("high", "critical"),
        "received_at": when,
        "history": [
            {"at": item[0].isoformat() if item[0] is not None else "", "status": dbmap._scrub(item[1], 80)}
            for item in history
        ],
    }


def create_ticket(connection, fields: dict, files: list[tuple[str, bytes]]) -> dict:
    fault = _FAULTS.get(str(fields.get("type") or ""))
    if fault is None:
        raise ValueError("type")
    address = " ".join(str(fields.get("address") or "").split())[:500]
    if len(address) < 3:
        raise ValueError("address")
    title, emergency, term = fault
    falling = str(fields.get("pole_falling") or "") == "yes"
    if fields.get("type") == "pole" and falling:
        emergency = True
        term = "Выезд в течение 2 часов"
    count = _COUNTS.get(str(fields.get("count") or ""))
    what = title if not count else f"{title}, {count}"
    comment = " ".join(str(fields.get("comment") or "").split())[:2000]
    name = " ".join(str(fields.get("name") or "").split())[:255] or "—"
    phone = _phone(fields.get("phone"))
    email = _email(fields.get("email"))
    pole = " ".join(str(fields.get("pole") or "").split())[:40]
    lat, lon = _coords(fields.get("lat"), fields.get("lon"))
    now = datetime.now(timezone.utc)
    year = now.year
    request_id = uuid.uuid4()
    description = _description(what, pole, comment, email, falling)
    photos = _photos(files)

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('kirovsvet-electronic'))")
        journal_id = _journal_id(cursor, now)
        status_id = _status_id(cursor)
        seq = _next_seq(cursor, journal_id, year)
        number = format_electronic(year, seq)
        cursor.execute(
            """
            INSERT INTO requests (
                id, created_at, updated_at, number, title, description, address,
                original_address, latitude, longitude, coordinates_source,
                received_at, dispatcher_name, phone, applicant_name,
                has_barrier, for_beresnev, repeat_count, repeat_dates, priority,
                journal_id, status_id
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                FALSE, FALSE, 0, '[]', %s,
                %s, %s
            )
            """,
            (
                str(request_id), now, now, number, what[:500], description, address,
                address, lat, lon, "manual" if lat is not None else None,
                now, "Сайт", phone, name,
                "high" if emergency else "medium",
                journal_id, status_id,
            ),
        )
        cursor.execute(
            """
            UPDATE request_journal_counters
            SET last_value = %s, updated_at = %s
            WHERE journal_id = %s AND year = %s AND deleted_at IS NULL
            """,
            (seq, now, journal_id, year),
        )
        history_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO request_history (
                id, created_at, updated_at, request_id, status_id, action, comment
            ) VALUES (%s, %s, %s, %s, %s, 'create', 'Заявка с сайта Кировсвет')
            """,
            (history_id, now, now, str(request_id), status_id),
        )
        cursor.execute(
            """
            INSERT INTO audit_log (
                id, created_at, updated_at, action, entity_type, entity_id, description
            ) VALUES (%s, %s, %s, 'create', 'request', %s, %s)
            """,
            (str(uuid.uuid4()), now, now, str(request_id), f"Создана заявка {number} с сайта"),
        )
        if lat is not None and lon is not None:
            cursor.execute(
                """
                INSERT INTO work_map_points (
                    id, created_at, updated_at, entity_type, entity_id, address_part,
                    latitude, longitude, source, confidence, sequence, is_primary
                ) VALUES (%s, %s, %s, 'request', %s, %s, %s, %s, 'manual', 'exact_house', 0, TRUE)
                """,
                (str(uuid.uuid4()), now, now, str(request_id), address[:1000], lat, lon),
            )
        saved = _store_photos(cursor, request_id, photos, now)
    connection.commit()
    return {"ok": True, "number": number, "term": term, "emergency": emergency, "photos": saved}


def _journal_id(cursor, now: datetime) -> str:
    cursor.execute(
        """
        SELECT id::text FROM request_journals
        WHERE code = %s AND deleted_at IS NULL
        """,
        (JOURNAL_CODE,),
    )
    row = cursor.fetchone()
    if row:
        return row[0]
    journal_id = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO request_journals (
            id, created_at, updated_at, code, name, sort_order, is_active
        ) VALUES (%s, %s, %s, %s, %s, 15, TRUE)
        """,
        (journal_id, now, now, JOURNAL_CODE, JOURNAL_NAME),
    )
    return journal_id


def _status_id(cursor) -> str:
    cursor.execute(
        """
        SELECT id::text FROM request_statuses
        WHERE code = 'new' AND deleted_at IS NULL AND is_active IS TRUE
        """
    )
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("status")
    return row[0]


def _next_seq(cursor, journal_id: str, year: int) -> int:
    cursor.execute(
        """
        SELECT id::text, last_value FROM request_journal_counters
        WHERE journal_id = %s AND year = %s AND deleted_at IS NULL
        FOR UPDATE
        """,
        (journal_id, year),
    )
    row = cursor.fetchone()
    prefix = f"Э-{year % 100}-"
    cursor.execute(
        "SELECT number FROM requests WHERE journal_id = %s AND number LIKE %s",
        (journal_id, prefix + "%"),
    )
    highest = 0
    for (number,) in cursor.fetchall():
        match = _ELECTRONIC.fullmatch(number or "")
        if match:
            highest = max(highest, int(match.group(2)))
    if row is None:
        seq = highest + 1
        cursor.execute(
            """
            INSERT INTO request_journal_counters (
                id, created_at, updated_at, journal_id, year, last_value
            ) VALUES (%s, NOW(), NOW(), %s, %s, 0)
            """,
            (str(uuid.uuid4()), journal_id, year),
        )
        return seq
    return max(row[1] or 0, highest) + 1


def _store_photos(cursor, request_id: uuid.UUID, photos: list[tuple[str, bytes]], now: datetime) -> int:
    root = Path(os.environ.get("OPORA_UPLOADS", "/opora-uploads"))
    saved = 0
    for ext, blob in photos:
        name = f"{uuid.uuid4().hex}.{ext}"
        key = f"requests/{request_id}/{name}"
        path = root / key
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        except OSError:
            continue
        cursor.execute(
            """
            INSERT INTO attachments (
                id, created_at, updated_at, entity_type, entity_id,
                file_name, storage_key, mime_type, file_size
            ) VALUES (%s, %s, %s, 'request', %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()), now, now, str(request_id),
                f"foto.{ext}", key, _mime(ext), len(blob),
            ),
        )
        saved += 1
    return saved


def _photos(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    ready = []
    for _name, blob in files[:MAX_PHOTOS]:
        if not blob or len(blob) > MAX_PHOTO_BYTES:
            continue
        ext = content.image_ext(blob)
        if ext:
            ready.append((ext, blob))
    return ready


def _description(what: str, pole: str, comment: str, email: str, falling: bool) -> str:
    lines = ["Заявка с сайта Кировсвет.", f"Что: {what}"]
    if falling:
        lines.append("Опора может упасть.")
    if pole:
        lines.append(f"Опора: {pole}")
    if comment:
        lines.append(f"Комментарий: {comment}")
    if email:
        lines.append(f"Почта: {email}")
    return "\n".join(lines)[:4000]


def _phone(value) -> str | None:
    text = " ".join(str(value or "").split())
    digits = re.sub(r"\D", "", text)
    if len(digits) < 5:
        return None
    return text[:30]


def _email(value) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text):
        return ""
    return text[:120]


def _coords(lat, lon):
    try:
        latitude = round(float(lat), 7)
        longitude = round(float(lon), 7)
    except (TypeError, ValueError):
        return None, None
    if not (58.3 <= latitude <= 58.9 and 49.0 <= longitude <= 50.1):
        return None, None
    return latitude, longitude


def _mime(ext: str) -> str:
    return {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "application/octet-stream")


def _step(code: str, is_final: bool) -> int:
    if code == "cancelled":
        return 0
    if code == "completed" or is_final:
        return 4
    if code in ("in_progress", "emergency_dispatched"):
        return 3
    if code == "accepted_by_master":
        return 2
    return 1
