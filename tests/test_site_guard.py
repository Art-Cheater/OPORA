"""Лимиты сайта: один адрес не шлёт пачку, три тысячи заявок за сутки не проходят."""

import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "site"))
guard = SourceFileLoader("ks_guard", str(ROOT / "site" / "guard.py")).load_module()
intake = SourceFileLoader("ks_intake_match", str(ROOT / "site" / "intake.py")).load_module()


def test_three_thousand_reports_stop_at_the_daily_cap():
    allowed = 0
    for _ in range(3000):
        verdict = guard.verdict_from_counts(
            ip_hour=0, ip_day=0, all_minute=0, all_hour=0, all_day=allowed
        )
        if verdict is None:
            allowed += 1
    assert allowed == guard.GLOBAL_DAY
    assert allowed < 3000
    assert guard.verdict_from_counts(
        ip_hour=0, ip_day=0, all_minute=0, all_hour=0, all_day=allowed
    ) == "busy"


def test_one_ip_cannot_send_a_stack_of_tickets():
    allowed = 0
    for _ in range(100):
        verdict = guard.verdict_from_counts(
            ip_hour=0, ip_day=allowed, all_minute=0, all_hour=0, all_day=0
        )
        if verdict is None:
            allowed += 1
    assert allowed == guard.IP_DAY
    assert guard.verdict_from_counts(
        ip_hour=guard.IP_HOUR, ip_day=0, all_minute=0, all_hour=0, all_day=0
    ) == "limit"


def test_form_token_waits_is_bound_to_ip_and_cannot_be_reused():
    token = guard.issue_token("10.0.0.8", now=1_000)
    assert guard.token_ok(token, "10.0.0.8", now=1_001) is False
    assert guard.token_ok(token, "10.0.0.9", now=1_010) is False
    assert guard.token_ok(token, "10.0.0.8", now=1_010) is True
    assert guard.token_ok(token, "10.0.0.8", now=1_020) is False


def test_same_house_matches_and_a_different_house_does_not():
    assert intake.addresses_match("ул. Ленина, д. 10", "Ленина 10")
    assert intake.addresses_match("проспект Октябрьский, 110", "пр-т Октябрьский 110")
    assert intake.addresses_match("Ленина 10", "ул. Ленина, 10а")
    assert not intake.addresses_match("Ленина 1", "Ленина 10")
    assert not intake.addresses_match("Ленина", "Ленина 10")
    assert intake.same_fault("Не горит, один фонарь", "Не горит")
    assert not intake.same_fault("Горит днём", "Не горит")
