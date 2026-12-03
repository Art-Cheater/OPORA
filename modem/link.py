"""Сессия AT-команд с Cinterion BGS2T. Настройки модема в память не записываются."""

from __future__ import annotations

import time

from modem.diag import AtReply, parse_reply

try:
    import serial
except ImportError:  # pragma: no cover - сообщение выводит check.py
    serial = None


class LinkError(RuntimeError):
    pass


def port_is_busy(exc: BaseException) -> bool:
    text = str(exc).casefold()
    if "cannot configure port" in text or ", 31)" in text or "не работает" in text:
        return False
    if isinstance(exc, PermissionError) and getattr(exc, "winerror", None) != 31:
        return True
    return "access is denied" in text or "отказано в доступе" in text


def port_uart_dead(exc: BaseException) -> bool:
    text = str(exc).casefold()
    return "cannot configure port" in text or ", 31)" in text or "не работает" in text


class AtLink:
    def __init__(self, port):
        self.port = port

    def close(self) -> None:
        self.port.close()

    def command(self, text: str, timeout: float = 2.0) -> AtReply:
        self.port.reset_input_buffer()
        self.port.write((text + "\r").encode("ascii"))
        self.port.flush()
        deadline = time.monotonic() + timeout
        data = bytearray()
        while time.monotonic() < deadline:
            waiting = getattr(self.port, "in_waiting", 0) or 1
            chunk = self.port.read(waiting)
            if not chunk:
                continue
            data.extend(chunk)
            reply = parse_reply(data.decode("latin-1", errors="replace"), text)
            if reply.complete:
                return reply
        return parse_reply(data.decode("latin-1", errors="replace"), text)


def open_port(device: str, baud: int, factory=None):
    if factory is None:
        if serial is None:
            raise LinkError("Не установлен pyserial. Выполните: pip install -r modem/requirements.txt")
        factory = serial.Serial
    port = factory(
        port=device,
        baudrate=baud,
        bytesize=8,
        parity="N",
        stopbits=1,
        timeout=0.3,
        write_timeout=1,
        rtscts=False,
        dsrdtr=False,
    )
    port.dtr = True
    port.rts = True
    time.sleep(0.1)
    return AtLink(port)


def probe(device: str, bauds: tuple[int, ...], factory=None) -> tuple[int, AtLink]:
    """Перебирает скорости, пока модуль не ответит OK на AT. Найденный порт остаётся открытым."""
    errors: list[str] = []
    for baud in bauds:
        try:
            link = open_port(device, baud, factory)
        except Exception as exc:
            if port_uart_dead(exc):
                raise LinkError(
                    f"{device} открывается, но драйвер CH340 не настраивает порт (ошибка 31). "
                    "Чип USB виден, UART не стартует. Это переходник или драйвер wch.cn, не модем и не занятая программа. "
                    "Нужен другой USB-RS232, лучше на FTDI."
                ) from exc
            if port_is_busy(exc):
                raise LinkError(
                    f"{device} виден системе, но открыть его нельзя: порт занят или драйвер его не отдаёт. "
                    "До команд AT дело не дошло. Закройте программу, которая держит этот COM, "
                    "вытащите USB-переходник, подождите 5 секунд и вставьте снова."
                ) from exc
            errors.append(f"{baud}: {exc}")
            continue
        try:
            for _ in range(3):
                if link.command("AT", timeout=0.7).ok:
                    return baud, link
        except Exception as exc:
            errors.append(f"{baud}: {exc}")
        link.close()
    detail = "; ".join(errors) if errors else "нет ответа на AT"
    raise LinkError(detail)
