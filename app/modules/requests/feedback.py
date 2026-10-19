"""Текст обратной связи заявителю после выполнения заявки."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
_DASHES = set("-–—−_")


def ru_days(count: int) -> str:
    n = abs(int(count))
    tail = n % 100
    if 11 <= tail <= 14:
        word = "дней"
    elif n % 10 == 1:
        word = "день"
    elif 2 <= n % 10 <= 4:
        word = "дня"
    else:
        word = "дней"
    return f"{n} {word}"


def _local_date(value: datetime | None):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=MOSCOW)
    return value.astimezone(MOSCOW).date()


def format_date(value: datetime | None) -> str:
    day = _local_date(value)
    if day is None:
        return "—"
    return day.strftime("%d.%m.%Y")


def days_between(received_at: datetime | None, completion_at: datetime | None) -> str:
    start = _local_date(received_at)
    end = _local_date(completion_at)
    if start is None or end is None:
        count = 1
    else:
        count = (end - start).days
        if count < 1:
            count = 1
    return ru_days(count)


def greeting(name: str | None) -> str:
    cleaned = " ".join((name or "").split())
    compact = cleaned.replace(" ", "")
    if not cleaned or all(ch in _DASHES for ch in compact):
        return "Здравствуйте!"
    return f"Здравствуйте, {cleaned}!"


def feedback_message(
    name: str | None,
    number: str | None,
    address: str | None,
    received_at: datetime | None,
    completion_at: datetime | None,
) -> str:
    who = greeting(name)
    num = " ".join((number or "").split()) or "—"
    place = " ".join((address or "").split()) or "—"
    when = format_date(completion_at)
    days = days_between(received_at, completion_at)
    return (
        f"{who} Ваша заявка {num} по адресу {place} выполнена {when} "
        f"(за {days}) в полном объёме. Будем благодарны за отзыв на картах и вашу рекомендацию другим."
    )


def applicant_phone(value: str | None) -> str:
    text = " ".join((value or "").split())
    if not text or text in {"—", "-", "–", "−"}:
        return ""
    return text


def is_completed(req) -> bool:
    status = getattr(req, "status", None)
    return getattr(status, "code", None) == "completed"


def feedback_allowed(user, req) -> bool:
    return bool(
        getattr(user, "is_admin", False)
        and is_completed(req)
        and applicant_phone(getattr(req, "phone", None))
    )


def feedback_draft(req) -> str:
    return feedback_message(
        getattr(req, "applicant_name", None),
        getattr(req, "number", None),
        getattr(req, "address", None),
        getattr(req, "received_at", None),
        getattr(req, "completion_at", None),
    )
