#!/bin/sh
set -eu
umask 077

cd "$(dirname "$0")/.."
DESTINATION=${1:-"backup-$(date +%Y%m%d-%H%M%S).tar.gz"}
docker compose exec -T monitor python - <<'PY' >/dev/null
import sqlite3
source=sqlite3.connect('/data/monitor.db')
target=sqlite3.connect('/data/monitor-backup.db')
source.backup(target)
target.close(); source.close()
PY
docker compose cp monitor:/data/monitor-backup.db ./monitor-backup.db
tar -czf "$DESTINATION" monitor-backup.db .env
rm -f monitor-backup.db
echo "$DESTINATION"
