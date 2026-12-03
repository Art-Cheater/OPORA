"""Агент шлюза печати (print_gateway/opora_print_gateway.py) без сети и принтеров."""

from __future__ import annotations

import importlib.util
import os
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
    """«Опора» для агента. fail={"status": [ServerError(502, ...)]} — ошибки по этапам по очереди."""

    def __init__(self, *, ack_ok=True, fail=None):
        self.calls = []
        self.ack_ok = ack_ok
        self.fail = {k: list(v) for k, v in (fail or {}).items()}

    def _maybe_fail(self, stage):
        queue = self.fail.get(stage)
        if queue:
            raise queue.pop(0)

    def ack(self, job_id, token):
        self.calls.append(("ack", job_id))
        self._maybe_fail("ack")
        if not self.ack_ok:
            raise agent.ServerError(409, "Аренда истекла")
        return {"ok": True}

    def download(self, job_id, dest, sha):
        self.calls.append(("download", job_id))
        dest.write_bytes(b"%PDF-1.4 test")

    def status(self, job_id, status, message="", external_job_id=None, code=None, external_state=None):
        self.calls.append(("status", job_id, status, code))
        self._maybe_fail("status")
        self.calls.append(("status_ok", job_id, status, external_state, external_job_id))
        return {"ok": True}

    def command_result(self, command_id, ok, result):
        self.calls.append(("command", command_id, ok, result))
        return {"ok": True}

    def statuses(self):
        return [c for c in self.calls if c[0] == "status_ok"]


class FakeBackend:
    """Не-CUPS устройство (прямой IPP): job_state → (состояние, сообщение)."""

    def __init__(self, crash=False, state="completed"):
        self.printed = []
        self.crash = crash
        self.state = state

    def print_pdf(self, pdf, title, options):
        if self.crash:
            raise KeyboardInterrupt  # имитация падения процесса посреди отправки
        self.printed.append((title, options))
        return "42"

    def job_state(self, job_id):
        return self.state, ""

    def probe(self):
        return {"reachable": True, "state": "idle"}


class FakeCups:
    """Локальный cupsd по IPP: очереди, приём заданий и их состояния."""

    def __init__(self, *, queue_state="idle", accepting=True, job_states=None, job_error=None, submit_error=None,
                 printers_error=None, queued=0):
        self.submitted = []
        self.queue_state = queue_state
        self.accepting = accepting
        self.job_states = list(job_states or ["queued"])
        self.job_error = job_error
        self.submit_error = submit_error
        self.printers_error = printers_error
        self.queued = queued

    def printers(self):
        if self.printers_error:
            raise self.printers_error
        return [{"name": "Kyocera_M2040dn", "state": self.queue_state, "accepting": self.accepting,
                 "queued_jobs": self.queued, "message": "", "reasons": [], "device": "ipp",
                 "device_uri": "ipp://20.42.0.118/ipp/print"}]

    def printer(self, queue):
        return next((p for p in self.printers() if p["name"] == queue), None)

    def print_job(self, queue, pdf, title, options):
        if self.submit_error:
            raise self.submit_error
        self.submitted.append((queue, title, options))
        return 11

    def job(self, queue, number):
        if self.job_error:
            raise self.job_error
        state = self.job_states.pop(0) if len(self.job_states) > 1 else self.job_states[0]
        if state is None:
            return None
        return {"state": state, "reasons": [], "message": ""}


def _gateway(tmp_path, client, backend=None, cups=None):
    state = agent.State(str(tmp_path))
    state.save_config({"server": "https://opora.example", "gateway_id": "g", "secret": "s"})
    gw = agent.Gateway(state, None)
    gw.client = client
    if cups is not None:
        gw.cups = cups
    if backend is not None:
        gw.backend_for = lambda printer: backend
    return gw, state


JOB = {"id": "job-1", "lease_token": "t", "title": "Смета", "printer": {"name": "P"}, "options": {"copies": 1}, "file": {}}
KYOCERA_JOB = {
    "id": "job-k",
    "lease_token": "t",
    "title": "Тестовая страница",
    "printer": {"name": "Kyocera M2040dn", "connection_type": "network_ipp", "host": "20.42.0.118", "port": 631,
                "resource_path": "/ipp/print", "cups_queue": "Kyocera_M2040dn"},
    "options": {"copies": 1},
    "file": {},
}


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


# —— CUPS: приём задания, его судьба, состояние очереди ——
def test_cups_accepted_job_reports_job_id(tmp_path):
    """1. CUPS принял задание и вернул job ID — «Опора» получает «Принято CUPS» с номером."""
    client, cups = FakeClient(), FakeCups()
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    assert len(cups.submitted) == 1
    assert ("status_ok", "job-k", "printing", "queued", "Kyocera_M2040dn-11") in client.statuses()
    assert state.load_journal()["job-k"]["external_id"] == "Kyocera_M2040dn-11"


def test_status_timeout_after_accept_keeps_job_and_never_reprints(tmp_path):
    """2. Задание принято, проверка статуса — тайм-аут: не ошибка, не повтор, ID сохранён."""
    client = FakeClient()
    cups = FakeCups(job_error=agent.PrintError("CUPS не ответил за 10 с.", "timeout"))
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    for _ in range(3):
        gw.watch_jobs()
        gw.flush_reports()
    assert len(cups.submitted) == 1
    entry = state.load_journal()["job-k"]
    assert entry["phase"] == "watching" and entry["external_id"] == "Kyocera_M2040dn-11"
    assert not [c for c in client.statuses() if c[2] in ("failed", "completed")]


def test_job_completed_in_cups(tmp_path):
    """3. CUPS подтвердил завершение — «completed»."""
    client, cups = FakeClient(), FakeCups(job_states=["completed"])
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.watch_jobs()
    assert ("status_ok", "job-k", "completed", "completed", "Kyocera_M2040dn-11") in client.statuses()
    assert state.load_journal() == {}


def test_job_aborted_in_cups_is_failed(tmp_path):
    """4. CUPS прервал задание (job-state aborted) — достоверная ошибка."""
    client, cups = FakeClient(), FakeCups(job_states=["failed"])
    gw, _ = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.watch_jobs()
    assert ("status", "job-k", "failed", "printer") in client.calls


def test_stopped_queue_is_reported_as_stopped_not_offline(tmp_path):
    """5. Очередь остановлена, шлюз работает: задание «ждёт», проверка показывает остановку."""
    client = FakeClient()
    cups = FakeCups(queue_state="stopped", accepting=True, job_states=["queued"])
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.watch_jobs()
    gw.flush_reports()  # промежуточные состояния уходят в конце цикла
    assert ("status_ok", "job-k", "printing", "stopped", "Kyocera_M2040dn-11") in client.statuses()
    result = gw.diagnose(KYOCERA_JOB["printer"])
    checks = {c["id"]: c for c in result["checks"]}
    assert checks["gateway"]["status"] == "ok" and checks["cups"]["status"] == "ok"
    assert checks["queue"]["status"] == "error" and "ОСТАНОВЛЕНА" in checks["queue"]["message"]
    assert result["state"] == "stopped" and result["reachable"] is True


def test_crm_down_after_accept_keeps_result_for_later(tmp_path):
    """6/10. «Опора» отвечает 502 или отказывает в соединении — результат хранится и уходит позже."""
    client = FakeClient(fail={"status": [agent.ServerError(502, "Bad Gateway"), ConnectionRefusedError(111, "refused"),
                                          agent.ServerError(502, "Bad Gateway")]})
    cups = FakeCups(job_states=["completed"])
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))  # «printing» не дошёл (502)
    gw.watch_jobs()  # «completed» не дошёл (connection refused)
    assert state.load_journal()["job-k"]["phase"] == "report"
    assert gw.diag["api_error"]["status"] in (0, 502) and gw.diag["api_error"]["stage"] == "status"
    with pytest.raises(agent.ServerError):
        gw.flush_reports()  # снова 502
    gw.flush_reports()  # «Опора» вернулась
    assert ("status_ok", "job-k", "completed", "completed", "Kyocera_M2040dn-11") in client.statuses()
    assert len(cups.submitted) == 1 and state.load_journal() == {}
    assert gw.diag["api_ok_at"]  # время успеха не подменяет время ошибки
    assert gw.diag["api_error"]["at"]


def test_idle_queue_without_jobs(tmp_path):
    """7. Очередь включена, заданий нет — idle."""
    cups = FakeCups(queue_state="idle", queued=0)
    assert agent.queue_state(cups.printers()[0]) == "idle"
    assert agent.CupsQueue("Kyocera_M2040dn", cups).probe()["state"] == "idle"
    assert agent.queue_state(FakeCups(queue_state="idle", queued=2).printers()[0]) == "pending"


def test_queue_list_never_uses_lpstat_v(monkeypatch):
    """8. lpstat -v зависает, lpstat -e работает: список очередей без -v."""
    calls = []

    def fake_run(cmd, timeout=agent.CUPS_TIMEOUT):
        calls.append(cmd)
        if cmd[:2] == ["lpstat", "-v"]:
            raise agent.PrintError("lpstat -v не ответил за 30 с.", "timeout")
        if cmd[:2] == ["lpstat", "-e"]:
            return "Kyocera_M2040dn\nHP_M236sdw\n"
        return "printer Kyocera_M2040dn disabled since Tue 21 Oct 2026\nprinter HP_M236sdw is idle.  enabled since x\n"

    monkeypatch.setattr(agent, "_run", fake_run)
    monkeypatch.setattr(agent, "cups_available", lambda: True)
    monkeypatch.setattr(agent.LocalCups, "printers", lambda self: (_ for _ in ()).throw(agent.PrintError("нет", "cups_unreachable")))
    queues = agent.cups_queues()
    assert {q["name"]: q["state"] for q in queues} == {"Kyocera_M2040dn": "stopped", "HP_M236sdw": "idle"}
    assert ["lpstat", "-v"] not in [c[:2] for c in calls]


def test_job_purged_from_history_is_not_reported_completed(tmp_path, monkeypatch):
    """9. Задание уже нет в истории CUPS: не «выполнено», а «не подтверждено» по истечении времени."""
    client, cups = FakeClient(), FakeCups(job_states=[None])
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.watch_jobs()
    assert not [c for c in client.statuses() if c[2] == "completed"]
    journal = state.load_journal()
    journal["job-k"]["sent_at"] -= agent.JOB_WATCH_TIMEOUT + 1
    gw.journal = journal
    gw.watch_jobs()
    assert ("status", "job-k", "unconfirmed", "watch_timeout") in client.calls
    assert len(cups.submitted) == 1


def test_resync_never_reprints(tmp_path):
    """11. Ручное обновление статуса и повторная синхронизация не печатают снова."""
    client, cups = FakeClient(), FakeCups(job_states=["processing", "completed"])
    gw, _ = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.refresh_job({"job_id": "job-k", "external_job_id": "Kyocera_M2040dn-11", "printer": KYOCERA_JOB["printer"]})
    gw.refresh_job({"job_id": "job-k", "external_job_id": "Kyocera_M2040dn-11", "printer": KYOCERA_JOB["printer"]})
    gw.watch_jobs()
    gw.flush_reports()
    assert len(cups.submitted) == 1
    # Проверка задания, которого уже нет в журнале (было «не подтверждено»), — только отчёт
    result = gw.refresh_job({"job_id": "old", "external_job_id": "Kyocera_M2040dn-9", "printer": KYOCERA_JOB["printer"]})
    assert result["external_job_id"] == "Kyocera_M2040dn-9" and len(cups.submitted) == 1


def test_printer_available_again_after_failure(tmp_path):
    """12. CUPS не отвечал, потом снова доступен — проверка это показывает."""
    client = FakeClient()
    cups = FakeCups(printers_error=agent.PrintError("CUPS не ответил за 10 с.", "timeout"))
    gw, _ = _gateway(tmp_path, client, cups=cups)
    first = {c["id"]: c["status"] for c in gw.diagnose(KYOCERA_JOB["printer"])["checks"]}
    assert first["cups"] == "timeout" and first["queue"] == "unknown"
    cups.printers_error = None
    second = gw.diagnose(KYOCERA_JOB["printer"])
    assert {c["id"]: c["status"] for c in second["checks"]}["queue"] == "ok" and second["state"] == "idle"


def test_submit_timeout_is_unconfirmed_not_failed(tmp_path):
    """Отправка в CUPS повисла: лист мог выйти — «не подтверждено», без повтора и без «ошибки»."""
    client = FakeClient()
    cups = FakeCups(submit_error=agent.PrintError("CUPS не ответил за 120 с.", "timeout"))
    gw, _ = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    assert ("status", "job-k", "unconfirmed", "timeout") in client.calls
    assert not [c for c in client.calls if c[0] == "status" and c[2] == "failed"]


def test_unreachable_cups_falls_back_to_lp_in_c_locale(tmp_path, monkeypatch):
    """IPP к cupsd недоступен — `lp` с LC_ALL=C; номер берётся из токена «Очередь-N»."""
    seen = {}

    def fake_run(cmd, timeout=agent.CUPS_TIMEOUT):
        seen["cmd"] = cmd
        return "идентификатор запроса — Kyocera_M2040dn-11 (файлов: 1)\n"  # локализованный вывод

    monkeypatch.setattr(agent, "_run", fake_run)
    monkeypatch.setattr(agent, "cups_available", lambda: True)
    cups = FakeCups(submit_error=agent.PrintError("Нет связи с CUPS", "cups_unreachable"))
    queue = agent.CupsQueue("Kyocera_M2040dn", cups)
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    assert queue.print_pdf(pdf, "Тест", {"copies": 1}) == "Kyocera_M2040dn-11"
    assert seen["cmd"][0] == "lp"


def test_lp_output_parsing_is_locale_independent():
    assert agent.parse_lp_job_id("Kyocera_M2040dn", "request id is Kyocera_M2040dn-13 (1 file(s))") == "Kyocera_M2040dn-13"
    assert agent.parse_lp_job_id("Kyocera_M2040dn", "идентификатор запроса — Kyocera_M2040dn-11 (файлов: 1)") == "Kyocera_M2040dn-11"
    with pytest.raises(agent.PrintError):
        agent.parse_lp_job_id("Kyocera_M2040dn", "")
    with pytest.raises(agent.PrintError):  # чужая очередь с похожим именем не подходит
        agent.parse_lp_job_id("Kyocera_M2040dn", "request id is Kyocera_M2040dn_7-5")


def test_run_uses_c_locale_and_converts_timeouts(monkeypatch):
    captured = {}

    def fake_subprocess_run(cmd, **kwargs):
        captured.update(kwargs)
        raise agent.subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(agent.subprocess, "run", fake_subprocess_run)
    with pytest.raises(agent.PrintError) as info:
        agent._run(["lpstat", "-e"])
    assert info.value.code == "timeout"
    assert captured["env"]["LC_ALL"] == "C"


def test_watch_survives_unexpected_errors(tmp_path):
    """Сбой опроса одного задания не роняет шлюз и не блокирует остальные."""
    client = FakeClient()
    cups = FakeCups(job_error=RuntimeError("boom"))
    gw, state = _gateway(tmp_path, client, cups=cups)
    gw.handle_job(dict(KYOCERA_JOB))
    gw.watch_jobs()  # не бросает
    assert state.load_journal()["job-k"]["phase"] == "watching"


def test_invalid_json_from_crm_is_server_error(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"<html>502 Bad Gateway</html>"

    monkeypatch.setattr(agent.urllib.request, "urlopen", lambda *a, **k: Response())
    client = agent.OporaClient("https://opora.example", "g", "s")
    with pytest.raises(agent.ServerError) as info:
        client.poll({})
    assert info.value.status == 0


# —— Диагностика и журналы ——
def test_diagnose_does_not_print(tmp_path):
    """«Проверить подключение» не отправляет заданий."""
    client, cups = FakeClient(), FakeCups()
    gw, _ = _gateway(tmp_path, client, cups=cups)
    gw.handle_command({"id": "c1", "kind": "probe", "printer": KYOCERA_JOB["printer"]})
    assert cups.submitted == []
    command = next(c for c in client.calls if c[0] == "command")
    checks = {c["id"]: c["status"] for c in command[3]["checks"]}
    assert checks["gateway"] == "ok" and checks["crm_api"] == "ok" and checks["queue"] == "ok"
    assert all(set(c) >= {"id", "label", "status", "message", "ms"} for c in command[3]["checks"])


def test_logs_have_time_level_and_filters_and_no_secrets(tmp_path):
    client = FakeClient()
    gw, state = _gateway(tmp_path, client, cups=FakeCups())
    handler = agent.EventLogHandler(state.events_path)
    agent.LOG.addHandler(handler)
    previous = agent.LOG.level
    agent.LOG.setLevel(agent.logging.INFO)
    try:
        agent.LOG.info("задание принято", extra={"stage": "submit", "job": "job-k", "cups_job": "Kyocera_M2040dn-11"})
        agent.LOG.warning("«Опора»: Bad Gateway — этап status, токен oprgw_SECRETVALUE и Bearer abc.def", extra={"stage": "status"})
        agent.LOG.error("CUPS: очередь остановлена", extra={"stage": "cups"})
    finally:
        agent.LOG.removeHandler(handler)
        agent.LOG.setLevel(previous)
    everything = gw.collect_logs({"lines": 50, "levels": ["INFO", "WARNING", "ERROR"], "sources": ["gateway"]})["logs"]
    assert [e["level"] for e in everything] == ["INFO", "WARNING", "ERROR"]
    assert everything[0]["ts"] and everything[0]["cups_job"] == "Kyocera_M2040dn-11"
    assert "SECRETVALUE" not in str(everything) and "abc.def" not in str(everything)
    only_errors = gw.collect_logs({"lines": 50, "levels": ["ERROR"], "sources": ["gateway"]})["logs"]
    assert [e["message"] for e in only_errors] == ["CUPS: очередь остановлена"]
    # Путь к файлу и команды из запроса не принимаются: лишние поля игнорируются
    weird = gw.collect_logs({"lines": "99999", "levels": ["INFO"], "sources": ["../../etc/passwd", "gateway"],
                             "path": "/etc/shadow", "command": "rm -rf /"})
    assert all(e["source"] == "gateway" for e in weird["logs"])


def test_cups_log_permission_error_is_explained(tmp_path):
    log = tmp_path / "error_log"
    log.write_text("E [21/Oct/2026:15:02:11 +0300] [Job 11] Backend ipp returned status 4 (stop printer)\n"
                   "I [21/Oct/2026:15:02:12 +0300] Saving job.cache...\n", encoding="utf-8")
    items, note = agent.read_cups_log(10, {"ERROR"}, path=str(log))
    assert note == "" and items[0]["level"] == "ERROR" and "status 4" in items[0]["message"]
    log.chmod(0)
    try:
        items, note = agent.read_cups_log(10, {"ERROR"}, path=str(log))
        if os.geteuid() != 0:
            assert items == [] and "Нет прав" in note
    finally:
        log.chmod(0o600)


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


def _server_networks():
    from app.modules.printing.catalog import DEFAULT_PRINTER_NETWORKS

    return [part for part in DEFAULT_PRINTER_NETWORKS.split(",") if part]


@pytest.mark.parametrize(
    "address",
    ["20.42.0.118", "20.0.0.1", "20.255.255.254", "10.0.0.10", "172.16.0.10", "172.31.255.254", "192.168.1.100"],
)
def test_agent_accepts_what_server_allows(address):
    """Шлюз с сетями от «Опоры» пропускает те же адреса, что сервер при сохранении."""
    assert agent.resolve_internal(address, _server_networks()) == address


@pytest.mark.parametrize("address", ["172.32.0.1", "8.8.8.8", "127.0.0.1", "224.0.0.1", "0.0.0.0"])
def test_agent_rejects_what_server_rejects(address):
    with pytest.raises(agent.PrintError):
        agent.resolve_internal(address, _server_networks())


def test_agent_without_server_list_keeps_rfc1918_only():
    with pytest.raises(agent.PrintError):
        agent.resolve_internal("20.42.0.118", [])  # до первого опроса — только RFC 1918
    assert agent.resolve_internal("192.168.1.100", []) == "192.168.1.100"


def test_agent_takes_networks_from_poll_and_skips_garbage(tmp_path):
    gw, _ = _gateway(tmp_path, FakeClient(), FakeBackend())
    gw.set_server_networks(["20.0.0.0/8", "не сеть", "10.0.0.0/8"])
    assert gw.server_networks == ["20.0.0.0/8", "10.0.0.0/8"]
    assert agent.resolve_internal("20.42.0.118", gw.allowed_networks) == "20.42.0.118"


def test_kyocera_with_cups_queue_uses_cups_backend(tmp_path, monkeypatch):
    state = agent.State(str(tmp_path))
    state.save_config({"server": "https://opora.example", "gateway_id": "g", "secret": "s"})
    gw = agent.Gateway(state, None)
    monkeypatch.setattr(agent, "cups_available", lambda: True)
    backend = gw.backend_for(
        {"connection_type": "network_ipp", "host": "20.42.0.118", "port": 631, "cups_queue": "Kyocera_M2040dn"}
    )
    assert isinstance(backend, agent.CupsQueue) and backend.queue == "Kyocera_M2040dn"
