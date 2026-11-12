#!/usr/bin/env bash
# Restore a DeskFlow database dump.
#
# DESTRUCTIVE: pg_restore --clean drops existing objects first. Requires --yes.
#
# Usage: ./scripts/restore_db.sh offline/backups/deskflow-<stamp>.dump --yes
set -euo pipefail

cd "$(dirname "$0")/.."

if [ "${2:-}" != "--yes" ]; then
  echo "refusing to run without --yes: this replaces the current database." >&2
  echo "usage: $0 <dump-file> --yes" >&2
  exit 2
fi

dump="${1:-}"
if [ -z "$dump" ] || [ ! -f "$dump" ]; then
  echo "error: dump file not found: ${dump:-<none>}" >&2
  exit 2
fi

if ! docker compose ps --status running --services 2>/dev/null | grep -qx db; then
  echo "error: the db service is not running" >&2
  exit 1
fi

echo "About to restore ${dump} into the DeskFlow database."
echo "Take a safety backup first: ./scripts/backup_db.sh"

docker compose exec -T db sh -c \
  'pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$dump"

echo "restore finished; now run:"
echo "  python manage.py showmigrations"
echo "  python manage.py migrate --plan     # should be empty"
echo "  python manage.py check"
