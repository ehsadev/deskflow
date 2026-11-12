#!/usr/bin/env bash
# Create a PostgreSQL custom-format dump of the DeskFlow database.
#
# Runs pg_dump *inside* the container because there is no psql/pg_dump client on
# the host PATH. Credentials come from the container environment (compose reads
# them from .env), so no secret is passed on the command line.
set -euo pipefail

cd "$(dirname "$0")/.."

if ! docker info >/dev/null 2>&1; then
  echo "error: Docker daemon is not running" >&2
  exit 1
fi

if ! docker compose ps --status running --services 2>/dev/null | grep -qx db; then
  echo "error: the db service is not running. Start it with: docker compose up -d" >&2
  exit 1
fi

mkdir -p offline/backups
stamp="$(date +%Y%m%d-%H%M%S)"
out="offline/backups/deskflow-${stamp}.dump"

echo "dumping database to ${out} ..."
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$out"

if [ ! -s "$out" ]; then
  echo "error: the dump is empty; treat this as a failed backup" >&2
  rm -f "$out"
  exit 1
fi

size="$(du -h "$out" | cut -f1)"
echo "ok: ${out} (${size})"
echo "reminder: verify it with docs/RUNBOOKS/DATABASE_RESTORE.md before relying on it"
