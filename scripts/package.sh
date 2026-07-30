#!/bin/sh
set -eu
umask 077

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
DEFAULT_NAME="ThreeXUIMonitor-docker-$(date +%Y%m%d).tar.gz"
DESTINATION=${1:-"$ROOT/dist/$DEFAULT_NAME"}
case "$DESTINATION" in
  /*) ;;
  *) DESTINATION="$PWD/$DESTINATION" ;;
esac

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT HUP INT TERM
BUNDLE="$STAGE/ThreeXUIMonitor"
mkdir -p "$BUNDLE" "$(dirname "$DESTINATION")"

for item in \
  app docs scripts tests \
  .dockerignore .env.example .geoip.env.example .gitignore \
  Caddyfile Dockerfile LICENSE README.md \
  compose.yaml compose.caddy.yaml compose.geoip.yaml pyproject.toml \
  requirements.txt requirements-dev.txt wsgi.py
do
  cp -R "$ROOT/$item" "$BUNDLE/"
done

find "$BUNDLE" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$BUNDLE" -type f \( -name '*.pyc' -o -name '*.db' -o -name '*.db-wal' -o -name '*.db-shm' \) -delete
tar -C "$STAGE" -czf "$DESTINATION" ThreeXUIMonitor
if command -v sha256sum >/dev/null 2>&1; then
  checksum=$(sha256sum "$DESTINATION" | awk '{print $1}')
elif command -v shasum >/dev/null 2>&1; then
  checksum=$(shasum -a 256 "$DESTINATION" | awk '{print $1}')
else
  checksum=""
fi
if [ -n "$checksum" ]; then
  printf '%s  %s\n' "$checksum" "$(basename "$DESTINATION")" > "$DESTINATION.sha256"
fi
echo "$DESTINATION"
