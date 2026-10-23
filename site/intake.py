"""Заявки с сайта: номер Э-26-1, фото и комментарий в той же базе, что у Опоры.

Обычные номера 25-114 этот счётчик не занимает. Проверка по номеру отдаёт
только статус и адрес, без телефона, имени и текста обращения.
"""

from __future__ import annotations

import json
import math
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import content
import dbmap

JOURNAL_CODE = "electronic"
JOURNAL_NAME = "Электронные заявки"
MAX_PHOTOS = 3
MAX_PHOTO_BYTES = 4 * 1024 * 1024
NEAR_M = 50
_ADDRESS_WORDS = frozenset(
    "город киров улица ул проспект просп пр т переулок пер дом д корпус корп".split()
)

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
        cursor.execute(
            """
            SELECT c.published_at, c.published_body
            FROM comments c
            WHERE c.entity_type = 'request'
              AND c.entity_id::text = %s
              AND c.deleted_at IS NULL
              AND c.published_at IS NOT NULL
              AND c.published_body IS NOT NULL
            ORDER BY c.published_at
            """,
            (request_id,),
        )
        note_rows = cursor.fetchall()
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
        "notes": public_notes(note_rows),
    }


def public_notes(rows) -> list[dict]:
    """Только текст, который диспетчер нажал «Опубликовать». Телефон и почта вырезаются."""
    notes = []
    for published_at, body in rows:
        text = dbmap._scrub(body, 1000)
        if not text:
            continue
        notes.append({
            "at": published_at.isoformat() if published_at is not None else "",
            "text": text,
        })
    return notes


def address_key(text: str) -> str:
    value = str(text or "").lower().replace("ё", "е")
    value = re.sub(r"[^a-zа-я0-9]+", " ", value)
    words = [word for word in value.split() if word not in _ADDRESS_WORDS]
    return " ".join(words)


def addresses_match(left: str, right: str) -> bool:
    first = address_key(left).split()
    second = address_key(right).split()
    if not first or not second:
        return False
    if not (_house_token(first[-1]) and _house_token(second[-1])):
        return False
    if first == second:
        return True
    if first[:-1] != second[:-1]:
        return False
    return _same_house(first[-1], second[-1])


def same_fault(existing: str, fault_title: str) -> bool:
    have = " ".join((existing or "").lower().replace("ё", "е").split())
    need = fault_title.lower().replace("ё", "е")
    if not have or not need:
        return False
    head = have.split(",")[0].strip()
    return head == need or head.startswith(need) or need.startswith(head) or need in have


def similar(connection, fields: dict) -> dict | None:
    try:
        parsed = _prepare(fields)
    except ValueError:
        return None
    with connection.cursor() as cursor:
        found = _find_open(cursor, parsed)
    if found is None:
        return None
    return {
        "number": found["number"],
        "appeal": int(found["repeat_count"] or 0) + 2,
        "address": dbmap._public_address(found["street"], found["house"], found["address"]),
        "status": dbmap._scrub(found["status"], 80),
    }


def create_ticket(connection, fields: dict, files: list[tuple[str, bytes]]) -> dict:
    parsed = _prepare(fields)
    photos = _photos(files)
    now = parsed["now"]
    year = now.year
    request_id = uuid.uuid4()
    description = _description(parsed["what"], parsed["pole"], parsed["comment"], parsed["email"], parsed["falling"])

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('kirovsvet-electronic'))")
        found = _find_open(cursor, parsed)
        if found is not None:
            repeated = _attach(cursor, found, parsed, photos, now)
            if repeated is not None:
                connection.commit()
                return repeated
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
                str(request_id), now, now, number, parsed["what"][:500], description, parsed["address"],
                parsed["address"], parsed["lat"], parsed["lon"], "manual" if parsed["lat"] is not None else None,
                now, "Сайт", parsed["phone"], parsed["name"],
                "high" if parsed["emergency"] else "medium",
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
        if parsed["lat"] is not None and parsed["lon"] is not None:
            cursor.execute(
                """
                INSERT INTO work_map_points (
                    id, created_at, updated_at, entity_type, entity_id, address_part,
                    latitude, longitude, source, confidence, sequence, is_primary
                ) VALUES (%s, %s, %s, 'request', %s, %s, %s, %s, 'manual', 'exact_house', 0, TRUE)
                """,
                (str(uuid.uuid4()), now, now, str(request_id), parsed["address"][:1000], parsed["lat"], parsed["lon"]),
            )
        saved = _store_photos(cursor, request_id, photos, now)
    connection.commit()
    return {
        "ok": True,
        "number": number,
        "term": parsed["term"],
        "emergency": parsed["emergency"],
        "photos": saved,
    }


def _prepare(fields: dict) -> dict:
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
    lat, lon = _coords(fields.get("lat"), fields.get("lon"))
    return {
        "fault_title": title,
        "what": title if not count else f"{title}, {count}",
        "emergency": emergency,
        "term": term,
        "address": address,
        "comment": " ".join(str(fields.get("comment") or "").split())[:2000],
        "name": " ".join(str(fields.get("name") or "").split())[:255] or "—",
        "phone": _phone(fields.get("phone")),
        "email": _email(fields.get("email")),
        "pole": " ".join(str(fields.get("pole") or "").split())[:40],
        "lat": lat,
        "lon": lon,
        "falling": falling,
        "now": datetime.now(timezone.utc),
    }


def _find_open(cursor, parsed: dict) -> dict | None:
    ors = []
    params: list = []
    key = address_key(parsed["address"])
    if len(key) >= 6:
        ors.append("lower(replace(coalesce(r.address, ''), 'ё', 'е')) LIKE %s")
        params.append(_like_pattern(key))
    if parsed["lat"] is not None and parsed["lon"] is not None:
        ors.append("(r.latitude BETWEEN %s AND %s AND r.longitude BETWEEN %s AND %s)")
        params.extend(
            (
                parsed["lat"] - 0.0007,
                parsed["lat"] + 0.0007,
                parsed["lon"] - 0.0012,
                parsed["lon"] + 0.0012,
            )
        )
    if not ors:
        return None
    cursor.execute(
        f"""
        SELECT r.id::text, r.number, r.title, r.address, r.street, r.house,
               r.description, r.latitude, r.longitude, r.repeat_count, s.name
        FROM requests r
        JOIN request_statuses s ON s.id = r.status_id
        WHERE r.deleted_at IS NULL
          AND s.deleted_at IS NULL
          AND s.is_final IS FALSE
          AND ({' OR '.join(ors)})
        ORDER BY r.received_at DESC NULLS LAST
        LIMIT 40
        """,
        params,
    )
    nearest = None
    nearest_m = None
    by_address = None
    for request_id, number, title, address, street, house, description, latitude, longitude, repeat_count, status in cursor.fetchall():
        if not same_fault(title or "", parsed["fault_title"]):
            continue
        existing_pole = _pole_from(description)
        if parsed["pole"] and existing_pole and parsed["pole"].lower() != existing_pole:
            continue
        item = {
            "id": request_id,
            "number": number,
            "address": address,
            "street": street,
            "house": house,
            "repeat_count": repeat_count or 0,
            "status": status,
        }
        if parsed["lat"] is not None and latitude is not None and longitude is not None:
            distance = _meters(parsed["lat"], parsed["lon"], float(latitude), float(longitude))
            if distance <= NEAR_M and (nearest_m is None or distance < nearest_m):
                nearest = item
                nearest_m = distance
        elif by_address is None and addresses_match(parsed["address"], address or ""):
            by_address = item
    return nearest or by_address


def _attach(cursor, found: dict, parsed: dict, photos: list[tuple[str, bytes]], now: datetime) -> dict | None:
    from psycopg2.extras import Json

    cursor.execute(
        """
        SELECT r.repeat_count, r.repeat_dates, r.description, r.latitude, r.priority,
               r.status_id::text, s.is_final
        FROM requests r
        JOIN request_statuses s ON s.id = r.status_id
        WHERE r.id = %s AND r.deleted_at IS NULL
        FOR UPDATE OF r
        """,
        (found["id"],),
    )
    row = cursor.fetchone()
    if row is None or row[6]:
        return None
    repeat_count, repeat_dates, description, latitude, priority, status_id, _final = row
    appeal = int(repeat_count or 0) + 2
    dates = _as_list(repeat_dates)
    dates.append(now.isoformat())
    extra = _description(parsed["what"], parsed["pole"], parsed["comment"], parsed["email"], parsed["falling"])
    text = ((description or "") + f"\n\n[Повтор {_kirov(now)}, {appeal}-е обращение с сайта]\n{extra}")[-4000:]
    new_priority = "high" if parsed["emergency"] and priority not in ("high", "critical") else priority
    sets = ["repeat_count = %s", "repeat_dates = %s", "description = %s", "updated_at = %s", "priority = %s"]
    values: list = [appeal - 1, Json(dates), text, now, new_priority]
    if parsed["phone"]:
        sets.append("phone = %s")
        values.append(parsed["phone"])
    if parsed["name"] != "—":
        sets.append("applicant_name = %s")
        values.append(parsed["name"])
    if latitude is None and parsed["lat"] is not None:
        sets.extend(["latitude = %s", "longitude = %s", "coordinates_source = 'manual'"])
        values.extend([parsed["lat"], parsed["lon"]])
    values.append(found["id"])
    cursor.execute(f"UPDATE requests SET {', '.join(sets)} WHERE id = %s", values)
    cursor.execute(
        """
        INSERT INTO request_history (
            id, created_at, updated_at, request_id, status_id, action, comment
        ) VALUES (%s, %s, %s, %s, %s, 'repeat_call', %s)
        """,
        (
            str(uuid.uuid4()), now, now, found["id"], status_id,
            f"Повторное обращение с сайта, {appeal}-е",
        ),
    )
    cursor.execute(
        """
        INSERT INTO audit_log (
            id, created_at, updated_at, action, entity_type, entity_id, description
        ) VALUES (%s, %s, %s, 'update', 'request', %s, %s)
        """,
        (
            str(uuid.uuid4()), now, now, found["id"],
            f"Повторное обращение по заявке {found['number']} с сайта ({appeal}-е)",
        ),
    )
    saved = _store_photos(cursor, found["id"], photos, now)
    return {
        "ok": True,
        "number": found["number"],
        "term": parsed["term"],
        "emergency": parsed["emergency"],
        "photos": saved,
        "repeat": True,
        "appeal": appeal,
    }


def _house_token(token: str) -> bool:
    return any(char.isdigit() for char in token)


def _same_house(left: str, right: str) -> bool:
    if left == right:
        return True
    if left.isdigit() and right.startswith(left) and not right[len(left):len(left) + 1].isdigit():
        return True
    if right.isdigit() and left.startswith(right) and not left[len(right):len(right) + 1].isdigit():
        return True
    return False


def _like_pattern(key: str) -> str:
    cleaned = key.replace("%", "").replace("_", "")
    return "%" + "%".join(cleaned.split()[:5]) + "%"


def _pole_from(description: str | None) -> str:
    for line in (description or "").splitlines():
        if line.lower().startswith("опора:"):
            return " ".join(line.split(":", 1)[1].split()).lower()
    return ""


def _as_list(value) -> list:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except json.JSONDecodeError:
            return []
        return list(loaded) if isinstance(loaded, list) else []
    return []


def _meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    hav = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(hav))


def _kirov(moment: datetime) -> str:
    return moment.astimezone(ZoneInfo("Europe/Kirov")).strftime("%d.%m.%Y %H:%M")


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
