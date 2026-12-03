from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from flask import Flask

from app import _reject_insecure_production_secrets


ROOT = Path(__file__).resolve().parents[1]


def _check_env_module():
    spec = importlib.util.spec_from_file_location("opora_check_env", ROOT / "scripts" / "check_env.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_env() -> str:
    return "\n".join(
        [
            "FLASK_ENV=production",
            "FLASK_DEBUG=0",
            "OPORA_ENV=production",
            "SECRET_KEY=correct-production-secret-key-with-32-chars",
            "USE_SQLITE=0",
            "POSTGRES_HOST=db",
            "POSTGRES_PORT=5432",
            "POSTGRES_DB=opora",
            "POSTGRES_USER=opora_user",
            "POSTGRES_PASSWORD=not-a-real-password",
            "ADMIN_EMAIL=admin@example.test",
            "ADMIN_PASSWORD=not-a-real-admin-password",
            "TLS_CERTS_DIR=/etc/letsencrypt",
            "SESSION_COOKIE_SECURE=True",
            "REMEMBER_COOKIE_SECURE=True",
            "PROXY_FIX_ENABLED=True",
            "",
        ]
    )


def test_check_env_accepts_valid_production_env(tmp_path):
    path = tmp_path / ".env"
    path.write_text(_valid_env(), encoding="utf-8")
    assert _check_env_module().validate_env(path) == []


def test_check_env_rejects_example_or_too_short_secret(tmp_path):
    path = tmp_path / ".env"
    path.write_text(_valid_env().replace("correct-production-secret-key-with-32-chars", "change-me-to-a-long-random-secret-value"), encoding="utf-8")
    assert any("SECRET_KEY" in error for error in _check_env_module().validate_env(path))


def test_check_env_rejects_nonempty_gunicorn_cmd_args(tmp_path):
    path = tmp_path / ".env"
    path.write_text(_valid_env() + "GUNICORN_CMD_ARGS=--workers 99\n", encoding="utf-8")
    assert any("GUNICORN_CMD_ARGS" in error for error in _check_env_module().validate_env(path))


@pytest.mark.parametrize(
    ("broken_line", "expected"),
    [
        ("FLASK_ENV=production FLASK_DEBUG=0 SECRET_KEY=abc", "несколько переменных"),
        ("POSTGRES_PASSWORD=abc POSTGRES_SCHEMA=opora", "несколько переменных"),
        ('INQUIRY_IMAP_PASSWORD="abc"WEB_CONCURRENCY=1', "несколько переменных"),
    ],
)
def test_check_env_rejects_joined_assignments_without_leaking_secret(tmp_path, broken_line, expected):
    path = tmp_path / ".env"
    path.write_text(_valid_env() + broken_line + "\n", encoding="utf-8")
    errors = _check_env_module().validate_env(path)
    rendered = "\n".join(errors)
    assert expected in rendered
    assert "not-a-real-password" not in rendered
    assert "SECRET_KEY=abc" not in rendered
    assert "INQUIRY_IMAP_PASSWORD=********" in rendered or "POSTGRES_PASSWORD=********" in rendered or "FLASK_ENV=" in rendered


def test_check_env_masks_secret_in_cli_output(tmp_path, capsys):
    path = tmp_path / ".env"
    path.write_text(_valid_env() + "SECRET_KEY=very-secret-value DB_POOL_SIZE=2\n", encoding="utf-8")
    assert _check_env_module().main(["check_env.py", str(path)]) == 1
    output = capsys.readouterr().err
    assert "very-secret-value" not in output
    assert "SECRET_KEY=********" in output


def test_deploy_checks_env_before_docker_build_and_reports_unhealthy_web():
    deploy = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert deploy.index("python3 scripts/check_env.py") < deploy.index("docker compose build")
    assert "show_web_failure" in deploy
    assert "compose logs --tail=120" in deploy
    assert "docker inspect opora_web" in deploy
    assert "docker-compose.timeweb.example.yml" in deploy
    assert "docker-compose.staging.yml" in deploy
    assert "COMPOSE_BAKE=false" in deploy
    code = "\n".join(line for line in deploy.splitlines() if not line.lstrip().startswith("#"))
    assert "--allow" not in code
    assert " down" not in code and "down -v" not in code
    for service in ("web", "nginx", "inquiry-sync", "eis-sync", "documents-notify", "tcp-gateway", "modem-sniffer", "irz-poller"):
        assert service in deploy
    assert "flask db" in deploy and "current" in deploy and "heads" in deploy
    assert deploy.index("flask db") < deploy.index("irz-import-meter-directory")
    assert deploy.index("irz-import-meter-directory") < deploy.index("irz-import-poles")
    assert deploy.index("irz-import-poles") < deploy.index("irz-match-existing-meter-directory")
    assert "irz-meter-directory-find 40191143" in deploy
    assert "irz-poles-find 2880041" in deploy
    assert "irz-deploy-check" in deploy
    assert "DEPLOY SUCCESS" in deploy
    assert deploy.index("irz-deploy-check") < deploy.index("DEPLOY SUCCESS")
    assert "opora_tcp_gateway 5000/tcp" in deploy
    assert "opora_modem_sniffer 5009/tcp" in deploy


def test_tcp_gateway_reuses_web_image_and_does_not_overwrite_it():
    overlay = (ROOT / "docker-compose.timeweb.example.yml").read_text(encoding="utf-8")
    gateway = overlay.split("  tcp-gateway:", 1)[1].split("\n\n", 1)[0]
    assert "image: opora-web:latest" in gateway
    assert "build:" not in gateway
    assert "app.tcp_gateway.main\", \"--healthcheck" not in gateway


def test_tcp_gateway_healthcheck_command_talks_to_the_real_health_server(monkeypatch):
    import asyncio
    import re
    import subprocess
    import sys

    from app.tcp_gateway.main import Gateway

    overlay = (ROOT / "docker-compose.timeweb.example.yml").read_text(encoding="utf-8")
    gateway = overlay.split("  tcp-gateway:", 1)[1]
    code = re.search(r'test: \["CMD", "python", "-c", "(.+)"\]', gateway).group(1)

    async def scenario():
        server = await asyncio.start_server(lambda r, w: Gateway.health(None, r, w), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        env = {"DEVICE_HEALTH_PORT": str(port), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
        async with server:
            process = await asyncio.create_subprocess_exec(sys.executable, "-c", code, env=env)
            ok = await asyncio.wait_for(process.wait(), 10)
        closed = subprocess.run([sys.executable, "-c", code], env=env, timeout=10).returncode
        return ok, closed

    ok, closed = asyncio.run(scenario())
    assert ok == 0 and closed != 0


FAKE_DOCKER = r'''#!/usr/bin/env bash
echo "docker $*" >> "$PWD/calls.log"
if [[ "$1" == "compose" ]]; then
  shift; args=()
  while [[ $# -gt 0 ]]; do case "$1" in -f) shift 2;; *) args+=("$1"); shift;; esac; done
  set -- "${args[@]}"
  case "$1" in
    ps) echo "id_${@: -1}";;
    config) printf '%s\n' db web nginx eis-sync inquiry-sync documents-notify modem-sniffer irz-poller tcp-gateway;;
    exec)
      if [[ "$*" == *"db current"* ]]; then echo "${FAKE_DB_CURRENT:-061_irz_monitoring_dashboard} (head)"
      elif [[ "$*" == *"db heads"* ]]; then echo "061_irz_monitoring_dashboard (head)"
      elif [[ "$*" == *"irz-meter-directory-find"* ]]; then
        printf '%s\n' "Serial: 40191143" "ШУНО: ИП-6" "ID ШУНО: 221" \
          "Model: Меркурий 230 ART-03 PQRSIDN" "Latitude: 58.60934796" "Longitude: 49.68161881"
      elif [[ "$*" == *"irz-poles-find"* ]]; then
        printf '%s\n' "Pole: 2880041" "Luminaire: MAG31-130" "Quantity: 1" "Latitude: 58.60199936" "Longitude: 49.67259864"
      elif [[ "$*" == *"irz-deploy-check"* ]]; then echo "IRZ deploy check: OK"
      elif [[ "$*" == *"irz-import-meter-directory"* ]]; then echo "Добавлено: 0"; echo "Ошибок: 0"
      elif [[ "$*" == *"irz-import-poles"* ]]; then echo "Добавлено: 0"; echo "Ошибок: 0"
      elif [[ "$*" == *"irz-match-existing"* ]]; then echo "Всего: 0, MATCH: 0"
      fi;;
  esac
  exit 0
fi
case "$1" in
  inspect)
    shift; fmt=""; id=""
    while [[ $# -gt 0 ]]; do case "$1" in -f|--format) fmt="$2"; shift 2;; *) id="$1"; shift;; esac; done
    service="${id#id_}"
    case "$fmt" in
      "{{.State.Status}}/"*) [[ "$service" == "${FAKE_UNHEALTHY:-}" ]] && echo "running/unhealthy" || echo "running/healthy";;
      "{{.Created}}") date -u +%Y-%m-%dT%H:%M:%S.000000000Z;;
      *printf*) echo "$service row";;
    esac;;
  port)
    case "$2 ${3:-}" in
      "opora_tcp_gateway 5000/tcp") echo "0.0.0.0:5000";;
      "opora_modem_sniffer 5009/tcp") echo "0.0.0.0:5009";;
      "opora_tcp_gateway ") echo "5000/tcp -> 0.0.0.0:5000";;
      "opora_modem_sniffer ") echo "5009/tcp -> 0.0.0.0:5009";;
    esac;;
esac
exit 0
'''


def _bash() -> str | None:
    import os
    import shutil
    if os.name == "nt":
        for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
            if Path(candidate).exists():
                return candidate
        return None
    return shutil.which("bash")


def test_irz_catalog_xlsx_are_not_gitignored():
    import subprocess
    for name in ("meters_with_cabinets.xlsx", "опоры.xlsx"):
        assert (ROOT / name).is_file()
        ignored = subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT)
        assert ignored.returncode == 1


def test_compose_exposes_irz_imports_to_web_not_image():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "${IRZ_IMPORTS_HOST_PATH:-./data/imports}:/data/imports:ro" in compose
    assert "*.xlsx" in (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "/data/imports/*" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "/meters_with_cabinets.xlsx" not in (ROOT / ".gitignore").read_text(encoding="utf-8")


def _run_deploy(tmp_path, skip_xlsx=False, before_run=None, **env):
    import os
    import shutil
    import subprocess
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "deploy.sh").write_bytes((ROOT / "scripts" / "deploy.sh").read_bytes().replace(b"\r\n", b"\n"))
    shutil.copytree(ROOT / "docker", tmp_path / "docker")
    (tmp_path / ".env").write_text("OPORA_ENV=production\n", encoding="utf-8", newline="\n")
    if not skip_xlsx:
        (tmp_path / "meters_with_cabinets.xlsx").write_bytes(b"PK\x03\x04catalog")
        (tmp_path / "опоры.xlsx").write_bytes(b"PK\x03\x04poles")
    if before_run is not None:
        before_run(tmp_path)
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    certbot = (
        "#!/usr/bin/env bash\n"
        "echo \"certbot $*\" >> \"$PWD/calls.log\"\n"
        "mkdir -p \"$PWD/data/letsencrypt/live/opora.truthqwark.ru\"\n"
        "printf '%s\\n' fake-cert > \"$PWD/data/letsencrypt/live/opora.truthqwark.ru/fullchain.pem\"\n"
        "printf '%s\\n' fake-key > \"$PWD/data/letsencrypt/live/opora.truthqwark.ru/privkey.pem\"\n"
        "exit 0\n"
    )
    stubs = {"docker": FAKE_DOCKER, "sleep": "#!/usr/bin/env bash\nexit 0\n",
             "git": '#!/usr/bin/env bash\necho "git $*" >> "$PWD/calls.log"\n[[ "$1" == rev-parse ]] && echo abc123\n'
                    '[[ "$1" == reset && -n "${FAKE_NEW_DEPLOY:-}" && ! -f "$PWD/.replaced" ]] && '
                    '{ cp "$FAKE_NEW_DEPLOY" scripts/deploy.new; mv scripts/deploy.new scripts/deploy.sh; touch "$PWD/.replaced"; }\nexit 0\n',
             "python3": '#!/usr/bin/env bash\necho "python3 $*" >> "$PWD/calls.log"\nexit 0\n',
             "certbot": certbot}
    for name, content in stubs.items():
        path = fakebin / name
        path.write_text(content, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    run_env = {**os.environ, "OPORA_ACME_WEBROOT": "acme", **env}
    process = subprocess.run([bash, "-c", 'export PATH="$PWD/fakebin:$PATH"; bash scripts/deploy.sh'],
                             cwd=tmp_path, env=run_env, capture_output=True, timeout=120)
    output = process.stdout.decode("utf-8", "replace") + process.stderr.decode("utf-8", "replace")
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines() if (tmp_path / "calls.log").exists() else []
    return process.returncode, output, calls


def test_deploy_builds_once_and_recreates_every_service_without_build(tmp_path):
    code, output, calls = _run_deploy(tmp_path)
    assert code == 0, output
    builds = [line for line in calls if line.startswith("docker compose") and " build " in line]
    assert len(builds) == 3
    assert "public-site" not in builds[0]
    assert " public-site" in builds[1]
    assert " telegram-watch" in builds[2]
    watch = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8").split("telegram-бот", 1)[1]
    assert watch.index("detach_from_watch_cgroup") < watch.index("--force-recreate telegram-watch")
    for service in ("web", "nginx", "inquiry-sync", "eis-sync", "documents-notify", "modem-sniffer", "irz-poller"):
        assert f" {service}" in builds[0]
    assert "tcp-gateway" not in builds[0]
    ups = [line for line in calls if line.startswith("docker compose") and " up " in line]
    assert ups and all("--no-build" in line for line in ups)
    assert not any(" down" in line or " -v" in line for line in calls)
    recreated = " ".join(line for line in ups if "--force-recreate" in line)
    for service in ("web", "nginx", "inquiry-sync", "eis-sync", "documents-notify", "tcp-gateway", "modem-sniffer", "irz-poller"):
        assert f" {service}" in recreated
    web_up = next(index for index, line in enumerate(calls) if " up " in line and line.endswith(" web"))
    current = next(index for index, line in enumerate(calls) if "flask db current" in line)
    import_cabinets = next(index for index, line in enumerate(calls) if "irz-import-meter-directory" in line)
    import_poles = next(index for index, line in enumerate(calls) if "irz-import-poles" in line)
    match_existing = next(index for index, line in enumerate(calls) if "irz-match-existing-meter-directory" in line)
    others_up = next(index for index, line in enumerate(calls) if " up " in line and "tcp-gateway" in line)
    assert calls.index(builds[0]) < web_up < current < import_cabinets < import_poles < match_existing < others_up
    assert "COMMIT: abc123" in output
    assert "MIGRATION HEAD: 061_irz_monitoring_dashboard" in output
    assert "DEPLOY SUCCESS" in output
    assert (tmp_path / "data" / "imports" / "meters_with_cabinets.xlsx").is_file()
    assert (tmp_path / "data" / "imports" / "опоры.xlsx").is_file()
    assert "tcp-gateway row" in output and "modem-sniffer row" in output
    assert sum(1 for line in calls if line == "git reset --hard origin/main") == 2


def test_deploy_restarts_with_the_script_version_checked_out_by_git(tmp_path):
    script = (ROOT / "scripts" / "deploy.sh").read_bytes().replace(b"\r\n", b"\n")
    marker = 'echo "==> OPORA deploy: $ROOT"'.encode()
    assert marker in script
    (tmp_path / "new_deploy.sh").write_bytes(script.replace(marker, b'echo "==> NEW deploy version"'))
    code, output, calls = _run_deploy(tmp_path, FAKE_NEW_DEPLOY="new_deploy.sh")
    assert code == 0, output
    assert "==> NEW deploy version" in output
    builds = [line for line in calls if line.startswith("docker compose") and " build " in line]
    assert len(builds) == 3 and " public-site" in builds[1] and " telegram-watch" in builds[2]


def test_deploy_stops_when_catalog_xlsx_missing(tmp_path):
    code, output, calls = _run_deploy(tmp_path, skip_xlsx=True)
    assert code != 0
    assert "FAIL: нет" in output and "meters_with_cabinets.xlsx" in output
    assert not any(" build " in line for line in calls)


def test_deploy_stops_when_migrations_are_not_at_head(tmp_path):
    code, output, calls = _run_deploy(tmp_path, FAKE_DB_CURRENT="060_irz_meter_snapshots")
    assert code != 0
    assert "FAIL: миграции не применены до head" in output
    assert not any(" up " in line and "tcp-gateway" in line for line in calls)


def test_deploy_names_the_actually_failing_service(tmp_path):
    code, output, _calls = _run_deploy(tmp_path, FAKE_UNHEALTHY="tcp-gateway")
    assert code != 0
    assert "FAIL: сервис tcp-gateway" in output
    assert "FAIL: сервис web" not in output


def test_deploy_issues_new_certificate_and_redirects_legacy_host(tmp_path):
    code, output, calls = _run_deploy(tmp_path)
    assert code == 0, output
    legacy = (tmp_path / "data" / "nginx" / "legacy-site.conf").read_text(encoding="utf-8")
    public = (tmp_path / "data" / "nginx" / "public-https.conf").read_text(encoding="utf-8")
    assert "return 301 https://opora.truthqwark.ru$request_uri;" in legacy
    assert "live/opora.zheleznogame.ru/fullchain.pem" in legacy
    assert "server_name opora.truthqwark.ru" in public
    assert any("certbot certonly" in line and "--webroot" in line and "--cert-name opora.truthqwark.ru" in line for line in calls)
    assert any("nginx -s reload" in line for line in calls)
    assert not any("certbot delete" in line or "--nginx" in line for line in calls)
    hook = tmp_path / "data" / "letsencrypt" / "renewal-hooks" / "deploy" / "opora-nginx-reload.sh"
    assert "nginx -s reload" in hook.read_text(encoding="utf-8")
    site = (tmp_path / "data" / "nginx" / "public-site.conf").read_text(encoding="utf-8")
    assert "server_name kirovsvet.truthqwark.ru;" in site
    assert "proxy_pass http://$public_site_upstream;" in site
    assert "web:5000" not in site
    assert "opora.truthqwark.ru" not in site
    assert "будет перенаправляться" in output
    assert "резервная копия конфигурации nginx" in output


def test_deploy_can_keep_legacy_host_without_redirect(tmp_path):
    def before(path):
        live = path / "data" / "letsencrypt" / "live" / "opora.truthqwark.ru"
        live.mkdir(parents=True)
        (live / "fullchain.pem").write_text("fake-cert", encoding="utf-8")
        (live / "privkey.pem").write_text("fake-key", encoding="utf-8")
        env_file = path / ".env"
        env_file.write_text(env_file.read_text(encoding="utf-8") + "OPORA_LEGACY_REDIRECT=0\n", encoding="utf-8", newline="\n")

    code, output, calls = _run_deploy(tmp_path, before_run=before)
    assert code == 0, output
    legacy = (tmp_path / "data" / "nginx" / "legacy-site.conf").read_text(encoding="utf-8")
    mapping = (tmp_path / "data" / "nginx" / "legacy-redirect-map.conf").read_text(encoding="utf-8")
    assert "include /etc/nginx/proxy-locations.conf;" in legacy
    assert "live/opora.zheleznogame.ru/fullchain.pem" in legacy
    assert "return 301 https://opora.truthqwark.ru" not in legacy
    assert "legacy redirect off" in mapping
    assert not any("--cert-name opora.truthqwark.ru" in line for line in calls)
    assert "продолжает открывать сайт" in output


def test_check_env_accepts_staging_without_timeweb_tls(tmp_path):
    path = tmp_path / ".env"
    content = _valid_env().replace("OPORA_ENV=production", "OPORA_ENV=staging")
    content = content.replace("TLS_CERTS_DIR=/etc/letsencrypt\n", "")
    content = content.replace("SESSION_COOKIE_SECURE=True\n", "")
    content = content.replace("REMEMBER_COOKIE_SECURE=True\n", "")
    content = content.replace("PROXY_FIX_ENABLED=True\n", "")
    path.write_text(content, encoding="utf-8")
    assert _check_env_module().validate_env(path) == []


def test_production_secret_protection_rejects_default_and_accepts_strong_secret():
    insecure = Flask(__name__)
    insecure.config.update(SECRET_KEY="change-me-to-a-long-random-secret-value", ADMIN_PASSWORD="safe-admin-password")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        _reject_insecure_production_secrets(insecure)

    safe = Flask(__name__)
    safe.config.update(SECRET_KEY="correct-production-secret-key-with-32-chars", ADMIN_PASSWORD="safe-admin-password")
    _reject_insecure_production_secrets(safe)
