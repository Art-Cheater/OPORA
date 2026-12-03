"""Print Hub: этажи, кабинеты, шлюзы печати, принтеры, файлы и очередь заданий.

Только новые таблицы; существующие не меняются.

Revision ID: 081_print_hub
Revises: 080_defect_completion
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.models.types import GUID, JSONType

revision = "081_print_hub"
down_revision = "080_defect_completion"
branch_labels = None
depends_on = None

_ACTIVE = sa.text("deleted_at IS NULL")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _base_columns() -> list:
    return [
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_by", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def _base_indexes(table: str) -> None:
    op.create_index(f"ix_{table}_created_at", table, ["created_at"])
    op.create_index(f"ix_{table}_deleted_at", table, ["deleted_at"])


def upgrade() -> None:
    tables = _tables()

    if "print_floors" not in tables:
        op.create_table(
            "print_floors",
            *_base_columns(),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
        _base_indexes("print_floors")
        op.create_index(
            "uq_print_floors_name", "print_floors", ["name"], unique=True,
            postgresql_where=_ACTIVE, sqlite_where=_ACTIVE,
        )

    if "print_rooms" not in tables:
        op.create_table(
            "print_rooms",
            *_base_columns(),
            sa.Column("floor_id", GUID(), sa.ForeignKey("print_floors.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
        _base_indexes("print_rooms")
        op.create_index("ix_print_rooms_floor_id", "print_rooms", ["floor_id"])
        op.create_index(
            "uq_print_rooms_floor_name", "print_rooms", ["floor_id", "name"], unique=True,
            postgresql_where=_ACTIVE, sqlite_where=_ACTIVE,
        )

    if "print_gateways" not in tables:
        op.create_table(
            "print_gateways",
            *_base_columns(),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("secret_hash", sa.String(length=128), nullable=True),
            sa.Column("registration_token_hash", sa.String(length=128), nullable=True),
            sa.Column("registration_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("registered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_ip", sa.String(length=64), nullable=True),
            sa.Column("agent_version", sa.String(length=50), nullable=True),
            sa.Column("hostname", sa.String(length=255), nullable=True),
            sa.Column("platform", sa.String(length=120), nullable=True),
            sa.Column("backends", JSONType(), nullable=True),
            sa.Column("reported_queues", JSONType(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
        )
        _base_indexes("print_gateways")
        op.create_index(
            "ix_print_gateways_registration_token_hash", "print_gateways",
            ["registration_token_hash"], unique=True,
        )
        op.create_index("ix_print_gateways_last_seen_at", "print_gateways", ["last_seen_at"])

    if "printers" not in tables:
        op.create_table(
            "printers",
            *_base_columns(),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("manufacturer", sa.String(length=120), nullable=True),
            sa.Column("model", sa.String(length=200), nullable=True),
            sa.Column("room_id", GUID(), sa.ForeignKey("print_rooms.id", ondelete="SET NULL"), nullable=True),
            sa.Column("gateway_id", GUID(), sa.ForeignKey("print_gateways.id", ondelete="SET NULL"), nullable=True),
            sa.Column("connection_type", sa.String(length=30), nullable=False),
            sa.Column("host", sa.String(length=255), nullable=True),
            sa.Column("port", sa.Integer(), nullable=True),
            sa.Column("resource_path", sa.String(length=255), nullable=True),
            sa.Column("use_tls", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("cups_queue", sa.String(length=255), nullable=True),
            sa.Column("connection_key", sa.String(length=600), nullable=False),
            sa.Column("is_color", sa.Boolean(), nullable=True),
            sa.Column("duplex", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("paper_sizes", JSONType(), nullable=True),
            sa.Column("detected", JSONType(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_check_ok", sa.Boolean(), nullable=True),
            sa.Column("last_state", sa.String(length=40), nullable=True),
            sa.Column("last_state_message", sa.String(length=500), nullable=True),
        )
        _base_indexes("printers")
        op.create_index("ix_printers_room_id", "printers", ["room_id"])
        op.create_index("ix_printers_gateway_id", "printers", ["gateway_id"])
        op.create_index("ix_printers_connection_key", "printers", ["connection_key"])

    if "print_files" not in tables:
        op.create_table(
            "print_files",
            *_base_columns(),
            sa.Column("owner_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("kind", sa.String(length=20), nullable=False, server_default="upload"),
            sa.Column(
                "source_attachment_id", GUID(),
                sa.ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True,
            ),
            sa.Column("original_name", sa.String(length=500), nullable=False),
            sa.Column("original_storage_key", sa.String(length=1000), nullable=True),
            sa.Column("original_mime", sa.String(length=150), nullable=False),
            sa.Column("original_size", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("pdf_storage_key", sa.String(length=1000), nullable=True),
            sa.Column("pdf_size", sa.BigInteger(), nullable=True),
            sa.Column("pdf_sha256", sa.String(length=64), nullable=True),
            sa.Column("pages", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="uploaded"),
            sa.Column("error", sa.String(length=500), nullable=True),
            sa.Column("convert_started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision", sa.String(length=20), nullable=True),
            sa.Column(
                "saved_attachment_id", GUID(),
                sa.ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True,
            ),
        )
        _base_indexes("print_files")
        op.create_index("ix_print_files_owner_id", "print_files", ["owner_id"])
        op.create_index("ix_print_files_status", "print_files", ["status"])
        op.create_index("ix_print_files_expires_at", "print_files", ["expires_at"])
        op.create_index("ix_print_files_source_attachment_id", "print_files", ["source_attachment_id"])

    if "print_jobs" not in tables:
        op.create_table(
            "print_jobs",
            *_base_columns(),
            sa.Column("owner_id", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("printer_id", GUID(), sa.ForeignKey("printers.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("gateway_id", GUID(), sa.ForeignKey("print_gateways.id", ondelete="SET NULL"), nullable=True),
            sa.Column("file_id", GUID(), sa.ForeignKey("print_files.id", ondelete="SET NULL"), nullable=True),
            sa.Column("source", sa.String(length=20), nullable=False, server_default="upload"),
            sa.Column(
                "source_attachment_id", GUID(),
                sa.ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True,
            ),
            sa.Column("title", sa.String(length=500), nullable=False, server_default=""),
            sa.Column("options", JSONType(), nullable=True),
            sa.Column("copies", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("pages", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="queued"),
            sa.Column("error", sa.String(length=1000), nullable=True),
            sa.Column("error_code", sa.String(length=50), nullable=True),
            sa.Column("idempotency_key", sa.String(length=64), nullable=True),
            sa.Column("retry_of_id", GUID(), sa.ForeignKey("print_jobs.id", ondelete="SET NULL"), nullable=True),
            sa.Column("lease_token_hash", sa.String(length=64), nullable=True),
            sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("printing_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("external_job_id", sa.String(length=100), nullable=True),
        )
        _base_indexes("print_jobs")
        op.create_index("ix_print_jobs_status", "print_jobs", ["status"])
        op.create_index("ix_print_jobs_owner_id", "print_jobs", ["owner_id"])
        op.create_index("ix_print_jobs_printer_id", "print_jobs", ["printer_id"])
        op.create_index("ix_print_jobs_gateway_status", "print_jobs", ["gateway_id", "status"])
        op.create_index(
            "uq_print_jobs_owner_idempotency", "print_jobs", ["owner_id", "idempotency_key"], unique=True,
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
        )

    if "print_job_events" not in tables:
        op.create_table(
            "print_job_events",
            *_base_columns(),
            sa.Column("job_id", GUID(), sa.ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(length=30), nullable=False),
            sa.Column("message", sa.String(length=1000), nullable=False, server_default=""),
            sa.Column("actor", sa.String(length=20), nullable=False, server_default="system"),
        )
        _base_indexes("print_job_events")
        op.create_index("ix_print_job_events_job_id", "print_job_events", ["job_id"])

    if "print_gateway_commands" not in tables:
        op.create_table(
            "print_gateway_commands",
            *_base_columns(),
            sa.Column("gateway_id", GUID(), sa.ForeignKey("print_gateways.id", ondelete="CASCADE"), nullable=False),
            sa.Column("printer_id", GUID(), sa.ForeignKey("printers.id", ondelete="CASCADE"), nullable=True),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("payload", JSONType(), nullable=True),
            sa.Column("result", JSONType(), nullable=True),
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        _base_indexes("print_gateway_commands")
        op.create_index(
            "ix_print_gateway_commands_gateway_status", "print_gateway_commands", ["gateway_id", "status"]
        )
        op.create_index("ix_print_gateway_commands_printer_id", "print_gateway_commands", ["printer_id"])


def downgrade() -> None:
    tables = _tables()
    for table in (
        "print_gateway_commands",
        "print_job_events",
        "print_jobs",
        "print_files",
        "printers",
        "print_gateways",
        "print_rooms",
        "print_floors",
    ):
        if table in tables:
            op.drop_table(table)
