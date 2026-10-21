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

VERSION = "1.0.1"
LOG = logging.getLogger("opora-print-gateway")
DEFAULT_STATE_DIR = os.environ.get("OPORA_GATEWAY_STATE", "/var/lib/opora-print-gateway")
USER_AGENT = f"OporaPrintGateway/{VERSION}"
QUEUE_REPORT_EVERY = 300  # с
JOB_WATCH_TIMEOUT = 30 * 60  # с: дольше не следим за статусом задания на принтере
MAX_PDF_BYTES = 200 * 1024 * 1024


# ============================================================ состояние на диске
class State:
    """config.json (адрес «Опоры», id и секрет шлюза) и journal.json (задания в работе)."""

    def __init__(self, directory: str):
        self.dir = Path(directory)
        self.config_path = self.dir / "config.json"
        self.journal_path = self.dir / "journal.json"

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
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read().decode("utf-8")).get("error") or exc.reason
            except Exception:  # noqa: BLE001
                message = str(exc.reason)
            raise ServerError(exc.code, message) from None

    def register(self, token: str, info: dict) -> dict:
        return self._request("POST", "/register", {"registration_token": token, **info}, auth=False)

    def poll(self, info: dict) -> dict:
        return self._request("POST", "/poll", info)

    def ack(self, job_id: str, lease_token: str) -> dict:
        return self._request("POST", f"/jobs/{job_id}/ack", {"lease_token": lease_token})

    def status(self, job_id: str, status: str, message: str = "", external_job_id=None, code=None) -> dict:
        body = {"status": status, "message": message[:900], "external_job_id": external_job_id, "code": code}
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


def cups_available() -> bool:
    return bool(shutil.which("lp") and shutil.which("lpstat"))


def _run(cmd: list[str], timeout: int = 30) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    if result.returncode != 0:
        raise PrintError((result.stderr or result.stdout or "ошибка CUPS").strip()[:300], "cups")
    return result.stdout


def cups_queues() -> list[dict]:
    if not cups_available():
        return []
    queues = []
    try:
        devices = {}
        for line in _run(["lpstat", "-v"]).splitlines():
            m = re.match(r"device for (\S+): (\w+):", line)
            if m:
                devices[m.group(1)] = m.group(2)  # только схема (usb/ipp/smb…), без адреса и паролей
        for line in _run(["lpstat", "-p"]).splitlines():
            m = re.match(r"printer (\S+) (?:is )?(\w+)", line)
            if m:
                queues.append({"name": m.group(1), "state": m.group(2), "device": devices.get(m.group(1), "")})
    except (PrintError, OSError, subprocess.TimeoutExpired) as exc:
        LOG.warning("CUPS: не удалось получить очереди: %s", exc)
    return queues


class CupsQueue:
    def __init__(self, queue: str):
        if not QUEUE_RE.match(queue or ""):
            raise PrintError("Недопустимое имя очереди CUPS.", "config")
        if not cups_available():
            raise PrintError("На компьютере шлюза не установлен CUPS (команды lp/lpstat).", "cups")
        self.queue = queue

    def probe(self) -> dict:
        out = _run(["lpstat", "-l", "-p", self.queue])
        first = out.splitlines()[0] if out else ""
        state = "unknown"
        if " idle" in first:
            state = "idle"
        elif "now printing" in first:
            state = "processing"
        elif "disabled" in first:
            state = "stopped"
        message = " ".join(line.strip() for line in out.splitlines()[1:3] if line.strip())
        return {"reachable": True, "method": "cups", "state": state, "state_message": message[:300]}

    def print_pdf(self, pdf: Path, title: str, options: dict) -> str:
        cmd = ["lp", "-d", self.queue, "-n", str(int(options.get("copies") or 1)), "-t", title[:200] or "opora"]
        sides = options.get("sides")
        if sides in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
            cmd += ["-o", f"sides={sides}"]
        if options.get("media") in MEDIA_IPP:
            cmd += ["-o", f"media={options['media']}"]
        if options.get("page_ranges") and re.match(r"^[0-9,-]+$", options["page_ranges"]):
            cmd += ["-o", f"page-ranges={options['page_ranges']}"]
        cmd += ["--", str(pdf)]
        out = _run(cmd, timeout=120)
        m = re.search(r"request id is (\S+)", out)
        if not m:
            raise PrintError("CUPS не вернул номер задания.", "cups")
        return m.group(1)

    def job_state(self, job_id: str) -> tuple[str, str]:
        pending = _run(["lpstat", "-W", "not-completed", "-o", self.queue])
        if re.search(rf"^{re.escape(job_id)}\s", pending, re.M):
            return "printing", ""
        done = _run(["lpstat", "-W", "completed", "-o", self.queue])
        if re.search(rf"^{re.escape(job_id)}\s", done, re.M):
            return "completed", ""
        return "unknown", ""


# ============================================================ основной цикл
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
            return CupsQueue(printer["cups_queue"])
        if printer.get("connection_type") == "network_ipp" and printer.get("host"):
            return IppPrinter(printer, self.allowed_networks, self.insecure_printer_tls)
        raise PrintError("Для этого принтера нужна очередь CUPS — укажите её в «Опоре».", "config")

    def info(self) -> dict:
        data = {
            "version": VERSION,
            "hostname": socket.gethostname(),
            "platform": f"{platform.system()} {platform.release()}",
            "backends": ["ipp"] + (["cups"] if cups_available() else []),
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
                # Не знаем, дошло ли задание до принтера. Не печатаем снова — сообщаем человеку.
                entry.update(
                    phase="report",
                    report={
                        "status": "failed",
                        "code": "uncertain",
                        "message": "Шлюз перезапустился во время отправки на принтер. Проверьте лоток — "
                        "если листа нет, повторите задание вручную.",
                    },
                )
        self.save()

    def flush_reports(self) -> None:
        for job_id, entry in list(self.journal.items()):
            if entry.get("phase") != "report":
                continue
            report = entry["report"]
            try:
                self.client.status(job_id, report["status"], report.get("message", ""), entry.get("external_id"), report.get("code"))
            except ServerError as exc:
                if exc.status in (404, 409):
                    LOG.warning("задание %s: сервер отклонил отчёт (%s) — убираю из журнала", job_id, exc)
                else:
                    raise
            del self.journal[job_id]
            self.save()

    # —— задания ——
    def handle_job(self, job: dict) -> None:
        job_id = job["id"]
        if job_id in self.journal:
            LOG.info("задание %s уже в журнале — повторно не печатаю", job_id)
            return
        try:
            self.client.ack(job_id, job["lease_token"])
        except ServerError as exc:
            LOG.warning("задание %s: подтверждение отклонено (%s) — не печатаю", job_id, exc)
            return
        self.journal[job_id] = {"phase": "acked", "printer": job["printer"], "title": job.get("title", ""), "at": time.time()}
        self.save()
        tmp = Path(tempfile.mkstemp(prefix="opora-job-", suffix=".pdf")[1])
        try:
            try:
                self.client.download(job_id, tmp, (job.get("file") or {}).get("sha256"))
                backend = self.backend_for(job["printer"])
            except (ServerError, PrintError) as exc:
                self._finish(job_id, "failed", str(exc), getattr(exc, "code", "download"))
                return
            # Отметка ДО отправки: если упадём здесь, повторной печати не будет.
            self.journal[job_id]["phase"] = "sending"
            self.save()
            try:
                external_id = backend.print_pdf(tmp, job.get("title", ""), job.get("options") or {})
            except PrintError as exc:
                self._finish(job_id, "failed", str(exc), exc.code)
                return
            except subprocess.TimeoutExpired:
                self._finish(job_id, "failed", "CUPS не ответил вовремя.", "timeout")
                return
            self.journal[job_id].update(phase="watching", external_id=external_id, sent_at=time.time())
            self.save()
            LOG.info("задание %s отправлено на «%s» (№ %s)", job_id, job["printer"].get("name"), external_id)
            try:
                self.client.status(job_id, "printing", "Принтер принял задание", external_id)
            except ServerError as exc:
                LOG.warning("задание %s: не удалось сообщить «печатается»: %s", job_id, exc)
        finally:
            tmp.unlink(missing_ok=True)

    def _finish(self, job_id: str, status: str, message: str, code=None) -> None:
        entry = self.journal.setdefault(job_id, {})
        entry.update(phase="report", report={"status": status, "message": message, "code": code})
        self.save()
        self.flush_reports()

    def watch_jobs(self) -> None:
        for job_id, entry in list(self.journal.items()):
            if entry.get("phase") != "watching":
                continue
            try:
                state, message = self.backend_for(entry["printer"]).job_state(entry["external_id"])
            except PrintError as exc:
                state, message = "unknown", str(exc)
            age = time.time() - entry.get("sent_at", time.time())
            if state == "completed":
                self._finish(job_id, "completed", message or "Принтер сообщил о завершении")
            elif state == "failed":
                self._finish(job_id, "failed", message, "printer")
            elif state == "unknown" and age > 120:
                # Устройство не сообщает судьбу задания (или CUPS уже забыл его): честно фиксируем это.
                self._finish(job_id, "completed", "Принтер принял задание; подтверждение печати устройство не передаёт")
            elif age > JOB_WATCH_TIMEOUT:
                self._finish(job_id, "failed", "Принтер не завершил задание за 30 минут. Проверьте устройство.", "timeout")

    # —— команды ——
    def handle_command(self, command: dict) -> None:
        kind = command.get("kind")
        try:
            if kind == "probe":
                result = self.backend_for(command["printer"]).probe()
                ok = True
            elif kind == "discover":
                result, ok = {"queues": cups_queues()}, True
            else:
                result, ok = {"error": "Неизвестная команда."}, False
        except PrintError as exc:
            result, ok = {"reachable": False, "error": str(exc), "state": "unknown"}, False
        except Exception as exc:  # noqa: BLE001
            LOG.exception("команда %s", kind)
            result, ok = {"reachable": False, "error": f"Ошибка шлюза: {exc.__class__.__name__}"}, False
        self.client.command_result(command["id"], ok, result)

    def run(self, once: bool = False) -> None:
        LOG.info("шлюз %s запущен (версия %s, CUPS: %s)", socket.gethostname(), VERSION, "да" if cups_available() else "нет")
        self.recover()
        backoff = 5
        while True:
            try:
                self.flush_reports()
                response = self.client.poll(self.info())
                self.interval = int(response.get("poll_interval") or 5)
                if "allowed_networks" in response:
                    self.set_server_networks(response["allowed_networks"])
                for command in response.get("commands") or []:
                    self.handle_command(command)
                for job in response.get("jobs") or []:
                    self.handle_job(job)
                self.watch_jobs()
                backoff = 5
            except ServerError as exc:
                if exc.status == 401:
                    LOG.error("«Опора» отклонила учётные данные шлюза (отозван?): %s", exc)
                    if once:
                        raise
                    time.sleep(60)
                    continue
                self.last_error = str(exc)
                LOG.warning("ошибка «Опоры»: %s", exc)
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                LOG.warning("нет связи с «Опорой»: %s — повтор через %s с", exc, backoff)
                if once:
                    raise
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)
                continue
            if once:
                return
            time.sleep(self.interval)


# ============================================================ CLI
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
    args.func(args)


if __name__ == "__main__":
    main()
