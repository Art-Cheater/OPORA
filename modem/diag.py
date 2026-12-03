"""Разбор ответов AT и текст отчёта. Порт здесь не открывается."""

from __future__ import annotations

import re
from dataclasses import dataclass

BAUD_RATES = (115200, 9600, 57600, 38400, 19200, 4800, 230400)

_FINAL = re.compile(r"^(OK|ERROR|\+CME ERROR:.*|\+CMS ERROR:.*)$", re.IGNORECASE)
_CSQ = re.compile(r"\+CSQ:\s*(\d+)\s*,\s*(\d+)", re.IGNORECASE)
_CREG = re.compile(r"\+CREG:\s*(\d+)(?:\s*,\s*(\d+))?", re.IGNORECASE)
_CPIN = re.compile(r"\+CPIN:\s*(.+)", re.IGNORECASE)
_COPS = re.compile(r'\+COPS:\s*\d+\s*,\s*\d+\s*,\s*"([^"]*)"', re.IGNORECASE)
_CSCA = re.compile(r'\+CSCA:\s*"([^"]*)"', re.IGNORECASE)
_CPMS = re.compile(
    r'\+CPMS:\s*"([^"]+)"\s*,\s*(\d+)\s*,\s*(\d+)',
    re.IGNORECASE,
)
_IMEI = re.compile(r"\b(\d{15})\b")

_REGISTRATION = {
    0: "не в сети",
    1: "зарегистрирован в домашней сети",
    2: "идёт поиск сети",
    3: "регистрация запрещена",
    4: "статус сети неизвестен",
    5: "зарегистрирован в роуминге",
}

_USB_SERIAL = ("ftdi", "ch340", "ch910", "cp210", "prolific", "usb serial", "usb-serial", "uart")


@dataclass(frozen=True)
class AtReply:
    command: str
    lines: tuple[str, ...]
    terminator: str | None
    raw: str

    @property
    def ok(self) -> bool:
        return (self.terminator or "").upper() == "OK"

    @property
    def complete(self) -> bool:
        return self.terminator is not None

    def first(self, prefix: str) -> str | None:
        key = prefix.upper()
        for line in self.lines:
            if line.upper().startswith(key):
                return line
        return None


@dataclass(frozen=True)
class Report:
    lines: tuple[str, ...]
    ready: bool

    def text(self) -> str:
        return "\n".join(self.lines)


def parse_reply(raw: str, command: str) -> AtReply:
    parts = [part.strip() for part in raw.replace("\x00", "").replace("\r", "\n").split("\n")]
    parts = [part for part in parts if part]
    if parts and parts[0].upper() == command.strip().upper():
        parts = parts[1:]
    body: list[str] = []
    terminator = None
    for part in parts:
        if _FINAL.match(part):
            terminator = "OK" if part.upper() == "OK" else part
            break
        body.append(part)
    return AtReply(command, tuple(body), terminator, raw)


def parse_csq(line: str) -> tuple[int, int] | None:
    match = _CSQ.search(line)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def csq_dbm(rssi: int) -> int | None:
    if rssi == 99 or not 0 <= rssi <= 31:
        return None
    return -113 + 2 * rssi


def csq_label(rssi: int) -> str:
    if rssi == 99:
        return "нет данных"
    if rssi <= 9:
        return "слабый"
    if rssi <= 14:
        return "приемлемый"
    return "нормальный"


def parse_creg(line: str) -> int | None:
    match = _CREG.search(line)
    if match is None:
        return None
    return int(match.group(2) if match.group(2) is not None else match.group(1))


def parse_cpin(line: str) -> str | None:
    match = _CPIN.search(line)
    return match.group(1).strip() if match else None


def parse_operator(line: str) -> str | None:
    match = _COPS.search(line)
    name = match.group(1).strip() if match else ""
    return name or None


def parse_smsc(line: str) -> str | None:
    match = _CSCA.search(line)
    number = match.group(1).strip() if match else ""
    return number or None


def parse_cpms(line: str) -> tuple[str, int, int] | None:
    match = _CPMS.search(line)
    if match is None:
        return None
    return match.group(1), int(match.group(2)), int(match.group(3))


def parse_imei(reply: AtReply) -> str | None:
    match = _IMEI.search(" ".join(reply.lines))
    return match.group(1) if match else None


def port_rank(device: str, description: str = "", hwid: str = "") -> int:
    """0 — похож на USB-RS232, 1 — обычный COM, 2 — Bluetooth, его не трогаем без явного порта."""
    text = f"{device} {description} {hwid}".lower()
    if "bluetooth" in text:
        return 2
    if any(token in text for token in _USB_SERIAL):
        return 0
    return 1


def _line(reply: AtReply | None, prefix: str) -> str | None:
    if reply is None or not reply.ok:
        return None
    return reply.first(prefix) or (reply.lines[0] if reply.lines else None)


def _plain(reply: AtReply | None) -> str | None:
    if reply is None or not reply.ok or not reply.lines:
        return None
    return " ".join(reply.lines)


def build_report(port: str, baud: int, replies: dict[str, AtReply]) -> Report:
    lines = [f"Порт {port}, скорость {baud}"]
    problems: list[str] = []

    model = _plain(replies.get("model")) or _plain(replies.get("ati"))
    revision = _plain(replies.get("revision"))
    imei = parse_imei(replies["imei"]) if "imei" in replies else None
    if model:
        lines.append(f"Модуль: {model}")
    if revision and revision != model:
        lines.append(f"Прошивка: {revision}")
    if imei:
        lines.append(f"IMEI: {imei}")

    pin_reply = replies.get("pin")
    pin = parse_cpin(pin_reply.first("+CPIN:") or "") if pin_reply and pin_reply.first("+CPIN:") else None
    if pin == "READY":
        lines.append("SIM: готова")
    elif pin:
        lines.append(f"SIM: {pin}")
        problems.append(f"SIM в состоянии {pin}")
    elif pin_reply and pin_reply.terminator and not pin_reply.ok:
        lines.append(f"SIM: {pin_reply.terminator}")
        problems.append(f"SIM не читается ({pin_reply.terminator})")
    else:
        lines.append("SIM: нет ответа")
        problems.append("модуль не ответил по SIM")

    csq_line = _line(replies.get("signal"), "+CSQ:")
    csq = parse_csq(csq_line or "")
    if csq is None:
        lines.append("Сигнал: нет ответа")
        problems.append("нет уровня сигнала")
    else:
        rssi, _ber = csq
        dbm = csq_dbm(rssi)
        level = f"{rssi}/31 ({dbm} дБм)" if dbm is not None else f"{rssi}/31"
        lines.append(f"Сигнал: {level}, {csq_label(rssi)}")
        if rssi == 99:
            problems.append("уровень сигнала неизвестен, проверьте антенну")
        elif rssi <= 9:
            problems.append("слабый сигнал")

    reg_line = _line(replies.get("registration"), "+CREG:")
    status = parse_creg(reg_line or "")
    if status is None:
        lines.append("Сеть: нет ответа")
        problems.append("нет статуса регистрации в сети")
    else:
        lines.append(f"Сеть: {_REGISTRATION.get(status, f'код {status}')}")
        if status not in (1, 5):
            problems.append(_REGISTRATION.get(status, "модем не в сети"))

    operator_reply = replies.get("operator")
    operator = parse_operator(" ".join(operator_reply.lines)) if operator_reply and operator_reply.ok else None
    if operator:
        lines.append(f"Оператор: {operator}")
    elif operator_reply and not operator_reply.complete:
        lines.append("Оператор: не ответил")

    smsc_line = _line(replies.get("smsc"), "+CSCA:")
    smsc = parse_smsc(smsc_line or "")
    if smsc:
        lines.append(f"SMS-центр: {smsc}")
    else:
        lines.append("SMS-центр: не задан")
        problems.append("не задан номер SMS-центра")

    storage = parse_cpms(_line(replies.get("storage"), "+CPMS:") or "")
    if storage:
        memory, used, total = storage
        lines.append(f"Память SMS: {memory}, {used} из {total}")

    ready = not problems
    if ready:
        lines.append("")
        lines.append("Модем отвечает и готов к отправке SMS. Сообщения не отправлялись.")
    else:
        lines.append("")
        lines.append("К отправке не готов: " + "; ".join(problems) + ".")
    return Report(tuple(lines), ready)
