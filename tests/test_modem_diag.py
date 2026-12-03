"""Разбор ответов BGS2T без подключённого модема."""

from modem.diag import (
    AtReply,
    build_report,
    csq_dbm,
    parse_creg,
    parse_csq,
    parse_reply,
    port_rank,
)
import pytest

from modem.link import AtLink, LinkError, probe


class _FakePort:
    def __init__(self, script, **kwargs):
        self.script = script
        self.baudrate = kwargs.get("baudrate")
        self.buffer = b""
        self.dtr = False
        self.rts = False
        self.closed = False
        self.kwargs = kwargs

    def reset_input_buffer(self):
        self.buffer = b""

    def write(self, data):
        answer = self.script.get((self.baudrate, data), b"")
        self.buffer += answer

    def flush(self):
        return None

    def read(self, size):
        chunk = self.buffer[:size]
        self.buffer = self.buffer[size:]
        return chunk

    @property
    def in_waiting(self):
        return len(self.buffer)

    def close(self):
        self.closed = True


def _factory(script):
    def factory(**kwargs):
        return _FakePort(script, **kwargs)

    return factory


def test_parse_reply_strips_echo_and_stops_at_ok():
    reply = parse_reply("AT+CSQ\r\r\n+CSQ: 18,99\r\nOK\r\n", "AT+CSQ")

    assert reply.ok
    assert reply.lines == ("+CSQ: 18,99",)


def test_parse_reply_keeps_cme_error():
    reply = parse_reply("\r\n+CME ERROR: SIM not inserted\r\n", "AT+CPIN?")

    assert not reply.ok
    assert reply.complete
    assert reply.terminator == "+CME ERROR: SIM not inserted"


def test_parse_reply_is_incomplete_without_final_line():
    reply = parse_reply("\r\n+CSQ: 10,99\r\n", "AT+CSQ")

    assert not reply.complete


def test_signal_and_registration_parsers():
    assert parse_csq("+CSQ: 18,99") == (18, 99)
    assert csq_dbm(18) == -77
    assert csq_dbm(99) is None
    assert parse_creg("+CREG: 0,1") == 1
    assert parse_creg("+CREG: 5") == 5


def test_bluetooth_ports_are_left_alone():
    assert port_rank("COM4", "Standard Serial over Bluetooth link", "") == 2
    assert port_rank("COM5", "USB Serial Port", "FTDI") == 0
    assert port_rank("COM1", "Communications Port", "") == 1


def test_report_is_ready_when_sim_network_and_smsc_are_present():
    replies = {
        "model": AtReply("AT+CGMM", ("BGS2-T",), "OK", ""),
        "revision": AtReply("AT+CGMR", ("REVISION 01.100",), "OK", ""),
        "imei": AtReply("AT+CGSN", ("356789012345678",), "OK", ""),
        "pin": AtReply("AT+CPIN?", ("+CPIN: READY",), "OK", ""),
        "signal": AtReply("AT+CSQ", ("+CSQ: 18,99",), "OK", ""),
        "registration": AtReply("AT+CREG?", ("+CREG: 0,1",), "OK", ""),
        "operator": AtReply("AT+COPS?", ('+COPS: 0,0,"MTS"',), "OK", ""),
        "smsc": AtReply("AT+CSCA?", ('+CSCA: "+79168999100",145',), "OK", ""),
        "storage": AtReply("AT+CPMS?", ('+CPMS: "SM",1,20,"SM",1,20,"SM",1,20',), "OK", ""),
    }

    report = build_report("COM5", 115200, replies)

    assert report.ready
    text = report.text()
    assert "BGS2-T" in text
    assert "356789012345678" in text
    assert "-77 дБм" in text
    assert "MTS" in text
    assert "Сообщения не отправлялись" in text


def test_report_explains_missing_sim_and_network():
    replies = {
        "pin": AtReply("AT+CPIN?", (), "+CME ERROR: SIM not inserted", ""),
        "signal": AtReply("AT+CSQ", ("+CSQ: 99,99",), "OK", ""),
        "registration": AtReply("AT+CREG?", ("+CREG: 0,2",), "OK", ""),
        "operator": AtReply("AT+COPS?", (), None, ""),
        "smsc": AtReply("AT+CSCA?", (), "+CME ERROR: unknown", ""),
    }

    report = build_report("COM3", 9600, replies)

    assert not report.ready
    text = report.text()
    assert "SIM not inserted" in text
    assert "поиск сети" in text
    assert "К отправке не готов" in text


def test_probe_reports_dead_ch340_uart():
    def factory(**kwargs):
        raise serial_error()

    with pytest.raises(LinkError, match="ошибка 31"):
        probe("COM6", (115200, 9600), factory)


def serial_error():
    return OSError(
        "Cannot configure port, something went wrong. "
        "Original message: PermissionError(13, 'Подсоединенное к системе устройство не работает.', None, 31)"
    )


def test_probe_stops_when_windows_refuses_the_port():
    def factory(**kwargs):
        raise PermissionError(13, "Отказано в доступе.", None, 5)

    with pytest.raises(LinkError, match="открыть его нельзя"):
        probe("COM6", (115200, 9600), factory)


def test_probe_keeps_the_baud_that_answers_at():
    script = {
        (115200, b"AT\r"): b"",
        (9600, b"AT\r"): b"\r\nOK\r\n",
    }

    baud, link = probe("COM5", (115200, 9600), _factory(script))

    assert baud == 9600
    assert isinstance(link, AtLink)
    link.close()
    assert link.port.closed
    assert link.port.rts is True
    assert link.port.dtr is True
