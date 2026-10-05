"""Номера заявок с сайта: Э-26-1, без подмены внутренних 25-114."""

import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "site"))
intake = SourceFileLoader("ks_intake", str(ROOT / "site" / "intake.py")).load_module()


def test_electronic_number_starts_at_one_for_the_year():
    assert intake.format_electronic(2026, 1) == "Э-26-1"
    assert intake.format_electronic(2025, 114) == "Э-25-114"


def test_lookup_accepts_electronic_and_dispatcher_numbers():
    assert intake.canonical_number("э-26-1") == "Э-26-1"
    assert intake.canonical_number("E-26-12") == "Э-26-12"
    assert intake.canonical_number("е-26-3") == "Э-26-3"
    assert intake.canonical_number("25-114") == "25-114"
    assert intake.canonical_number("004812") is None
    assert intake.canonical_number("кс-26-004812") is None


def test_electronic_journal_is_separate_from_dispatcher_numbers():
    from app.modules.requests.journals import JOURNAL_ELECTRONIC, REQUEST_JOURNALS

    codes = [code for code, _name, _order in REQUEST_JOURNALS]
    assert JOURNAL_ELECTRONIC in codes
    assert "Электронные заявки" in {name for _code, name, _order in REQUEST_JOURNALS}
