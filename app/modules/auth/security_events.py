"""Журнал событий безопасности. Пароли, challenge и коды восстановления не пишутся."""

from __future__ import annotations

import uuid

from flask import has_request_context, request

from app.core.audit_service import AuditService
from app.models.enums import EntityType


def log_security_event(
    *,
    event: str,
    success: bool,
    description: str,
    actor_id: uuid.UUID | None = None,
    target_user_id: uuid.UUID | None = None,
    reason: str | None = None,
    commit: bool = False,
) -> None:
    details: dict[str, object] = {
        "event": event,
        "success": bool(success),
        "target_user_id": str(target_user_id) if target_user_id else None,
        "actor_id": str(actor_id) if actor_id else None,
    }
    if reason:
        details["reason"] = reason[:80]
    user_agent = None
    if has_request_context():
        user_agent = (request.headers.get("User-Agent") or "")[:500] or None
    AuditService.log(
        user_id=actor_id if actor_id is not None else target_user_id,
        action=event,
        entity_type=EntityType.USER.value,
        entity_id=target_user_id,
        description=description,
        new_values=details,
        user_agent=user_agent,
        commit=commit,
    )
