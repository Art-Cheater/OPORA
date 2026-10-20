"""Application factory — точка входа в приложение «Опора»."""

from pathlib import Path

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import get_config
from app.extensions import csrf, db, login_manager, migrate
from app.modules.auth.repositories import UserRepository
from app.modules.registry import register_blueprints


def _is_static_request(request) -> bool:
    """True для CSS/JS/шрифтов: без сессии, аудита и запросов в БД."""
    return request.endpoint == "static" or (request.path or "").startswith("/static/")


def create_app(config_name: str | None = None) -> Flask:
    """Создаёт и настраивает экземпляр Flask-приложения."""
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )

    app.config.from_object(get_config(config_name))
    _validate_webauthn_config(app)
    if app.config.get("PROXY_FIX_ENABLED"):
        hops = max(1, int(app.config.get("TRUSTED_PROXY_HOPS", 1)))
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)
    _reject_insecure_production_secrets(app)
    _configure_email_validator()

    _init_extensions(app)
    _register_performance_profiler(app)
    _configure_static_assets(app)
    register_blueprints(app)
    _register_audit_hooks(app)
    _register_security_hooks(app)
    _register_spa_nav(app)
    _register_error_handlers(app)
    _register_context_processors(app)
    _register_template_filters(app)
    _register_cli_commands(app)
    _ensure_upload_folder(app)

    return app


_INSECURE_SECRET_KEYS = {
    "dev-secret-key-change-in-production",
    "change-me-to-a-random-secret-key",
}
_INSECURE_ADMIN_PASSWORDS = {
    "admin123",
    "change-me-strong-password",
}


def _validate_webauthn_config(app: Flask) -> None:
    from app.modules.auth.webauthn_config import validate_webauthn_settings

    validate_webauthn_settings(
        str(app.config.get("WEBAUTHN_RP_ID") or ""),
        str(app.config.get("WEBAUTHN_ORIGIN") or ""),
        enforce_production=bool(app.config.get("WEBAUTHN_ENFORCE_PRODUCTION_RP")),
    )


def _reject_insecure_production_secrets(app: Flask) -> None:
    if app.testing or app.debug:
        return
    secret_key = (app.config.get("SECRET_KEY") or "")
    if secret_key in _INSECURE_SECRET_KEYS or secret_key.lower().startswith(("change-me", "dev-secret")):
        raise RuntimeError(
            "В production нельзя оставлять SECRET_KEY по умолчанию. Задайте свой ключ в .env."
        )
    admin_pw = (app.config.get("ADMIN_PASSWORD") or "").strip()
    if admin_pw in _INSECURE_ADMIN_PASSWORDS:
        raise RuntimeError(
            "В production задайте свой ADMIN_PASSWORD в .env (не значение из .env.example)."
        )


def _configure_email_validator() -> None:
    """Разрешает корпоративные зоны (.local) для внутренних email."""
    try:
        import email_validator

        special = list(email_validator.SPECIAL_USE_DOMAIN_NAMES)
        if "local" in special:
            special.remove("local")
            email_validator.SPECIAL_USE_DOMAIN_NAMES = special
    except Exception:
        pass


def _ensure_upload_folder(app: Flask) -> None:
    upload_folder = app.config.get("UPLOAD_FOLDER")
    if upload_folder:
        Path(upload_folder).mkdir(parents=True, exist_ok=True)


def _configure_static_assets(app: Flask) -> None:
    """Кэш статики с cache-bust (?v=RELEASE), иначе nginx immutable залипает на старом JS."""
    from app.release import RELEASE

    app.config.setdefault("SEND_FILE_MAX_AGE_DEFAULT", 60 * 60 * 24 * 30)
    # Не APP_VERSION из .env — он почти не меняется и после деплоя браузер держит битый JS.
    version = str(RELEASE)

    @app.url_defaults
    def _static_cache_bust(endpoint, values):
        if endpoint != "static" or "filename" not in values or "v" in values:
            return
        values["v"] = version

    @app.template_global()
    def static_url(filename: str) -> str:
        from flask import url_for

        return url_for("static", filename=filename, v=version)

    @app.after_request
    def _cache_static_assets(response):
        from flask import request

        if request.endpoint == "static" and response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=2592000, immutable"
        return response


def _register_audit_hooks(app: Flask) -> None:
    from app.core.audit_hooks import register_audit_hooks

    register_audit_hooks(app)


def _register_performance_profiler(app: Flask) -> None:
    from app.core.performance import register_performance_profiler

    register_performance_profiler(app)


def _init_extensions(app: Flask) -> None:
    """Инициализация Flask-расширений."""
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)
    _configure_sqlite(app)
    _ensure_postgres_schema(app)

    from app.models import (  # noqa: F401
        Attachment,
        AuditLog,
        Comment,
        Contract,
        CustomField,
        CustomFieldValue,
        FieldDefinition,
        FieldOption,
        LoginLog,
        Message,
        MessengerConversation,
        MessengerMessage,
        Notification,
        PersonalContract,
        Permission,
        Position,
        Project,
        ProjectMember,
        Defect,
        DefectCategory,
        DefectHistory,
        DefectStatus,
        Request,
        RequestDispatcher,
        RequestHistory,
        RequestJournal,
        RequestJournalCounter,
        RequestStatus,
        Waybill,
        WaybillHistory,
        WaybillMember,
        WaybillStop,
        WorkPlan,
        WorkPlanHistory,
        WorkPlanItem,
        Role,
        RoleFieldPermission,
        RolePermission,
        SystemModule,
        TenderApplication,
        TenderDocument,
        TenderProject,
        User,
        UserPresence,
        UserRole,
        UserWebAuthnCredential,
        WebAuthnChallenge,
        WebAuthnRecoveryToken,
        Wallpaper,
        Device,
        DeviceCommand,
        IRZExchangeLog,
        IRZExperiment,
        WorkObject,
    )

    @login_manager.user_loader
    def load_user(user_id: str):
        from flask import has_request_context, request

        # CSS/JS не должны грузить RBAC: иначе 304 статики ждут SQLite и висят по 5–6 с.
        if has_request_context() and _is_static_request(request):
            return None
        user = UserRepository.get_by_id(user_id)
        if user is None or user.is_blocked or not user.is_active:
            return None
        return user


def _configure_sqlite(app: Flask) -> None:
    """Включает FK и прочие pragma для SQLite."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith("sqlite"):
        return

    # Регистрируем один раз на уровне Engine (не дублируем при повторном create_app)
    if getattr(_configure_sqlite, "_registered", False):
        return

    @event.listens_for(Engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        module = getattr(dbapi_connection, "__class__", type(None)).__module__
        if not str(module).startswith("sqlite3"):
            return
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL: читатели не ждут писателей. Без этого threaded Flask + запись
        # (создание, heartbeat) стопорят соседние запросы на ~5 с (busy timeout).
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.close()

    _configure_sqlite._registered = True  # type: ignore[attr-defined]


def _ensure_postgres_schema(app: Flask) -> None:
    """Создаёт рабочую схему PostgreSQL, если задана POSTGRES_SCHEMA ≠ public."""
    from sqlalchemy import text

    uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith("postgresql"):
        return

    schema = str(app.config.get("POSTGRES_SCHEMA") or "public").strip()
    if not schema or schema == "public":
        return
    if not schema.replace("_", "").isalnum():
        raise RuntimeError(f"Недопустимое имя схемы PostgreSQL: {schema!r}")

    with app.app_context():
        with db.engine.begin() as conn:
            conn.execute(
                text(f'CREATE SCHEMA IF NOT EXISTS "{schema}" AUTHORIZATION CURRENT_USER')
            )


def _register_security_hooks(app: Flask) -> None:
    """Хуки безопасности: проверка блокировки, обработка неавторизованных."""

    @login_manager.unauthorized_handler
    def unauthorized():
        from flask import flash, redirect, request, url_for

        flash("Для доступа необходимо войти в систему.", "warning")
        next_url = request.full_path if request.full_path != "/?" else request.path
        if next_url.endswith("?"):
            next_url = next_url[:-1]
        return redirect(url_for("auth.login", next=next_url))

    @app.before_request
    def enforce_user_access():
        from flask import flash, redirect, request, url_for
        from flask_login import current_user, logout_user

        # CSS/JS не должны ходить в БД за current_user — иначе статика встаёт в очередь за HTML.
        if _is_static_request(request) or request.path == "/health":
            return

        if not current_user.is_authenticated:
            return

        if current_user.is_blocked or not current_user.is_active:
            logout_user()
            flash("Ваша учётная запись заблокирована или деактивирована.", "danger")
            return redirect(url_for("auth.login"))

    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(self), microphone=(), camera=()",
        )
        # Базовый CSP: приложение — server-rendered + inline scripts в шаблонах.
        response.headers.setdefault(
            "Content-Security-Policy",
            "frame-ancestors 'self'; base-uri 'self'; form-action 'self'",
        )
        return response


def _register_spa_nav(app: Flask) -> None:
    """Клиентский кабинет: по заголовку отдаём только середину страницы, без сайдбара."""

    @app.before_request
    def detect_spa_nav():
        from flask import g, request
        from flask_login import current_user

        g.spa_nav = False
        if request.method != "GET":
            return
        if request.headers.get("X-Opora-Nav") != "1":
            return
        if _is_static_request(request) or request.path == "/health":
            return
        path = request.path or ""
        if (path.startswith("/messenger") or path.startswith("/auth")):
            return
        if "/download" in path or path.rstrip("/").endswith("/export"):
            return
        if not getattr(current_user, "is_authenticated", False):
            return
        g.spa_nav = True

    @app.after_request
    def spa_nav_headers(response):
        from flask import g

        if getattr(g, "spa_nav", False):
            response.headers["X-Opora-Partial"] = "1"
            response.headers["Vary"] = "X-Opora-Nav, Cookie"
            response.headers["Cache-Control"] = "private, max-age=30, stale-while-revalidate=90"
        return response


def _register_error_handlers(app: Flask) -> None:
    """Регистрация обработчиков ошибок."""

    @app.errorhandler(404)
    def not_found(error):
        from flask import render_template
        from app.core.http import ajax_error, is_ajax

        if is_ajax():
            return ajax_error("Запрошенные данные не найдены.", status=404)

        return render_template("errors/404.html"), 404

    @app.errorhandler(413)
    def request_entity_too_large(error):
        from flask import flash, redirect, request, url_for
        from app.core.http import ajax_error, is_ajax

        limit_mb = int(app.config.get("MAX_CONTENT_LENGTH", 0) / (1024 * 1024)) or 64
        message = (
            f"Файлы слишком большие. Лимит загрузки — {limit_mb} МБ за один запрос "
            "(можно несколько файлов, но суммарно не больше лимита)."
        )
        if is_ajax():
            return ajax_error(message, status=413)
        flash(message, "danger")
        ref = request.referrer
        if ref:
            return redirect(ref)
        return redirect(url_for("main.index"))

    @app.errorhandler(500)
    def internal_error(error):
        from flask import render_template
        from app.core.http import ajax_error, is_ajax

        app.logger.exception("Unhandled server error: %s", error)
        db.session.rollback()
        if is_ajax():
            return ajax_error(
                "Внутренняя ошибка сервера. Повторите попытку позже.",
                status=500,
            )
        return render_template("errors/500.html"), 500

    @app.errorhandler(400)
    def bad_request(error):
        from flask import render_template
        from flask_wtf.csrf import CSRFError
        from app.core.http import ajax_error, is_ajax

        if isinstance(error, CSRFError):
            return _csrf_response()
        if is_ajax():
            return ajax_error("Некорректный запрос.", status=400)

        return render_template("errors/404.html"), 400

    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        return _csrf_response()

    def _csrf_response():
        from flask import flash, redirect, render_template, request
        from app.core.http import ajax_error, is_ajax

        message = (
            "Сессия формы устарела. Обновите страницу и повторите действие — "
            "повторный вход не требуется."
        )
        if is_ajax():
            return ajax_error(message, status=400)
        flash(message, "warning")
        ref = request.referrer
        if ref and request.url_root in ref and "/auth/login" not in ref:
            return redirect(ref)
        return render_template("errors/csrf.html", back_url=ref), 400


def _register_context_processors(app: Flask) -> None:
    """Глобальные переменные для шаблонов."""

    @app.context_processor
    def inject_globals():
        from flask import has_request_context, request
        from flask_login import current_user

        from app.core.builtin_field_service import BuiltinFieldService
        from app.core.ui_backgrounds import build_background_options, resolve_user_background_url

        max_upload_mb = int(app.config.get("MAX_CONTENT_LENGTH", 0) / (1024 * 1024)) or 64
        ui_bg_url = None
        ui_theme = None
        ui_background = "none"
        bg_options = []
        if getattr(current_user, "is_authenticated", False):
            ui_bg_url = resolve_user_background_url(current_user)
            ui_theme = current_user.ui_theme
            ui_background = current_user.ui_background or "none"
            bg_options = build_background_options(current_user)
        can_view_external_projects = False
        if getattr(current_user, "is_authenticated", False):
            from app.modules.external_projects.eligibility import user_can_view_external_projects

            can_view_external_projects = user_can_view_external_projects(current_user)
        passkey_host_ok = False
        webauthn_origin = str(app.config.get("WEBAUTHN_ORIGIN") or "")
        step_up_required = False
        step_up_ready = True
        if has_request_context():
            host = (request.host or "").split(":")[0].lower()
            passkey_host_ok = host == str(app.config.get("WEBAUTHN_RP_ID") or "").lower()
            endpoint = request.endpoint or ""
            if (
                getattr(current_user, "is_authenticated", False)
                and endpoint in {"employees.detail", "employees.edit", "employees.create"}
            ):
                from app.modules.auth.step_up import StepUpService

                step_up_required, step_up_ready = StepUpService.flags(current_user)
        return {
            "app_name": app.config["APP_NAME"],
            "app_version": app.config["APP_VERSION"],
            "max_upload_mb": max_upload_mb,
            "max_upload_files": int(app.config.get("MAX_UPLOAD_FILES", 20)),
            "messenger_poll_interval_ms": int(app.config.get("MESSENGER_POLL_INTERVAL_MS", 8000)),
            "messenger_unread_interval_ms": int(app.config.get("MESSENGER_UNREAD_INTERVAL_MS", 45000)),
            "is_builtin_visible": BuiltinFieldService.is_visible,
            "builtin_label": BuiltinFieldService.label,
            "ui_background_url": ui_bg_url,
            "ui_theme_pref": ui_theme,
            "ui_background_id": ui_background,
            "ui_background_options": bg_options,
            "passkey_host_ok": passkey_host_ok,
            "webauthn_origin": webauthn_origin,
            "step_up_required": step_up_required,
            "step_up_ready": step_up_ready,
            "can_view_external_projects": can_view_external_projects,
        }


def _register_template_filters(app: Flask) -> None:
    @app.template_filter("local_dt")
    def local_dt(value, fmt="%d.%m.%Y %H:%M"):
        from app.models.base import format_local_dt

        tz_name = app.config.get("EIS_SYNC_TIMEZONE") or "Europe/Moscow"
        return format_local_dt(value, fmt=fmt, tz_name=tz_name)


def _register_cli_commands(app: Flask) -> None:
    """Регистрация CLI-команд."""
    import click

    @app.cli.command("seed-admin")
    def seed_admin():
        """Создаёт администратора по умолчанию и назначает роль admin."""
        from app.modules.auth.services import AuthService

        AuthService.create_default_admin()
        print("Администратор создан или обновлён (роль admin назначена).")

    @app.cli.command("repair-user-access")
    def repair_user_access():
        """Назначает роль admin пользователям без ролей."""
        from app.modules.auth.services import AuthService

        fixed = AuthService.repair_users_without_roles()
        print(f"Восстановлен доступ для пользователей: {fixed}")

    @app.cli.command("seed-reference-data")
    def seed_reference_data():
        """Заполняет справочники (статусы, роли, разрешения)."""
        from app.seed.reference_data import ReferenceDataService

        ReferenceDataService.seed_all()
        print("Справочные данные заполнены.")

    @app.cli.command("seed-wallpapers")
    def seed_wallpapers():
        """Добавляет реальные фото Кирова в каталог обоев."""
        from app.modules.wallpapers.seed import WallpaperSeedService

        n = WallpaperSeedService.ensure_kirov_wallpapers()
        print(f"Обои Кирова: создано новых {n}, каталог обновлён.")

    @app.cli.command("sync-security")
    def sync_security():
        """Синхронизирует каталог модулей и разрешений (без сброса ролей)."""
        from app.seed.reference_data import ReferenceDataService

        ReferenceDataService.sync_security_roles()
        print("Каталог модулей и прав обновлён (назначения ролей не сброшены).")

    @app.cli.command("import-lighting-plan")
    @click.option(
        "--path",
        "file_path",
        required=True,
        help="Путь к Excel «План работ освещение …»",
    )
    @click.option("--user-email", default=None, help="Email пользователя для аудита (по умолчанию admin)")
    def import_lighting_plan(file_path: str, user_email: str | None):
        """Импорт объектов из Excel-плана освещения."""
        from pathlib import Path

        from app.models.auth.user import User
        from app.modules.objects.services import ObjectService

        path = Path(file_path)
        user = None
        if user_email:
            user = db.session.scalar(
                db.select(User).where(User.email == user_email.lower().strip(), User.active_filter())
            )
        if user is None:
            user = db.session.scalar(
                db.select(User).where(User.active_filter()).order_by(User.created_at.asc()).limit(1)
            )
        if user is None:
            click.echo("Нет пользователей в БД — сначала seed-admin.")
            return
        result = ObjectService.import_from_lighting_plan(path, user.id)
        click.echo(
            f"Готово: создано {result.created}, обновлено {result.updated}, "
            f"пропущено {result.skipped}, строк в файле {result.total}."
        )

    @app.cli.command("wipe-work-objects")
    def wipe_work_objects():
        """Мягко удалить все объекты (перед повторным импортом)."""
        from app.models.auth.user import User
        from app.modules.objects.services import ObjectService

        user = db.session.scalar(
            db.select(User).where(User.active_filter()).order_by(User.created_at.asc()).limit(1)
        )
        if user is None:
            click.echo("Нет пользователей в БД.")
            return
        count = ObjectService.wipe_all(user.id)
        click.echo(f"Удалено объектов: {count}")

    @app.cli.command("wipe-requests")
    def wipe_requests():
        """Полностью удалить все заявки из БД."""
        from app.models.auth.user import User
        from app.modules.requests.services import RequestService

        user = db.session.scalar(
            db.select(User).where(User.active_filter()).order_by(User.created_at.asc()).limit(1)
        )
        if user is None:
            click.echo("Нет пользователей в БД.")
            return
        count = RequestService.wipe_all(user.id)
        click.echo(f"Удалено заявок: {count}")

    @app.cli.command("eis-sync")
    @click.option("--loop", "as_loop", is_flag=True, help="Ждать 12:00 и 18:00 и запускать снова")
    @click.option("--user-email", default=None, help="Пользователь для аудита")
    def eis_sync(as_loop: bool, user_email: str | None):
        """Импорт закупок и контрактов ЕИС в Опору."""
        from app.modules.eis.scheduler import run_loop, run_once

        if as_loop:
            run_loop()
            return
        try:
            run_once(trigger="manual", user_email=user_email)
        except Exception as exc:
            click.echo(f"Ошибка импорта ЕИС: {exc}")
            raise
        click.echo("Импорт ЕИС завершён.")

    @app.cli.command("inquiry-sync")
    @click.option("--loop", "as_loop", is_flag=True, help="Забирать письма по кругу")
    def inquiry_sync(as_loop: bool):
        """Забор писем с корпоративного ящика в раздел «Обращения»."""
        from app.modules.inquiries.scheduler import run_loop, run_once

        if as_loop:
            run_loop()
            return
        run_once()
        click.echo("Забор писем завершён.")

    @app.cli.command("inquiry-purge")
    def inquiry_purge():
        """Удалить обращения старше INQUIRY_YEAR_FROM (по умолчанию 2026)."""
        from app.modules.inquiries.services import InquiryService

        removed = InquiryService.purge_older_than_year()
        year = InquiryService.mailbox_config()["year_from"]
        click.echo(f"Удалены письма старше {year}: {removed}.")

    @app.cli.command("inquiry-test")
    def inquiry_test():
        """Проверить вход в mail.ru по IMAP, письма не забирать."""
        from app.modules.inquiries.services import InquiryService

        ok, message = InquiryService.test_connection()
        click.echo(message)
        if not ok:
            raise SystemExit(1)

    @app.cli.command("dedupe-agreements")
    def dedupe_agreements():
        """Скрыть повторные договора с одним номером, оставить экземпляр с большей адресной программой."""
        from app.modules.agreements.services import AgreementService

        hidden = AgreementService.collapse_duplicates()
        click.echo(f"Убраны повторы: {hidden}.")

    @app.cli.command("documents-notify")
    @click.option("--loop", "as_loop", is_flag=True, help="Проверять сроки по кругу")
    def documents_notify(as_loop: bool):
        """Напоминания о сроках личных договоров (за месяц и за 2 недели)."""
        from app.modules.documents.scheduler import run_loop, run_once

        if as_loop:
            run_loop()
            return
        result = run_once()
        click.echo(
            f"Напоминания: месяц={result.get('month', 0)}, две недели={result.get('two_weeks', 0)}"
        )

    @app.cli.command("print-worker")
    @click.option("--loop", "as_loop", is_flag=True, help="Работать постоянно (сайдкар print-worker)")
    def print_worker(as_loop: bool):
        """Print Hub: подготовка файлов к печати, очередь, очистка временных файлов."""
        from app.modules.printing.worker import run_loop, run_once

        if as_loop:
            run_loop()
            return
        click.echo(f"print-worker: {run_once()}")

    @app.cli.command("print-worker-health")
    def print_worker_health():
        """Healthcheck контейнера print-worker: цикл обновлял отметку не позже минуты назад."""
        from app.modules.printing.worker import heartbeat_ok

        if not heartbeat_ok():
            raise SystemExit(1)
        click.echo("ok")

    @app.cli.command("irz-poll")
    @click.option("--loop", "as_loop", is_flag=True, help="Опрос IRZ по расписанию")
    def irz_poll(as_loop: bool):
        """Staggered read-only polling of live ATM21/Mercury devices."""
        from app.modules.irz.scheduler import run_loop, run_once

        if as_loop:
            run_loop()
            return
        click.echo(run_once())

    @app.cli.command("irz-verify")
    @click.option("--imei", required=True, help="IMEI подключённого ATM21")
    @click.option("--address", default=0, show_default=True, help="Сетевой адрес Mercury")
    @click.option("--command", "commands", multiple=True, default=("all",), show_default=True,
                  help="ID команды (можно несколько) или all")
    @click.option("--save", "save_path", default="", help="Сохранить fixture JSON (без IMEI)")
    def irz_verify(imei: str, address: int, commands: tuple[str, ...], save_path: str):
        """Физическая проверка read-only команд Mercury 230 через живую сессию ATM21."""
        import json as json_module

        from app.modules.irz import verify

        command_ids = verify.available_commands() if "all" in commands else list(commands)
        report = verify.run(imei, address, command_ids)
        for entry in report:
            click.echo(verify.format_entry(entry))
        if save_path:
            with open(save_path, "w", encoding="utf-8") as handle:
                json_module.dump(verify.fixture(address, report), handle, ensure_ascii=False, indent=2, default=str)
            click.echo(f"Fixture сохранён: {save_path}")

    @app.cli.command("irz-import-meter-directory")
    @click.option("--file", "path", default="", help="Путь к meters_with_cabinets.xlsx; «-» — читать из stdin")
    @click.option("--dry-run", is_flag=True, help="Разобрать файл без записи в БД")
    @click.option("--show-warnings", is_flag=True, help="Вывести все предупреждения по строкам")
    def irz_import_meter_directory(path: str, dry_run: bool, show_warnings: bool):
        """Импорт справочника «серийный № Mercury → ШУНО» (лист «Счётчики»)."""
        import sys

        from app.modules.irz import cabinets

        if path == "-":
            source = sys.stdin.buffer
        else:
            source = Path(path) if path else cabinets.default_directory_path(Path(app.root_path).parent)
            if not source.is_file():
                raise click.ClickException(f"Файл не найден: {source}")
        try:
            report = cabinets.import_meter_directory(source, dry_run=dry_run)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Всего строк: {report['total']}")
        click.echo(f"Добавлено: {report['inserted']}")
        click.echo(f"Обновлено: {report['updated']}")
        click.echo(f"Без изменений: {report['unchanged']}")
        click.echo(f"Пропущено: {report['skipped']}")
        for reason, count in report["skip_reasons"].items():
            click.echo(f"  {reason}: {count}")
        click.echo(f"Ошибок: {report['errors']}")
        click.echo(f"Предупреждений: {len(report['warnings'])}")
        for warning in report["warnings"] if show_warnings else report["warnings"][:10]:
            click.echo(f"  {warning}")
        if dry_run:
            click.echo("Пробный запуск: изменения не сохранены")

    @app.cli.command("irz-meter-directory-find")
    @click.argument("serial")
    def irz_meter_directory_find(serial: str):
        """Показать запись справочника ШУНО по серийному номеру Mercury."""
        from app.models.irz import IRZDevice
        from app.modules.irz import cabinets

        entry = cabinets.find_entry(serial)
        if entry is None:
            raise click.ClickException(f"Серийный № {cabinets.normalize_meter_serial(serial) or serial} не найден в справочнике")
        click.echo(f"Serial: {entry.meter_serial}")
        click.echo(f"ШУНО: {entry.cabinet_name or '—'}")
        click.echo(f"ID ШУНО: {entry.cabinet_external_id or '—'}")
        click.echo(f"Model: {entry.meter_model or '—'}")
        click.echo(f"Installed: {entry.installed_raw or '—'}")
        click.echo(f"КТТ: {entry.ktt if entry.ktt is not None else '—'}")
        click.echo(f"Latitude: {entry.latitude if entry.latitude is not None else '—'}")
        click.echo(f"Longitude: {entry.longitude if entry.longitude is not None else '—'}")
        linked = db.session.scalar(db.select(IRZDevice).where(IRZDevice.active_filter(), IRZDevice.directory_entry_id == entry.id))
        click.echo(f"IRZ: {f'{linked.name} (IMEI {linked.imei})' if linked else 'не сопоставлен'}")

    @app.cli.command("irz-meter-directory-debug")
    @click.argument("serial")
    def irz_meter_directory_debug(serial: str):
        """Показать raw/normalized serial и точный или похожий lookup в справочнике."""
        from app.modules.irz import cabinets

        normalized = cabinets.normalize_meter_serial(serial)
        click.echo("INPUT:")
        click.echo(f"raw: {serial!r}")
        click.echo(f"normalized: {normalized!r}")
        click.echo("")
        entry = cabinets.find_entry(serial)
        click.echo("DATABASE:")
        click.echo(f"exact match: {'YES' if entry else 'NO'}")
        if entry is not None:
            click.echo(f"meter_serial: {entry.meter_serial}")
            click.echo(f"cabinet_name: {entry.cabinet_name or '—'}")
            click.echo(f"cabinet_external_id: {entry.cabinet_external_id or '—'}")
            click.echo(f"meter_model: {entry.meter_model or '—'}")
            click.echo(f"latitude: {entry.latitude if entry.latitude is not None else '—'}")
            click.echo(f"longitude: {entry.longitude if entry.longitude is not None else '—'}")
            return
        similar = cabinets.similar_serials(serial)
        if similar:
            click.echo("SIMILAR DATABASE VALUES:")
            for value in similar:
                click.echo(f"  {value!r}")

    @app.cli.command("irz-match-existing-meter-directory")
    @click.option("--dry-run", is_flag=True, help="Только показать, без записи в БД")
    def irz_match_existing_meter_directory(dry_run: bool):
        """Повторно сопоставить существующие IRZ со справочником, включая прежние NOT_FOUND."""
        from app.modules.irz import cabinets

        rows = cabinets.match_existing_devices(dry_run=dry_run)
        if not rows:
            click.echo("IRZ устройств нет")
            return
        for row in rows:
            serial = row["serial"] or "—"
            cabinet = row["cabinet"] or "—"
            click.echo(f"{serial}")
            click.echo(f"-> {cabinet}")
            click.echo(f"-> {row['result']}")
            if row.get("imei"):
                click.echo(f"   IMEI {row['imei']}")
        matched = sum(1 for row in rows if row["result"] == "MATCH")
        click.echo(f"Всего: {len(rows)}, MATCH: {matched}")
        if dry_run:
            click.echo("Пробный запуск: изменения не сохранены")

    @app.cli.command("irz-import-poles")
    @click.option("--file", "path", default="", help="Путь к опоры.xlsx; «-» — читать из stdin")
    @click.option("--dry-run", is_flag=True, help="Разобрать файл без записи в БД")
    @click.option("--show-warnings", is_flag=True, help="Вывести все предупреждения по строкам")
    def irz_import_poles(path: str, dry_run: bool, show_warnings: bool):
        """Импорт опор освещения (номер, светильник, координаты, количество) для слоя карты IRZ."""
        import sys

        from app.modules.irz import poles

        if path == "-":
            source = sys.stdin.buffer
        else:
            source = Path(path) if path else poles.default_poles_path(Path(app.root_path).parent)
            if not source.is_file():
                raise click.ClickException(f"Файл не найден: {source}")
        try:
            report = poles.import_poles(source, dry_run=dry_run)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Всего строк: {report['total']}")
        click.echo(f"Опор (уникальных номеров): {report['poles']}")
        click.echo(f"  строк объединено (несколько светильников на опоре): {report['merged']}")
        click.echo(f"Добавлено: {report['inserted']}")
        click.echo(f"Обновлено: {report['updated']}")
        click.echo(f"Без изменений: {report['unchanged']}")
        click.echo(f"Пропущено: {report['skipped']}")
        for reason, count in report["skip_reasons"].items():
            click.echo(f"  {reason}: {count}")
        click.echo(f"Ошибок: {report['errors']}")
        click.echo(f"Предупреждений: {len(report['warnings'])}")
        for warning in report["warnings"] if show_warnings else report["warnings"][:10]:
            click.echo(f"  {warning}")
        if dry_run:
            click.echo("Пробный запуск: изменения не сохранены")

    @app.cli.command("irz-poles-find")
    @click.argument("pole_number")
    def irz_poles_find(pole_number: str):
        """Показать опору по номеру из production-таблицы light_poles."""
        from app.modules.irz import poles

        pole = poles.find_pole(pole_number)
        if pole is None:
            raise click.ClickException(f"Опора № {pole_number} не найдена")
        click.echo(f"Pole: {pole.pole_number}")
        click.echo(f"Luminaire: {pole.luminaire_name or '—'}")
        click.echo(f"Quantity: {pole.quantity if pole.quantity is not None else '—'}")
        click.echo(f"Latitude: {pole.latitude if pole.latitude is not None else '—'}")
        click.echo(f"Longitude: {pole.longitude if pole.longitude is not None else '—'}")

    @app.cli.command("irz-deploy-check")
    def irz_deploy_check():
        """Контроль справочников ШУНО/опор и маршрутов IRZ после деплоя. Mercury не опрашивает."""
        from flask import current_app

        from app.models.irz import LightPole, MeterCabinetDirectory
        from app.modules.irz import cabinets, poles, status

        entry = cabinets.find_entry("40191143")
        if entry is None:
            raise click.ClickException("Серийный № 40191143 не найден в справочнике ШУНО")
        if (entry.cabinet_name, entry.cabinet_external_id, entry.meter_model) != (
            "ИП-6", "221", "Меркурий 230 ART-03 PQRSIDN"):
            raise click.ClickException(
                f"40191143: ожидались ИП-6 / 221 / Меркурий 230, получено "
                f"{entry.cabinet_name} / {entry.cabinet_external_id} / {entry.meter_model}")
        if abs((entry.latitude or 0) - 58.60934796) > 1e-8 or abs((entry.longitude or 0) - 49.68161881) > 1e-8:
            raise click.ClickException(f"40191143: неверные координаты {entry.latitude}, {entry.longitude}")
        pole = poles.find_pole("2880041")
        if pole is None:
            raise click.ClickException("Опора № 2880041 не найдена")
        if pole.latitude is None or pole.longitude is None:
            raise click.ClickException("Опора № 2880041 без координат")
        missing = [name for name in ("irz.index", "irz.map_display", "irz.poles_page", "irz.poles_map")
                   if name not in current_app.view_functions]
        if missing:
            raise click.ClickException("Нет маршрутов IRZ: " + ", ".join(missing))
        for code in (status.ON, status.OFF, status.PROBLEM, status.CRITICAL):
            if code not in status.LABELS:
                raise click.ClickException(f"Нет подписи эксплуатационного статуса {code}")
        cabinets_count = db.session.scalar(db.select(db.func.count(MeterCabinetDirectory.id)).where(
            MeterCabinetDirectory.active_filter())) or 0
        poles_count = db.session.scalar(db.select(db.func.count(LightPole.id)).where(LightPole.active_filter())) or 0
        click.echo(f"ШУНО: {entry.meter_serial} {entry.cabinet_name} {entry.cabinet_external_id}")
        click.echo(f"Model: {entry.meter_model}")
        click.echo(f"Latitude: {entry.latitude}")
        click.echo(f"Longitude: {entry.longitude}")
        click.echo(f"Pole: {pole.pole_number} {pole.luminaire_name}")
        click.echo(f"Directory rows: {cabinets_count}")
        click.echo(f"Poles: {poles_count}")
        click.echo("IRZ deploy check: OK")

    @app.cli.command("repair-request-districts")
    @click.option("--dry-run", is_flag=True, help="Только показать, без записи в БД")
    @click.option("--limit", default=0, show_default=True, help="Максимум заявок (0 = все)")
    def repair_request_districts(dry_run: bool, limit: int):
        """Пересчитать район по адресу (с домом — через геокодер)."""
        import time

        from app.core.address import get_address_suggestion_service
        from app.models.requests.request import Request
        from app.modules.requests.address_format import split_address_query
        from app.modules.requests.districts import normalize_request_district

        service = get_address_suggestion_service()
        stmt = (
            db.select(Request)
            .where(Request.active_filter())
            .order_by(Request.created_at.desc())
        )
        if limit and limit > 0:
            stmt = stmt.limit(limit)
        rows = list(db.session.scalars(stmt))
        changed = 0
        skipped = 0
        for index, req in enumerate(rows, 1):
            address = (req.address or req.normalized_address or "").strip()
            if not address:
                skipped += 1
                continue
            _kind, _name, house = split_address_query(address)
            try:
                hits = service.suggest(address, limit=5)
            except Exception as exc:
                click.echo(f"#{req.number}: ошибка геокодера: {exc}")
                skipped += 1
                continue
            if house:
                # Не чаще 1 запроса в секунду к Nominatim
                time.sleep(1.05)
            if not hits:
                skipped += 1
                continue
            new_district = normalize_request_district(hits[0].district)
            old_district = normalize_request_district(req.district)
            if not new_district or new_district == old_district:
                skipped += 1
                continue
            click.echo(
                f"{req.number}: {old_district or '—'} → {new_district} ({address[:80]})"
            )
            if not dry_run:
                req.district = new_district
                changed += 1
            else:
                changed += 1
            if index % 20 == 0 and not dry_run:
                db.session.commit()
        if not dry_run:
            db.session.commit()
        click.echo(f"Готово: обновлено {changed}, без изменений/пропуск {skipped}, всего {len(rows)}.")

    @app.cli.command("repair-work-coordinates")
    @click.option("--entity", type=click.Choice(["requests", "defects", "all"]), default="all", show_default=True)
    @click.option("--only-missing", is_flag=True, help="Обрабатывать только записи без пары координат")
    @click.option("--dry-run", is_flag=True, help="Проверить без записи в БД")
    @click.option("--build-points", is_flag=True, help="Создать точки для уверенно найденных частей сложного адреса")
    @click.option("--limit", default=0, show_default=True, help="Максимум записей каждого типа (0 = все)")
    @click.option("--verbose", is_flag=True, help="Показывать parsed address и детали обработки")
    @click.option("--no-geocode", is_flag=True, help="Не обращаться к геокодеру; только безопасная диагностика")
    @click.option("--timeout", "geocode_timeout", type=click.FloatRange(0.3, 5.0), default=3.0, show_default=True, help="Таймаут одного запроса к геокодеру в секундах")
    @click.option("--max-geocode-parts", type=click.IntRange(1, 5), default=3, show_default=True, help="Максимум частей адреса для геокодирования одной работы")
    def repair_work_coordinates(
        entity: str,
        only_missing: bool,
        dry_run: bool,
        build_points: bool,
        limit: int,
        verbose: bool,
        no_geocode: bool,
        geocode_timeout: float,
        max_geocode_parts: int,
    ):
        """Безопасно дополнить координаты заявок и дефектов по сохранённому адресу."""
        from collections import Counter, defaultdict
        import re
        import time

        from app.models.defects.defect import Defect
        from app.models.requests.request import Request
        from app.modules.requests.services import RequestService
        from app.core.address.map_points import split_map_address_parts
        from app.core.address.work_map_point_service import WorkMapPointService
        from app.models.maps.work_map_point import WorkMapPoint

        def emit(message: str) -> None:
            # Click flushes stdout itself; явный flush нужен и для pipe/docker exec.
            click.echo(message)
            click.get_text_stream("stdout").flush()

        def short(value: str, size: int = 100) -> str:
            value = " ".join((value or "").split())
            return value if len(value) <= size else f"{value[:size - 1]}…"

        free_text_settlement = re.compile(
            r"(?:^|[\s,])(?:д\.|деревня|с\.|село|п\.|пос\.|сл\.|н\.?вятск|нововятск)(?:\s|,|$)", re.I
        )

        def skip_reason(label, item, has_points: bool) -> str | None:
            if has_points:
                return "unchanged_existing_points"
            if getattr(item, "coordinates_source", None) == "manual":
                return "already_has_coordinates"
            if not (getattr(item, "normalized_address", None) or getattr(item, "address", None) or "").strip():
                return "no_address"
            journal = getattr(item, "journal", None)
            journal_code = getattr(journal, "code", "") or ""
            raw_address = getattr(item, "address", "") or ""
            if (
                getattr(item, "address_source", None) == "village_manual"
                or journal_code.endswith("_villages")
                or free_text_settlement.search(raw_address)
            ):
                return "village_free_text"
            return None

        models = []
        if entity in {"requests", "all"}:
            models.append(("request", Request))
        if entity in {"defects", "all"}:
            models.append(("defect", Defect))
        rows: list[tuple[str, object]] = []
        for label, model in models:
            stmt = db.select(model).where(model.active_filter()).order_by(model.created_at.desc())
            if only_missing:
                stmt = stmt.where((model.latitude.is_(None)) | (model.longitude.is_(None)))
            if limit > 0:
                stmt = stmt.limit(limit)
            rows.extend((label, item) for item in db.session.scalars(stmt))

        reasons: Counter[str] = Counter()
        examples: dict[str, list[str]] = defaultdict(list)
        processed = updated = created_points = skipped = limited_parts = 0
        total = len(rows)

        def note(reason: str, label: str, item, prefix: str) -> None:
            nonlocal skipped
            reasons[reason] += 1
            skipped += 1
            identity = f"{label} {item.number}"
            examples[reason].append(f"{identity}, \"{short(getattr(item, 'address', ''))}\"")
            emit(f"{prefix} skipped: {reason}")

        for index, (label, item) in enumerate(rows, 1):
            processed += 1
            prefix = f"[{index}/{total}] {label} {item.number}:"
            has_points = db.session.scalar(
                db.select(WorkMapPoint.id)
                .where(
                    WorkMapPoint.entity_type == label,
                    WorkMapPoint.entity_id == item.id,
                    WorkMapPoint.active_filter(),
                )
                .limit(1)
            ) is not None
            reason = skip_reason(label, item, has_points)
            if reason:
                note(reason, label, item, prefix)
                continue

            query = (item.normalized_address or item.address or "").strip()
            parts, warning = split_map_address_parts(query) if build_points else ([query], None)
            if verbose:
                emit(f"{prefix} parsed: {short(', '.join(parts))}" + (f"; {warning}" if warning else ""))
            if not parts:
                note("no_address", label, item, prefix)
                continue
            if all(not any(char.isdigit() for char in part) for part in parts):
                note("low_confidence", label, item, prefix)
                continue

            selected_parts = parts[:max_geocode_parts]
            omitted = max(len(parts) - len(selected_parts), 0)
            if omitted:
                limited_parts += omitted
                emit(f"{prefix} geocode parts limited: {len(selected_parts)}/{len(parts)}")
            if dry_run:
                reasons["dry_run"] += 1
                emit(f"{prefix} would_attempt_geocode: parts={len(selected_parts)} timeout={geocode_timeout:g}s")
                if build_points:
                    emit(f"{prefix} would_create_points: up to {len(selected_parts)}")
                continue
            if no_geocode:
                note("no_geocode", label, item, prefix)
                continue

            resolved: dict[str, object] = {}
            failed_reason: str | None = None
            for part_number, part in enumerate(selected_parts, 1):
                emit(f"{prefix} geocoding {part_number}/{len(selected_parts)}: {short(part, 80)}")
                try:
                    started_at = time.monotonic()
                    coords = RequestService._geocode_latlng(part, timeout_seconds=geocode_timeout)
                except TimeoutError:
                    failed_reason = "geocoder_timeout"
                    break
                except (ConnectionError, OSError):
                    failed_reason = "geocoder_unavailable"
                    break
                except RuntimeError:
                    failed_reason = "geocoder_not_configured"
                    break
                except Exception:
                    failed_reason = "error"
                    break
                if coords is None and time.monotonic() - started_at >= geocode_timeout * 0.9:
                    failed_reason = "geocoder_timeout"
                    break
                if coords:
                    resolved[part] = coords
            if not resolved:
                note(failed_reason or "geocoder_no_result", label, item, prefix)
                continue

            primary = next(iter(resolved.values()))
            item.latitude, item.longitude = primary
            item.coordinates_source = "geocoder"
            if hasattr(item, "geocode_quality"):
                item.geocode_quality = "EXACT" if any(char.isdigit() for char in (getattr(item, "house", None) or getattr(item, "address", "") or "")) else "STREET"
            updated += 1
            if build_points:
                # Передаём только уже найденные координаты: sync не делает повторных
                # сетевых запросов и не выходит за max_geocode_parts.
                WorkMapPointService.sync(item, label, lambda part: resolved.get(part))
                created = len(resolved)
                created_points += created
                emit(f"{prefix} updated lat={primary[0]} lon={primary[1]}; created map_points={created} primary={short(next(iter(resolved)))}")
            else:
                emit(f"{prefix} updated lat={primary[0]} lon={primary[1]}")

        if not dry_run:
            db.session.commit()
        emit(
            f"processed={processed} updated_coordinates={updated} "
            f"created_map_points={created_points} skipped={skipped} "
            f"geocode_parts_limited={limited_parts}"
        )
        for reason, count in sorted(reasons.items()):
            sample = "; ".join(examples[reason][:3])
            emit(f"{reason}={count}" + (f": {sample}" if sample else ""))
        emit("Проверка завершена без записи в БД." if dry_run else "Координаты сохранены.")

    @app.cli.command("check-routing")
    def check_routing():
        """Проверить конфигурацию и дорожный маршрут Valhalla/OSRM без записи в БД."""
        from app.core.routing import RoutingService

        provider = app.config.get("ROUTING_PROVIDER") or "не выбран"
        base = RoutingService._base_url()
        if not RoutingService.is_configured():
            click.echo("ROUTING")
            click.echo("Disabled / not in current scope")
            return
        health = RoutingService.check_health()
        click.echo(f"Провайдер: {provider}")
        click.echo(f"ROUTING_BASE_URL: {base}")
        if not health["ok"]:
            raise click.ClickException(f"{health['code']}: {health['message']}")
        click.echo(f"OK: {health['provider']}; {health['distance_m']} м, {health['duration_s']} с.")

    @app.cli.command("geo-import")
    @click.option("--file", "path", required=True, type=click.Path(exists=True, dir_okay=False))
    @click.option("--source", default="import")
    def geo_import_command(path, source):
        """Идемпотентно загрузить адресный NDJSON. Не выполняется при старте сайта."""
        from app.core.address.directory_import import import_ndjson

        stats = import_ndjson(path, source=source)
        click.echo(
            "created={created} updated={updated} skipped={skipped} errors={errors}".format(**stats)
        )

    @app.cli.command("geo-import-gar")
    @click.option("--archive", required=True, type=click.Path(exists=True, dir_okay=False))
    @click.option("--region", default="43", show_default=True)
    def geo_import_gar_command(archive, region):
        """Загрузить один регион из официального zip ГАР/ФИАС. Не запускается при деплое."""
        from app.core.address.gar_import import import_gar_archive

        stats = import_gar_archive(archive, region=region, progress=click.echo)
        click.echo(
            "settlements={settlements} streets={streets} houses={houses} "
            "created={created} updated={updated} skipped={skipped}".format(**stats)
        )

    @app.cli.command("geo-import-entrances")
    @click.option("--pbf", "pbf_path", type=click.Path(exists=True, dir_okay=False))
    @click.option("--file", "file_path", type=click.Path(exists=True, dir_okay=False))
    def geo_import_entrances_command(pbf_path, file_path):
        """Загрузить подъезды из OSM PBF, OSM XML или Overpass JSON. Не запускается при деплое."""
        from app.core.address.entrance_import import import_entrances

        chosen = pbf_path or file_path
        if not chosen:
            raise click.UsageError("Укажите --pbf или --file.")
        stats = import_entrances(chosen, progress=click.echo)
        click.echo("created={created} updated={updated} skipped={skipped}".format(**stats))

    @app.cli.command("geo-status")
    def geo_status_command():
        """Сводка справочника, подъездов, геокодера, карты и проверки входа."""
        from app.core.geo.status import geo_status_lines

        for line in geo_status_lines(app.config):
            click.echo(line)

    @app.cli.command("security-status")
    def security_status_command():
        """Показывает, включена ли проверка входа, не печатая ключи."""
        from app.core.geo.status import security_status_lines

        for line in security_status_lines(app.config):
            click.echo(line)

    @app.cli.command("map-stats")
    def map_stats():
        """Краткая диагностика покрытия активных работ координатами и map points."""
        from sqlalchemy import func
        from app.models.defects.defect import Defect
        from app.models.maps.work_map_point import WorkMapPoint
        from app.models.requests.request import Request

        def stats(model, entity_type: str) -> tuple[int, int, int, int]:
            total = db.session.scalar(db.select(func.count()).select_from(model).where(model.active_filter())) or 0
            with_coords = db.session.scalar(db.select(func.count()).select_from(model).where(model.active_filter(), model.latitude.isnot(None), model.longitude.isnot(None))) or 0
            point_counts = dict(db.session.execute(
                db.select(WorkMapPoint.entity_id, func.count())
                .where(WorkMapPoint.entity_type == entity_type, WorkMapPoint.active_filter())
                .group_by(WorkMapPoint.entity_id)
            ).all())
            one = sum(1 for count in point_counts.values() if count == 1)
            multiple = sum(1 for count in point_counts.values() if count > 1)
            return total, with_coords, one, multiple

        req_total, req_coords, req_one, req_multi = stats(Request, "request")
        def_total, def_coords, def_one, def_multi = stats(Defect, "defect")
        map_total = db.session.scalar(db.select(func.count()).select_from(WorkMapPoint).where(WorkMapPoint.active_filter())) or 0
        click.echo(f"requests: total={req_total} with_coordinates={req_coords} without_coordinates={req_total - req_coords} one_point={req_one} multiple_points={req_multi}")
        click.echo(f"defects: total={def_total} with_coordinates={def_coords} without_coordinates={def_total - def_coords} one_point={def_one} multiple_points={def_multi}")
        click.echo(f"map_points: returned={map_total} works_not_routable={req_total + def_total - req_coords - def_coords}")

    @app.cli.command("init-db")
    def init_db():
        """Создаёт схему (SQLite: create_all) и заполняет справочники + админа."""
        from sqlalchemy import inspect

        from app.modules.auth.services import AuthService
        from app.seed.reference_data import ReferenceDataService

        uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
        if uri.startswith("sqlite"):
            db.create_all()
            print("SQLite: таблицы созданы через create_all().")
        else:
            inspector = inspect(db.engine)
            if "users" not in inspector.get_table_names():
                print("Таблицы не найдены. Сначала выполните: python -m flask db upgrade")
                return

        ReferenceDataService.seed_all()
        ReferenceDataService.sync_security_roles()
        AuthService.create_default_admin()
        # Не логируем полный URL с паролем
        safe = uri.split("@")[-1] if "@" in uri else uri
        print(f"База готова: {safe}")
        print("Администратор: см. ADMIN_EMAIL / ADMIN_PASSWORD в .env")
