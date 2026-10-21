"""Конфигурация приложения «Опора»."""

import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(exist_ok=True)


def _use_sqlite() -> bool:
    """Временный локальный режим без PostgreSQL (USE_SQLITE=1 / true / yes)."""
    return os.getenv("USE_SQLITE", "").strip().lower() in {"1", "true", "yes", "on"}


def _env_text(name: str, default: str) -> str:
    """Пустая переменная не затирает безопасное значение по умолчанию."""
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip()
    return value or default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _sqlite_url() -> str:
    """Файл SQLite в instance/opora.db (или DATABASE_URL=sqlite:///...)."""
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw.startswith("sqlite:"):
        return raw
    db_path = (INSTANCE_DIR / "opora.db").resolve()
    return f"sqlite:///{db_path.as_posix()}"


def _use_psycopg2(url: str) -> str:
    """postgresql:// без драйвера в SQLAlchemy 2.1 означает пакет psycopg, его нет в образе."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg2://" + url[len("postgresql://") :]
    return url


def _build_postgres_url() -> str | None:
    """Собирает URL из POSTGRES_* (пароль с спецсимволами кодируется)."""
    user = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    if not user or password is None:
        return None
    host = os.getenv("DB_HOST") or os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("DB_PORT") or os.getenv("POSTGRES_PORT", "5432")
    db_name = os.getenv("POSTGRES_DB", "opora")
    return _use_psycopg2(
        f"postgresql://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/{db_name}"
    )


def _default_database_url() -> str:
    """DATABASE_URL / USE_SQLITE / POSTGRES_*."""
    if _use_sqlite():
        return _sqlite_url()

    # Docker Compose задаёт DB_HOST=db — URL из POSTGRES_* (пароль с спецсимволами кодируется).
    if os.getenv("DB_HOST", "").strip():
        built = _build_postgres_url()
        if built:
            return built

    raw = os.getenv("DATABASE_URL", "").strip()
    if raw:
        if raw.startswith("sqlite:"):
            return raw
        return _use_psycopg2(raw)

    built = _build_postgres_url()
    if built:
        return built

    raise RuntimeError(
        "Не задана база данных. Укажите USE_SQLITE=1, DATABASE_URL или "
        "POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_HOST / POSTGRES_DB в .env"
    )


def _sqlite_connect_args() -> dict:
    """Потоки Flask + ожидание блокировки вместо мгновенного «database is locked»."""
    return {"check_same_thread": False, "timeout": 15.0}


def _engine_options(database_url: str) -> dict:
    """Параметры движка: SQLite или PostgreSQL (search_path схемы opora)."""
    if database_url.startswith("sqlite"):
        return {"connect_args": _sqlite_connect_args()}

    schema = os.getenv("POSTGRES_SCHEMA", "opora").strip() or "public"
    connect_args: dict = {"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "5"))}
    if schema and schema != "public":
        # Таблицы создаются в схеме, которой владеет приложение
        connect_args["options"] = f"-csearch_path={schema},public"
    return {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_timeout": int(os.getenv("DB_POOL_TIMEOUT", "8")),
        # 3 gunicorn × (5+5) + 2 синка × 2 ≈ 34, с запасом до max_connections Postgres
        "pool_size": int(os.getenv("DB_POOL_SIZE", "5")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "5")),
        "connect_args": connect_args,
    }


_DATABASE_URL = _default_database_url()


class Config:
    """Базовая конфигурация."""

    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-change-in-production")
    APP_NAME = os.getenv("APP_NAME", "Опора")
    APP_VERSION = os.getenv("APP_VERSION", "0.1.0")
    OPORA_ENV = os.getenv("OPORA_ENV", "development").strip().lower()

    SQLALCHEMY_DATABASE_URI = _DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS: dict = _engine_options(_DATABASE_URL)
    POSTGRES_SCHEMA = os.getenv("POSTGRES_SCHEMA", "opora").strip() or "public"
    USE_SQLITE = _DATABASE_URL.startswith("sqlite")

    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "False").lower() == "true"
    REMEMBER_COOKIE_SECURE = os.getenv("REMEMBER_COOKIE_SECURE", "False").lower() == "true"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_NAME = "opora_session"
    REMEMBER_COOKIE_NAME = "opora_remember"
    # Локальные значения. ProductionConfig подменяет их и запрещает другой origin.
    WEBAUTHN_RP_ID = "localhost"
    WEBAUTHN_RP_NAME = "ОПОРА"
    WEBAUTHN_ORIGIN = "http://localhost:5000"
    WEBAUTHN_ENFORCE_PRODUCTION_RP = False
    WEBAUTHN_CHALLENGE_TTL_SECONDS = 180
    WEBAUTHN_STEP_UP_TTL_SECONDS = 300
    WEBAUTHN_RECOVERY_TTL_SECONDS = 600
    REMEMBER_COOKIE_DURATION = timedelta(days=int(os.getenv("REMEMBER_COOKIE_DAYS", "30")))
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    # Host-only cookie: COOKIE_DOMAIN deliberately remains unset.

    CAPTCHA_ENABLED = _env_bool("CAPTCHA_ENABLED", False)
    TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY", "").strip()
    TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
    TURNSTILE_VERIFY_URL = os.getenv("TURNSTILE_VERIFY_URL", "https://challenges.cloudflare.com/turnstile/v0/siteverify").strip()
    TURNSTILE_TIMEOUT_SECONDS = float(os.getenv("TURNSTILE_TIMEOUT_SECONDS", "8"))
    LOGIN_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "300"))
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS = int(os.getenv("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "8"))
    LOGIN_RATE_LIMIT_COOLDOWN_SECONDS = int(os.getenv("LOGIN_RATE_LIMIT_COOLDOWN_SECONDS", "300"))
    PROXY_FIX_ENABLED = _env_bool("PROXY_FIX_ENABLED", False)
    TRUSTED_PROXY_HOPS = int(os.getenv("TRUSTED_PROXY_HOPS", "1"))

    DEVICE_GATEWAY_HOST = os.getenv("DEVICE_GATEWAY_HOST", "0.0.0.0")
    DEVICE_GATEWAY_PORT = int(os.getenv("DEVICE_GATEWAY_PORT", "5000"))
    DEVICE_HEALTH_PORT = int(os.getenv("DEVICE_HEALTH_PORT", "8081"))
    DEVICE_PROTOCOL_VERSION = os.getenv("DEVICE_PROTOCOL_VERSION", "1").strip()
    DEVICE_SECRET_ENCRYPTION_KEY = os.getenv("DEVICE_SECRET_ENCRYPTION_KEY", "").strip()
    DEVICE_AUTH_TIMEOUT_SECONDS = float(os.getenv("DEVICE_AUTH_TIMEOUT_SECONDS", "10"))
    DEVICE_MAX_FRAME_BYTES = int(os.getenv("DEVICE_MAX_FRAME_BYTES", "8192"))
    DEVICE_PING_SECONDS = int(os.getenv("DEVICE_PING_SECONDS", "25"))
    DEVICE_PONG_TIMEOUT_SECONDS = int(os.getenv("DEVICE_PONG_TIMEOUT_SECONDS", "15"))
    DEVICE_COMMAND_POLL_SECONDS = float(os.getenv("DEVICE_COMMAND_POLL_SECONDS", "1"))
    DEVICE_COMMAND_TIMEOUT_SECONDS = int(os.getenv("DEVICE_COMMAND_TIMEOUT_SECONDS", "12"))
    DEVICE_STATE_CONFIRM_TIMEOUT_SECONDS = int(os.getenv("DEVICE_STATE_CONFIRM_TIMEOUT_SECONDS", "10"))
    DEVICE_STATE_STALE_SECONDS = int(os.getenv("DEVICE_STATE_STALE_SECONDS", "90"))
    DEVICE_STATUS_POLL_MS = int(os.getenv("DEVICE_STATUS_POLL_MS", "500"))
    DEVICE_COMMANDS_ENABLED = _env_bool("DEVICE_COMMANDS_ENABLED", True)
    IRZ_GATEWAY_URL = os.getenv("IRZ_GATEWAY_URL", "http://modem-sniffer:5010").strip()
    IRZ_GATEWAY_TIMEOUT_SECONDS = float(os.getenv("IRZ_GATEWAY_TIMEOUT_SECONDS", "2"))
    IRZ_POLL_MS = int(os.getenv("IRZ_POLL_MS", "1000"))
    IRZ_AUTO_POLL_INTERVAL_SECONDS = int(os.getenv("IRZ_AUTO_POLL_INTERVAL_SECONDS", "600"))
    IRZ_DATA_FRESH_SECONDS = int(os.getenv("IRZ_DATA_FRESH_SECONDS", "900"))
    IRZ_MAP_DISPLAY_REFRESH_SECONDS = int(os.getenv("IRZ_MAP_DISPLAY_REFRESH_SECONDS", "20"))
    IRZ_CRITICAL_AFTER_SECONDS = int(os.getenv("IRZ_CRITICAL_AFTER_SECONDS", "3600"))
    IRZ_POLL_TIMEOUT_SECONDS = int(os.getenv("IRZ_POLL_TIMEOUT_SECONDS", "90"))
    IRZ_POLL_WORKERS = int(os.getenv("IRZ_POLL_WORKERS", "8"))
    IRZ_METER_TIMEZONE = os.getenv("IRZ_METER_TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"
    # Сырой hex каждого пакета. 0 — не удалять. Экран смотрит только последние 200 строк.
    IRZ_EXCHANGE_LOG_RETENTION_DAYS = int(os.getenv("IRZ_EXCHANGE_LOG_RETENTION_DAYS", "2"))
    # История опросов счётчиков. 0 — не удалять. Текущие показания живут на самом счётчике.
    IRZ_SNAPSHOT_RETENTION_DAYS = int(
        os.getenv("IRZ_SNAPSHOT_RETENTION_DAYS", os.getenv("IRZ_TELEMETRY_RETENTION_DAYS", "90"))
    )

    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = 3600

    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@opora.ru")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
    ADMIN_FULL_NAME = os.getenv("ADMIN_FULL_NAME", "Администратор системы")

    UPLOAD_FOLDER = INSTANCE_DIR / "uploads"
    # Лимит всего запроса (несколько файлов). По умолчанию 64 МБ, через .env: MAX_UPLOAD_MB=100
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_MB", "64")) * 1024 * 1024
    MAX_UPLOAD_FILES = int(os.getenv("MAX_UPLOAD_FILES", "20"))
    MAX_UPLOAD_FILE_MB = int(os.getenv("MAX_UPLOAD_FILE_MB", "32"))
    # Print Hub: файлы для печати и конвертация (сайдкар print-worker).
    PRINT_MAX_UPLOAD_MB = int(os.getenv("PRINT_MAX_UPLOAD_MB", "25"))
    PRINT_MAX_PAGES = int(os.getenv("PRINT_MAX_PAGES", "500"))
    PRINT_TEMP_TTL_HOURS = int(os.getenv("PRINT_TEMP_TTL_HOURS", "24"))
    PRINT_CONVERT_TIMEOUT = int(os.getenv("PRINT_CONVERT_TIMEOUT", "120"))
    PRINT_SOFFICE_BIN = os.getenv("PRINT_SOFFICE_BIN", "soffice")
    # Сети, в которых могут стоять принтеры (только для Print Hub — не для других
    # проверок адресов в CRM). Тот же список шлюз получает при каждом опросе.
    # 20.0.0.0/8 — внутренняя адресация организации.
    PRINT_ALLOWED_NETWORKS = os.getenv(
        "PRINT_ALLOWED_NETWORKS",
        "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,20.0.0.0/8,fc00::/7,fe80::/10",
    )
    # 1 — готовить файл прямо в запросе (локальная разработка без print-worker).
    PRINT_CONVERT_INLINE = os.getenv("PRINT_CONVERT_INLINE", "0").strip() == "1"
    MESSENGER_ONLINE_TIMEOUT = int(os.getenv("MESSENGER_ONLINE_TIMEOUT", "120"))
    MESSENGER_POLL_INTERVAL_MS = int(os.getenv("MESSENGER_POLL_INTERVAL_MS", "8000"))
    # Короткий poll вместо SSE: не держит воркеры gunicorn
    # Реже опрос непрочитанных — меньше нагрузка на воркеры при открытых вкладках
    # Чаще опрос непрочитанных — звук и тосты приходят быстрее (можно поднять в .env).
    MESSENGER_UNREAD_INTERVAL_MS = int(os.getenv("MESSENGER_UNREAD_INTERVAL_MS", "10000"))
    WEB_PUSH_VAPID_PUBLIC_KEY = os.getenv("WEB_PUSH_VAPID_PUBLIC_KEY", "").strip()
    WEB_PUSH_VAPID_PRIVATE_KEY = os.getenv("WEB_PUSH_VAPID_PRIVATE_KEY", "").strip()
    WEB_PUSH_VAPID_SUBJECT = os.getenv("WEB_PUSH_VAPID_SUBJECT", "").strip()

    # Серверные адресные подсказки. Браузер к Nominatim напрямую не обращается.
    GEOCODING_PROVIDER = os.getenv("GEOCODING_PROVIDER", "nominatim").strip().lower()
    NOMINATIM_BASE_URL = os.getenv(
        "NOMINATIM_BASE_URL", "https://nominatim.openstreetmap.org"
    ).strip()
    NOMINATIM_USER_AGENT = os.getenv(
        "NOMINATIM_USER_AGENT",
        "OPORA-address/0.1 (configure NOMINATIM_USER_AGENT)",
    ).strip()
    NOMINATIM_VIEWBOX = os.getenv(
        "NOMINATIM_VIEWBOX",
        "41.17,61.07,53.92,56.03",
    ).strip()
    GEOCODING_TIMEOUT_SECONDS = float(os.getenv("GEOCODING_TIMEOUT_SECONDS", "2.5"))
    # Подсказки в форме не ждут внешний геокодер: иначе ввод адреса «молчит».
    GEOCODING_SUGGEST_TIMEOUT_SECONDS = float(
        os.getenv("GEOCODING_SUGGEST_TIMEOUT_SECONDS", "2.5")
    )
    GEOCODING_CACHE_TTL_SECONDS = float(
        os.getenv("GEOCODING_CACHE_TTL_SECONDS", "600")
    )
    GEOCODING_CACHE_MAX_SIZE = int(os.getenv("GEOCODING_CACHE_MAX_SIZE", "512"))
    NOMINATIM_RATE_LIMIT_SECONDS = float(
        os.getenv("NOMINATIM_RATE_LIMIT_SECONDS", "1.0")
    )
    ADDRESS_SUGGESTION_LIMIT = int(os.getenv("ADDRESS_SUGGESTION_LIMIT", "8"))
    ADDRESS_SELECTION_TOKEN_MAX_AGE = int(
        os.getenv("ADDRESS_SELECTION_TOKEN_MAX_AGE", "3600")
    )
    # Photon совместим с Nominatim, но подключается только явной настройкой.
    PHOTON_BASE_URL = os.getenv("PHOTON_BASE_URL", "").strip()
    PHOTON_REGION_BIAS = os.getenv("PHOTON_REGION_BIAS", "Киров, Кировская область").strip()
    GEOCODER_FALLBACK_PROVIDER = os.getenv("GEOCODER_FALLBACK_PROVIDER", "").strip().lower()
    GEO_DATA_HOST_PATH = os.getenv("GEO_DATA_HOST_PATH", "/opt/opora/data/geo").strip()
    GEO_DATA_CONTAINER_PATH = os.getenv("GEO_DATA_CONTAINER_PATH", "/data/geo").strip()
    # MapLibre получает стиль из конфигурации: JS не должен знать адрес tiles provider.
    MAP_PROVIDER = os.getenv("MAP_PROVIDER", "maplibre").strip().lower()
    MAP_FRONTEND_PROVIDER = os.getenv("MAP_FRONTEND_PROVIDER", "maplibre").strip().lower()
    MAPLIBRE_STYLE_URL = os.getenv(
        "MAPLIBRE_STYLE_URL", "https://tiles.openfreemap.org/styles/liberty"
    ).strip()
    MAP_CENTER_LNG = _env_float("MAP_CENTER_LNG", 49.668)
    MAP_CENTER_LAT = _env_float("MAP_CENTER_LAT", 58.6035)
    MAP_ZOOM = _env_float("MAP_ZOOM", 12)
    MAP_MIN_ZOOM = _env_float("MAP_MIN_ZOOM", 8)
    MAP_MAX_ZOOM = _env_float("MAP_MAX_ZOOM", 20)
    MAP_ENTRANCE_MIN_ZOOM = _env_float("MAP_ENTRANCE_MIN_ZOOM", 17)
    # По умолчанию дорогу считает публичный OSRM. Свой Valhalla задаётся в .env.
    # ROUTING_PROVIDER=off выключает маршруты, не подменяя их прямой линией.
    ROUTING_PROVIDER = os.getenv("ROUTING_PROVIDER", "osrm").strip().lower()
    ROUTING_BASE_URL = os.getenv("ROUTING_BASE_URL", "https://router.project-osrm.org").strip()
    VALHALLA_BASE_URL = os.getenv("VALHALLA_BASE_URL", "").strip()
    ROUTING_TIMEOUT_SECONDS = float(os.getenv("ROUTING_TIMEOUT_SECONDS", "8"))
    ROUTING_RETRIES = int(os.getenv("ROUTING_RETRIES", "1"))
    ROUTING_CACHE_TTL_SECONDS = int(os.getenv("ROUTING_CACHE_TTL_SECONDS", "900"))
    ROUTING_CACHE_MAX_SIZE = int(os.getenv("ROUTING_CACHE_MAX_SIZE", "512"))
    NEARBY_ROUTE_DISTANCE_METERS = int(os.getenv("NEARBY_ROUTE_DISTANCE_METERS", "1500"))
    NEARBY_ROUTE_TOLERANCE_METERS = int(os.getenv("NEARBY_ROUTE_TOLERANCE_METERS", "200"))
    NEARBY_ROUTING_CANDIDATE_LIMIT = int(os.getenv("NEARBY_ROUTING_CANDIDATE_LIMIT", "20"))
    MESSENGER_USER_LOOKUP_LIMIT = int(os.getenv("MESSENGER_USER_LOOKUP_LIMIT", "50"))

    EIS_SYNC_HOURS = os.getenv("EIS_SYNC_HOURS", "12,18").strip()
    EIS_SYNC_TIMEZONE = os.getenv("EIS_SYNC_TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"
    EIS_SYNC_PAGES = int(os.getenv("EIS_SYNC_PAGES", "20"))
    EIS_SYNC_PER_PAGE = os.getenv("EIS_SYNC_PER_PAGE", "_50").strip() or "_50"
    EIS_SYNC_DELAY = float(os.getenv("EIS_SYNC_DELAY", "1.2"))
    EIS_SYNC_STALE_MINUTES = int(os.getenv("EIS_SYNC_STALE_MINUTES", "120"))
    EIS_YEAR_FROM = int(os.getenv("EIS_YEAR_FROM", "2025"))
    EIS_YEAR_TO = int(os.getenv("EIS_YEAR_TO", "2100"))

    INQUIRY_MAILBOX = os.getenv("INQUIRY_MAILBOX", "kirovsvet@mail.ru").strip() or "kirovsvet@mail.ru"
    INQUIRY_IMAP_HOST = os.getenv("INQUIRY_IMAP_HOST", "imap.mail.ru").strip() or "imap.mail.ru"
    INQUIRY_IMAP_PORT = int(os.getenv("INQUIRY_IMAP_PORT", "993"))
    INQUIRY_IMAP_USER = os.getenv("INQUIRY_IMAP_USER", "").strip() or INQUIRY_MAILBOX
    INQUIRY_IMAP_PASSWORD = os.getenv("INQUIRY_IMAP_PASSWORD", "").strip().strip('"').strip("'")
    INQUIRY_IMAP_FOLDER = os.getenv("INQUIRY_IMAP_FOLDER", "INBOX").strip() or "INBOX"
    INQUIRY_FETCH_LIMIT = int(os.getenv("INQUIRY_FETCH_LIMIT", "15"))
    INQUIRY_SYNC_INTERVAL_SECONDS = int(os.getenv("INQUIRY_SYNC_INTERVAL_SECONDS", "120"))
    INQUIRY_YEAR_FROM = int(os.getenv("INQUIRY_YEAR_FROM", "2026"))

    # Профилировщик полностью выключен по умолчанию и никогда не пишет SQL-параметры.
    PERFORMANCE_PROFILER_ENABLED = _env_bool("PERFORMANCE_PROFILER_ENABLED")
    PERFORMANCE_PROFILER_LOG_ALL = _env_bool("PERFORMANCE_PROFILER_LOG_ALL")
    PERFORMANCE_PROFILER_RESPONSE_HEADERS = _env_bool(
        "PERFORMANCE_PROFILER_RESPONSE_HEADERS"
    )
    PERFORMANCE_SLOW_REQUEST_MS = int(os.getenv("PERFORMANCE_SLOW_REQUEST_MS", "500"))
    PERFORMANCE_SLOW_QUERY_MS = int(os.getenv("PERFORMANCE_SLOW_QUERY_MS", "100"))
    PERFORMANCE_QUERY_COUNT_WARNING = int(
        os.getenv("PERFORMANCE_QUERY_COUNT_WARNING", "30")
    )


class DevelopmentConfig(Config):
    """Конфигурация для разработки (PostgreSQL)."""

    DEBUG = True
    TESTING = False
    WEBAUTHN_RP_ID = _env_text("WEBAUTHN_RP_ID", "localhost")
    WEBAUTHN_RP_NAME = _env_text("WEBAUTHN_RP_NAME", "ОПОРА")
    WEBAUTHN_ORIGIN = _env_text("WEBAUTHN_ORIGIN", "http://localhost:5000").rstrip("/")
    WEBAUTHN_ENFORCE_PRODUCTION_RP = False


class ProductionConfig(Config):
    """Конфигурация для production (PostgreSQL)."""

    DEBUG = False
    TESTING = False
    # По умолчанию False: сайт в локальной сети по HTTP.
    # За HTTPS выставьте SESSION_COOKIE_SECURE=True в .env
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "False").lower() == "true"
    REMEMBER_COOKIE_SECURE = os.getenv("REMEMBER_COOKIE_SECURE", "False").lower() == "true"
    # Passkey выпускается только для нового домена. Пустые переменные не подменяют его.
    WEBAUTHN_RP_ID = _env_text("WEBAUTHN_RP_ID", "opora.truthqwark.ru")
    WEBAUTHN_RP_NAME = _env_text("WEBAUTHN_RP_NAME", "ОПОРА")
    WEBAUTHN_ORIGIN = _env_text("WEBAUTHN_ORIGIN", "https://opora.truthqwark.ru").rstrip("/")
    WEBAUTHN_ENFORCE_PRODUCTION_RP = True


class TestingConfig(Config):
    """Конфигурация для тестов (отдельный URL или in-memory SQLite)."""

    TESTING = True
    DEBUG = True
    WTF_CSRF_ENABLED = False
    # Тесты не ходят в публичный OSRM. Пустые значения — маршруты выключены.
    ROUTING_PROVIDER = ""
    ROUTING_BASE_URL = ""
    VALHALLA_BASE_URL = ""
    # Тесты не читают production origin из окружения разработчика.
    WEBAUTHN_RP_ID = "localhost"
    WEBAUTHN_RP_NAME = "ОПОРА"
    WEBAUTHN_ORIGIN = "http://localhost"
    WEBAUTHN_ENFORCE_PRODUCTION_RP = False

    @classmethod
    def _test_uri(cls) -> str:
        raw = os.getenv("TEST_DATABASE_URL", "").strip()
        if raw:
            return raw
        return "sqlite:///:memory:"

    SQLALCHEMY_DATABASE_URI = None  # задаётся в get_config
    SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": _sqlite_connect_args()}


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
    "default": DevelopmentConfig,
}


def get_config(config_name: str | None = None) -> type[Config]:
    """Возвращает класс конфигурации по имени окружения."""
    name = config_name or os.getenv("FLASK_ENV", "development")
    config_cls = config_by_name.get(name, DevelopmentConfig)

    if config_cls is TestingConfig:
        uri = TestingConfig._test_uri()
        config_cls.SQLALCHEMY_DATABASE_URI = uri
        if uri.startswith("sqlite"):
            config_cls.SQLALCHEMY_ENGINE_OPTIONS = {
                "connect_args": _sqlite_connect_args()
            }
        else:
            config_cls.SQLALCHEMY_ENGINE_OPTIONS = {
                "pool_pre_ping": True,
                "pool_recycle": 300,
            }
    return config_cls
