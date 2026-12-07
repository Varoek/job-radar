#!/usr/bin/env bash
# Restore the database from a backup file.
# Usage: ./scripts/restore.sh /mnt/wd-ssd/jobradar/data/backups/jobradar-YYYYMMDD-HHMMSS.db
set -euo pipefail
cd "$(dirname "$0")/.."
BACKUP="${1:?give the path of a backup .db file}"
[ -f "$BACKUP" ] || { echo "not found: $BACKUP" >&2; exit 1; }
DATA="$(grep -E '^HOST_DATA_DIR=' .env | head -1 | cut -d= -f2- | tr -d '"' || true)"
DATA="${DATA:-/mnt/wd-ssd/jobradar/data}"
echo "Stopping jobradar..."
docker compose stop jobradar
STAMP="$(date +%Y%m%d-%H%M%S)"
[ -f "$DATA/jobradar.db" ] && cp -p "$DATA/jobradar.db" "$DATA/jobradar.db.before-restore-$STAMP"
rm -f "$DATA/jobradar.db-wal" "$DATA/jobradar.db-shm"
cp -p "$BACKUP" "$DATA/jobradar.db"
echo "Restored $BACKUP -> $DATA/jobradar.db (previous file kept as jobradar.db.before-restore-$STAMP)"
docker compose start jobradar
