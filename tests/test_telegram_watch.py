"""Пульт Telegram: телефон, тревога, журнал и подпись ответа."""

from __future__ import annotations

import hashlib
import hmac
import json
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from watch.logic import (
    claims_admin,
    classify_line,
    delivery_note,
    format_day_stats,
    ignore_ips,
    normalize_phone,
    phone_from_start,
    phone_payload,
    probe_hits,
    recent_pages,
    redact,
    signature_ok,
    tick,
)
from watch.store import Store

ROOT = Path(__file__).parents[1]


def test_deploy_does_not_recalculate_districts():
    text = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert "repair-request-districts" not in text
    assert "пересчёт районов" not in text.lower()
site_link = SourceFileLoader("ks_telegram_link", str(ROOT / "site" / "telegram_link.py")).load_module()


def test_phone_normalizes_russian_mobile():
    assert normalize_phone("+7 (900) 111-22-33") == "79001112233"
    assert normalize_phone("8 900 111 22 33") == "79001112233"
    assert normalize_phone("9001112233") == "79001112233"
    assert normalize_phone("76-00-00") is None
    assert normalize_phone("") is None


def test_start_payload_matches_public_site_and_rejects_tampering():
    secret = "s" * 16
    phone = "79001112233"
    payload = phone_payload(phone, secret)
    assert payload == site_link.phone_payload(phone, secret)
    assert phone_from_start(payload, secret) == phone
    assert phone_from_start(payload[:-1] + ("0" if payload[-1] != "0" else "1"), secret) is None
    assert phone_from_start(payload, "other-secret") is None


def test_public_link_uses_bot_username(monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_KEY", "s" * 16)
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "KirovSvetDesk")
    monkeypatch.setenv("TELEGRAM_BOT_META", str(tmp_path / "missing.json"))
    assert site_link.start_url("+7 900 111-22-33") == (
        "https://t.me/KirovSvetDesk?start=" + phone_payload("79001112233", "s" * 16)
    )
    monkeypatch.delenv("TELEGRAM_BOT_USERNAME")
    assert site_link.start_url("+7 900 111-22-33") is None


def test_admin_claim_accepts_suffix_or_full_token_only():
    token = "123456789:AA" + "q" * 20
    assert claims_admin(token[-8:], token) is True
    assert claims_admin(token, token) is True
    assert claims_admin("zzzzzzzz", token) is False
    assert claims_admin(token[-7:], token) is False


def test_alert_repeats_until_ack_and_fires_again_after_recovery():
    state, kind = tick(None, True, 0, 40)
    assert kind is None and state["ok"] is True
    state, kind = tick(state, False, 10, 40)
    assert kind == "down" and state["count"] == 1
    state, kind = tick(state, False, 30, 40)
    assert kind is None
    state, kind = tick(state, False, 50, 40)
    assert kind == "remind" and state["count"] == 2
    state = {**state, "acked": True}
    state, kind = tick(state, False, 200, 40)
    assert kind is None and state["acked"] is True
    state, kind = tick(state, True, 210, 40)
    assert kind == "up" and state["ok"] is True
    state, kind = tick(state, False, 220, 40)
    assert kind == "down"


def test_office_ip_is_absent_from_visits_and_probes():
    office = "92.39.73.254"
    assert office in ignore_ips()
    lines = [
        f'2026-10-19T08:00:00+00:00 kirovsvet.truthqwark.ru {office} "GET /soobshit/ HTTP/1.1" 200',
        '2026-10-19T08:00:01+00:00 kirovsvet.truthqwark.ru 203.0.113.8 "GET /wp-login.php HTTP/1.1" 404',
        '2026-10-19T08:00:02+00:00 opora.truthqwark.ru 203.0.113.9 "GET /requests/ HTTP/1.1" 200',
        '2026-10-19T08:00:03+00:00 opora.truthqwark.ru 203.0.113.9 "GET /static/app.js HTTP/1.1" 200',
        '203.0.113.10 - - [19/Oct/2026:08:00:04 +0300] "GET /.env HTTP/1.1" 404 12 "-" "-"',
        f'{office} - - [19/Oct/2026:08:00:05 +0300] "GET /.env HTTP/1.1" 404 12 "-" "-"',
    ]
    ignored = ignore_ips()
    assert classify_line(lines[0], ignored) is None
    probes = probe_hits(lines, ignored)
    assert office not in probes
    assert probes["203.0.113.8"] == ["/wp-login.php"]
    assert probes["203.0.113.10"] == ["/.env"]
    pages = recent_pages(lines, ignored)
    assert pages == [("opora.truthqwark.ru /requests/", 1)]


def test_stats_text_lists_pages_without_calling_them_attacks():
    text = format_day_stats(views=4, people=2, pages=[("/soobshit/", 3), ("/karta/", 1)], tickets={"new": 1, "repeat": 0, "blocked": 2})
    assert "без рабочего IP" in text
    assert "/soobshit/ — 3" in text
    assert "отклонённых 2" in text


def test_redact_and_signature_and_delivery_note():
    assert redact("token=abcd password=zzzz", ["abcd", "zzzz"]) == "token=*** password=***"
    body = b'{"a":1}'
    sign = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert signature_ok("secret", body, sign) is True
    assert signature_ok("secret", body, "0" * len(sign)) is False
    assert delivery_note({"delivered": True}) == "Сообщение ушло в Telegram на этот номер."
    assert "ещё не открыл бота" in delivery_note({"queued": True})


def test_request_page_has_telegram_reply(admin_client):
    response = admin_client.post(
        "/requests/new",
        data={
            "number": "26-7781",
            "address": "Ленина 1",
            "received_at": "2026-10-19T10:00",
            "dispatcher_name": "Иванова А.С.",
            "applicant_name": "Тест",
            "phone": "+7 900 111-22-33",
            "priority": "medium",
            "submit": "Сохранить",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200, response.get_data(as_text=True)[:500]
    page = response.get_data(as_text=True)
    assert "Ответить в Telegram" not in page
    assert "Дать обратную связь" not in page
    assert "/telegram" not in page


def test_store_queues_reply_until_phone_is_linked(tmp_path):
    store = Store(str(tmp_path / "state.sqlite"))
    store.init()
    assert store.get_meta("owner") is None
    store.set_meta("owner", "42")
    assert store.get_meta("owner") == "42"
    store.enqueue("79001112233", "Кировсвет\n\nСвет включили", "2026-10-19T00:00:00+00:00")
    assert store.chat_for_phone("79001112233") is None
    assert len(store.pending("79001112233")) == 1
    store.link_phone("79001112233", 7, "2026-10-19T00:01:00+00:00")
    assert store.chat_for_phone("79001112233") == 7
    item_id, body = store.pending("79001112233")[0]
    assert "Свет включили" in body
    store.mark_sent(item_id, "2026-10-19T00:02:00+00:00")
    assert store.pending("79001112233") == []


def test_post_reply_does_not_blame_the_token_when_the_container_is_down():
    from app.core.exceptions import ValidationError
    from app.modules.requests.telegram_bridge import post_reply

    with pytest.raises(ValidationError) as caught:
        post_reply("79001112233", "Готово", "Э-26-1", secret="s" * 16, url="http://127.0.0.1:1/reply")
    text = str(caught.value)
    assert "opora_telegram_watch" in text
    assert "Вставьте токен" not in text


def test_post_reply_reads_bot_result():
    from app.modules.requests.telegram_bridge import outcome_message, post_reply

    captured = {}

    class _Body:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def opener(request, timeout=8):
        captured["url"] = request.full_url
        captured["sign"] = request.get_header("X-opora-sign")
        captured["timeout"] = timeout
        return _Body({"ok": True, "delivered": False, "queued": True})

    result = post_reply("79001112233", "Готово", "Э-26-1", secret="s" * 16, url="http://watch/reply", opener=opener)
    assert captured["url"] == "http://watch/reply"
    assert captured["sign"]
    assert outcome_message(result).startswith("Номер ещё не открыл бота")
