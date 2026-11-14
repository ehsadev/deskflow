#!/usr/bin/env bash
# Restore a DeskFlow database dump.
#
# DESTRUCTIVE: pg_restore --clean drops existing objects first. Requires --yes.
#
#   ./scripts/restore_db.sh <dump> --yes
#   ./scripts/restore_db.sh <dump> --yes --database deskflow_restore_test
#
# --database restores into an isolated database instead of the configured one,
# which is the safe way to rehearse a restore. The target must already exist:
#   docker compose exec -T db createdb -U deskflow deskflow_restore_test
set -euo pipefail

cd "$(dirname "$0")/.."

die() {
  echo "error: $*" >&2
  exit 2
}

DUMP=""
DB_NAME=""
CONFIRMED=0
while [ $# -gt 0 ]; do
  case "$1" in
    --yes) CONFIRMED=1; shift ;;
    --database)
      [ $# -ge 2 ] || die "--database requires a name"
      DB_NAME="$2"
      shift 2
      ;;
    --database=*)
      DB_NAME="${1#*=}"
      shift
      ;;
    -h | --help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    -*)
      die "unknown option: $1"
      ;;
    *)
      [ -z "$DUMP" ] || die "only one dump file may be given"
      DUMP="$1"
      shift
      ;;
  esac
done

[ "$CONFIRMED" -eq 1 ] || {
  echo "refusing to run without --yes: this replaces objects in the target database." >&2
  echo "usage: $0 <dump-file> --yes [--database NAME]" >&2
  exit 2
}
[ -n "$DUMP" ] && [ -f "$DUMP" ] || die "dump file not found: ${DUMP:-<none>}"

if [ -n "$DB_NAME" ]; then
  [[ "$DB_NAME" =~ ^[A-Za-z0-9_]+$ ]] \
    || die "database names may contain only letters, digits and underscores"
fi

docker compose ps --status running --services 2>/dev/null | grep -qx db \
  || die "the db service is not running"

if [ -n "$DB_NAME" ]; then
  found="$(docker compose exec -T db sh -c \
    "psql -tAc \"SELECT 1 FROM pg_database WHERE datname='$DB_NAME'\" -U \"\$POSTGRES_USER\" -d postgres" \
    | tr -d '[:space:]')"
  [ "$found" = "1" ] || die "database '$DB_NAME' does not exist. Create it first:
  docker compose exec -T db createdb -U deskflow $DB_NAME"
fi

echo "About to restore ${DUMP} into ${DB_NAME:-the configured database}."
[ -n "$DB_NAME" ] || echo "Take a safety backup first: ./scripts/backup_db.sh"

if [ -n "$DB_NAME" ]; then
  docker compose exec -T db sh -c \
    "pg_restore --clean --if-exists --no-owner -U \"\$POSTGRES_USER\" -d \"$DB_NAME\"" \
    <"$DUMP"
else
  docker compose exec -T db sh -c \
    'pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
    <"$DUMP"
fi

echo "restore finished"
if [ -z "$DB_NAME" ]; then
  echo "now run:"
  echo "  python manage.py showmigrations"
  echo "  python manage.py migrate --plan     # should be empty"
  echo "  python manage.py check"
fi
