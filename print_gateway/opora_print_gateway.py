#!/usr/bin/env python3
"""Шлюз печати «Опоры» (Print Gateway) — работает на офисном компьютере.

Только стандартная библиотека Python 3.9+. Сам обращается к «Опоре» по HTTPS
(исходящие запросы), входящие порты в офисе не нужны.

Команды:
  register --server https://opora.example --token oprreg_…   разовая регистрация
  run                                                         постоянная работа (systemd/Docker)
  probe --host 192.168.1.50 [--port 631] [--path /ipp/print]  проверить IPP-принтер вручную
  queues                                                      очереди CUPS этого компьютера

Печать:
  • сетевой IPP-принтер без очереди — напрямую по IPP (PDF), только адреса внутренней сети;
  • любая очередь CUPS (USB, общий принтер, сетевой с драйвером) — через `lp`.

Повторной печати после сбоя не бывает: перед отправкой на принтер шлюз пишет
отметку в журнал на диске. Если шлюз упал между отметкой и подтверждением, задание
помечается «неизвестно, напечатано ли» — повторить его может только человек.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import platform
import random
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.1.0"
LOG = logging.getLogger("opora-print-gateway")
DEFAULT_STATE_DIR = os.environ.get("OPORA_GATEWAY_STATE", "/var/lib/opora-print-gateway")
USER_AGENT = f"OporaPrintGateway/{VERSION}"
QUEUE_REPORT_EVERY = 300  # с
JOB_WATCH_TIMEOUT = 30 * 60  # с: дольше не следим за статусом задания на принтере
MAX_PDF_BYTES = 200 * 1024 * 1024
CUPS_TIMEOUT = 10  # с на один запрос к локальному CUPS
EVENTS_KEEP = 2000  # записей в events.jsonl (журнал для «Открыть логи»)
CUPS_ERROR_LOG = "/var/log/cups/error_log"  # фиксированный путь; из запроса не принимается
_SECRET_RE = re.compile(r"(oprgw_|oprreg_)[A-Za-z0-9_\-]+|(Bearer\s+)\S+|(\"secret\"\s*:\s*\")[^\"]*", re.I)


def redact(text) -> str:
    """Убирает из текста токены и секреты шлюза."""
    return _SECRET_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3) or "") + "***", str(text or ""))


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# ============================================================ состояние на диске
class State:
    """config.json (адрес «Опоры», id и секрет шлюза) и journal.json (задания в работе)."""

    def __init__(self, directory: str):
        self.dir = Path(directory)
        self.config_path = self.dir / "config.json"
        self.journal_path = self.dir / "journal.json"
        self.events_path = self.dir / "events.jsonl"

    def ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass

    def _write(self, path: Path, data: dict) -> None:
        self.ensure()
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def load_config(self) -> dict:
        if not self.config_path.exists():
            raise SystemExit(f"Шлюз не зарегистрирован: нет {self.config_path}. Выполните команду register.")
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def save_config(self, data: dict) -> None:
        self._write(self.config_path, data)

    def load_journal(self) -> dict:
        if not self.journal_path.exists():
            return {}
        try:
            return json.loads(self.journal_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOG.error("journal.json повреждён — сохраняю копию и начинаю новый")
            shutil.copy(self.journal_path, self.journal_path.with_suffix(".broken"))
            return {}

    def save_journal(self, journal: dict) -> None:
        self._write(self.journal_path, journal)


# ============================================================ HTTPS к «Опоре»
class ServerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class OporaClient:
    def __init__(self, server: str, gateway_id: str = "", secret: str = "", ca_file: str | None = None):
        parsed = urllib.parse.urlparse(server)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise SystemExit("Адрес «Опоры» должен начинаться с https:// (http разрешён только для localhost).")
        self.base = server.rstrip("/") + "/print/gateway/api"
        self.gateway_id = gateway_id
        self.secret = secret
        self.context = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()

    def _request(self, method: str, path: str, payload: dict | None = None, *, auth: bool = True, raw: bool = False):
        data = json.dumps(payload or {}).encode("utf-8") if method == "POST" else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", f"Bearer {self.gateway_id}.{self.secret}")
        try:
            with urllib.request.urlopen(req, timeout=60, context=self.context) as response:  # noqa: S310
                if raw:
                    return response
                body = response.read()
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read().decode("utf-8")).get("error") or exc.reason
            except Exception:  # noqa: BLE001
                message = str(exc.reason)
            raise ServerError(exc.code, message) from None
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise ServerError(0, "«Опора» вернула пустой или некорректный ответ")
        return data

    def register(self, token: str, info: dict) -> dict:
        return self._request("POST", "/register", {"registration_token": token, **info}, auth=False)

    def poll(self, info: dict) -> dict:
        return self._request("POST", "/poll", info)

    def ack(self, job_id: str, lease_token: str) -> dict:
        return self._request("POST", f"/jobs/{job_id}/ack", {"lease_token": lease_token})

    def status(
        self, job_id: str, status: str, message: str = "", external_job_id=None, code=None, external_state=None
    ) -> dict:
        body = {
            "status": status,
            "message": redact(message)[:900],
            "external_job_id": external_job_id,
            "code": code,
            "external_state": external_state,
        }
        return self._request("POST", f"/jobs/{job_id}/status", body)

    def command_result(self, command_id: str, ok: bool, result: dict) -> dict:
        return self._request("POST", f"/commands/{command_id}/result", {"ok": ok, "result": result})

    def download(self, job_id: str, dest: Path, expected_sha256: str | None) -> None:
        req = urllib.request.Request(f"{self.base}/jobs/{job_id}/file", method="GET")
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Authorization", f"Bearer {self.gateway_id}.{self.secret}")
        digest = hashlib.sha256()
        size = 0
        try:
            with urllib.request.urlopen(req, timeout=120, context=self.context) as response, dest.open("wb") as out:  # noqa: S310
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_PDF_BYTES:
                        raise ServerError(413, "Файл задания слишком большой.")
                    digest.update(chunk)
                    out.write(chunk)
        except urllib.error.HTTPError as exc:
            raise ServerError(exc.code, "Не удалось скачать файл задания.") from None
        if expected_sha256 and digest.hexdigest() != expected_sha256:
            raise ServerError(422, "Файл задания повреждён при передаче (контрольная сумма не совпала).")


# ============================================================ сеть принтеров
# Сети по умолчанию, если «Опора» ещё не прислала свой список (до первого опроса).
DEFAULT_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")


def resolve_internal(host: str, allowed_extra: list[str]) -> str:
    """IP принтера только из разрешённых сетей. Защита от подмены через DNS: проверяем
    все адреса, в которые разрешается имя, и подключаемся к проверенному адресу.

    Разрешённые сети = DEFAULT_NETWORKS + список «Опоры» (PRINT_ALLOWED_NETWORKS,
    приходит при опросе) + allowed_networks из config.json шлюза. Служебные адреса
    (loopback, multicast, 0.0.0.0, зарезервированные) запрещены всегда.
    """
    networks = [ipaddress.ip_network(net, strict=False) for net in (*DEFAULT_NETWORKS, *allowed_extra)]
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise PrintError(f"Имя «{host}» не найдено в сети офиса.", "dns") from exc
    addresses = sorted({info[4][0] for info in infos})
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise PrintError(f"Адрес {ip} служебный — подключение запрещено.", "address")
        if not any(ip in net for net in networks):
            raise PrintError(f"Адрес {ip} не входит в разрешённые сети принтеров — подключение запрещено.", "address")
    if not addresses:
        raise PrintError(f"Имя «{host}» не найдено в сети офиса.", "dns")
    return addresses[0]


class PrintError(Exception):
    def __init__(self, message: str, code: str = "printer"):
        super().__init__(message)
        self.code = code


# ============================================================ минимальный IPP-клиент
TAG_OPERATION, TAG_JOB, TAG_END, TAG_PRINTER = 0x01, 0x02, 0x03, 0x04
VT_INTEGER, VT_BOOLEAN, VT_ENUM, VT_RANGE = 0x21, 0x22, 0x23, 0x33
VT_TEXT, VT_NAME, VT_KEYWORD, VT_URI, VT_CHARSET, VT_LANG, VT_MIME = 0x41, 0x42, 0x44, 0x45, 0x47, 0x48, 0x49
OP_PRINT_JOB, OP_GET_JOB_ATTRS, OP_GET_PRINTER_ATTRS = 0x0002, 0x0009, 0x000B
PRINTER_STATES = {3: "idle", 4: "processing", 5: "stopped"}
JOB_COMPLETED, JOB_CANCELED, JOB_ABORTED = 9, 7, 8
MEDIA_IPP = {
    "A4": "iso_a4_210x297mm",
    "A3": "iso_a3_297x420mm",
    "A5": "iso_a5_148x210mm",
    "Letter": "na_letter_8.5x11in",
    "Legal": "na_legal_8.5x14in",
}


def _attr(tag: int, name: str, values: list) -> bytes:
    out = b""
    for index, value in enumerate(values):
        if tag in (VT_INTEGER, VT_ENUM):
            payload = struct.pack(">i", int(value))
        elif tag == VT_BOOLEAN:
            payload = b"\x01" if value else b"\x00"
        elif tag == VT_RANGE:
            payload = struct.pack(">ii", int(value[0]), int(value[1]))
        else:
            payload = str(value).encode("utf-8")
        key = name.encode("utf-8") if index == 0 else b""
        out += struct.pack(">BH", tag, len(key)) + key + struct.pack(">H", len(payload)) + payload
    return out


def encode_ipp(operation: int, request_id: int, operation_attrs: list, job_attrs: list | None = None) -> bytes:
    body = struct.pack(">BBHI", 1, 1, operation, request_id) + bytes([TAG_OPERATION])
    for tag, name, values in operation_attrs:
        body += _attr(tag, name, values)
    if job_attrs:
        body += bytes([TAG_JOB])
        for tag, name, values in job_attrs:
            body += _attr(tag, name, values)
    return body + bytes([TAG_END])


def decode_ipp(data: bytes) -> tuple[int, dict]:
    """(status-code, {имя: [значения]}) — атрибуты всех групп вперемешку."""
    if len(data) < 9:
        raise PrintError("Принтер прислал пустой ответ IPP.")
    status = struct.unpack(">H", data[2:4])[0]
    attrs: dict[str, list] = {}
    pos, last = 8, None
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == TAG_END:
            break
        if tag < 0x10:
            continue  # начало группы атрибутов
        name_len = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        name = data[pos:pos + name_len].decode("utf-8", "replace")
        pos += name_len
        value_len = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        raw = data[pos:pos + value_len]
        pos += value_len
        if tag in (VT_INTEGER, VT_ENUM) and value_len == 4:
            value = struct.unpack(">i", raw)[0]
        elif tag == VT_BOOLEAN:
            value = raw == b"\x01"
        elif tag == VT_RANGE and value_len == 8:
            value = struct.unpack(">ii", raw)
        elif tag in (0x34, 0x37, 0x4A):  # коллекции не разбираем
            value = None
        else:
            value = raw.decode("utf-8", "replace")
        if name:
            last = name
            attrs.setdefault(name, []).append(value)
        elif last and tag not in (0x37, 0x4A):
            attrs[last].append(value)
    return status, attrs


def decode_ipp_groups(data: bytes) -> tuple[int, list[tuple[int, dict]]]:
    """Как decode_ipp, но с разбивкой по группам (нужно для CUPS-Get-Printers: группа на очередь)."""
    if len(data) < 9:
        raise PrintError("CUPS прислал пустой ответ IPP.", "cups")
    status = struct.unpack(">H", data[2:4])[0]
    groups: list[tuple[int, dict]] = []
    current: dict | None = None
    pos, last = 8, None
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == TAG_END:
            break
        if tag < 0x10:
            current = {}
            groups.append((tag, current))
            continue
        name_len = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        name = data[pos:pos + name_len].decode("utf-8", "replace")
        pos += name_len
        value_len = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        raw = data[pos:pos + value_len]
        pos += value_len
        if tag in (VT_INTEGER, VT_ENUM) and value_len == 4:
            value = struct.unpack(">i", raw)[0]
        elif tag == VT_BOOLEAN:
            value = raw == b"\x01"
        elif tag == VT_RANGE and value_len == 8:
            value = struct.unpack(">ii", raw)
        elif tag in (0x34, 0x37, 0x4A):
            value = None
        else:
            value = raw.decode("utf-8", "replace")
        if current is None:
            current = {}
            groups.append((0, current))
        if name:
            last = name
            current.setdefault(name, []).append(value)
        elif last and tag not in (0x37, 0x4A):
            current.setdefault(last, []).append(value)
    return status, groups


class IppPrinter:
    def __init__(self, printer: dict, allowed_networks: list[str], insecure_tls: bool):
        self.host = printer["host"]
        self.port = int(printer.get("port") or 631)
        self.path = printer.get("resource_path") or "/ipp/print"
        self.tls = bool(printer.get("use_tls"))
        self.allowed = allowed_networks
        self.insecure_tls = insecure_tls
        self._request_id = random.randint(1, 1_000_000)

    @property
    def uri(self) -> str:
        return f"{'ipps' if self.tls else 'ipp'}://{self.host}:{self.port}{self.path}"

    def _send(self, body: bytes, timeout: int = 30) -> tuple[int, dict]:
        address = resolve_internal(self.host, self.allowed)
        if self.tls:
            context = ssl.create_default_context()
            if self.insecure_tls:
                # Только по явной настройке insecure_printer_tls: у многих принтеров
                # самоподписанный сертификат. Соединение при этом не выходит из офисной сети.
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(address, self.port, timeout=timeout, context=context)
        else:
            conn = http.client.HTTPConnection(address, self.port, timeout=timeout)
        try:
            conn.request(
                "POST",
                self.path,
                body=body,
                headers={"Content-Type": "application/ipp", "Host": f"{self.host}:{self.port}", "User-Agent": USER_AGENT},
            )
            response = conn.getresponse()
            payload = response.read()
            if response.status != 200:
                raise PrintError(f"Принтер ответил HTTP {response.status}.", "http")
            return decode_ipp(payload)
        except (OSError, http.client.HTTPException) as exc:
            raise PrintError(f"Нет связи с принтером {self.host}:{self.port} ({exc.__class__.__name__}).", "offline") from exc
        finally:
            conn.close()

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _base_attrs(self) -> list:
        return [
            (VT_CHARSET, "attributes-charset", ["utf-8"]),
            (VT_LANG, "attributes-natural-language", ["ru"]),
            (VT_URI, "printer-uri", [self.uri]),
        ]

    def attributes(self) -> dict:
        wanted = [
            "printer-state", "printer-state-reasons", "printer-state-message", "printer-make-and-model",
            "color-supported", "sides-supported", "media-supported", "document-format-supported",
            "printer-is-accepting-jobs",
        ]
        status, attrs = self._send(
            encode_ipp(OP_GET_PRINTER_ATTRS, self._next_id(), self._base_attrs() + [(VT_KEYWORD, "requested-attributes", wanted)])
        )
        if status >= 0x0100:
            raise PrintError(f"Принтер отклонил запрос состояния (IPP 0x{status:04x}).", "ipp")
        return attrs

    def probe(self) -> dict:
        attrs = self.attributes()
        state = PRINTER_STATES.get((attrs.get("printer-state") or [0])[0], "unknown")
        if attrs.get("printer-is-accepting-jobs") == [False]:
            state = "stopped"
        return {
            "reachable": True,
            "method": "ipp",
            "state": state,
            "state_message": (attrs.get("printer-state-message") or [""])[0],
            "state_reasons": attrs.get("printer-state-reasons") or [],
            "make_and_model": (attrs.get("printer-make-and-model") or [""])[0],
            "color_supported": (attrs.get("color-supported") or [None])[0],
            "sides_supported": attrs.get("sides-supported") or [],
            "media_supported": attrs.get("media-supported") or [],
            "document_formats": attrs.get("document-format-supported") or [],
        }

    def print_pdf(self, pdf: Path, title: str, options: dict) -> str:
        info = self.attributes()
        formats = info.get("document-format-supported") or []
        if formats and "application/pdf" not in formats:
            raise PrintError(
                "Принтер не принимает PDF напрямую. Добавьте его в CUPS с драйвером и укажите очередь в «Опоре».",
                "format",
            )
        operation = self._base_attrs() + [
            (VT_NAME, "requesting-user-name", ["opora"]),
            (VT_NAME, "job-name", [title[:200] or "opora"]),
            (VT_MIME, "document-format", ["application/pdf"]),
        ]
        job_attrs = [(VT_INTEGER, "copies", [int(options.get("copies") or 1)])]
        sides = options.get("sides") or "one-sided"
        if sides in (info.get("sides-supported") or [sides]):
            job_attrs.append((VT_KEYWORD, "sides", [sides]))
        media = MEDIA_IPP.get(options.get("media") or "")
        if media and media in (info.get("media-supported") or [media]):
            job_attrs.append((VT_KEYWORD, "media", [media]))
        ranges = parse_ranges(options.get("page_ranges"))
        if ranges:
            job_attrs.append((VT_RANGE, "page-ranges", ranges))
        body = encode_ipp(OP_PRINT_JOB, self._next_id(), operation, job_attrs) + pdf.read_bytes()
        status, attrs = self._send(body, timeout=180)
        if status >= 0x0100:
            raise PrintError(f"Принтер отклонил задание (IPP 0x{status:04x}).", "rejected")
        job_id = (attrs.get("job-id") or [None])[0]
        if job_id is None:
            raise PrintError("Принтер не вернул номер задания.", "ipp")
        return str(job_id)

    def job_state(self, job_id: str) -> tuple[str, str]:
        operation = self._base_attrs() + [
            (VT_INTEGER, "job-id", [int(job_id)]),
            (VT_NAME, "requesting-user-name", ["opora"]),
            (VT_KEYWORD, "requested-attributes", ["job-state", "job-state-message", "job-state-reasons"]),
        ]
        status, attrs = self._send(encode_ipp(OP_GET_JOB_ATTRS, self._next_id(), operation))
        if status >= 0x0100:
            return "unknown", ""
        state = (attrs.get("job-state") or [0])[0]
        message = (attrs.get("job-state-message") or [""])[0] or ", ".join(
            r for r in attrs.get("job-state-reasons") or [] if isinstance(r, str) and r != "none"
        )
        if state == JOB_COMPLETED:
            return "completed", message
        if state in (JOB_CANCELED, JOB_ABORTED):
            return "failed", message or "Принтер отменил задание."
        return "printing", message


def parse_ranges(raw) -> list:
    out = []
    for chunk in str(raw or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        a, _, b = chunk.partition("-")
        out.append((int(a), int(b or a)))
    return out


# ============================================================ CUPS (USB, общие, с драйвером)
QUEUE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,127}$")
OP_CUPS_GET_PRINTERS = 0x4002
IPP_NOT_FOUND = 0x0406
CUPS_SOCKETS = ("/run/cups/cups.sock", "/var/run/cups/cups.sock", "/private/var/run/cupsd")
# Состояния задания CUPS (RFC 8011, job-state)
CUPS_JOB_STATES = {3: "queued", 4: "held", 5: "processing", 6: "stopped", 7: "cancelled", 8: "failed", 9: "completed"}
# Окружение для команд CUPS: английский вывод, без зависимости от локали systemd.
CUPS_ENV = {"LC_ALL": "C", "LANG": "C", "PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")}


def cups_available() -> bool:
    return bool(shutil.which("lp") and shutil.which("lpstat"))


def _run(cmd: list[str], timeout: int = CUPS_TIMEOUT) -> str:
    """Команда CUPS с фиксированными аргументами: C-локаль, проверка кода выхода, тайм-аут → PrintError."""
    try:
        result = subprocess.run(  # noqa: S603 — фиксированный список аргументов, без shell
            cmd, capture_output=True, text=True, timeout=timeout, check=False, env={**os.environ, **CUPS_ENV}
        )
    except subprocess.TimeoutExpired as exc:
        raise PrintError(f"Команда «{' '.join(cmd[:2])}» не ответила за {timeout} с.", "timeout") from exc
    except OSError as exc:
        raise PrintError(f"Не удалось запустить «{cmd[0]}»: {exc.strerror}.", "cups") from exc
    if result.returncode != 0:
        raise PrintError((result.stderr or result.stdout or "ошибка CUPS").strip()[:300], "cups")
    return result.stdout


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: int):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


class LocalCups:
    """Локальный cupsd по IPP: машиночитаемые коды состояний и job-id, без разбора локализованного текста.

    Подключение — к фиксированному адресу (unix-сокет CUPS или localhost:631); адрес из
    «Опоры» и из браузера сюда не попадает.
    """

    def __init__(self, timeout: int = CUPS_TIMEOUT):
        self.timeout = timeout
        self._request_id = random.randint(1, 1_000_000)

    def _connection(self):
        custom = os.environ.get("CUPS_SERVER", "")
        if custom.startswith("/") and os.path.exists(custom):
            return _UnixHTTPConnection(custom, self.timeout)
        for path in CUPS_SOCKETS:
            if os.path.exists(path):
                return _UnixHTTPConnection(path, self.timeout)
        return http.client.HTTPConnection("localhost", 631, timeout=self.timeout)

    def _call(self, resource: str, body: bytes, timeout: int | None = None, groups: bool = False):
        conn = self._connection()
        if timeout:
            conn.timeout = timeout
        try:
            conn.connect()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            # Не подключились — запрос точно не ушёл в CUPS.
            raise PrintError(f"Нет связи с CUPS ({exc.__class__.__name__}).", "cups_unreachable") from exc
        try:
            conn.request("POST", resource, body=body, headers={"Content-Type": "application/ipp", "Host": "localhost"})
            response = conn.getresponse()
            payload = response.read()
        except TimeoutError as exc:
            raise PrintError(f"CUPS не ответил за {conn.timeout} с.", "timeout") from exc
        except (OSError, http.client.HTTPException) as exc:
            # Запрос мог дойти до CUPS — для отправки задания это «неизвестно», не «ошибка».
            raise PrintError(f"Связь с CUPS прервалась ({exc.__class__.__name__}).", "uncertain") from exc
        finally:
            conn.close()
        if response.status != 200:
            raise PrintError(f"CUPS ответил HTTP {response.status}.", "cups")
        return decode_ipp_groups(payload) if groups else decode_ipp(payload)

    def _base(self, uri: str) -> list:
        self._request_id += 1
        return [
            (VT_CHARSET, "attributes-charset", ["utf-8"]),
            (VT_LANG, "attributes-natural-language", ["en"]),
            (VT_URI, "printer-uri", [uri]),
            (VT_NAME, "requesting-user-name", [_local_user()]),
        ]

    @staticmethod
    def _printer_uri(queue: str) -> str:
        return f"ipp://localhost/printers/{queue}"

    def printers(self) -> list[dict]:
        wanted = [
            "printer-name", "printer-state", "printer-state-reasons", "printer-state-message",
            "printer-is-accepting-jobs", "queued-job-count", "device-uri",
        ]
        ops = [
            (VT_CHARSET, "attributes-charset", ["utf-8"]),
            (VT_LANG, "attributes-natural-language", ["en"]),
            (VT_KEYWORD, "requested-attributes", wanted),
        ]
        self._request_id += 1
        status, groups = self._call("/", encode_ipp(OP_CUPS_GET_PRINTERS, self._request_id, ops), groups=True)
        if status == IPP_NOT_FOUND:
            return []  # в CUPS нет ни одной очереди
        if status >= 0x0100:
            raise PrintError(f"CUPS отклонил запрос списка очередей (IPP 0x{status:04x}).", "cups")
        return [_printer_from_group(attrs) for tag, attrs in groups if tag == TAG_PRINTER and attrs.get("printer-name")]

    def printer(self, queue: str) -> dict | None:
        for item in self.printers():
            if item["name"] == queue:
                return item
        return None

    def print_job(self, queue: str, pdf: Path, title: str, options: dict) -> int:
        ops = self._base(self._printer_uri(queue)) + [
            (VT_NAME, "job-name", [title[:200] or "opora"]),
            (VT_MIME, "document-format", ["application/pdf"]),
        ]
        job_attrs = [(VT_INTEGER, "copies", [int(options.get("copies") or 1)])]
        if options.get("sides") in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
            job_attrs.append((VT_KEYWORD, "sides", [options["sides"]]))
        if options.get("media") in MEDIA_IPP:
            job_attrs.append((VT_KEYWORD, "media", [MEDIA_IPP[options["media"]]]))
        ranges = parse_ranges(options.get("page_ranges"))
        if ranges:
            job_attrs.append((VT_RANGE, "page-ranges", ranges))
        body = encode_ipp(OP_PRINT_JOB, self._request_id, ops, job_attrs) + pdf.read_bytes()
        status, attrs = self._call(f"/printers/{queue}", body, timeout=120)
        if status >= 0x0100:
            message = (attrs.get("status-message") or [""])[0]
            raise PrintError(f"CUPS не принял задание (IPP 0x{status:04x}) {message}".strip(), "rejected")
        job_id = (attrs.get("job-id") or [None])[0]
        if not isinstance(job_id, int):
            raise PrintError("CUPS принял запрос, но не вернул номер задания.", "cups")
        return job_id

    def job(self, queue: str, cups_job_id: int) -> dict | None:
        """Состояние задания. None — CUPS его уже не помнит (история очищена)."""
        ops = self._base(self._printer_uri(queue)) + [
            (VT_INTEGER, "job-id", [int(cups_job_id)]),
            (VT_KEYWORD, "requested-attributes", ["job-state", "job-state-reasons", "job-printer-state-message"]),
        ]
        status, attrs = self._call("/", encode_ipp(OP_GET_JOB_ATTRS, self._request_id, ops))
        if status == IPP_NOT_FOUND:
            return None
        if status >= 0x0100:
            raise PrintError(f"CUPS не отдал состояние задания (IPP 0x{status:04x}).", "cups")
        code = (attrs.get("job-state") or [0])[0]
        reasons = [r for r in attrs.get("job-state-reasons") or [] if isinstance(r, str) and r != "none"]
        return {
            "state": CUPS_JOB_STATES.get(code, "unknown"),
            "reasons": reasons,
            "message": (attrs.get("job-printer-state-message") or [""])[0] or "",
        }


def _local_user() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError):
        return os.environ.get("USER") or "opora"


def _printer_from_group(attrs: dict) -> dict:
    def first(key, default=None):
        values = attrs.get(key) or []
        return values[0] if values else default

    queued = first("queued-job-count", 0)
    device = str(first("device-uri", "") or "")
    return {
        "name": str(first("printer-name", "")),
        "state": PRINTER_STATES.get(first("printer-state", 0), "unknown"),
        "accepting": bool(first("printer-is-accepting-jobs", True)),
        "queued_jobs": queued if isinstance(queued, int) else 0,
        "message": str(first("printer-state-message", "") or ""),
        "reasons": [r for r in attrs.get("printer-state-reasons") or [] if isinstance(r, str) and r != "none"],
        "device": device.split(":", 1)[0] if ":" in device else "",
        "device_uri": device,
    }


def queue_state(info: dict) -> str:
    """Состояние очереди для «Опоры»: idle / printing / pending / stopped."""
    if info["state"] == "stopped" or not info["accepting"]:
        return "stopped"
    if info["state"] == "processing":
        return "printing"
    if info["queued_jobs"] > 0:
        return "pending"
    return "idle" if info["state"] == "idle" else "unknown"


def cups_queues() -> list[dict]:
    """Список очередей. Основной путь — IPP к cupsd; запасной — `lpstat -e` + `lpstat -p`.

    `lpstat -v` не используется: он запрашивает URI устройств, в том числе у временных
    (DNS-SD/driverless) направлений, и может ждать сеть десятки секунд.
    """
    try:
        return [
            {"name": q["name"], "state": queue_state(q), "device": q["device"]}
            for q in LocalCups().printers()
        ]
    except PrintError as exc:
        LOG.warning("CUPS по IPP недоступен (%s) — список очередей через lpstat", exc, extra={"stage": "cups"})
    if not cups_available():
        return []
    try:
        names = [line.strip() for line in _run(["lpstat", "-e"]).splitlines() if line.strip()]
        states = {}
        for line in _run(["lpstat", "-p"]).splitlines():
            m = re.match(r"printer (\S+) (?:is )?(\w+)", line)
            if m:
                states[m.group(1)] = {"idle": "idle", "now": "printing", "disabled": "stopped"}.get(m.group(2), "unknown")
        return [{"name": name, "state": states.get(name, "unknown"), "device": ""} for name in names]
    except PrintError as exc:
        LOG.warning("CUPS: не удалось получить очереди: %s", exc, extra={"stage": "cups"})
        return []


class CupsQueue:
    def __init__(self, queue: str, cups: LocalCups | None = None):
        if not QUEUE_RE.match(queue or ""):
            raise PrintError("Недопустимое имя очереди CUPS.", "config")
        self.queue = queue
        self.cups = cups or LocalCups()

    # —— состояние очереди ——
    def queue_info(self) -> dict:
        try:
            info = self.cups.printer(self.queue)
        except PrintError as exc:
            if not cups_available():
                raise
            LOG.warning("очередь %s: IPP к CUPS не ответил (%s), пробую lpstat", self.queue, exc, extra={"stage": "cups"})
            return self._queue_info_lpstat()
        if info is None:
            raise PrintError(f"Очереди «{self.queue}» нет в CUPS этого компьютера.", "queue_missing")
        return info

    def _queue_info_lpstat(self) -> dict:
        out = _run(["lpstat", "-p", self.queue, "-l"])
        first = out.splitlines()[0] if out else ""
        state = "stopped" if " disabled" in first else ("processing" if "now printing" in first else "idle")
        return {"name": self.queue, "state": state, "accepting": True, "queued_jobs": 0,
                "message": " ".join(line.strip() for line in out.splitlines()[1:3] if line.strip()), "device": "",
                "device_uri": ""}

    def probe(self) -> dict:
        info = self.queue_info()
        state = queue_state(info)
        return {"reachable": True, "method": "cups", "state": state, "state_message": info.get("message", "")[:300]}

    # —— печать ——
    def print_pdf(self, pdf: Path, title: str, options: dict) -> str:
        """Номер задания CUPS в виде «Очередь-N». Через IPP; если cupsd по IPP недоступен — `lp` в C-локали."""
        try:
            return f"{self.queue}-{self.cups.print_job(self.queue, pdf, title, options)}"
        except PrintError as exc:
            if exc.code != "cups_unreachable" or not cups_available():
                raise  # CUPS отказал, не ответил или связь оборвалась после отправки — не дублируем через lp
            LOG.warning("очередь %s: IPP к CUPS недоступен (%s) — отправка через lp", self.queue, exc, extra={"stage": "cups"})
        cmd = ["lp", "-d", self.queue, "-n", str(int(options.get("copies") or 1)), "-t", title[:200] or "opora"]
        sides = options.get("sides")
        if sides in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
            cmd += ["-o", f"sides={sides}"]
        if options.get("media") in MEDIA_IPP:
            cmd += ["-o", f"media={options['media']}"]
        if options.get("page_ranges") and re.match(r"^[0-9,-]+$", options["page_ranges"]):
            cmd += ["-o", f"page-ranges={options['page_ranges']}"]
        cmd += ["--", str(pdf)]
        return parse_lp_job_id(self.queue, _run(cmd, timeout=120))

    # —— судьба задания ——
    def job_status(self, external_id: str) -> dict:
        """{"state": queued|held|processing|stopped|completed|failed|cancelled|unknown, "message"}."""
        number = cups_job_number(external_id)
        if number is None:
            return {"state": "unknown", "message": "Номер задания CUPS не распознан."}
        try:
            job = self.cups.job(self.queue, number)
        except PrintError as exc:
            return self._job_status_lpstat(external_id, str(exc))
        if job is None:
            return {"state": "unknown", "message": "CUPS уже не хранит это задание в истории."}
        message = job["message"] or ", ".join(job["reasons"])
        if job["state"] in ("queued", "held", "stopped"):
            try:
                info = self.cups.printer(self.queue)
            except PrintError:
                info = None
            if info and queue_state(info) == "stopped":
                why = info.get("message") or ", ".join(info.get("reasons") or []) or "причина не указана"
                return {"state": "stopped", "message": f"Очередь CUPS остановлена: {why}"}
        return {"state": job["state"], "message": message}

    def _job_status_lpstat(self, external_id: str, why: str) -> dict:
        try:
            pending = _run(["lpstat", "-W", "not-completed", "-o", self.queue])
            if re.search(rf"^{re.escape(external_id)}\s", pending, re.M):
                return {"state": "queued", "message": ""}
            done = _run(["lpstat", "-W", "completed", "-o", self.queue])
            if re.search(rf"^{re.escape(external_id)}\s", done, re.M):
                return {"state": "completed", "message": ""}
        except PrintError as exc:
            return {"state": "unknown", "message": f"Статус не получен: {exc}"}
        return {"state": "unknown", "message": f"Статус не получен: {why}"}


def parse_lp_job_id(queue: str, output: str) -> str:
    """ID из вывода `lp`: ищем токен «Очередь-N», а не английскую фразу (вывод может быть локализован)."""
    m = re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(queue)}-(\d+)\b", output or "")
    if not m:
        raise PrintError("lp завершился успешно, но номер задания в ответе не найден.", "cups")
    return f"{queue}-{m.group(1)}"


def cups_job_number(external_id) -> int | None:
    m = re.search(r"-(\d+)$", str(external_id or "")) or re.fullmatch(r"(\d+)", str(external_id or ""))
    return int(m.group(1)) if m else None


# ============================================================ журнал событий шлюза
class EventLogHandler(logging.Handler):
    """Последние события шлюза в events.jsonl — их показывает «Открыть логи» в «Опоре»."""

    def __init__(self, path: Path, keep: int = EVENTS_KEEP):
        super().__init__(level=logging.INFO)
        self.path = path
        self.keep = keep
        self._count = None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(record.created)),
                "level": record.levelname,
                "source": "gateway",
                "stage": getattr(record, "stage", "") or "",
                "job": getattr(record, "job", "") or "",
                "cups_job": getattr(record, "cups_job", "") or "",
                "message": redact(record.getMessage())[:1000],
            }
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            if self._count is None:
                self._count = sum(1 for _ in self.path.open(encoding="utf-8"))
            self._count += 1
            if self._count > self.keep * 1.25:
                lines = self.path.read_text(encoding="utf-8").splitlines()[-self.keep:]
                self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                self._count = len(lines)
        except Exception:  # noqa: BLE001 — журнал не должен ронять шлюз
            pass


LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def read_gateway_events(path: Path, limit: int, levels: set[str]) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-5000:]:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("level") in levels:
            out.append(item)
    return out[-limit:]


_CUPS_LOG_RE = re.compile(r"^([DEIWC]) \[([^\]]+)\] (.*)$")
_CUPS_LEVEL = {"E": "ERROR", "C": "ERROR", "W": "WARNING", "I": "INFO", "D": "DEBUG"}


def read_cups_log(limit: int, levels: set[str], path: str = CUPS_ERROR_LOG) -> tuple[list[dict], str]:
    """Хвост error_log CUPS (не больше 512 КБ с конца). Путь фиксирован."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 512 * 1024))
            text = handle.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return [], "Файл журнала CUPS не найден."
    except PermissionError:
        return [], "Нет прав на чтение журнала CUPS. Добавьте пользователя шлюза в группу adm: sudo usermod -aG adm opora-print"
    out = []
    for line in text.splitlines():
        m = _CUPS_LOG_RE.match(line)
        if not m:
            continue
        level = _CUPS_LEVEL.get(m.group(1), "INFO")
        if level in levels:
            out.append({"ts": m.group(2), "level": level, "source": "cups", "stage": "cups", "job": "", "cups_job": "",
                        "message": redact(m.group(3))[:1000]})
    return out[-limit:], ""


def read_journal(limit: int, levels: set[str]) -> tuple[list[dict], str]:
    """journalctl сервиса шлюза (фиксированные аргументы). Нужна группа systemd-journal или adm."""
    if not shutil.which("journalctl"):
        return [], "journalctl недоступен."
    try:
        out = _run(["journalctl", "-u", "opora-print-gateway.service", "-n", str(int(limit)), "--no-pager", "-o", "json"], timeout=15)
    except PrintError as exc:
        return [], f"Журнал systemd недоступен: {exc}"
    priority = {"0": "ERROR", "1": "ERROR", "2": "ERROR", "3": "ERROR", "4": "WARNING", "5": "INFO", "6": "INFO", "7": "DEBUG"}
    items = []
    for line in out.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        level = priority.get(str(row.get("PRIORITY", "6")), "INFO")
        message = str(row.get("MESSAGE", ""))
        for name in LEVELS:  # уровень из нашего формата строки, если есть
            if f" {name} " in message[:40]:
                level = name
        if level in levels:
            ts = int(row.get("__REALTIME_TIMESTAMP", "0") or 0) / 1_000_000
            items.append({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts)), "level": level,
                          "source": "systemd", "stage": "", "job": "", "cups_job": "", "message": redact(message)[:1000]})
    return items[-limit:], ""


# ============================================================ основной цикл
FINAL_REPORTS = {"completed", "failed", "cancelled", "unconfirmed"}


class Gateway:
    def __init__(self, state: State, args):
        self.state = state
        cfg = state.load_config()
        self.client = OporaClient(cfg["server"], cfg["gateway_id"], cfg["secret"], cfg.get("ca_file"))
        self.local_networks = list(cfg.get("allowed_networks") or [])
        self.server_networks: list[str] = []
        self.insecure_printer_tls = bool(cfg.get("insecure_printer_tls", False))
        self.journal = state.load_journal()
        self.last_queue_report = 0.0
        self.last_error = ""
        self.interval = 5
        self.diag: dict = {}
        self.cups = LocalCups()

    @property
    def allowed_networks(self) -> list[str]:
        return self.local_networks + self.server_networks

    def set_server_networks(self, networks) -> None:
        clean = []
        for net in networks or []:
            try:
                clean.append(str(ipaddress.ip_network(str(net), strict=False)))
            except ValueError:
                LOG.warning("«Опора» прислала некорректную сеть %r — пропускаю", net)
        self.server_networks = clean

    def backend_for(self, printer: dict):
        if printer.get("cups_queue"):
            return CupsQueue(printer["cups_queue"], self.cups)
        if printer.get("connection_type") == "network_ipp" and printer.get("host"):
            return IppPrinter(printer, self.allowed_networks, self.insecure_printer_tls)
        raise PrintError("Для этого принтера нужна очередь CUPS — укажите её в «Опоре».", "config")

    # —— связь с «Опорой»: каждый вызов с этапом, ошибки фиксируются отдельно от печати ——
    def api(self, stage: str, func, *args, job: str = "", **kwargs):
        try:
            result = func(*args, **kwargs)
        except ServerError as exc:
            self._api_failed(stage, job, exc.status, str(exc))
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            self._api_failed(stage, job, 0, f"нет связи: {reason}")
            raise
        self.diag["api_ok_at"] = now_iso()
        return result

    def _api_failed(self, stage: str, job: str, status: int, message: str) -> None:
        self.diag["api_error"] = {"at": now_iso(), "stage": stage, "status": status, "message": redact(message)[:300], "job": job}
        self.last_error = f"{status or ''} {message} (этап: {stage})".strip()
        LOG.warning("«Опора»: %s — этап %s%s", message, stage, f", задание {job}" if job else "",
                    extra={"stage": stage, "job": job})

    def _cups_ok(self) -> None:
        self.diag["cups_ok_at"] = now_iso()

    def _cups_failed(self, message: str, stage: str = "cups") -> None:
        self.diag["cups_error"] = {"at": now_iso(), "stage": stage, "message": redact(message)[:300]}

    def info(self) -> dict:
        data = {
            "version": VERSION,
            "hostname": socket.gethostname(),
            "platform": f"{platform.system()} {platform.release()}",
            "backends": ["ipp"] + (["cups"] if cups_available() else []),
            "diag": dict(self.diag),
        }
        if time.time() - self.last_queue_report > QUEUE_REPORT_EVERY:
            data["queues"] = cups_queues()
            self.last_queue_report = time.time()
        if self.last_error:
            data["last_error"] = self.last_error
            self.last_error = ""
        return data

    def save(self) -> None:
        self.state.save_journal(self.journal)

    # —— восстановление после перезапуска ——
    def recover(self) -> None:
        for job_id, entry in list(self.journal.items()):
            if entry.get("phase") == "sending":
                # Не знаем, дошло ли задание до CUPS. Не печатаем снова — сообщаем человеку.
                entry.update(
                    phase="report",
                    report={
                        "status": "failed",
                        "code": "uncertain",
                        "message": "Шлюз перезапустился во время отправки в CUPS. Проверьте лоток — "
                        "если листа нет, повторите задание вручную.",
                    },
                )
        self.save()

    # —— отчёты: сначала журнал на диске, потом «Опора»; повтор до подтверждения ——
    def _queue_report(self, job_id: str, status: str, message: str = "", code=None, external_state=None) -> None:
        entry = self.journal.setdefault(job_id, {})
        report = {"status": status, "message": message, "code": code, "external_state": external_state}
        if status in FINAL_REPORTS or entry.get("phase") == "report":
            entry.update(phase="report", report=report)
        else:
            entry["outbox"] = report
        self.save()

    def flush_reports(self) -> None:
        for job_id, entry in list(self.journal.items()):
            pending = entry.get("report") if entry.get("phase") == "report" else entry.get("outbox")
            if not pending:
                continue
            try:
                self.api(
                    "status", self.client.status, job_id, pending["status"], pending.get("message", ""),
                    entry.get("external_id"), pending.get("code"), pending.get("external_state"), job=job_id,
                )
            except ServerError as exc:
                if exc.status in (404, 409):
                    LOG.warning("задание %s: «Опора» отклонила отчёт (%s) — убираю его", job_id, exc,
                                extra={"stage": "status", "job": job_id})
                else:
                    raise  # 502/0 — повторим на следующем круге, печать не повторяется
            if entry.get("phase") == "report":
                del self.journal[job_id]
            else:
                entry.pop("outbox", None)
                entry["reported_state"] = pending.get("external_state")
            self.save()

    # —— задания ——
    def handle_job(self, job: dict) -> None:
        job_id = job["id"]
        if job_id in self.journal:
            LOG.info("задание %s уже в журнале — повторно не печатаю", job_id, extra={"stage": "dispatch", "job": job_id})
            return
        try:
            self.api("ack", self.client.ack, job_id, job["lease_token"], job=job_id)
        except ServerError as exc:
            LOG.warning("задание %s: подтверждение отклонено (%s) — не печатаю", job_id, exc,
                        extra={"stage": "ack", "job": job_id})
            return
        LOG.info("задание %s получено и подтверждено", job_id, extra={"stage": "ack", "job": job_id})
        self.journal[job_id] = {"phase": "acked", "printer": job["printer"], "title": job.get("title", ""), "at": time.time()}
        self.save()
        tmp = Path(tempfile.mkstemp(prefix="opora-job-", suffix=".pdf")[1])
        try:
            try:
                self.api("download", self.client.download, job_id, tmp, (job.get("file") or {}).get("sha256"), job=job_id)
                backend = self.backend_for(job["printer"])
            except (ServerError, PrintError) as exc:
                self._finish(job_id, "failed", f"Задание не отправлено на принтер: {exc}", getattr(exc, "code", "download"))
                return
            # Отметка ДО отправки: если упадём здесь, повторной печати не будет.
            self.journal[job_id]["phase"] = "sending"
            self.save()
            try:
                external_id = backend.print_pdf(tmp, job.get("title", ""), job.get("options") or {})
            except PrintError as exc:
                if exc.code in ("timeout", "uncertain"):
                    # Ответа нет — CUPS мог задание и принять. Не повторяем, не называем ошибкой печати.
                    self._finish(job_id, "unconfirmed", f"CUPS не ответил при отправке ({exc}). Проверьте очередь — "
                                 "задание могло быть принято.", "timeout")
                else:
                    self._cups_failed(str(exc), "submit")
                    self._finish(job_id, "failed", f"CUPS не принял задание: {exc}", exc.code)
                return
            self._cups_ok()
            self.journal[job_id].update(phase="watching", external_id=external_id, sent_at=time.time())
            self.save()
            LOG.info("задание %s принято CUPS как %s", job_id, external_id,
                     extra={"stage": "submit", "job": job_id, "cups_job": external_id})
            self._queue_report(job_id, "printing", f"Принято CUPS, задание {external_id}", external_state="queued")
            try:
                self.flush_reports()
            except (ServerError, urllib.error.URLError, OSError, TimeoutError):
                pass  # отчёт уйдёт на следующем круге; печать уже сделана один раз
        finally:
            tmp.unlink(missing_ok=True)

    def _finish(self, job_id: str, status: str, message: str, code=None, external_state=None) -> None:
        self._queue_report(job_id, status, message, code, external_state)
        LOG.log(logging.WARNING if status in ("failed", "unconfirmed") else logging.INFO,
                "задание %s: %s — %s", job_id, status, message,
                extra={"stage": "result", "job": job_id, "cups_job": self.journal.get(job_id, {}).get("external_id", "")})
        try:
            self.flush_reports()
        except (ServerError, urllib.error.URLError, OSError, TimeoutError):
            pass  # итог сохранён в journal.json и уйдёт позже

    def check_job(self, job_id: str, entry: dict) -> dict:
        backend = self.backend_for(entry["printer"])
        if isinstance(backend, CupsQueue):
            result = backend.job_status(entry["external_id"])
        else:
            try:
                state, message = backend.job_state(entry["external_id"])
            except PrintError as exc:
                state, message = "unknown", str(exc)
            result = {"state": {"printing": "processing"}.get(state, state), "message": message}
        if result["state"] != "unknown":
            self._cups_ok()
        return result

    def watch_jobs(self) -> None:
        for job_id, entry in list(self.journal.items()):
            if entry.get("phase") != "watching":
                continue
            try:
                result = self.check_job(job_id, entry)
            except Exception as exc:  # noqa: BLE001 — сбой одного задания не останавливает остальные
                result = {"state": "unknown", "message": f"Ошибка проверки: {exc.__class__.__name__}"}
            state, message = result["state"], result.get("message", "")
            age = time.time() - entry.get("sent_at", time.time())
            if state == "completed":
                self._finish(job_id, "completed", message or "CUPS сообщил о завершении задания", external_state="completed")
            elif state == "failed":
                self._finish(job_id, "failed", message or "CUPS прервал задание", "printer", external_state="failed")
            elif state == "cancelled":
                self._finish(job_id, "cancelled", message or "Задание отменено в CUPS", external_state="cancelled")
            elif age > JOB_WATCH_TIMEOUT:
                self._finish(job_id, "unconfirmed",
                             f"CUPS принял задание {entry.get('external_id')}, но за 30 минут итог не подтверждён"
                             + (f": {message}" if message else "."), "watch_timeout", external_state=state)
            elif state != entry.get("reported_state") and not entry.get("outbox"):
                self._queue_report(job_id, "printing", message, external_state=state)

    # —— команды ——
    def handle_command(self, command: dict) -> None:
        kind = command.get("kind")
        try:
            if kind == "probe":
                result = self.diagnose(command.get("printer") or {})
                ok = result.pop("_ok")
            elif kind == "discover":
                result, ok = {"queues": cups_queues()}, True
            elif kind == "logs":
                result, ok = self.collect_logs(command.get("payload") or {}), True
            elif kind == "job_status":
                result, ok = self.refresh_job(command.get("payload") or {}), True
            else:
                result, ok = {"error": "Неизвестная команда."}, False
        except PrintError as exc:
            result, ok = {"reachable": False, "error": str(exc), "state": "unknown", "error_code": exc.code}, False
        except Exception as exc:  # noqa: BLE001
            LOG.exception("команда %s", kind, extra={"stage": "command"})
            result, ok = {"reachable": False, "error": f"Ошибка шлюза: {exc.__class__.__name__}", "state": "unknown"}, False
        self.api("command", self.client.command_result, command["id"], ok, result)

    def diagnose(self, printer: dict) -> dict:
        """Независимые проверки. Ничего не печатает и не меняет очереди."""
        checks = []

        def check(check_id: str, label: str, func):
            started = time.monotonic()
            try:
                status, message, data = func()
            except PrintError as exc:
                status = "timeout" if exc.code == "timeout" else ("unknown" if exc.code in ("cups_unknown",) else "error")
                message, data = str(exc), None
            except Exception as exc:  # noqa: BLE001
                status, message, data = "unknown", f"Не удалось определить: {exc.__class__.__name__}", None
            checks.append({"id": check_id, "label": label, "status": status, "message": redact(message)[:300],
                           "ms": int((time.monotonic() - started) * 1000)})
            return data

        check("gateway", "Шлюз", lambda: ("ok", f"Шлюз {socket.gethostname()} работает, версия {VERSION}", None))
        api_error = self.diag.get("api_error")
        check("crm_api", "Связь шлюза с «Опорой»", lambda: (
            "ok", "Команда получена из «Опоры» сейчас"
            + (f"; последняя ошибка обмена: {api_error['status'] or ''} {api_error['message']} в {api_error['at']}"
               f" (этап {api_error['stage']})" if api_error else ""), None))

        queues = check("cups", "Служба CUPS", lambda: (lambda qs: ("ok", f"CUPS отвечает, очередей: {len(qs)}", qs))(self.cups.printers()))
        if queues is not None:
            self._cups_ok()
        result = {"checks": checks, "method": "cups" if printer.get("cups_queue") else "ipp", "state": "unknown",
                  "reachable": False}
        queue = printer.get("cups_queue")
        queue_info = None
        if queue:
            def queue_check():
                if queues is None:
                    raise PrintError("Состояние очереди не получено: CUPS не ответил.", "cups_unknown")
                info = next((q for q in queues if q["name"] == queue), None)
                if info is None:
                    raise PrintError(f"Очереди «{queue}» нет в CUPS этого компьютера.", "queue_missing")
                state = queue_state(info)
                text = {"idle": "работает, ждёт задания", "printing": "печатает", "pending": f"в очереди заданий: {info['queued_jobs']}",
                        "stopped": "ОСТАНОВЛЕНА" + (f": {info['message']}" if info["message"] else " (причина не указана)")}.get(state, state)
                return ("error" if state == "stopped" else "ok"), f"Очередь {queue}: {text}", info
            queue_info = check("queue", "Очередь CUPS", queue_check)
            if queue_info is not None:
                result.update(state=queue_state(queue_info), state_message=queue_info.get("message", ""), reachable=True)

        def device_check():
            host, port = printer.get("host"), printer.get("port")
            uri = (queue_info or {}).get("device_uri", "")
            if not host and uri:
                parsed = urllib.parse.urlparse(uri)
                if parsed.scheme in ("ipp", "ipps", "socket", "http", "https", "lpd") and parsed.hostname:
                    host, port = parsed.hostname, parsed.port or {"socket": 9100, "lpd": 515}.get(parsed.scheme, 631)
            if not host:
                return "unknown", "Устройство подключено не по сети (USB/общий) — напрямую не проверяется.", None
            address = resolve_internal(host, self.allowed_networks)
            try:
                with socket.create_connection((address, int(port or 631)), timeout=5):
                    pass
            except TimeoutError as exc:
                raise PrintError(f"{host}:{port} не ответил за 5 с.", "timeout") from exc
            except OSError as exc:
                raise PrintError(f"{host}:{port} недоступен ({exc.strerror or exc.__class__.__name__}).", "offline") from exc
            if printer.get("connection_type") == "network_ipp" and not printer.get("cups_queue"):
                info = IppPrinter(printer, self.allowed_networks, self.insecure_printer_tls).probe()
                result.update({k: v for k, v in info.items() if k != "reachable"}, reachable=True)
                return "ok", f"Принтер отвечает по IPP: {info.get('make_and_model') or ''} ({info.get('state')})", None
            return "ok", f"Принтер отвечает на {host}:{port} (порт открыт; это не гарантирует печать)", None

        check("printer", "Принтер в сети", device_check)
        statuses = {c["id"]: c["status"] for c in checks}
        result["_ok"] = statuses.get("queue", statuses.get("printer")) == "ok"
        if not queue and statuses.get("printer") == "ok":
            result["reachable"] = True
        if statuses.get("printer") in ("error",) and not queue:
            result["state"] = "unavailable"
        return result

    def collect_logs(self, payload: dict) -> dict:
        try:
            limit = max(1, min(int(payload.get("lines") or 200), 500))
        except (TypeError, ValueError):
            limit = 200
        levels = {lvl for lvl in payload.get("levels") or ["INFO", "WARNING", "ERROR"] if lvl in LEVELS} or {"INFO", "WARNING", "ERROR"}
        sources = {src for src in payload.get("sources") or ["gateway", "cups"] if src in ("gateway", "cups", "systemd")}
        logs, notes = [], []
        if "gateway" in sources:
            logs += read_gateway_events(self.state.events_path, limit, levels)
        if "cups" in sources:
            items, note = read_cups_log(limit, levels)
            logs += items
            if note:
                notes.append(note)
        if "systemd" in sources:
            items, note = read_journal(limit, levels)
            logs += items
            if note:
                notes.append(note)
        return {"logs": logs[-limit * len(sources):], "notes": notes}

    def refresh_job(self, payload: dict) -> dict:
        """Обновить статус уже отправленного задания. Никогда не печатает повторно."""
        job_id = str(payload.get("job_id") or "")
        external_id = str(payload.get("external_job_id") or "")
        printer = payload.get("printer") or {}
        entry = self.journal.get(job_id) or {"printer": printer, "external_id": external_id}
        if not entry.get("external_id"):
            return {"state": "unknown", "error": "Номер задания CUPS неизвестен — проверить нечего."}
        result = self.check_job(job_id, entry)
        state = result["state"]
        LOG.info("задание %s: ручная проверка статуса — %s", job_id, state,
                 extra={"stage": "refresh", "job": job_id, "cups_job": entry["external_id"]})
        if job_id not in self.journal:
            status = {"completed": "completed", "failed": "failed", "cancelled": "cancelled"}.get(state, "printing")
            if state == "unknown":
                status = "unconfirmed"
            self.journal[job_id] = {"phase": "report", "external_id": entry["external_id"], "printer": printer,
                                    "report": {"status": status, "message": result.get("message", ""), "external_state": state}}
            self.save()
            try:
                self.flush_reports()
            except (ServerError, urllib.error.URLError, OSError, TimeoutError):
                pass
        return {"state": state, "message": result.get("message", ""), "external_job_id": entry["external_id"]}

    def run(self, once: bool = False) -> None:
        LOG.info("шлюз %s запущен (версия %s, CUPS: %s)", socket.gethostname(), VERSION,
                 "да" if cups_available() else "нет", extra={"stage": "start"})
        self.recover()
        backoff = 5
        while True:
            try:
                self.flush_reports()
                response = self.api("poll", self.client.poll, self.info())
                self.interval = int(response.get("poll_interval") or 5)
                if "allowed_networks" in response:
                    self.set_server_networks(response["allowed_networks"])
                for command in response.get("commands") or []:
                    self.handle_command(command)
                for job in response.get("jobs") or []:
                    self.handle_job(job)
                self.watch_jobs()
                self.flush_reports()
                backoff = 5
            except ServerError as exc:
                if exc.status == 401:
                    LOG.error("«Опора» отклонила учётные данные шлюза (отозван?): %s", exc, extra={"stage": "auth"})
                    if once:
                        raise
                    time.sleep(60)
                    continue
                if once:
                    raise
            except (urllib.error.URLError, OSError, TimeoutError):
                if once:
                    raise
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)
                continue
            if once:
                return
            time.sleep(self.interval)


# ============================================================ CLI
class RedactFilter(logging.Filter):
    """Секреты не попадают ни в journald, ни в events.jsonl."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def cmd_register(args) -> None:
    state = State(args.state_dir)
    client = OporaClient(args.server, ca_file=args.ca_file)
    info = {"version": VERSION, "hostname": socket.gethostname(), "platform": f"{platform.system()} {platform.release()}"}
    try:
        data = client.register(args.token.strip(), info)
    except ServerError as exc:
        raise SystemExit(f"Регистрация не удалась: {exc}")
    cfg = {"server": args.server.rstrip("/"), "gateway_id": data["gateway_id"], "secret": data["secret"]}
    if args.ca_file:
        cfg["ca_file"] = args.ca_file
    state.save_config(cfg)
    print(f"Шлюз «{data.get('name')}» зарегистрирован. Настройки: {state.config_path} (права 600).")
    print("Запустите постоянную работу: opora_print_gateway.py run (или systemd-сервис из README).")


def cmd_run(args) -> None:
    Gateway(State(args.state_dir), args).run(once=args.once)


def cmd_probe(args) -> None:
    printer = {"host": args.host, "port": args.port, "resource_path": args.path, "use_tls": args.tls}
    try:
        checker = IppPrinter(printer, args.allow_network or [], args.insecure_tls)
        print(json.dumps(checker.probe(), ensure_ascii=False, indent=2))
    except PrintError as exc:
        raise SystemExit(f"Проверка не удалась: {exc}")


def cmd_queues(_args) -> None:
    print(json.dumps(cups_queues(), ensure_ascii=False, indent=2))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Шлюз печати «Опоры»")
    parser.add_argument("--state-dir", default=DEFAULT_STATE_DIR, help=f"каталог настроек и журнала ({DEFAULT_STATE_DIR})")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register", help="зарегистрировать шлюз по токену из «Опоры»")
    reg.add_argument("--server", required=True)
    reg.add_argument("--token", required=True)
    reg.add_argument("--ca-file", help="свой корневой сертификат, если «Опора» за корпоративным прокси")
    reg.set_defaults(func=cmd_register)
    run = sub.add_parser("run", help="постоянная работа")
    run.add_argument("--once", action="store_true", help="один цикл и выход (проверка)")
    run.set_defaults(func=cmd_run)
    probe = sub.add_parser("probe", help="проверить IPP-принтер")
    probe.add_argument("--host", required=True)
    probe.add_argument("--port", type=int, default=631)
    probe.add_argument("--path", default="/ipp/print")
    probe.add_argument("--tls", action="store_true")
    probe.add_argument("--insecure-tls", action="store_true", help="принять самоподписанный сертификат принтера")
    probe.add_argument("--allow-network", action="append", help="доп. разрешённая сеть, например 10.20.0.0/16")
    probe.set_defaults(func=cmd_probe)
    sub.add_parser("queues", help="очереди CUPS").set_defaults(func=cmd_queues)
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactFilter())
    if args.command == "run":
        state = State(args.state_dir)
        state.ensure()
        LOG.setLevel(logging.DEBUG if args.verbose else logging.INFO)
        LOG.addHandler(EventLogHandler(state.events_path))
    args.func(args)


if __name__ == "__main__":
    main()
