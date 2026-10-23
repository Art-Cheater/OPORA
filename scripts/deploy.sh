#!/usr/bin/env bash
# Обновление с origin/main: cd /opt/opora && sudo bash scripts/deploy.sh
# Тома БД и uploads не трогаем (никаких down -v). Образы собираются один раз,
# затем все application services пересоздаются с --no-build.
set -euo pipefail
DEPLOY_STARTED="$(date +%s)"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "==> OPORA deploy: $ROOT"

command -v git >/dev/null || { echo "Нужен git"; exit 1; }
command -v docker >/dev/null || { echo "Нужен docker"; exit 1; }
docker compose version >/dev/null || { echo "Нужен Docker Compose plugin"; exit 1; }

echo "==> git fetch / reset to origin/main"
git fetch origin
git checkout main
git reset --hard origin/main

# reset replaced this file on disk, but bash keeps reading the old copy.
# Restart once so the rest of the deploy runs the version just checked out.
if [[ "${OPORA_DEPLOY_REEXEC:-0}" != "1" ]]; then
  export OPORA_DEPLOY_REEXEC=1
  exec bash "$ROOT/scripts/deploy.sh" "$@"
fi

if [[ ! -f "$ROOT/.env" ]]; then
  echo "Нет файла .env. Скопируйте .env.example и заполните секреты."
  exit 1
fi

echo "==> production .env pre-flight"
if ! python3 scripts/check_env.py "$ROOT/.env"; then
  echo "==> deploy остановлен до Docker build. Исправьте .env и повторите проверку:"
  echo "    python3 scripts/check_env.py .env"
  exit 1
fi

CABINETS_XLSX="$ROOT/meters_with_cabinets.xlsx"
POLES_XLSX="$ROOT/опоры.xlsx"
IMPORTS_HOST="${IRZ_IMPORTS_HOST_PATH:-$ROOT/data/imports}"
IMPORTS_CONTAINER="${IRZ_IMPORTS_CONTAINER_PATH:-/data/imports}"
echo "==> справочники IRZ в репозитории"
[[ -f "$CABINETS_XLSX" ]] || { echo "FAIL: нет $CABINETS_XLSX в git-рабочем дереве"; exit 1; }
[[ -f "$POLES_XLSX" ]] || { echo "FAIL: нет $POLES_XLSX в git-рабочем дереве"; exit 1; }
mkdir -p "$IMPORTS_HOST"
cp -f "$CABINETS_XLSX" "$IMPORTS_HOST/meters_with_cabinets.xlsx"
cp -f "$POLES_XLSX" "$IMPORTS_HOST/опоры.xlsx"
echo "    host: $IMPORTS_HOST"
echo "    container: $IMPORTS_CONTAINER"

# Do not source .env: it can contain shell-significant passwords. Read only the
# profile key and select an overlay; the main command remains unchanged.
OPORA_ENV="$(awk -F= '$1 == "OPORA_ENV" { value=$2 } END { print value }' "$ROOT/.env" | tr -d '\r\"' | tr '[:upper:]' '[:lower:]')"
case "$OPORA_ENV" in
  production)
    COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.timeweb.example.yml)
    # tcp-gateway runs the web image (opora-web:latest) and has no own build.
    BUILD_SERVICES=(web nginx inquiry-sync eis-sync documents-notify modem-sniffer irz-poller)
    # print-worker тоже на образе opora-web (LibreOffice для Print Hub), без своей сборки.
    RECREATE_SERVICES=(web nginx inquiry-sync eis-sync documents-notify tcp-gateway modem-sniffer irz-poller print-worker)
    CRITICAL_SERVICES=(web nginx tcp-gateway modem-sniffer irz-poller)
    ;;
  staging)
    COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.staging.yml)
    BUILD_SERVICES=(web nginx)
    RECREATE_SERVICES=(web nginx print-worker)
    CRITICAL_SERVICES=(web nginx)
    ;;
  *)
    echo "OPORA_ENV должен быть staging или production."
    exit 1
    ;;
esac
OTHER_SERVICES=()
for service in "${RECREATE_SERVICES[@]}"; do
  [[ "$service" == "web" ]] || OTHER_SERVICES+=("$service")
done

compose() {
  # Compose >= 2.30 delegates builds to Buildx Bake and passes --allow=fs.read;
  # an older docker-buildx rejects it ("unknown flag: --allow"). The classic
  # Compose build path does not use that flag.
  COMPOSE_BAKE=false docker compose "${COMPOSE_FILES[@]}" "$@"
}

PUBLIC_DOMAIN="opora.truthqwark.ru"
LEGACY_DOMAIN="opora.zheleznogame.ru"
PUBLIC_SITE_DOMAIN="kirovsvet.truthqwark.ru"

load_tls_paths() {
  certs_dir="$(awk -F= '$1 == "TLS_CERTS_DIR" { value=$2 } END { print value }' "$ROOT/.env" | tr -d '\r\"')"
  if [[ -z "$certs_dir" ]]; then
    certs_dir="$ROOT/data/letsencrypt"
  fi
  state_dir="$ROOT/data/nginx"
  webroot="${OPORA_ACME_WEBROOT:-/var/www/certbot}"
}

legacy_redirect_enabled() {
  local value
  value="$(awk -F= '$1 == "OPORA_LEGACY_REDIRECT" { value=$2 } END { print value }' "$ROOT/.env" | tr -d '\r\"' | tr '[:upper:]' '[:lower:]')"
  case "$value" in
    0|false|no|off) return 1 ;;
    *) return 0 ;;
  esac
}

public_certificate_ready() {
  [[ -f "$certs_dir/live/$PUBLIC_DOMAIN/fullchain.pem" && -f "$certs_dir/live/$PUBLIC_DOMAIN/privkey.pem" ]]
}

public_site_certificate_ready() {
  [[ -f "$certs_dir/live/$PUBLIC_SITE_DOMAIN/fullchain.pem" && -f "$certs_dir/live/$PUBLIC_SITE_DOMAIN/privkey.pem" ]]
}

public_site_bootstrap_ready() {
  [[ -f "$state_dir/kirovsvet-bootstrap.crt" && -f "$state_dir/kirovsvet-bootstrap.key" ]]
}

ensure_public_site_bootstrap_cert() {
  # Временный сертификат только для имени Кировсвета. Пока его нет, HTTPS
  # этого хоста обслуживает default_server CRM и открывается вход в Опору.
  if public_site_bootstrap_ready; then
    return 0
  fi
  if ! command -v openssl >/dev/null 2>&1; then
    echo "WARN: нет openssl, временный сертификат $PUBLIC_SITE_DOMAIN не создан"
    return 1
  fi
  local cnf
  cnf="$(mktemp)"
  cat >"$cnf" <<EOF
[req]
distinguished_name=req_dn
x509_extensions=v3
prompt=no
[req_dn]
CN=$PUBLIC_SITE_DOMAIN
[v3]
subjectAltName=DNS:$PUBLIC_SITE_DOMAIN
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EOF
  openssl req -x509 -nodes -newkey rsa:2048 -days 30 \
    -keyout "$state_dir/kirovsvet-bootstrap.key" \
    -out "$state_dir/kirovsvet-bootstrap.crt" \
    -config "$cnf" || { rm -f "$cnf"; return 1; }
  rm -f "$cnf"
}

install_renew_hook() {
  local hook="$certs_dir/renewal-hooks/deploy/opora-nginx-reload.sh"
  mkdir -p "$(dirname "$hook")"
  cat > "$hook" << 'EOF'
#!/bin/sh
# Certbot renews files in place. Reload nginx; do not recreate TCP listeners.
docker exec opora_nginx nginx -s reload
EOF
  chmod +x "$hook"
}

install_site_file() {
  local src="$1" dest="$2"
  cp "$src" "$dest.tmp"
  mv -f "$dest.tmp" "$dest"
}

write_site_enabled_files() {
  mkdir -p "$state_dir"
  if public_certificate_ready; then
    install_site_file "$ROOT/docker/nginx.public-https.conf" "$state_dir/public-https.conf"
  else
    printf '# %s: сертификат ещё не выпущен, HTTPS-сервер не включаем.\n' "$PUBLIC_DOMAIN" > "$state_dir/public-https.conf.tmp"
    mv -f "$state_dir/public-https.conf.tmp" "$state_dir/public-https.conf"
  fi
  if public_certificate_ready && legacy_redirect_enabled; then
    install_site_file "$ROOT/docker/nginx.legacy-redirect.conf" "$state_dir/legacy-site.conf"
    install_site_file "$ROOT/docker/nginx.legacy-redirect-map.conf" "$state_dir/legacy-redirect-map.conf"
    echo "==> старый домен будет перенаправляться на https://$PUBLIC_DOMAIN"
  else
    install_site_file "$ROOT/docker/nginx.legacy-serve.conf" "$state_dir/legacy-site.conf"
    printf '# legacy redirect off\n' > "$state_dir/legacy-redirect-map.conf.tmp"
    mv -f "$state_dir/legacy-redirect-map.conf.tmp" "$state_dir/legacy-redirect-map.conf"
    if legacy_redirect_enabled; then
      echo "==> редирект со старого домена не включён: нет сертификата $PUBLIC_DOMAIN"
    else
      echo "==> старый домен $LEGACY_DOMAIN продолжает открывать сайт"
    fi
  fi
  if public_site_certificate_ready; then
    install_site_file "$ROOT/docker/nginx.public-site.conf" "$state_dir/public-site.conf"
    echo "==> публичный сайт https://$PUBLIC_SITE_DOMAIN"
  elif public_site_bootstrap_ready; then
    install_site_file "$ROOT/docker/nginx.public-site-bootstrap.conf" "$state_dir/public-site.conf"
    echo "==> публичный сайт https://$PUBLIC_SITE_DOMAIN (временный сертификат, затем Let's Encrypt)"
  else
    install_site_file "$ROOT/docker/nginx.public-site-open.conf" "$state_dir/public-site.conf"
    echo "==> публичный сайт http://$PUBLIC_SITE_DOMAIN (сертификат ещё не выпущен)"
  fi
}

prepare_public_nginx_files() {
  load_tls_paths
  mkdir -p "$state_dir" "$webroot" "$certs_dir/renewal-hooks/deploy"
  local backup="$ROOT/data/nginx-backups/$(date +%Y%m%d%H%M%S)"
  mkdir -p "$backup/site-enabled"
  cp -a "$state_dir/." "$backup/site-enabled/" || true
  cp "$ROOT/docker/nginx.timeweb.conf" "$backup/nginx.timeweb.conf"
  echo "==> резервная копия конфигурации nginx: $backup"
  install_renew_hook
  ensure_public_site_bootstrap_cert || echo "WARN: временный сертификат $PUBLIC_SITE_DOMAIN не создан"
  write_site_enabled_files
}

finish_public_certificate() {
  load_tls_paths
  if public_certificate_ready; then
    echo "==> TLS: сертификат $PUBLIC_DOMAIN уже установлен"
    return 0
  fi
  echo "==> TLS: выпускаем сертификат $PUBLIC_DOMAIN, старый сертификат не изменяется"
  if ! command -v certbot >/dev/null 2>&1; then
    echo "FAIL: на сервере нет certbot. Новый HTTPS не включён."
    exit 1
  fi
  if ! certbot certonly --webroot -w "$webroot" \
      --cert-name "$PUBLIC_DOMAIN" \
      -d "$PUBLIC_DOMAIN" \
      --non-interactive \
      --agree-tos \
      --keep-until-expiring \
      --no-eff-email; then
    echo "FAIL: не удалось выпустить сертификат $PUBLIC_DOMAIN. Старый сайт оставлен без редиректа."
    exit 1
  fi
  if ! public_certificate_ready; then
    echo "FAIL: certbot завершился, но сертификат $PUBLIC_DOMAIN не появился в $certs_dir/live."
    exit 1
  fi
  write_site_enabled_files
  echo "==> TLS: проверяем nginx и подключаем сертификат без перезапуска TCP"
  if ! docker exec opora_nginx nginx -t; then
    printf '# %s: nginx -t не принял HTTPS-блок, сервер не включаем.\n' "$PUBLIC_DOMAIN" > "$state_dir/public-https.conf.tmp"
    mv -f "$state_dir/public-https.conf.tmp" "$state_dir/public-https.conf"
    install_site_file "$ROOT/docker/nginx.legacy-serve.conf" "$state_dir/legacy-site.conf"
    printf '# legacy redirect off\n' > "$state_dir/legacy-redirect-map.conf.tmp"
    mv -f "$state_dir/legacy-redirect-map.conf.tmp" "$state_dir/legacy-redirect-map.conf"
    echo "FAIL: nginx -t не принял конфигурацию нового домена. HTTPS нового домена не включён."
    exit 1
  fi
  docker exec opora_nginx nginx -s reload
  if command -v openssl >/dev/null 2>&1; then
    openssl x509 -in "$certs_dir/live/$PUBLIC_DOMAIN/fullchain.pem" -noout -subject -issuer -dates || true
  fi
  echo "==> TLS: сертификат $PUBLIC_DOMAIN подключён"
}

apply_public_site_https() {
  install_site_file "$ROOT/docker/nginx.public-site.conf" "$state_dir/public-site.conf"
  if ! docker exec opora_nginx nginx -t; then
    if public_site_bootstrap_ready; then
      install_site_file "$ROOT/docker/nginx.public-site-bootstrap.conf" "$state_dir/public-site.conf"
    else
      install_site_file "$ROOT/docker/nginx.public-site-open.conf" "$state_dir/public-site.conf"
    fi
    docker exec opora_nginx nginx -s reload || true
    echo "WARN: nginx не принял сертификат $PUBLIC_SITE_DOMAIN. Опора не затронута."
    return 0
  fi
  docker exec opora_nginx nginx -s reload
  if command -v openssl >/dev/null 2>&1; then
    openssl x509 -in "$certs_dir/live/$PUBLIC_SITE_DOMAIN/fullchain.pem" -noout -subject -issuer -dates || true
  fi
  echo "==> TLS: сертификат $PUBLIC_SITE_DOMAIN подключён"
}

finish_public_site_certificate() {
  load_tls_paths
  if public_site_certificate_ready; then
    echo "==> TLS: сертификат $PUBLIC_SITE_DOMAIN уже есть, подключаем его к nginx"
    apply_public_site_https
    return 0
  fi
  echo "==> TLS: выпускаем сертификат $PUBLIC_SITE_DOMAIN"
  if ! command -v certbot >/dev/null 2>&1; then
    echo "WARN: на сервере нет certbot. $PUBLIC_SITE_DOMAIN остаётся на HTTP, Опора не затронута."
    return 0
  fi
  if ! certbot certonly --webroot -w "$webroot" \
      --config-dir "$certs_dir" \
      --cert-name "$PUBLIC_SITE_DOMAIN" \
      -d "$PUBLIC_SITE_DOMAIN" \
      --non-interactive \
      --agree-tos \
      --keep-until-expiring \
      --no-eff-email; then
    echo "WARN: сертификат $PUBLIC_SITE_DOMAIN не выпущен. Публичный сайт открыт по HTTP, Опора не затронута."
    return 0
  fi
  if ! public_site_certificate_ready; then
    echo "WARN: certbot не положил сертификат $PUBLIC_SITE_DOMAIN. Сайт остаётся на HTTP."
    return 0
  fi
  apply_public_site_https
}

container_of() { compose ps -a -q "$1" 2>/dev/null | head -n1; }

container_state() {
  local id
  id="$(container_of "$1")"
  [[ -n "$id" ]] || { echo "missing/none"; return; }
  docker inspect -f '{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null || echo "missing/none"
}

show_service_failure() {
  local service="$1" state id
  state="$(container_state "$service")"
  id="$(container_of "$service")"
  echo "==> FAIL: сервис $service, состояние $state"
  if [[ -n "$id" ]]; then
    docker inspect "$id" --format 'Image={{.Config.Image}} Created={{.Created}} RestartCount={{.RestartCount}} ExitCode={{.State.ExitCode}} Error={{.State.Error}}' || true
    docker inspect "$id" --format '{{if .State.Health}}{{range .State.Health.Log}}health exit={{.ExitCode}} {{.Output}}{{end}}{{end}}' | tail -n 5 || true
  fi
  compose logs --tail=120 "$service" || true
}

show_web_failure() {
  show_service_failure web
  docker inspect opora_web --format 'Path={{.Path}} Args={{json .Args}}' 2>/dev/null || true
}

# Бот пульта запускает этот скрипт из своего контейнера (pid: host).
# Пока процесс сидит в cgroup контейнера, docker stop при пересоздании бота
# убивает сам deploy, и новый контейнер не успевает подняться.
detach_from_watch_cgroup() {
  local cg dest
  cg="$(awk -F: 'NF { line = $NF } END { print line }' /proc/self/cgroup 2>/dev/null || true)"
  case "$cg" in
    *docker*|*containerd*|*kubepods*|*libpod*) ;;
    *) return 0 ;;
  esac
  echo "==> выходим из cgroup контейнера бота, чтобы его перезапуск не оборвал deploy"
  for dest in \
    /sys/fs/cgroup/init.scope/cgroup.procs \
    /sys/fs/cgroup/system.slice/cgroup.procs \
    /sys/fs/cgroup/cgroup.procs
  do
    if [[ -w "$dest" ]] && echo "$$" >"$dest" 2>/dev/null; then
      return 0
    fi
  done
  echo "WARN: не удалось выйти из cgroup бота. После пересборки пульт может не подняться."
  return 0
}

wait_ready() {
  # running + healthy, or running without a healthcheck; fails fast on unhealthy/exited.
  local service="$1" timeout="$2" deadline state
  deadline=$(( $(date +%s) + timeout ))
  while :; do
    state="$(container_state "$service")"
    case "$state" in
      running/healthy|running/none) return 0 ;;
      */unhealthy|exited/*|dead/*) return 1 ;;
    esac
    (( $(date +%s) < deadline )) || return 1
    sleep 2
  done
}

build_from_local_images() {
  echo "==> Docker Hub недоступен — сборка из локальных образов (код из git)"
  if ! docker image inspect opora-web:latest >/dev/null 2>&1; then
    echo "Нет образа opora-web:latest. Нужен хотя бы один успешный build с Docker Hub."
    exit 1
  fi
  if ! docker image inspect opora-nginx:latest >/dev/null 2>&1; then
    echo "Нет образа opora-nginx:latest. Нужен хотя бы один успешный build с Docker Hub."
    exit 1
  fi

  local tmp_web tmp_nginx
  tmp_web="$(mktemp)"
  tmp_nginx="$(mktemp)"
  cat >"$tmp_web" <<'EOF'
FROM opora-web:latest
WORKDIR /app
COPY . .
EOF
  cat >"$tmp_nginx" <<'EOF'
FROM opora-nginx:latest
COPY docker/nginx.conf /etc/nginx/nginx.conf
COPY app/static /usr/share/nginx/html/static
EOF

  DOCKER_BUILDKIT=0 docker build -f "$tmp_web" -t opora-web:latest .
  docker tag opora-web:latest opora-eis-sync:latest
  docker tag opora-web:latest opora-inquiry-sync:latest
  docker tag opora-web:latest opora-documents-notify:latest
  docker tag opora-web:latest opora-modem-sniffer:latest
  docker tag opora-web:latest opora-irz-poller:latest
  DOCKER_BUILDKIT=0 docker build -f "$tmp_nginx" -t opora-nginx:latest .
  rm -f "$tmp_web" "$tmp_nginx"
}

alembic_revisions() {
  { compose exec -T web flask db "$1" 2>/dev/null | grep -Eo '^[0-9]{3}_[0-9A-Za-z_]+' | sort -u | tr '\n' ' ' | sed 's/ $//'; } || true
}

echo "==> окружение: $OPORA_ENV"

echo "==> docker compose build (один раз, через overlay $OPORA_ENV): ${BUILD_SERVICES[*]}"
if ! compose build --pull=false "${BUILD_SERVICES[@]}"; then
  echo "==> сборка через BuildKit не удалась, повтор классическим builder (DOCKER_BUILDKIT=0)"
  if ! DOCKER_BUILDKIT=0 compose build --pull=false "${BUILD_SERVICES[@]}"; then
    echo "==> обычная сборка не удалась, пробуем локальные базовые образы"
    build_from_local_images
  fi
fi

echo "==> db: запуск без пересоздания (том postgres_data не трогаем)"
compose up -d --no-build db
wait_ready db 120 || { show_service_failure db; exit 1; }

echo "==> web: пересоздание и миграции"
if ! compose up -d --no-build --no-deps --force-recreate web; then
  show_web_failure
  exit 1
fi
wait_ready web 240 || { show_web_failure; exit 1; }

echo "==> проверяем Alembic: flask db current == flask db heads"
DB_CURRENT="$(alembic_revisions current)"
DB_HEADS="$(alembic_revisions heads)"
echo "    current: ${DB_CURRENT:-—}"
echo "    heads:   ${DB_HEADS:-—}"
if [[ -z "$DB_HEADS" || "$DB_CURRENT" != "$DB_HEADS" ]]; then
  echo "FAIL: миграции не применены до head"
  compose logs --tail=80 web || true
  exit 1
fi

web_exec() {
  compose exec -T web "$@"
}

echo "==> импорт справочника ШУНО и опор (после миграций, та же БД что у сайта)"
web_exec test -f "$IMPORTS_CONTAINER/meters_with_cabinets.xlsx" \
  || { echo "FAIL: в контейнере web нет $IMPORTS_CONTAINER/meters_with_cabinets.xlsx"; exit 1; }
web_exec test -f "$IMPORTS_CONTAINER/опоры.xlsx" \
  || { echo "FAIL: в контейнере web нет $IMPORTS_CONTAINER/опоры.xlsx"; exit 1; }
if ! web_exec flask irz-import-meter-directory --file "$IMPORTS_CONTAINER/meters_with_cabinets.xlsx"; then
  echo "FAIL: импорт справочника ШУНО"
  exit 1
fi
if ! web_exec flask irz-import-poles --file "$IMPORTS_CONTAINER/опоры.xlsx"; then
  echo "FAIL: импорт опор"
  exit 1
fi

echo "==> контроль ШУНО 40191143"
if ! CABINET_CHECK="$(web_exec flask irz-meter-directory-find 40191143)"; then
  echo "FAIL: irz-meter-directory-find 40191143"
  echo "$CABINET_CHECK"
  exit 1
fi
echo "$CABINET_CHECK"
for needle in "40191143" "ИП-6" "221" "Меркурий 230 ART-03 PQRSIDN" "58.60934796" "49.68161881"; do
  grep -Fq -- "$needle" <<<"$CABINET_CHECK" || { echo "FAIL: в выводе find нет «$needle»"; exit 1; }
done

echo "==> сопоставление существующих IRZ со справочником (без перезаписи ручных карточек)"
if ! web_exec flask irz-match-existing-meter-directory; then
  echo "FAIL: irz-match-existing-meter-directory"
  exit 1
fi

echo "==> контроль опоры 2880041"
if ! POLE_CHECK="$(web_exec flask irz-poles-find 2880041)"; then
  echo "FAIL: irz-poles-find 2880041"
  echo "$POLE_CHECK"
  exit 1
fi
echo "$POLE_CHECK"
grep -Fq -- "2880041" <<<"$POLE_CHECK" || { echo "FAIL: опора 2880041 не найдена"; exit 1; }

echo "==> контроль маршрутов IRZ и справочников в той же БД"
if ! IRZ_CHECK="$(web_exec flask irz-deploy-check)"; then
  echo "FAIL: irz-deploy-check"
  echo "$IRZ_CHECK"
  exit 1
fi
echo "$IRZ_CHECK"
grep -Fq "IRZ deploy check: OK" <<<"$IRZ_CHECK" || { echo "FAIL: irz-deploy-check не подтвердил справочники"; exit 1; }

echo "==> публичный сайт: контейнер opora_public_site (отдельно от CRM)"
if compose build --pull=false public-site || DOCKER_BUILDKIT=0 compose build --pull=false public-site; then
  if compose up -d --no-build --no-deps --force-recreate public-site; then
    wait_ready public-site 180 || { echo "WARN: opora_public_site не готов"; docker logs --tail 50 opora_public_site || true; }
  else
    echo "WARN: контейнер opora_public_site не запустился. Опора продолжает работу."
  fi
else
  echo "WARN: образ Кировсвета не собрался. Опора продолжает работу."
fi

if [[ "$OPORA_ENV" == "production" ]]; then
  echo "==> nginx: файлы нового домена до пересоздания контейнера"
  prepare_public_nginx_files
fi

echo "==> пересоздаём остальные сервисы без сборки: ${OTHER_SERVICES[*]}"
if ! compose up -d --no-build --no-deps --force-recreate "${OTHER_SERVICES[@]}"; then
  for service in "${OTHER_SERVICES[@]}"; do
    [[ "$(container_state "$service")" == running/* ]] || show_service_failure "$service"
  done
  exit 1
fi

echo "==> ждём готовности сервисов"
FAILED=()
for service in "${OTHER_SERVICES[@]}"; do
  wait_ready "$service" 180 || FAILED+=("$service")
done
sleep 5
for service in "${RECREATE_SERVICES[@]}"; do
  [[ "$(container_state "$service")" == running/* ]] || FAILED+=("$service")
done
if (( ${#FAILED[@]} )); then
  for service in $(printf '%s\n' "${FAILED[@]}" | sort -u); do show_service_failure "$service"; done
  exit 1
fi

echo "==> проверяем, что critical containers созданы текущим deploy"
for service in "${CRITICAL_SERVICES[@]}"; do
  created="$(docker inspect -f '{{.Created}}' "$(container_of "$service")")"
  created_epoch="$(date -d "$created" +%s)"
  (( created_epoch >= DEPLOY_STARTED )) || { echo "FAIL: $service не был пересоздан текущим deploy ($created)"; exit 1; }
done

if [[ "$OPORA_ENV" == "production" ]]; then
  echo "==> проверяем published ports (5000 = другие платы, 5009 = IRZ/ATM21)"
  docker port opora_tcp_gateway 5000/tcp | grep -Eq ':5000$' || { echo "FAIL: 5000 не опубликован tcp-gateway"; exit 1; }
  docker port opora_modem_sniffer 5009/tcp | grep -Eq ':5009$' || { echo "FAIL: 5009 не опубликован modem-sniffer"; exit 1; }
  if docker port opora_modem_sniffer | grep -Eq ':5000$' || docker port opora_tcp_gateway | grep -Eq ':5009$'; then
    echo "FAIL: порты 5000 и 5009 перепутаны между tcp-gateway и modem-sniffer"
    exit 1
  fi
  finish_public_certificate
fi

if [[ "$OPORA_ENV" == "production" ]]; then
  finish_public_site_certificate
fi

echo "==> telegram-бот наблюдения"
if ! awk -F= '$1 == "TELEGRAM_BOT_TOKEN" { value=$2 } END { gsub(/[ \r"]/, "", value); if (value == "") exit 1 }' "$ROOT/.env"; then
  echo "    TELEGRAM_BOT_TOKEN пуст: контейнер поднимется и будет ждать токен в .env"
fi
if compose build --pull=false telegram-watch || DOCKER_BUILDKIT=0 compose build --pull=false telegram-watch; then
  detach_from_watch_cgroup
  if ! compose up -d --no-build --no-deps --force-recreate telegram-watch; then
    echo "WARN: первый запуск бота не удался, повторяю"
    detach_from_watch_cgroup
    compose up -d --no-build --no-deps --force-recreate telegram-watch \
      || echo "WARN: контейнер бота не запустился. Опора продолжает работу."
  fi
  if wait_ready telegram-watch 120; then
    if compose exec -T web python -c "import urllib.request; print(urllib.request.urlopen('http://telegram-watch:8091/health', timeout=3).read().decode())"; then
      echo "    сайт достучался до telegram-watch по сети Docker"
    else
      echo "WARN: сайт не видит telegram-watch:8091 — ответ заявителю из Опоры не уйдёт, пока не почините сеть контейнеров"
    fi
  else
    echo "WARN: opora_telegram_watch не готов"
    docker logs --tail 40 opora_telegram_watch || true
    echo "==> повторный запуск бота"
    detach_from_watch_cgroup
    if compose up -d --no-build --no-deps telegram-watch; then
      wait_ready telegram-watch 60 || echo "WARN: бот так и не поднялся. Опора продолжает работу."
    else
      echo "WARN: контейнер бота не запустился. Опора продолжает работу."
    fi
  fi
else
  echo "WARN: образ бота не собрался. Опора продолжает работу."
fi

echo
echo "COMMIT: $(git rev-parse HEAD)"
echo "MIGRATION HEAD: $DB_HEADS"
echo "IRZ IMPORTS: $IMPORTS_CONTAINER"
printf '%-18s %-26s %-28s %-21s %-9s %-10s %s\n' SERVICE CONTAINER IMAGE CREATED STATUS HEALTH PORTS
for service in $(compose config --services); do
  id="$(container_of "$service")"
  if [[ -z "$id" ]]; then
    printf '%-18s %s\n' "$service" "—"
    continue
  fi
  docker inspect "$id" --format "{{printf \"%-18s\" \"$service\"}} {{printf \"%-26s\" (slice .Name 1)}} {{printf \"%-28s\" .Config.Image}} {{printf \"%-21s\" (slice .Created 0 19)}} {{printf \"%-9s\" .State.Status}} {{printf \"%-10s\" (or (and .State.Health .State.Health.Status) \"-\")}} {{range \$port, \$bindings := .NetworkSettings.Ports}}{{if \$bindings}}{{(index \$bindings 0).HostPort}}->{{\$port}} {{end}}{{end}}"
done
echo "==> Готово. Deploy занял $(( $(date +%s) - DEPLOY_STARTED )) с."
echo "DEPLOY SUCCESS"
