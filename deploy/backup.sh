#!/usr/bin/env bash
# Nightly backup of the single-server stack (ADR-021, docs/DEPLOYMENT.md §7): a database dump
# plus the rotated QuickBooks token. Receipts live in S3 (ADR-022) and are protected there by
# bucket versioning, not by this script. Run from the repo
# directory on the server, as a user that can run docker:
#   deploy/backup.sh
# Dumps hold reimbursement details and extracted receipt data (PII): they are written owner-only and, when
# BACKUP_S3_URI is set, uploaded with server-side encryption.
set -euo pipefail

cd "$(dirname "$0")/.."
COMPOSE=(docker compose -f docker-compose.prod.yml)

# Read single settings from .env without sourcing it (it holds JSON and secrets).
setting() { grep -E "^$1=" .env | tail -n 1 | cut -d= -f2- | tr -d '"'"'" || true; }
S3_URI="$(setting BACKUP_S3_URI)"
KEEP_DAYS="$(setting BACKUP_KEEP_DAYS)"
KEEP_DAYS="${KEEP_DAYS:-14}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/ai-expense-agent}"

umask 077
mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
db="$BACKUP_DIR/expense-$stamp.dump"
files="$BACKUP_DIR/files-$stamp.tar.gz"

# Custom format: compressed, and pg_restore can restore it into an empty database.
"${COMPOSE[@]}" exec -T postgres pg_dump -U expense -d expense --format=custom >"$db.partial"
mv "$db.partial" "$db"
"${COMPOSE[@]}" exec -T worker tar -C /app/var -czf - qbo >"$files.partial"
mv "$files.partial" "$files"
echo "backup: wrote $(basename "$db") ($(du -h "$db" | cut -f1)) and $(basename "$files") ($(du -h "$files" | cut -f1))"

if [[ -n "$S3_URI" ]]; then
  for f in "$db" "$files"; do
    aws s3 cp --only-show-errors --sse AES256 "$f" "${S3_URI%/}/$(basename "$f")"
  done
  echo "backup: uploaded to ${S3_URI%/}/"
fi

# Older local copies; S3 keeps its own retention (a lifecycle rule on the bucket).
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'expense-*.dump' -o -name 'files-*.tar.gz' \) \
  -mtime +"$KEEP_DAYS" -delete
