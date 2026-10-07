"""Повторное подтверждение Passkey для опасных действий администратора.

Обычная работа после входа PIN не спрашивает. Подтверждение живёт несколько минут
и требуется только если у администратора уже есть Passkey.
"""

from __future__ import annotations

import time
import uuid

from flask import current_app, has_request_context, session

from app.core.exceptions import ValidationError
from app.models.auth.user import User

UNTIL_KEY = "webauthn_step_up_until"
USER_KEY = "webauthn_step_up_user"
STEP_UP_MESSAGE = (
    "Подтвердите действие своим Passkey. Нажмите «Подтвердить своим Passkey» и повторите."
)


class StepUpService:
    @staticmethod
    def flags(user: User) -> tuple[bool, bool]:
        """(нужно подтверждение, подтверждение ещё действует)."""
        from app.modules.auth.passkey_service import PasskeyService

        required = PasskeyService.active_count(user.id) > 0
        if not required:
            return False, True
        if not has_request_context():
            return True, False
        until = session.get(UNTIL_KEY)
        bound = session.get(USER_KEY)
        ready = (
            bound == str(user.id)
            and isinstance(until, (int, float))
            and time.time() < float(until)
        )
        return True, ready

    @staticmethod
    def require(user: User) -> None:
        _required, ready = StepUpService.flags(user)
        if not ready:
            raise ValidationError(STEP_UP_MESSAGE)

    @staticmethod
    def grant(user_id: uuid.UUID) -> None:
        session[USER_KEY] = str(user_id)
        session[UNTIL_KEY] = time.time() + int(current_app.config["WEBAUTHN_STEP_UP_TTL_SECONDS"])
        session.modified = True
