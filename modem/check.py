"""Проверка Cinterion BGS2T: связь, SIM, сеть, SMS-центр. SMS не отправляет.

Запуск из корня проекта:

    pip install -r modem/requirements.txt
    python -m modem
    python -m modem --port COM5
    python -m modem --port COM5 --baud 115200
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass

if __name__ == "__main__" and __package__ in (None, ""):
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modem.diag import BAUD_RATES, Report, build_report, port_rank
from modem.link import AtLink, LinkError, probe


@dataclass(frozen=True)
class ListedPort:
    device: str
    description: str = ""
    hwid: str = ""


_QUERIES = (
    ("model", "AT+CGMM", 2.0),
    ("revision", "AT+CGMR", 2.0),
    ("imei", "AT+CGSN", 2.0),
    ("pin", "AT+CPIN?", 5.0),
    ("signal", "AT+CSQ", 2.0),
    ("registration", "AT+CREG?", 3.0),
    ("operator", "AT+COPS?", 8.0),
    ("smsc", "AT+CSCA?", 5.0),
    ("storage", "AT+CPMS?", 3.0),
)


def list_ports() -> list[ListedPort]:
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise LinkError("Не установлен pyserial. Выполните: pip install -r modem/requirements.txt") from exc
    return [
        ListedPort(item.device, item.description or "", item.hwid or "")
        for item in list_ports.comports()
    ]


def candidates(ports: list[ListedPort], requested: str | None) -> list[ListedPort]:
    if requested:
        known = {item.device.upper(): item for item in ports}
        found = known.get(requested.upper())
        return [found or ListedPort(requested)]
    ordered = sorted(ports, key=lambda item: (port_rank(item.device, item.description, item.hwid), item.device))
    usable = [item for item in ordered if port_rank(item.device, item.description, item.hwid) < 2]
    return usable


def prepare(link: AtLink) -> None:
    """Сбрасывает эхо и аппаратный контроль потока только на время сессии."""
    link.command("ATE0", timeout=1.0)
    link.command("AT+CMEE=2", timeout=1.0)
    flow = link.command("AT\\Q0", timeout=1.0)
    if not flow.ok:
        link.command("AT+IFC=0,0", timeout=1.0)


def inspect(device: str, baud: int | None, factory=None) -> Report:
    bauds = (baud,) if baud else BAUD_RATES
    used, link = probe(device, bauds, factory)
    try:
        prepare(link)
        replies = {name: link.command(text, timeout=timeout) for name, text, timeout in _QUERIES}
    finally:
        link.close()
    return build_report(device, used, replies)


def format_port_list(ports: list[ListedPort]) -> str:
    if not ports:
        return "COM-порты не найдены. Подключите переходник USB-RS232."
    return "\n".join(
        f"  {item.device}: {item.description or 'без описания'}"
        for item in ports
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверка модема Cinterion BGS2T по RS232")
    parser.add_argument("--port", help="COM-порт, например COM5")
    parser.add_argument("--baud", type=int, help="Скорость. Без аргумента перебираются типовые")
    parser.add_argument("--list", action="store_true", help="Только показать COM-порты")
    args = parser.parse_args(argv)

    try:
        ports = list_ports()
    except LinkError as exc:
        print(exc)
        return 1

    if args.list:
        print(format_port_list(ports))
        return 0

    chosen = candidates(ports, args.port)
    if not chosen:
        print(format_port_list(ports))
        print("Подходящего COM-порта нет. Укажите его явно: python -m modem --port COM5")
        return 1

    failures: list[str] = []
    for item in chosen:
        print(f"Проверяю {item.device}...")
        try:
            report = inspect(item.device, args.baud)
        except LinkError as exc:
            if "открыть его нельзя" in str(exc) or "ошибка 31" in str(exc):
                print(exc)
                return 1
            failures.append(f"{item.device}: {exc}")
            continue
        print(report.text())
        return 0 if report.ready else 1

    print("Модем не ответил на AT.")
    print("Порты:\n" + format_port_list(ports))
    if failures:
        print("Ошибки: " + "; ".join(failures))
    print("Проверьте питание модема (от USB его не запитать), кабель RX/TX и номер COM-порта.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
