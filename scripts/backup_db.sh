#!/usr/bin/env bash
# Create a PostgreSQL custom-format dump of the DeskFlow database.
#
#   ./scripts/backup_db.sh                              # the configured database
#   ./scripts/backup_db.sh --database deskflow_verify    # an isolated database
#
# Runs pg_dump *inside* the container because there is no psql/pg_dump client on
# the host PATH. Credentials come from the container environment (compose reads
# them from .env), so no secret is passed on the command line.
set -euo pipefail

cd "$(dirname "$0")/.."

die() {
  echo "error: $*" >&2
  exit 1
}

DB_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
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
      sed -n '2,9p' "$0"
      exit 0
      ;;
    *) die "unknown argument: $1" ;;
  esac
done

if [ -n "$DB_NAME" ]; then
  [[ "$DB_NAME" =~ ^[A-Za-z0-9_]+$ ]] \
    || die "database names may contain only letters, digits and underscores"
fi

docker info >/dev/null 2>&1 || die "the Docker daemon is not running"
docker compose ps --status running --services 2>/dev/null | grep -qx db \
  || die "the db service is not running. Start it with: docker compose up -d"

mkdir -p offline/backups
stamp="$(date +%Y%m%d-%H%M%S)"
out="offline/backups/deskflow-${stamp}.dump"

echo "dumping database ${DB_NAME:-the configured database} to ${out} ..."
if [ -n "$DB_NAME" ]; then
  docker compose exec -T -e TARGET_DB="$DB_NAME" db \
    sh -c 'pg_dump -U "$POSTGRES_USER" -d "$TARGET_DB" -Fc' >"$out"
else
  docker compose exec -T db \
    sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' >"$out"
fi

if [ ! -s "$out" ]; then
  rm -f "$out"
  die "the dump is empty; treat this as a failed backup"
fi

# A dump that cannot be listed cannot be restored. Fail now, not at restore time.
if ! docker compose exec -T db pg_restore --list <"$out" >/dev/null 2>&1; then
  rm -f "$out"
  die "the dump is not a readable pg_restore archive"
fi

size="$(du -h "$out" | cut -f1)"
echo "ok: ${out} (${size})"
echo "verified: pg_restore can read the archive"
echo "rehearse a restore with docs/RUNBOOKS/DATABASE_RESTORE.md before relying on it"
