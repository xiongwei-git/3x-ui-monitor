#!/bin/sh
set -eu
umask 077

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
ENV_FILE="$ROOT/.env"
DOMAIN=""
PORT=""

usage() {
  cat <<'EOF'
Usage:
  ./scripts/deploy.sh [--domain monitor.example.com] [--port 18088]

Without --domain, the web port binds to 127.0.0.1 and should be accessed
through an SSH tunnel. With --domain, the optional Caddy service exposes
automatic HTTPS on 80/443.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --domain)
      [ "$#" -ge 2 ] || { echo "--domain requires a value" >&2; exit 2; }
      DOMAIN=$2
      shift 2
      ;;
    --port)
      [ "$#" -ge 2 ] || { echo "--port requires a value" >&2; exit 2; }
      PORT=$2
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 is required" >&2
  exit 1
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "OpenSSL is required for first-time secret generation" >&2
  exit 1
fi

case "$DOMAIN" in
  "") ;;
  .*|*.|*[!A-Za-z0-9.-]*|*..*)
    echo "Invalid domain: $DOMAIN" >&2
    exit 2
    ;;
  *)
    case "$DOMAIN" in
      *.*) ;;
      *) echo "Domain must be a public DNS name" >&2; exit 2 ;;
    esac
    ;;
esac

if [ -n "$PORT" ]; then
  case "$PORT" in *[!0-9]*|"") echo "Invalid port: $PORT" >&2; exit 2 ;; esac
  [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || { echo "Invalid port: $PORT" >&2; exit 2; }
fi

read_env() {
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1
}

set_env() {
  key=$1
  value=$2
  tmp="$ENV_FILE.tmp.$$"
  awk -F= -v key="$key" -v value="$value" '
    BEGIN { found = 0 }
    $1 == key { print key "=" value; found = 1; next }
    { print }
    END { if (!found) print key "=" value }
  ' "$ENV_FILE" > "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$ENV_FILE"
}

if [ ! -f "$ENV_FILE" ]; then
  : > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

app_secret=$(read_env APP_SECRET)
case "$app_secret" in ""|replace-*) set_env APP_SECRET "$(openssl rand -hex 48)" ;; esac
encryption_key=$(read_env APP_ENCRYPTION_KEY)
case "$encryption_key" in ""|replace-*) set_env APP_ENCRYPTION_KEY "$(openssl rand -base64 32 | tr '/+' '_-' | tr -d '\n')" ;; esac
setup_token=$(read_env APP_SETUP_TOKEN)
case "$setup_token" in ""|replace-*) set_env APP_SETUP_TOKEN "$(openssl rand -hex 16)" ;; esac

[ -n "$(read_env DATABASE_PATH)" ] || set_env DATABASE_PATH "/data/monitor.db"
[ -n "$(read_env POLL_INTERVAL_SECONDS)" ] || set_env POLL_INTERVAL_SECONDS "300"
[ -n "$(read_env ONLINE_POLL_INTERVAL_SECONDS)" ] || set_env ONLINE_POLL_INTERVAL_SECONDS "10"
[ -n "$(read_env CONNECTION_RETENTION_DAYS)" ] || set_env CONNECTION_RETENTION_DAYS "7"
[ -n "$(read_env CONNECTION_ACTIVE_SECONDS)" ] || set_env CONNECTION_ACTIVE_SECONDS "30"
[ -n "$(read_env GEOIP_CITY_DB)" ] || set_env GEOIP_CITY_DB "/geoip/GeoLite2-City.mmdb"
[ -n "$(read_env GEOIP_ASN_DB)" ] || set_env GEOIP_ASN_DB "/geoip/GeoLite2-ASN.mmdb"
[ -n "$(read_env GEOIP_UPLOAD_MAX_BYTES)" ] || set_env GEOIP_UPLOAD_MAX_BYTES "134217728"
[ -n "$(read_env WEB_PORT)" ] || set_env WEB_PORT "18088"
[ -n "$(read_env BIND_ADDRESS)" ] || set_env BIND_ADDRESS "127.0.0.1"
[ -n "$(read_env COOKIE_SECURE)" ] || set_env COOKIE_SECURE "false"
[ -n "$(read_env ALLOW_HTTP)" ] || set_env ALLOW_HTTP "false"
[ -n "$(read_env START_SCHEDULER)" ] || set_env START_SCHEDULER "true"

if [ -n "$PORT" ]; then
  set_env WEB_PORT "$PORT"
fi
if [ -n "$DOMAIN" ]; then
  set_env MONITOR_DOMAIN "$DOMAIN"
  set_env COOKIE_SECURE "true"
else
  DOMAIN=$(read_env MONITOR_DOMAIN)
fi

cd "$ROOT"
if [ -n "$DOMAIN" ]; then
  docker compose -f compose.yaml -f compose.caddy.yaml config >/dev/null
  docker compose -f compose.yaml -f compose.caddy.yaml up -d --build
else
  docker compose config >/dev/null
  docker compose up -d --build
fi

WEB_PORT=$(read_env WEB_PORT)
SETUP_TOKEN=$(read_env APP_SETUP_TOKEN)
echo
if [ -n "$DOMAIN" ]; then
  echo "Web: https://$DOMAIN"
  echo "DNS must point to this server; allow inbound TCP 80/443 and UDP 443."
else
  echo "Web is bound to localhost only. From your Mac, run:"
  echo "ssh -L ${WEB_PORT}:127.0.0.1:${WEB_PORT} <user>@<server-ip>"
  echo "Then open: http://127.0.0.1:${WEB_PORT}"
fi
echo "One-time setup code: $SETUP_TOKEN"
echo "Feishu must allow this server's public egress IP."
