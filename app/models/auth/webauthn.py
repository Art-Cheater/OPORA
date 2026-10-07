"""WebAuthn credentials, one-time challenges and recovery enrollment.

Private keys, Windows PIN and biometric data are never stored. The credential
public key is the COSE key returned by the authenticator and checked by the
WebAuthn library.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.types import GUID, JSONType

if TYPE_CHECKING:
    from app.models.auth.user import User


class UserWebAuthnCredential(BaseModel):
    """Публичный ключ Passkey. Закрытый ключ остаётся на устройстве."""

    __tablename__ = "user_webauthn_credentials"
    __table_args__ = (
        Index("ix_user_webauthn_credentials_user_id", "user_id"),
        Index("uq_user_webauthn_credentials_credential_id", "credential_id", unique=True),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    credential_id: Mapped[str] = mapped_column(String(512), nullable=False)
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(80), nullable=False, default="Рабочий компьютер")
    transports: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    aaguid: Mapped[str | None] = mapped_column(String(36), nullable=True)
    attachment: Mapped[str | None] = mapped_column(String(32), nullable=True)
    backup_eligible: Mapped[bool | None] = mapped_column(nullable=True)
    backup_state: Mapped[bool | None] = mapped_column(nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(
        "User",
        back_populates="webauthn_credentials",
        foreign_keys=[user_id],
    )

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None or self.deleted_at is not None

    @property
    def kind_label(self) -> str:
        if self.attachment == "cross-platform":
            return "Ключ безопасности"
        if self.attachment == "platform":
            return "Этот компьютер"
        return "Passkey"

    @property
    def status_label(self) -> str:
        return "Отозван" if self.is_revoked else "Активен"

    def __repr__(self) -> str:
        return f"<UserWebAuthnCredential {self.name}>"


class WebAuthnRecoveryToken(BaseModel):
    """Одноразовый код регистрации нового Passkey. В базе только хеш."""

    __tablename__ = "webauthn_recovery_tokens"
    __table_args__ = (
        Index("ix_webauthn_recovery_tokens_user_id", "user_id"),
        Index("uq_webauthn_recovery_tokens_token_hash", "token_hash", unique=True),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


class WebAuthnChallenge(BaseModel):
    """Одноразовый challenge церемонии. После использования значение стирается."""

    __tablename__ = "webauthn_challenges"
    __table_args__ = (
        Index("ix_webauthn_challenges_session_purpose", "session_hash", "purpose"),
    )

    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    challenge: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    session_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    recovery_token_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(),
        ForeignKey("webauthn_recovery_tokens.id", ondelete="CASCADE"),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<WebAuthnChallenge {self.purpose}>"
