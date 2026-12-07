#!/usr/bin/env bash
# Manual backup. The app also backs up by itself every night (schedule.backup_time).
# Usage: ./scripts/backup.sh        (run from the repository folder on the Docker host)
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose exec -T jobradar python -m app run backup
