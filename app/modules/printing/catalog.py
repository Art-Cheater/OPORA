"""Этажи, кабинеты и принтеры Print Hub."""

from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache

from flask import current_app
from sqlalchemy import func, select

from app.core.audit_service import AuditService
from app.core.exceptions import NotFoundError, ValidationError
from app.extensions import db
from app.models.base import as_utc_aware, format_local_dt, utcnow
from app.models.enums import AuditAction, EntityType
from app.models.printing.print_hub import (
    CMD_PENDING,
    CMD_PROBE,
    CONN_NETWORK_IPP,
    CONN_NETWORK_SOCKET,
    CONN_SHARED,
    CONN_USB,
    CONNECTION_TYPES,
    JOB_ACTIVE,
    PrintFloor,
    PrintGateway,
    PrintGatewayCommand,
    Printer,
    PrintJob,
    PrintRoom,
)

CONNECTION_LABELS = {
    CONN_NETWORK_IPP: "Сетевой (IPP)",
    CONN_NETWORK_SOCKET: "Сетевой (порт 9100)",
    CONN_USB: "USB у компьютера со шлюзом",
    CONN_SHARED: "Общий через компьютер",
}
CONNECTION_HINTS = {
    CONN_NETWORK_IPP: "Принтер в локальной сети с поддержкой IPP. Шлюз печатает на него напрямую.",
    CONN_NETWORK_SOCKET: (
        "Принтер слушает порт 9100 (AppSocket/JetDirect). Нужна очередь CUPS с драйвером "
        "на компьютере шлюза — открытый порт сам по себе не гарантирует печать."
    ),
    CONN_USB: "Принтер подключён по USB к компьютеру, где работает шлюз, и добавлен в CUPS.",
    CONN_SHARED: "Принтер расшарен с другого компьютера (SMB/LPD) и добавлен в CUPS на компьютере шлюза.",
}
# Какие поля нужны для типа подключения.
NEEDS_HOST = {CONN_NETWORK_IPP, CONN_NETWORK_SOCKET}
NEEDS_QUEUE = {CONN_NETWORK_SOCKET, CONN_USB, CONN_SHARED}
DEFAULT_PORTS = {CONN_NETWORK_IPP: 631, CONN_NETWORK_SOCKET: 9100}

PAPER_SIZES = ("A4", "A3", "A5", "Letter", "Legal")
GATEWAY_ONLINE_SECONDS = 90
CHECK_FRESH_MINUTES = 15

_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]{0,200}$")
_QUEUE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,127}$")


def _clean(value) -> str:
    return str(value or "").strip()


def _parse_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


_DIGITS_AND_DOTS = re.compile(r"^[0-9.]+$")
DEFAULT_PRINTER_NETWORKS = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,20.0.0.0/8,fc00::/7,fe80::/10"


@lru_cache(maxsize=8)
def _parse_networks(spec: str) -> tuple:
    networks = []
    for chunk in str(spec or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk:
            networks.append(ipaddress.ip_network(chunk, strict=False))
    return tuple(networks)


def printer_networks() -> tuple:
    """Сети, где разрешено размещать принтеры (PRINT_ALLOWED_NETWORKS)."""
    try:
        spec = current_app.config.get("PRINT_ALLOWED_NETWORKS") or DEFAULT_PRINTER_NETWORKS
    except RuntimeError:  # вне контекста приложения
        spec = DEFAULT_PRINTER_NETWORKS
    return _parse_networks(spec)


def printer_networks_label() -> str:
    return ", ".join(str(net) for net in printer_networks() if net.version == 4)


def validate_printer_ip(raw: str) -> str:
    """IP принтера: корректный адрес, не служебный и из разрешённых сетей Print Hub."""
    text = _clean(raw).strip("[]")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError as exc:
        raise ValidationError(f"«{text}» — некорректный IP-адрес.") from exc
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise ValidationError("Этот адрес нельзя использовать для принтера.")
    if not any(ip in net for net in printer_networks()):
        raise ValidationError(f"Адрес {ip} не входит в разрешённые сети принтеров: {printer_networks_label()}.")
    return str(ip)


def validate_printer_host(raw: str) -> str:
    """IP из разрешённых сетей или имя хоста — без схемы, порта и путей.

    Сервер к принтеру не подключается. Имя хоста шлюз перед каждым подключением
    разрешает сам и проверяет, что все его адреса входят в те же сети.
    """
    host = _clean(raw).strip("[]")
    if not host:
        raise ValidationError("Укажите IP-адрес или сетевое имя принтера.")
    if _DIGITS_AND_DOTS.match(host) or ":" in host:
        return validate_printer_ip(host)  # похоже на IP — только строгий разбор, без «имён» вида 999.1.1.1
    if not _HOSTNAME_RE.match(host) or host.lower() == "localhost":
        raise ValidationError("Адрес принтера: только IP или имя хоста, без http://, порта и пути.")
    return host.lower()


@dataclass(frozen=True)
class Availability:
    code: str  # ready | busy | stopped | unknown | unavailable | no_gateway | gateway_offline | unchecked | disabled
    label: str
    tone: str  # ok | warn | bad | muted
    detail: str = ""


GATEWAY_OFFLINE_SECONDS = 5 * 60


def gateway_online(gateway: PrintGateway | None) -> bool:
    if gateway is None or gateway.deleted_at is not None or gateway.revoked_at is not None:
        return False
    seen = as_utc_aware(gateway.last_seen_at)
    return bool(seen and utcnow() - seen <= timedelta(seconds=GATEWAY_ONLINE_SECONDS))


def gateway_status(gateway: PrintGateway | None) -> Availability:
    """online / unknown / offline. Короткая тишина — «нет данных», а не «отключён»."""
    if gateway is None or gateway.deleted_at is not None:
        return Availability("none", "Шлюз не выбран", "muted")
    if gateway.revoked_at is not None:
        return Availability("revoked", "Отозван", "muted")
    seen = as_utc_aware(gateway.last_seen_at)
    if seen is None:
        return Availability("unknown", "Ещё не подключался", "warn", "Нет данных о связи")
    age = utcnow() - seen
    when = format_local_dt(gateway.last_seen_at, "%d.%m %H:%M:%S")
    if age <= timedelta(seconds=GATEWAY_ONLINE_SECONDS):
        return Availability("online", "На связи", "ok", f"Последний контакт {when}")
    minutes = int(age.total_seconds() // 60)
    if age <= timedelta(seconds=GATEWAY_OFFLINE_SECONDS):
        return Availability("unknown", f"Нет связи {max(minutes, 1)} мин", "warn", f"Последний контакт {when}")
    return Availability("offline", "Не на связи", "bad", f"Последний контакт {when}")


QUEUE_STATE_LABELS = {
    "idle": ("ready", "Готов", "ok"),
    "printing": ("busy", "Печатает", "warn"),
    "processing": ("busy", "Печатает", "warn"),
    "pending": ("pending", "Есть задания в очереди", "warn"),
    "stopped": ("stopped", "Очередь CUPS остановлена", "bad"),
    "unavailable": ("unavailable", "Недоступен", "bad"),
}


def printer_availability(printer: Printer) -> Availability:
    """Честный статус: «Готов» только по свежей проверке через работающий шлюз.

    «Скрыт из каталога» — это видимость для сотрудников, а не связь с принтером.
    """
    if not printer.is_active:
        underlying = _connection_availability(printer)
        return Availability("disabled", "Скрыт из каталога", "muted", f"Сотрудники его не видят · {underlying.label}")
    return _connection_availability(printer)


def _connection_availability(printer: Printer) -> Availability:
    gateway = printer.gateway
    if gateway is None or gateway.deleted_at is not None or gateway.revoked_at is not None:
        return Availability("no_gateway", "Нет шлюза", "bad", "Привяжите принтер к подключённому шлюзу")
    link = gateway_status(gateway)
    if link.code == "offline":
        return Availability("gateway_offline", "Шлюз не на связи", "bad", f"{gateway.name} · {link.detail}")
    if link.code == "unknown":
        return Availability("gateway_unknown", "Нет данных от шлюза", "warn", f"{gateway.name} · {link.detail}")
    checked = as_utc_aware(printer.last_check_at)
    if checked is None:
        return Availability("unchecked", "Не проверен", "muted", "Нажмите «Проверить подключение»")
    when = format_local_dt(printer.last_check_at, "%d.%m %H:%M")
    if printer.last_check_ok is None:
        return Availability("unknown", "Не удалось проверить", "muted", printer.last_state_message or f"Проверка {when}")
    if printer.last_check_ok is False:
        return Availability("unavailable", "Недоступен", "bad", printer.last_state_message or f"Проверка {when}")
    if utcnow() - checked > timedelta(minutes=CHECK_FRESH_MINUTES):
        return Availability("stale", "Давно не проверялся", "muted", f"Последняя проверка {when}")
    code, label, tone = QUEUE_STATE_LABELS.get(printer.last_state or "unknown", ("unknown", "Состояние неизвестно", "muted"))
    return Availability(code, label, tone, printer.last_state_message or f"Проверен {when}")


def printer_location(printer: Printer) -> str:
    room = printer.room
    if room is None or room.deleted_at is not None:
        return "Расположение не указано"
    floor = room.floor
    return f"{floor.name}, {room.name}" if floor else room.name


class LocationService:
    @staticmethod
    def floors() -> list[PrintFloor]:
        return list(
            db.session.scalars(
                select(PrintFloor).where(PrintFloor.active_filter()).order_by(PrintFloor.sort_order, PrintFloor.name)
            )
        )

    @staticmethod
    def rooms() -> list[PrintRoom]:
        return list(
            db.session.scalars(
                select(PrintRoom)
                .join(PrintFloor, PrintFloor.id == PrintRoom.floor_id)
                .where(PrintRoom.active_filter(), PrintFloor.active_filter())
                .order_by(PrintFloor.sort_order, PrintFloor.name, PrintRoom.sort_order, PrintRoom.name)
            )
        )

    @staticmethod
    def get_floor(floor_id) -> PrintFloor:
        floor = db.session.get(PrintFloor, _parse_uuid(floor_id)) if _parse_uuid(floor_id) else None
        if floor is None or floor.deleted_at is not None:
            raise NotFoundError("Этаж не найден.")
        return floor

    @staticmethod
    def get_room(room_id) -> PrintRoom:
        room = db.session.get(PrintRoom, _parse_uuid(room_id)) if _parse_uuid(room_id) else None
        if room is None or room.deleted_at is not None:
            raise NotFoundError("Кабинет не найден.")
        return room

    @classmethod
    def save_floor(cls, user_id: uuid.UUID, name: str, sort_order=None, floor_id=None) -> PrintFloor:
        name = _clean(name)[:100]
        if not name:
            raise ValidationError("Название этажа обязательно.")
        floor = cls.get_floor(floor_id) if floor_id else PrintFloor(created_by=user_id)
        clash = db.session.scalar(
            select(PrintFloor).where(
                func.lower(PrintFloor.name) == name.lower(), PrintFloor.active_filter(), PrintFloor.id != floor.id
            )
        )
        if clash is not None:
            raise ValidationError(f"Этаж «{name}» уже есть.")
        floor.name = name
        floor.sort_order = _int_or(sort_order, floor.sort_order or 0)
        floor.updated_by = user_id
        db.session.add(floor)
        db.session.flush()
        _audit(user_id, AuditAction.UPDATE if floor_id else AuditAction.CREATE, floor.id, f"Этаж печати: {name}")
        db.session.commit()
        return floor

    @classmethod
    def save_room(cls, user_id: uuid.UUID, floor_id, name: str, sort_order=None, room_id=None) -> PrintRoom:
        name = _clean(name)[:100]
        if not name:
            raise ValidationError("Название кабинета обязательно.")
        floor = cls.get_floor(floor_id)
        room = cls.get_room(room_id) if room_id else PrintRoom(created_by=user_id)
        clash = db.session.scalar(
            select(PrintRoom).where(
                PrintRoom.floor_id == floor.id,
                func.lower(PrintRoom.name) == name.lower(),
                PrintRoom.active_filter(),
                PrintRoom.id != room.id,
            )
        )
        if clash is not None:
            raise ValidationError(f"Кабинет «{name}» на этаже «{floor.name}» уже есть.")
        room.floor_id = floor.id
        room.name = name
        room.sort_order = _int_or(sort_order, room.sort_order or 0)
        room.updated_by = user_id
        db.session.add(room)
        db.session.flush()
        _audit(user_id, AuditAction.UPDATE if room_id else AuditAction.CREATE, room.id, f"Кабинет печати: {floor.name}, {name}")
        db.session.commit()
        return room

    @classmethod
    def delete_floor(cls, user_id: uuid.UUID, floor_id) -> None:
        floor = cls.get_floor(floor_id)
        if floor.rooms:
            raise ValidationError("Сначала удалите или перенесите кабинеты этого этажа.")
        floor.soft_delete(deleted_by=user_id)
        _audit(user_id, AuditAction.SOFT_DELETE, floor.id, f"Удалён этаж печати: {floor.name}")
        db.session.commit()

    @classmethod
    def delete_room(cls, user_id: uuid.UUID, room_id) -> None:
        room = cls.get_room(room_id)
        busy = db.session.scalar(
            select(func.count(Printer.id)).where(Printer.room_id == room.id, Printer.active_filter())
        )
        if busy:
            raise ValidationError("В кабинете есть принтеры — сначала перенесите их.")
        room.soft_delete(deleted_by=user_id)
        _audit(user_id, AuditAction.SOFT_DELETE, room.id, f"Удалён кабинет печати: {room.name}")
        db.session.commit()


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _audit(user_id, action: AuditAction, entity_id, description: str, entity_type=EntityType.PRINT_LOCATION) -> None:
    AuditService.log(
        user_id=user_id,
        action=action.value,
        entity_type=entity_type.value,
        entity_id=entity_id,
        description=description,
    )


def _bool(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "on", "yes", "да"}


def _tri(value) -> bool | None:
    raw = str(value or "").strip().lower()
    if raw in {"1", "true", "on", "yes", "color"}:
        return True
    if raw in {"0", "false", "off", "no", "mono"}:
        return False
    return None


class PrinterService:
    @staticmethod
    def list(*, include_inactive: bool = True) -> list[Printer]:
        stmt = select(Printer).where(Printer.active_filter())
        if not include_inactive:
            stmt = stmt.where(Printer.is_active.is_(True))
        return list(db.session.scalars(stmt.order_by(Printer.name)))

    @staticmethod
    def get(printer_id, *, include_deleted: bool = False) -> Printer:
        pid = _parse_uuid(printer_id)
        printer = db.session.get(Printer, pid) if pid else None
        if printer is None or (printer.deleted_at is not None and not include_deleted):
            raise NotFoundError("Принтер не найден.")
        return printer

    @staticmethod
    def connection_key(data: dict) -> str:
        ctype = data["connection_type"]
        if ctype == CONN_NETWORK_IPP:
            return f"ipp:{data['host']}:{data['port']}{data.get('resource_path') or '/ipp/print'}"
        if ctype == CONN_NETWORK_SOCKET:
            return f"socket:{data['host']}:{data['port']}"
        return f"cups:{data.get('gateway_id') or '-'}:{data['cups_queue']}"

    @classmethod
    def clean(cls, form) -> dict:
        """Проверка формы принтера. Поля, не нужные типу подключения, обнуляются."""
        ctype = _clean(form.get("connection_type"))
        if ctype not in CONNECTION_TYPES:
            raise ValidationError("Выберите тип подключения.")
        name = _clean(form.get("name"))[:200]
        if not name:
            raise ValidationError("Название принтера обязательно.")
        data: dict = {
            "name": name,
            "manufacturer": _clean(form.get("manufacturer"))[:120] or None,
            "model": _clean(form.get("model"))[:200] or None,
            "connection_type": ctype,
            "host": None,
            "port": None,
            "resource_path": None,
            "use_tls": False,
            "cups_queue": None,
            "note": _clean(form.get("note"))[:2000] or None,
            "is_color": _tri(form.get("is_color")),
            "duplex": _bool(form.get("duplex")),
            "is_active": _bool(form.get("is_active")),
        }
        sizes = form.getlist("paper_sizes") if hasattr(form, "getlist") else form.get("paper_sizes") or []
        if isinstance(sizes, str):
            sizes = [sizes]
        data["paper_sizes"] = [s for s in PAPER_SIZES if s in set(sizes)] or ["A4"]

        room_id = _parse_uuid(form.get("room_id"))
        data["room_id"] = LocationService.get_room(room_id).id if room_id else None

        gateway_id = _parse_uuid(form.get("gateway_id"))
        if gateway_id:
            gateway = db.session.get(PrintGateway, gateway_id)
            if gateway is None or gateway.deleted_at is not None or gateway.revoked_at is not None:
                raise ValidationError("Шлюз не найден или отозван.")
        data["gateway_id"] = gateway_id

        if ctype in NEEDS_HOST:
            data["host"] = validate_printer_host(form.get("host"))
            port = _int_or(form.get("port") or DEFAULT_PORTS[ctype], 0)
            if not 1 <= port <= 65535:
                raise ValidationError("Порт должен быть числом от 1 до 65535.")
            data["port"] = port
        if ctype == CONN_NETWORK_IPP:
            path = _clean(form.get("resource_path")) or "/ipp/print"
            if not _PATH_RE.match(path) or ".." in path:
                raise ValidationError("Путь IPP: например /ipp/print, без пробелов и спецсимволов.")
            data["resource_path"] = path
            data["use_tls"] = _bool(form.get("use_tls"))
        queue = _clean(form.get("cups_queue"))
        if ctype in NEEDS_QUEUE or (ctype == CONN_NETWORK_IPP and queue):
            if not queue:
                raise ValidationError("Укажите имя очереди CUPS на компьютере шлюза.")
            if not _QUEUE_RE.match(queue):
                raise ValidationError("Имя очереди CUPS: латиница, цифры, точка, дефис и подчёркивание.")
            data["cups_queue"] = queue
        if ctype in NEEDS_QUEUE and not gateway_id:
            raise ValidationError("Для этого типа подключения выберите шлюз — очередь живёт на его компьютере.")
        data["connection_key"] = cls.connection_key(data)
        return data

    @staticmethod
    def duplicates(data: dict, exclude_id: uuid.UUID | None = None) -> list[Printer]:
        stmt = select(Printer).where(Printer.connection_key == data["connection_key"], Printer.active_filter())
        if exclude_id:
            stmt = stmt.where(Printer.id != exclude_id)
        return list(db.session.scalars(stmt))

    @classmethod
    def save(cls, user_id: uuid.UUID, form, printer_id=None, *, allow_duplicate: bool = False) -> Printer:
        data = cls.clean(form)
        printer = cls.get(printer_id) if printer_id else Printer(created_by=user_id)
        dupes = cls.duplicates(data, exclude_id=printer.id if printer_id else None)
        if dupes and not allow_duplicate:
            names = ", ".join(f"«{p.name}»" for p in dupes[:3])
            raise DuplicatePrinterError(
                f"Это подключение уже используется: {names}. Если это действительно другое устройство, "
                "подтвердите сохранение."
            )
        before = cls.snapshot(printer) if printer_id else None
        endpoint_changed = bool(printer_id) and printer.connection_key != data["connection_key"]
        for key, value in data.items():
            setattr(printer, key, value)
        if endpoint_changed:
            # Старая проверка относится к другому адресу — не показываем её как текущую.
            printer.last_check_at = None
            printer.last_check_ok = None
            printer.last_state = None
            printer.last_state_message = None
        printer.updated_by = user_id
        db.session.add(printer)
        db.session.flush()
        AuditService.log(
            user_id=user_id,
            action=(AuditAction.UPDATE if printer_id else AuditAction.CREATE).value,
            entity_type=EntityType.PRINTER.value,
            entity_id=printer.id,
            description=f"Принтер «{printer.name}» {'изменён' if printer_id else 'добавлен'}",
            old_values=before,
            new_values=cls.snapshot(printer),
        )
        db.session.commit()
        return printer

    @staticmethod
    def snapshot(printer: Printer) -> dict:
        return {
            "name": printer.name,
            "connection_type": printer.connection_type,
            "host": printer.host,
            "port": printer.port,
            "resource_path": printer.resource_path,
            "cups_queue": printer.cups_queue,
            "gateway_id": str(printer.gateway_id) if printer.gateway_id else None,
            "room_id": str(printer.room_id) if printer.room_id else None,
            "is_color": printer.is_color,
            "duplex": printer.duplex,
            "paper_sizes": printer.paper_sizes,
            "is_active": printer.is_active,
        }

    @classmethod
    def set_active(cls, user_id: uuid.UUID, printer_id, active: bool) -> Printer:
        printer = cls.get(printer_id)
        printer.is_active = bool(active)
        printer.updated_by = user_id
        AuditService.log(
            user_id=user_id,
            action=AuditAction.UPDATE.value,
            entity_type=EntityType.PRINTER.value,
            entity_id=printer.id,
            description=f"Принтер «{printer.name}» {'включён' if active else 'отключён'} в каталоге",
        )
        db.session.commit()
        return printer

    @classmethod
    def delete(cls, user_id: uuid.UUID, printer_id) -> None:
        """Мягкое удаление: история заданий и аудит сохраняются."""
        printer = cls.get(printer_id)
        active_jobs = db.session.scalar(
            select(func.count(PrintJob.id)).where(PrintJob.printer_id == printer.id, PrintJob.status.in_(JOB_ACTIVE))
        )
        if active_jobs:
            raise ValidationError("У принтера есть незавершённые задания — дождитесь их или отмените.")
        printer.is_active = False
        printer.soft_delete(deleted_by=user_id)
        AuditService.log(
            user_id=user_id,
            action=AuditAction.SOFT_DELETE.value,
            entity_type=EntityType.PRINTER.value,
            entity_id=printer.id,
            description=f"Принтер «{printer.name}» удалён из каталога",
        )
        db.session.commit()

    @classmethod
    def request_probe(cls, user_id: uuid.UUID, printer_id) -> PrintGatewayCommand:
        """Проверку выполняет шлюз — сервер в офисную сеть не ходит."""
        printer = cls.get(printer_id)
        if printer.gateway is None or printer.gateway.revoked_at is not None or printer.gateway.deleted_at is not None:
            raise ValidationError("Принтер не привязан к шлюзу — проверить его некому.")
        if not gateway_online(printer.gateway):
            raise ValidationError(
                f"Шлюз «{printer.gateway.name}» не на связи. Проверьте, что программа шлюза запущена "
                "на офисном компьютере и у него есть интернет."
            )
        existing = db.session.scalar(
            select(PrintGatewayCommand).where(
                PrintGatewayCommand.printer_id == printer.id,
                PrintGatewayCommand.kind == CMD_PROBE,
                PrintGatewayCommand.status == CMD_PENDING,
            )
        )
        if existing is not None:
            return existing
        command = PrintGatewayCommand(
            gateway_id=printer.gateway_id,
            printer_id=printer.id,
            kind=CMD_PROBE,
            status=CMD_PENDING,
            payload={},
            created_by=user_id,
            updated_by=user_id,
        )
        db.session.add(command)
        db.session.commit()
        return command


class DuplicatePrinterError(ValidationError):
    """Подключение совпадает с уже существующим принтером."""
