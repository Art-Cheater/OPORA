"""PostgreSQL URL должен указывать драйвер, который есть в образе."""

from app.config import _use_psycopg2


def test_bare_postgres_url_uses_installed_psycopg2():
    assert _use_psycopg2("postgresql://user:secret@db:5432/opora") == (
        "postgresql+psycopg2://user:secret@db:5432/opora"
    )
    assert _use_psycopg2("postgres://user:secret@db:5432/opora") == (
        "postgresql+psycopg2://user:secret@db:5432/opora"
    )


def test_explicit_driver_and_sqlite_stay_untouched():
    explicit = "postgresql+psycopg2://user:secret@db:5432/opora"
    assert _use_psycopg2(explicit) == explicit
    assert _use_psycopg2("sqlite:///opora.db") == "sqlite:///opora.db"
