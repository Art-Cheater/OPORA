"""Агент шлюза печати (print_gateway/opora_print_gateway.py) без сети и принтеров."""

from __future__ import annotations

import importlib.util
import struct
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "print_gateway" / "opora_print_gateway.py"
_spec = importlib.util.spec_from_file_location("opora_print_gateway", _PATH)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)


def test_ipp_request_roundtrip():
    body = agent.encode_ipp(
        agent.OP_PRINT_JOB,
        7,
        [(agent.VT_CHARSET, "attributes-charset", ["utf-8"]), (agent.VT_NAME, "job-name", ["Смета"])],
        [
            (agent.VT_INTEGER, "copies", [2]),
            (agent.VT_KEYWORD, "sides", ["two-sided-long-edge"]),
            (agent.VT_RANGE, "page-ranges", [(1, 3), (5, 5)]),
        ],
    )
    assert body[:2] == b"\x01\x01" and struct.unpack(">H", body[2:4])[0] == agent.OP_PRINT_JOB
    status, attrs = agent.decode_ipp(body)  # тот же формат у ответа
    assert attrs["job-name"] == ["Смета"]
    assert attrs["copies"] == [2]
    assert attrs["page-ranges"] == [(1, 3), (5, 5)]


def test_parse_ranges():
    assert agent.parse_ranges("1-3,5") == [(1, 3), (5, 5)]
    assert agent.parse_ranges("") == []


@pytest.mark.parametrize("address", ["8.8.8.8", "127.0.0.1", "1.1.1.1"])
def test_printer_address_must_be_internal(address):
    with pytest.raises(agent.PrintError):
        agent.resolve_internal(address, [])


def test_internal_address_allowed_and_extra_network():
    assert agent.resolve_internal("192.168.1.50", []) == "192.168.1.50"
    assert agent.resolve_internal("100.64.0.10", ["100.64.0.0/10"]) == "100.64.0.10"


def test_cups_queue_name_is_validated():
    with pytest.raises(agent.PrintError):
        agent.CupsQueue("printer; rm -rf /")


class FakeClient:
    def __init__(self, *, ack_ok=True):
        self.calls = []
        self.ack_ok = ack_ok

    def ack(self, job_id, token):
        self.calls.append(("ack", job_id))
        if not self.ack_ok:
            raise agent.ServerError(409, "Аренда истекла")
        return {"ok": True}

    def download(self, job_id, dest, sha):
        self.calls.append(("download", job_id))
        dest.write_bytes(b"%PDF-1.4 test")

    def status(self, job_id, status, message="", external_job_id=None, code=None):
        self.calls.append(("status", job_id, status, code))
        return {"ok": True}

    def command_result(self, command_id, ok, result):
        self.calls.append(("command", command_id, ok, result))
        return {"ok": True}


class FakeBackend:
    def __init__(self, crash=False):
        self.printed = []
        self.crash = crash

    def print_pdf(self, pdf, title, options):
        if self.crash:
            raise KeyboardInterrupt  # имитация падения процесса посреди отправки
        self.printed.append((title, options))
        return "42"

    def job_state(self, job_id):
        return "completed", ""

    def probe(self):
        return {"reachable": True, "state": "idle"}


def _gateway(tmp_path, client, backend):
    state = agent.State(str(tmp_path))
    state.save_config({"server": "https://opora.example", "gateway_id": "g", "secret": "s"})
    gw = agent.Gateway(state, None)
    gw.client = client
    gw.backend_for = lambda printer: backend
    return gw, state


JOB = {"id": "job-1", "lease_token": "t", "title": "Смета", "printer": {"name": "P"}, "options": {"copies": 1}, "file": {}}


def test_job_printed_once_and_reported(tmp_path):
    client, backend = FakeClient(), FakeBackend()
    gw, state = _gateway(tmp_path, client, backend)
    gw.handle_job(dict(JOB))
    assert len(backend.printed) == 1
    gw.handle_job(dict(JOB))  # повторная выдача того же задания — не печатаем
    assert len(backend.printed) == 1
    gw.watch_jobs()
    assert ("status", "job-1", "completed", None) in client.calls
    assert state.load_journal() == {}
    assert oct(state.config_path.stat().st_mode)[-3:] == "600"


def test_no_print_without_ack(tmp_path):
    client, backend = FakeClient(ack_ok=False), FakeBackend()
    gw, _ = _gateway(tmp_path, client, backend)
    gw.handle_job(dict(JOB))
    assert backend.printed == [] and ("download", "job-1") not in client.calls


def test_crash_during_send_is_reported_as_uncertain_not_reprinted(tmp_path):
    client, crashing = FakeClient(), FakeBackend(crash=True)
    gw, state = _gateway(tmp_path, client, crashing)
    with pytest.raises(KeyboardInterrupt):
        gw.handle_job(dict(JOB))
    assert state.load_journal()["job-1"]["phase"] == "sending"
    # «Перезапуск» шлюза
    client2, backend2 = FakeClient(), FakeBackend()
    gw2, _ = _gateway(tmp_path, client2, backend2)
    gw2.recover()
    gw2.flush_reports()
    assert ("status", "job-1", "failed", "uncertain") in client2.calls
    assert backend2.printed == []  # сам шлюз задание не повторяет
    assert state.load_journal() == {}


def test_probe_command_reports_result(tmp_path):
    client, backend = FakeClient(), FakeBackend()
    gw, _ = _gateway(tmp_path, client, backend)
    gw.handle_command({"id": "c1", "kind": "probe", "printer": {"host": "192.168.1.5"}})
    assert client.calls[-1] == ("command", "c1", True, {"reachable": True, "state": "idle"})


def test_plain_http_only_for_localhost():
    with pytest.raises(SystemExit):
        agent.OporaClient("http://opora.example")
    agent.OporaClient("http://localhost:5055")
    agent.OporaClient("https://opora.example")


def test_broken_journal_is_preserved(tmp_path):
    state = agent.State(str(tmp_path))
    state.ensure()
    state.journal_path.write_text("{broken", encoding="utf-8")
    assert state.load_journal() == {}
    assert state.journal_path.with_suffix(".broken").exists()
