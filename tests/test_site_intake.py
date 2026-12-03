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


def test_browser_multipart_keeps_address_type_and_photo():
    import io

    server = SourceFileLoader("ks_server", str(ROOT / "site" / "server.py")).load_module()
    boundary = "----opora"
    photo = b"\xff\xd8\xff\xd9"
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\noff\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="address"\r\n\r\nулица Ленина, 1\r\n',
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="photos"; filename="photo.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n"
        ),
    ]
    raw = parts[0].encode() + parts[1].encode("utf-8") + parts[2].encode() + photo + f"\r\n--{boundary}--\r\n".encode()

    class Handler:
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(raw)),
        }
        rfile = io.BytesIO(raw)

    fields, files = server._read_form(Handler())
    assert fields["type"] == "off"
    assert fields["address"] == "улица Ленина, 1"
    assert files == [("photo.jpg", photo)]


def test_site_ticket_ignores_name_phone_and_email():
    parsed = intake._prepare({
        "type": "off",
        "address": "улица Ленина, 1",
        "name": "Иван Иванов",
        "phone": "+7 900 111-22-33",
        "email": "ivan@example.com",
        "comment": "не горит",
    })
    assert "name" not in parsed
    assert "phone" not in parsed
    assert "email" not in parsed
    text = intake._description(parsed["what"], parsed["pole"], parsed["comment"], parsed["falling"])
    assert "Иван" not in text
    assert "900" not in text
    assert "ivan@" not in text
    assert "Почта" not in text
    assert "не горит" in text


def test_ticket_form_drops_contact_fields():
    import io

    server = SourceFileLoader("ks_server_contacts", str(ROOT / "site" / "server.py")).load_module()
    boundary = "----opora-contacts"
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\noff\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="address"\r\n\r\nулица Ленина, 1\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="name"\r\n\r\nИван\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="phone"\r\n\r\n+7 900 111-22-33\r\n',
        f'--{boundary}\r\nContent-Disposition: form-data; name="email"\r\n\r\nivan@example.com\r\n',
    ]
    raw = "".join(parts).encode("utf-8") + f"--{boundary}--\r\n".encode()

    class Handler:
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(raw)),
        }
        rfile = io.BytesIO(raw)

    fields, files = server._read_form(Handler())
    assert fields["type"] == "off"
    assert fields["address"] == "улица Ленина, 1"
    assert "name" not in fields
    assert "phone" not in fields
    assert "email" not in fields
    assert files == []


def test_electronic_journal_is_separate_from_dispatcher_numbers():
    from app.modules.requests.journals import JOURNAL_ELECTRONIC, REQUEST_JOURNALS

    codes = [code for code, _name, _order in REQUEST_JOURNALS]
    assert JOURNAL_ELECTRONIC in codes
    assert "Электронные заявки" in {name for _code, name, _order in REQUEST_JOURNALS}
