#!/usr/bin/env bash
# Restore a backup made by deploy/backup.sh (docs/DEPLOYMENT.md §8). REPLACES the current
# database and receipt files. Run from the repo directory on the server:
#   deploy/restore.sh /var/backups/ai-expense-agent/expense-<stamp>.dump \
#                     /var/backups/ai-expense-agent/files-<stamp>.tar.gz
set -euo pipefail

if [[ $# -ne 2 || ! -f "$1" || ! -f "$2" ]]; then
  echo "usage: $0 <expense-*.dump> <files-*.tar.gz>" >&2
  exit 2
fi
db="$(realpath "$1")"
files="$(realpath "$2")"
cd "$(dirname "$0")/.."
COMPOSE=(docker compose -f docker-compose.prod.yml)

if [[ "${RESTORE_CONFIRM:-}" != "yes" ]]; then
  read -r -p "This replaces the database and receipt files. Type 'restore' to continue: " answer
  [[ "$answer" == "restore" ]] || { echo "aborted"; exit 1; }
fi

# Nothing may write while the data is replaced.
"${COMPOSE[@]}" stop proxy api worker
"${COMPOSE[@]}" up -d --wait postgres

# Recreate the database empty, then load the dump into it.
"${COMPOSE[@]}" exec -T postgres dropdb -U expense --if-exists --force expense
"${COMPOSE[@]}" exec -T postgres createdb -U expense expense
"${COMPOSE[@]}" exec -T postgres pg_restore -U expense -d expense --no-owner --exit-on-error <"$db"

# Receipts and the QuickBooks token, into the worker's volumes (which the API shares).
"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh worker \
  -c 'find /app/var/storage /app/var/qbo -mindepth 1 -delete && tar -C /app/var -xzf -' <"$files"

# migrate runs first and brings an older backup up to the current schema.
"${COMPOSE[@]}" up -d --wait
echo "restore: done"
