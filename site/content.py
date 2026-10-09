"""Новости, телефоны и график включения, которые правит кабинет."""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timezone

PHONE_KEYS = ("dispatcher", "reception", "tech", "edds")

_SLUG_MAP = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def tel_from_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 6:
        digits = "78332" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    return f"+{digits}" if digits else ""


PLAN_YEARS = (2026, 2027)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS kirovsvet_plans (
        id varchar(36) PRIMARY KEY,
        plan_year integer NOT NULL,
        address varchar(300) NOT NULL,
        deadline varchar(120) NOT NULL,
        luminaire_count integer NOT NULL,
        length_km numeric(6, 2) NOT NULL,
        deleted_at timestamptz,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_plans_year ON kirovsvet_plans (plan_year)",
    """
    CREATE TABLE IF NOT EXISTS kirovsvet_works (
        id varchar(36) PRIMARY KEY,
        body text NOT NULL,
        image_name varchar(80),
        is_published boolean NOT NULL DEFAULT true,
        deleted_at timestamptz,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_kirovsvet_works_created ON kirovsvet_works (created_at)",
    "ALTER TABLE kirovsvet_news ADD COLUMN IF NOT EXISTS image_names text",
    "ALTER TABLE kirovsvet_works ADD COLUMN IF NOT EXISTS image_names text",
)

_PHOTO = re.compile(r"^[a-f0-9]{32}\.(?:jpg|png|webp)$")
MAX_PHOTOS = 8


def slugify(title: str) -> str:
    raw = (title or "").strip().lower().translate(_SLUG_MAP)
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    return (slug or "novost")[:70]


def news_title(text: str) -> str:
    line = " ".join((text or "").split())
    if not line:
        raise ValueError("text")
    if len(line) <= 90:
        return line[:200]
    cut = line[:90]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut or line[:90]


def clean_plan(fields: dict) -> dict:
    try:
        year = int(str(fields.get("year") or "").strip())
    except ValueError as exc:
        raise ValueError("year") from exc
    if year not in PLAN_YEARS:
        raise ValueError("year")
    address = " ".join((fields.get("address") or "").split())
    deadline = " ".join((fields.get("deadline") or "").split())
    if not address or len(address) > 300 or not deadline or len(deadline) > 120:
        raise ValueError("plan")
    try:
        count = int(str(fields.get("count") or "").strip())
    except ValueError as exc:
        raise ValueError("count") from exc
    raw = str(fields.get("length_km") or "").strip().replace(",", ".")
    try:
        length = float(raw)
    except ValueError as exc:
        raise ValueError("length") from exc
    if count < 0 or count > 100_000 or length < 0 or length > 500:
        raise ValueError("plan")
    return {
        "year": year,
        "address": address,
        "deadline": deadline,
        "count": count,
        "length_km": round(length, 2),
    }


def photo_names(raw: str | None, legacy: str | None = None) -> list[str]:
    names: list[str] = []
    if raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            parsed = []
        if isinstance(parsed, list):
            names = [item for item in parsed if isinstance(item, str) and _PHOTO.fullmatch(item)]
    if not names and isinstance(legacy, str) and _PHOTO.fullmatch(legacy):
        names = [legacy]
    return names[:MAX_PHOTOS]


def photo_urls(raw: str | None, legacy: str | None, folder: str) -> list[str]:
    return [f"/uploads/{folder}/{name}" for name in photo_names(raw, legacy)]


def clean_text(text: str, limit: int = 4000) -> str:
    body = (text or "").strip()
    if not body:
        raise ValueError("text")
    return body[:limit]


def image_ext(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    return None


def _rows(connection, sql: str, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _one(connection, sql: str, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone()


def public_content(connection) -> dict:
    phones = {}
    for key, title, note, phone, hours in _rows(
        connection,
        """
        SELECT key, title, note, phone, hours
        FROM kirovsvet_contacts
        ORDER BY sort_order, key
        """,
    ):
        phones[key] = {
            "title": title,
            "note": note or "",
            "phone": phone,
            "tel": tel_from_phone(phone),
            "hours": hours or "",
        }
    schedule = _one(
        connection,
        "SELECT on_after_sunset, off_before_sunrise FROM kirovsvet_schedule WHERE id = 1",
    )
    days = [
        {"date": day.isoformat(), "on": on_time, "off": off_time}
        for day, on_time, off_time in _rows(
            connection,
            """
            SELECT day, on_time, off_time
            FROM kirovsvet_schedule_days
            ORDER BY day
            """,
        )
    ]
    news = []
    for slug, title, lead, body, published_on, image_name, image_names in _rows(
        connection,
        """
        SELECT slug, title, lead, body, published_on, image_name, image_names
        FROM kirovsvet_news
        WHERE deleted_at IS NULL AND is_published IS TRUE
        ORDER BY published_on DESC, created_at DESC
        LIMIT 50
        """,
    ):
        images = photo_urls(image_names, image_name, "news")
        news.append({
            "slug": slug,
            "date": published_on.isoformat(),
            "title": title,
            "lead": lead,
            "text": body or lead,
            "image": images[0] if images else None,
            "images": images,
        })
    plans = {year: [] for year in PLAN_YEARS}
    for year, address, deadline, count, length_km in _rows(
        connection,
        """
        SELECT plan_year, address, deadline, luminaire_count, length_km
        FROM kirovsvet_plans
        WHERE deleted_at IS NULL AND plan_year IN (2026, 2027)
        ORDER BY plan_year, created_at
        """,
    ):
        plans[int(year)].append({
            "address": address,
            "deadline": deadline,
            "count": int(count),
            "length_km": float(length_km),
        })
    works = []
    for body, image_name, image_names in _rows(
        connection,
        """
        SELECT body, image_name, image_names
        FROM kirovsvet_works
        WHERE deleted_at IS NULL AND is_published IS TRUE
        ORDER BY created_at DESC
        LIMIT 60
        """,
    ):
        images = photo_urls(image_names, image_name, "works")
        works.append({
            "text": body,
            "image": images[0] if images else None,
            "images": images,
        })
    return {
        "phones": phones,
        "schedule": {
            "on_after_sunset": int(schedule[0]) if schedule else 15,
            "off_before_sunrise": int(schedule[1]) if schedule else 15,
            "days": days,
        },
        "news": news,
        "plans": {str(year): plans[year] for year in PLAN_YEARS},
        "works": works,
    }


def news_article(connection, slug: str):
    row = _one(
        connection,
        """
        SELECT slug, title, lead, body, published_on, image_name, image_names
        FROM kirovsvet_news
        WHERE slug = %s AND deleted_at IS NULL AND is_published IS TRUE
        """,
        (slug,),
    )
    if row is None:
        return None
    slug, title, lead, body, published_on, image_name, image_names = row
    images = photo_urls(image_names, image_name, "news")
    return {
        "slug": slug,
        "title": title,
        "lead": lead,
        "body": body or "",
        "date": published_on.isoformat(),
        "image": images[0] if images else None,
        "images": images,
    }


def admin_state(connection) -> dict:
    state = public_content(connection)
    state["news_all"] = []
    for item_id, slug, title, lead, body, published_on, image_name, image_names, is_published in _rows(
        connection,
        """
        SELECT id, slug, title, lead, body, published_on, image_name, image_names, is_published
        FROM kirovsvet_news
        WHERE deleted_at IS NULL
        ORDER BY published_on DESC, created_at DESC
        """,
    ):
        images = photo_urls(image_names, image_name, "news")
        state["news_all"].append({
            "id": str(item_id),
            "slug": slug,
            "title": title,
            "lead": lead,
            "body": body or "",
            "date": published_on.isoformat(),
            "image": images[0] if images else None,
            "images": images,
            "published": bool(is_published),
        })
    state["plans_all"] = {year: [] for year in PLAN_YEARS}
    for item_id, year, address, deadline, count, length_km in _rows(
        connection,
        """
        SELECT id, plan_year, address, deadline, luminaire_count, length_km
        FROM kirovsvet_plans
        WHERE deleted_at IS NULL AND plan_year IN (2026, 2027)
        ORDER BY plan_year, created_at
        """,
    ):
        state["plans_all"][int(year)].append({
            "id": str(item_id),
            "address": address,
            "deadline": deadline,
            "count": int(count),
            "length_km": float(length_km),
        })
    state["works_all"] = []
    for item_id, body, image_name, image_names, is_published in _rows(
        connection,
        """
        SELECT id, body, image_name, image_names, is_published
        FROM kirovsvet_works
        WHERE deleted_at IS NULL
        ORDER BY created_at DESC
        """,
    ):
        images = photo_urls(image_names, image_name, "works")
        state["works_all"].append({
            "id": str(item_id),
            "text": body,
            "image": images[0] if images else None,
            "images": images,
            "published": bool(is_published),
        })
    return state


def ensure_schema(connection) -> None:
    with connection.cursor() as cursor:
        for statement in _SCHEMA:
            cursor.execute(statement)


def ensure_public_contacts(connection) -> None:
    """Ставит контакты дирекции и мастеров. Диспетчерскую и ЕДДС не меняет."""
    official = {
        "reception": ("Дирекция благоустройства", "ул. Азина, 59, почта muddh_kirov@mail.ru", "22-19-01", "В рабочие часы", 20),
        "tech": ("Мастера", "Районные мастера", "32-45-35", "В рабочие часы", 30),
    }
    with connection.cursor() as cursor:
        for key, (title, note, phone, hours, sort_order) in official.items():
            cursor.execute(
                """
                INSERT INTO kirovsvet_contacts (key, title, note, phone, hours, sort_order)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (key) DO UPDATE
                SET title = EXCLUDED.title, note = EXCLUDED.note, phone = EXCLUDED.phone, hours = EXCLUDED.hours
                """,
                (key, title, note, phone, hours, sort_order),
            )


def save_phones(connection, phones: dict[str, dict]) -> None:
    with connection.cursor() as cursor:
        for key in PHONE_KEYS:
            item = phones.get(key) or {}
            cursor.execute(
                """
                UPDATE kirovsvet_contacts
                SET title = %s, note = %s, phone = %s, hours = %s
                WHERE key = %s
                """,
                (
                    (item.get("title") or "")[:120],
                    (item.get("note") or "")[:300],
                    (item.get("phone") or "")[:40],
                    (item.get("hours") or "")[:120],
                    key,
                ),
            )
    connection.commit()


def save_offsets(connection, after_sunset: int, before_sunrise: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE kirovsvet_schedule
            SET on_after_sunset = %s, off_before_sunrise = %s
            WHERE id = 1
            """,
            (after_sunset, before_sunrise),
        )
    connection.commit()


def save_day(connection, day: date, on_time: str, off_time: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO kirovsvet_schedule_days (day, on_time, off_time)
            VALUES (%s, %s, %s)
            ON CONFLICT (day) DO UPDATE SET on_time = EXCLUDED.on_time, off_time = EXCLUDED.off_time
            """,
            (day, on_time, off_time),
        )
    connection.commit()


def delete_day(connection, day: date) -> None:
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM kirovsvet_schedule_days WHERE day = %s", (day,))
    connection.commit()


def _pack_photos(names: list[str] | None) -> tuple[str | None, str]:
    clean = [name for name in (names or []) if _PHOTO.fullmatch(name)][:MAX_PHOTOS]
    if len(names or []) > MAX_PHOTOS:
        raise ValueError("image")
    return (clean[0] if clean else None), json.dumps(clean)


def save_news(connection, fields: dict, image_names: list[str] | None) -> str:
    item_id = (fields.get("id") or "").strip()
    title = (fields.get("title") or "").strip()[:200]
    lead = (fields.get("lead") or "").strip()[:500]
    body = (fields.get("body") or "").strip()[:20000]
    published_on = fields["date"]
    is_published = fields.get("published") == "1"
    first, packed = _pack_photos(image_names)
    now = datetime.now(timezone.utc)
    if item_id:
        found = _one(connection, "SELECT slug FROM kirovsvet_news WHERE id = %s AND deleted_at IS NULL", (item_id,))
        if found is None:
            raise ValueError("Новость не найдена")
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE kirovsvet_news
                SET title = %s, lead = %s, body = %s, published_on = %s,
                    is_published = %s, updated_at = %s,
                    image_name = COALESCE(%s, image_name),
                    image_names = CASE WHEN %s = '[]' THEN image_names ELSE %s END
                WHERE id = %s AND deleted_at IS NULL
                """,
                (title, lead, body, published_on, is_published, now, first, packed, packed, item_id),
            )
        connection.commit()
        return found[0]
    slug = _unique_slug(connection, slugify(title))
    new_id = str(uuid.uuid4())
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO kirovsvet_news
              (id, slug, title, lead, body, image_name, image_names, published_on, is_published, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (new_id, slug, title, lead, body, first, packed, published_on, is_published, now, now),
        )
    connection.commit()
    return slug


def delete_news(connection, item_id: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE kirovsvet_news SET deleted_at = %s WHERE id = %s AND deleted_at IS NULL",
            (datetime.now(timezone.utc), item_id),
        )
    connection.commit()


def save_plan(connection, fields: dict) -> None:
    item = clean_plan(fields)
    now = datetime.now(timezone.utc)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO kirovsvet_plans
              (id, plan_year, address, deadline, luminaire_count, length_km, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                item["year"],
                item["address"],
                item["deadline"],
                item["count"],
                item["length_km"],
                now,
                now,
            ),
        )
    connection.commit()


def delete_plan(connection, item_id: str) -> None:
    if not _safe_id(item_id):
        raise ValueError("id")
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE kirovsvet_plans SET deleted_at = %s WHERE id = %s AND deleted_at IS NULL",
            (datetime.now(timezone.utc), item_id),
        )
    connection.commit()


def save_work(connection, text: str, image_names: list[str] | None, published: bool) -> None:
    body = clean_text(text)
    first, packed = _pack_photos(image_names)
    now = datetime.now(timezone.utc)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO kirovsvet_works
              (id, body, image_name, image_names, is_published, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (str(uuid.uuid4()), body, first, packed, published, now, now),
        )
    connection.commit()


def delete_work(connection, item_id: str) -> None:
    if not _safe_id(item_id):
        raise ValueError("id")
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE kirovsvet_works SET deleted_at = %s WHERE id = %s AND deleted_at IS NULL",
            (datetime.now(timezone.utc), item_id),
        )
    connection.commit()


def _safe_id(item_id: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F-]{32,36}", item_id or ""))


def _unique_slug(connection, base: str) -> str:
    slug = base
    n = 2
    while _one(connection, "SELECT 1 FROM kirovsvet_news WHERE slug = %s", (slug,)):
        slug = f"{base[:60]}-{n}"
        n += 1
    return slug
