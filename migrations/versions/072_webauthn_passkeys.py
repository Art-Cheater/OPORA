"""Passkey: режим входа и учётные данные WebAuthn.

Revision ID: 072_webauthn_passkeys
Revises: 071_kirovsvet_visits

Существующие пользователи получают auth_mode=password.
Колонки пароля не удаляются.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID, JSONType

revision = "072_webauthn_passkeys"
down_revision = "071_kirovsvet_visits"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    if table not in _tables():
        return set()
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "auth_mode" not in _columns("users"):
        op.add_column(
            "users",
            sa.Column(
                "auth_mode",
                sa.String(length=32),
                nullable=False,
                server_default="password",
            ),
        )
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("users")}
    if "ix_users_auth_mode" not in indexes:
        op.create_index("ix_users_auth_mode", "users", ["auth_mode"])
    if bind.dialect.name == "postgresql":
        op.execute(
            "ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_auth_mode"
        )
        op.create_check_constraint(
            "ck_users_auth_mode",
            "users",
            "auth_mode IN ('password', 'password_or_passkey', 'passkey_only')",
        )

    if "user_webauthn_credentials" not in _tables():
        op.create_table(
            "user_webauthn_credentials",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID()),
            sa.Column("updated_by", GUID()),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
            sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("credential_id", sa.String(length=512), nullable=False),
            sa.Column("public_key", sa.LargeBinary(), nullable=False),
            sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("name", sa.String(length=80), nullable=False, server_default="Рабочий компьютер"),
            sa.Column("transports", JSONType(), nullable=True),
            sa.Column("aaguid", sa.String(length=36), nullable=True),
            sa.Column("attachment", sa.String(length=32), nullable=True),
            sa.Column("backup_eligible", sa.Boolean(), nullable=True),
            sa.Column("backup_state", sa.Boolean(), nullable=True),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_user_webauthn_credentials_user_id",
            "user_webauthn_credentials",
            ["user_id"],
        )
        op.create_index(
            "uq_user_webauthn_credentials_credential_id",
            "user_webauthn_credentials",
            ["credential_id"],
            unique=True,
        )

    if "webauthn_recovery_tokens" not in _tables():
        op.create_table(
            "webauthn_recovery_tokens",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID()),
            sa.Column("updated_by", GUID()),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
            sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_webauthn_recovery_tokens_user_id", "webauthn_recovery_tokens", ["user_id"])
        op.create_index(
            "uq_webauthn_recovery_tokens_token_hash",
            "webauthn_recovery_tokens",
            ["token_hash"],
            unique=True,
        )

    if "webauthn_challenges" not in _tables():
        op.create_table(
            "webauthn_challenges",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", GUID()),
            sa.Column("updated_by", GUID()),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
            sa.Column("purpose", sa.String(length=32), nullable=False),
            sa.Column("challenge", sa.LargeBinary(), nullable=True),
            sa.Column("session_hash", sa.String(length=64), nullable=False),
            sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column(
                "recovery_token_id",
                GUID(),
                sa.ForeignKey("webauthn_recovery_tokens.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_webauthn_challenges_session_purpose",
            "webauthn_challenges",
            ["session_hash", "purpose"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables()
    if "webauthn_challenges" in tables:
        op.drop_index("ix_webauthn_challenges_session_purpose", table_name="webauthn_challenges")
        op.drop_table("webauthn_challenges")
    if "webauthn_recovery_tokens" in tables:
        op.drop_index("uq_webauthn_recovery_tokens_token_hash", table_name="webauthn_recovery_tokens")
        op.drop_index("ix_webauthn_recovery_tokens_user_id", table_name="webauthn_recovery_tokens")
        op.drop_table("webauthn_recovery_tokens")
    if "user_webauthn_credentials" in tables:
        op.drop_index("uq_user_webauthn_credentials_credential_id", table_name="user_webauthn_credentials")
        op.drop_index("ix_user_webauthn_credentials_user_id", table_name="user_webauthn_credentials")
        op.drop_table("user_webauthn_credentials")
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_auth_mode")
    user_indexes = {item["name"] for item in sa.inspect(bind).get_indexes("users")}
    if "ix_users_auth_mode" in user_indexes:
        op.drop_index("ix_users_auth_mode", table_name="users")
    if "auth_mode" in _columns("users"):
        op.drop_column("users", "auth_mode")
