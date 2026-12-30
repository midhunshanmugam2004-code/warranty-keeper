#!/usr/bin/env bash
set -euo pipefail
umask 077

# Local backup script for Warranty Keeper.
# Creates timestamped MongoDB dump + uploaded bills tarball in ./backups/.
# Usage: bash scripts/backup.sh [backup_dir]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKUP_DIR="${1:-$PROJECT_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

cd "$PROJECT_DIR"

MONGO_BACKUP="$BACKUP_DIR/mongo_${TIMESTAMP}.archive.gz"
BILLS_BACKUP="$BACKUP_DIR/bills_${TIMESTAMP}.tar.gz"

echo "1/3 Backing up MongoDB -> $MONGO_BACKUP"
docker compose exec -T mongodb sh -c \
  'mongodump --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin --db "$MONGO_INITDB_DATABASE" --archive --gzip' \
  > "$MONGO_BACKUP"

# Detect the bills_data Docker volume name regardless of Compose project name
PROJECT_NAME="$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')"
BILLS_VOLUME="${PROJECT_NAME}_bills_data"

echo "2/3 Backing up Docker volume '$BILLS_VOLUME' -> $BILLS_BACKUP"
docker run --rm \
  -v "${BILLS_VOLUME}:/source:ro" \
  alpine:3.20 \
  tar -czf - -C /source . \
  > "$BILLS_BACKUP"

echo "3/3 Pruning backups older than ${KEEP_DAYS} days in $BACKUP_DIR"
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name "mongo_*.archive.gz" -o -name "bills_*.tar.gz" \) -mtime +"$KEEP_DAYS" -delete

echo "Backup complete:"
ls -lh "$MONGO_BACKUP" "$BILLS_BACKUP"
