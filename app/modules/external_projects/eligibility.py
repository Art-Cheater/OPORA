"""Кто может быть согласующим по проекту сторонней организации."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models.auth.user import User

MODULE_CODE = "external_projects"

# ФИО целиком: фамилия, имя, отчество. Сравнение по словам, без регистра.
NAMED_APPROVERS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("рубцов", "максим", "викторович"), "Рубцов Максим Викторович"),
    (("щинова", "марина", "анатольевна"), "Щинова Марина Анатольевна"),
)


def _tokens(full_name: str | None) -> set[str]:
    text = (full_name or "").lower().replace("ё", "е")
    return set(re.findall(r"[a-zа-я]+", text))


def is_named_approver(full_name: str | None) -> bool:
    tokens = _tokens(full_name)
    return any(set(parts) <= tokens for parts, _label in NAMED_APPROVERS)


def missing_named_approver_labels(users: Iterable[User]) -> list[str]:
    people = list(users)
    missing: list[str] = []
    for parts, label in NAMED_APPROVERS:
        if not any(set(parts) <= _tokens(user.full_name) for user in people):
            missing.append(label)
    return missing


def is_master(user: User) -> bool:
    position = user.position_ref
    if (
        position is not None
        and position.deleted_at is None
        and position.is_active
        and position.code == "master"
    ):
        return True
    return user.has_role("master")


def is_eligible_approver(user: User) -> bool:
    if user.deleted_at is not None or not user.is_active or user.is_blocked:
        return False
    return is_master(user) or is_named_approver(user.full_name)


def user_can_view_external_projects(user) -> bool:
    if not getattr(user, "is_authenticated", False):
        return False
    if user.has_permission(f"{MODULE_CODE}.view"):
        return True
    return is_named_approver(getattr(user, "full_name", None))


def list_approver_choices(extra_ids: Iterable[uuid.UUID] | None = None) -> list[User]:
    """Мастера, именные согласующие и уже назначенные люди.

    Сравнение ФИО делается в Python: SQLite LOWER/LIKE не меняет регистр кириллицы.
    """
    users = list(
        db.session.scalars(
            select(User)
            .options(selectinload(User.position_ref))
            .where(
                User.active_filter(),
                User.is_active.is_(True),
                User.is_blocked.is_(False),
            )
        )
    )
    by_id = {user.id: user for user in users if is_eligible_approver(user)}
    extras = [item for item in (extra_ids or []) if item not in by_id]
    if extras:
        for user in db.session.scalars(
            select(User).options(selectinload(User.position_ref)).where(User.id.in_(extras))
        ):
            by_id[user.id] = user
    return sorted(by_id.values(), key=lambda item: (item.full_name or "").lower())
