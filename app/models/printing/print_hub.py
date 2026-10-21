"""Print Hub: этажи, кабинеты, принтеры, шлюзы печати, файлы и очередь заданий.

Сервер «Опоры» к принтерам не подключается. Задания забирает локальный шлюз
(print_gateway/) исходящим HTTPS-запросом и сам отправляет их на устройство.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel
from app.models.types import GUID, JSONType

if TYPE_CHECKING:
    from app.models.auth.user import User
    from app.models.files.attachment import Attachment


# —— Статусы заданий ——
JOB_QUEUED = "queued"
JOB_PREPARING = "preparing"
JOB_WAITING_GATEWAY = "waiting_for_gateway"
JOB_DISPATCHED = "dispatched"
JOB_PRINTING = "printing"
JOB_COMPLETED = "completed"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"
# CUPS принял задание, но итог подтвердить не удалось (история очищена, нет ответа).
# Не ошибка печати: лист мог выйти. Повтор — только явно, с подтверждением.
JOB_UNCONFIRMED = "unconfirmed"

JOB_STATUSES = (
    JOB_PREPARING,
    JOB_QUEUED,
    JOB_WAITING_GATEWAY,
    JOB_DISPATCHED,
    JOB_PRINTING,
    JOB_COMPLETED,
    JOB_FAILED,
    JOB_CANCELLED,
    JOB_UNCONFIRMED,
)
JOB_ACTIVE = (JOB_PREPARING, JOB_QUEUED, JOB_WAITING_GATEWAY, JOB_DISPATCHED, JOB_PRINTING)
JOB_FINAL = (JOB_COMPLETED, JOB_FAILED, JOB_CANCELLED, JOB_UNCONFIRMED)
# До получения шлюзом задание можно безопасно отдать снова или отменить.
JOB_UNCLAIMED = (JOB_QUEUED, JOB_WAITING_GATEWAY)

# —— Источники заданий ——
SOURCE_UPLOAD = "upload"
SOURCE_DOCUMENT = "document"
SOURCE_TEST = "test"

# —— Типы подключения принтера ——
CONN_NETWORK_IPP = "network_ipp"
CONN_NETWORK_SOCKET = "network_socket"
CONN_USB = "usb"
CONN_SHARED = "shared"
CONNECTION_TYPES = (CONN_NETWORK_IPP, CONN_NETWORK_SOCKET, CONN_USB, CONN_SHARED)

# —— Файлы печати ——
FILE_UPLOADED = "uploaded"
FILE_CONVERTING = "converting"
FILE_READY = "ready"
FILE_FAILED = "failed"
FILE_DELETED = "deleted"
FILE_KIND_UPLOAD = "upload"
FILE_KIND_DERIVED = "derived"
DECISION_PENDING = "pending"
DECISION_SAVED = "saved"
DECISION_DELETED = "deleted"

# —— Команды шлюзу ——
CMD_PROBE = "probe"
CMD_DISCOVER = "discover"
CMD_LOGS = "logs"
CMD_JOB_STATUS = "job_status"
CMD_PENDING = "pending"
CMD_CLAIMED = "claimed"
CMD_DONE = "done"
CMD_FAILED = "failed"
CMD_EXPIRED = "expired"


class PrintFloor(BaseModel):
    """Этаж здания."""

    __tablename__ = "print_floors"
    __table_args__ = (
        Index(
            "uq_print_floors_name",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    rooms: Mapped[list[PrintRoom]] = relationship(
        "PrintRoom",
        primaryjoin="and_(PrintRoom.floor_id == PrintFloor.id, PrintRoom.deleted_at.is_(None))",
        order_by="(PrintRoom.sort_order, PrintRoom.name)",
        viewonly=True,
    )


class PrintRoom(BaseModel):
    """Кабинет на этаже."""

    __tablename__ = "print_rooms"
    __table_args__ = (
        Index("ix_print_rooms_floor_id", "floor_id"),
        Index(
            "uq_print_rooms_floor_name",
            "floor_id",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    floor_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("print_floors.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    floor: Mapped[PrintFloor] = relationship("PrintFloor", foreign_keys=[floor_id])


class PrintGateway(BaseModel):
    """Локальный узел печати в офисе. Секреты хранятся только в виде SHA-256."""

    __tablename__ = "print_gateways"
    __table_args__ = (
        Index("ix_print_gateways_registration_token_hash", "registration_token_hash", unique=True),
        Index("ix_print_gateways_last_seen_at", "last_seen_at"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    secret_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    registration_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    registration_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(120), nullable=True)
    backends: Mapped[list | None] = mapped_column(JSONType(), nullable=True)
    reported_queues: Mapped[list | None] = mapped_column(JSONType(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Что шлюз сообщает о себе: последний успешный обмен с «Опорой», последняя ошибка
    # обмена (этап, HTTP-код, время), последнее успешное обращение к CUPS и ошибка CUPS.
    diagnostics: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None


class Printer(BaseModel):
    """Принтер в каталоге «Опоры». Удаление мягкое — история заданий остаётся."""

    __tablename__ = "printers"
    __table_args__ = (
        Index("ix_printers_room_id", "room_id"),
        Index("ix_printers_gateway_id", "gateway_id"),
        Index("ix_printers_connection_key", "connection_key"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    room_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("print_rooms.id", ondelete="SET NULL"), nullable=True
    )
    gateway_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("print_gateways.id", ondelete="SET NULL"), nullable=True
    )
    connection_type: Mapped[str] = mapped_column(String(30), nullable=False)
    host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resource_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    use_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cups_queue: Mapped[str | None] = mapped_column(String(255), nullable=True)
    connection_key: Mapped[str] = mapped_column(String(600), nullable=False)
    is_color: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    duplex: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    paper_sizes: Mapped[list | None] = mapped_column(JSONType(), nullable=True)
    detected: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_state: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_state_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Результаты последней «Проверки подключения»: список проверок шлюза со статусами и временем.
    diagnostics: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)

    room: Mapped[PrintRoom | None] = relationship("PrintRoom", foreign_keys=[room_id])
    gateway: Mapped[PrintGateway | None] = relationship("PrintGateway", foreign_keys=[gateway_id])


class PrintFile(BaseModel):
    """Файл для печати: загрузка пользователя или PDF, полученный из документа CRM.

    Исходник загрузки и подготовленный PDF лежат в UPLOAD_FOLDER/print/…
    Документ CRM (Attachment) здесь не копируется — хранится только ссылка.
    """

    __tablename__ = "print_files"
    __table_args__ = (
        Index("ix_print_files_owner_id", "owner_id"),
        Index("ix_print_files_status", "status"),
        Index("ix_print_files_expires_at", "expires_at"),
        Index("ix_print_files_source_attachment_id", "source_attachment_id"),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default=FILE_KIND_UPLOAD)
    source_attachment_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True
    )
    original_name: Mapped[str] = mapped_column(String(500), nullable=False)
    original_storage_key: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    original_mime: Mapped[str] = mapped_column(String(150), nullable=False)
    original_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    pdf_storage_key: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    pdf_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=FILE_UPLOADED)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    convert_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    saved_attachment_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True
    )

    owner: Mapped[User] = relationship("User", foreign_keys=[owner_id])
    source_attachment: Mapped[Attachment | None] = relationship("Attachment", foreign_keys=[source_attachment_id])


class PrintJob(BaseModel):
    """Задание печати. Хранится в БД до финального статуса и после него (история)."""

    __tablename__ = "print_jobs"
    __table_args__ = (
        Index("ix_print_jobs_status", "status"),
        Index("ix_print_jobs_owner_id", "owner_id"),
        Index("ix_print_jobs_printer_id", "printer_id"),
        Index("ix_print_jobs_gateway_status", "gateway_id", "status"),
        Index(
            "uq_print_jobs_owner_idempotency",
            "owner_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    printer_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("printers.id", ondelete="RESTRICT"), nullable=False
    )
    gateway_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("print_gateways.id", ondelete="SET NULL"), nullable=True
    )
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("print_files.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(20), nullable=False, default=SOURCE_UPLOAD)
    source_attachment_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    options: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)
    copies: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=JOB_QUEUED)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_of_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("print_jobs.id", ondelete="SET NULL"), nullable=True
    )
    lease_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    printing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_job_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Состояние задания в CUPS отдельно от статуса в «Опоре»:
    # queued | held | processing | stopped | completed | failed | cancelled | unknown.
    external_state: Mapped[str | None] = mapped_column(String(30), nullable=True)
    external_state_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_message: Mapped[str | None] = mapped_column(String(500), nullable=True)

    owner: Mapped[User] = relationship("User", foreign_keys=[owner_id])
    printer: Mapped[Printer] = relationship("Printer", foreign_keys=[printer_id])
    gateway: Mapped[PrintGateway | None] = relationship("PrintGateway", foreign_keys=[gateway_id])
    file: Mapped[PrintFile | None] = relationship("PrintFile", foreign_keys=[file_id])


class PrintJobEvent(BaseModel):
    """История задания: смены статусов и сообщения шлюза."""

    __tablename__ = "print_job_events"
    __table_args__ = (Index("ix_print_job_events_job_id", "job_id"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    message: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    actor: Mapped[str] = mapped_column(String(20), nullable=False, default="system")


class PrintGatewayCommand(BaseModel):
    """Служебная команда шлюзу: проверить принтер или прислать список очередей."""

    __tablename__ = "print_gateway_commands"
    __table_args__ = (
        Index("ix_print_gateway_commands_gateway_status", "gateway_id", "status"),
        Index("ix_print_gateway_commands_printer_id", "printer_id"),
    )

    gateway_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("print_gateways.id", ondelete="CASCADE"), nullable=False
    )
    printer_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("printers.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=CMD_PENDING)
    payload: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSONType(), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
