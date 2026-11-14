#!/usr/bin/env bash
# Bootstrap a local DeskFlow environment. Safe to re-run.
#
#   ./scripts/setup_local.sh              # install from the network
#   OFFLINE=1 ./scripts/setup_local.sh    # install from offline/wheels only
#
# VENV_DIR overrides the virtual environment location (default: .venv).
set -euo pipefail

cd "$(dirname "$0")/.."

die() {
  echo "error: $*" >&2
  exit 1
}

VENV_DIR="${VENV_DIR:-.venv}"

command -v docker >/dev/null 2>&1 || die "docker is not installed"
docker info >/dev/null 2>&1 || die "start Docker Desktop first"

if command -v python3 >/dev/null 2>&1; then
  BOOTSTRAP_PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  BOOTSTRAP_PYTHON=python
else
  die "python is not on PATH"
fi

echo "== checking .env =="
if [ ! -f .env ]; then
  cp .env.example .env
  # Generated without Django so this works before the venv exists and offline.
  key="$("$BOOTSTRAP_PYTHON" -c 'import secrets; print(secrets.token_urlsafe(64))')"
  # Replace the placeholder without printing the key.
  "$BOOTSTRAP_PYTHON" - "$key" <<'PY'
import pathlib
import sys

path = pathlib.Path(".env")
path.write_text(
    path.read_text().replace(
        "DJANGO_SECRET_KEY=change-me", f"DJANGO_SECRET_KEY={sys.argv[1]}"
    )
)
PY
  echo "created .env with a generated DJANGO_SECRET_KEY"
else
  echo ".env already exists; leaving it untouched"
fi

if [ "${OFFLINE:-0}" = "1" ]; then
  # The bundle must be proven intact and the database image must already be on
  # the machine before Compose is asked to start anything: offline mode must
  # never depend on a registry pull.
  echo "== verifying offline bundle =="
  bash scripts/verify_offline_bundle.sh --checksums-only

  echo "== ensuring bundled PostgreSQL image =="
  archive="offline/docker-images/postgres-17-alpine.tar"
  [ -f "$archive" ] || die "missing $archive; regenerate the bundle online"
  if docker image inspect postgres:17-alpine >/dev/null 2>&1; then
    echo "postgres:17-alpine already loaded"
  else
    docker load -i "$archive" || die "could not load $archive"
  fi
fi

echo "== starting PostgreSQL =="
if [ "${OFFLINE:-0}" = "1" ]; then
  docker compose up -d --pull never
else
  docker compose up -d
fi
for _ in $(seq 1 30); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' deskflow-db 2>/dev/null || echo missing)" = "healthy" ] && break
  sleep 2
done
[ "$(docker inspect --format '{{.State.Health.Status}}' deskflow-db 2>/dev/null || echo missing)" = "healthy" ] \
  || die "database did not become healthy (docker compose logs db)"

echo "== virtual environment =="
if [ ! -x "$VENV_DIR/Scripts/python.exe" ] && [ ! -x "$VENV_DIR/bin/python" ]; then
  "$BOOTSTRAP_PYTHON" -m venv "$VENV_DIR"
fi
if [ -x "$VENV_DIR/Scripts/python.exe" ]; then
  PYTHON="$VENV_DIR/Scripts/python.exe"
else
  PYTHON="$VENV_DIR/bin/python"
fi

if [ "${OFFLINE:-0}" = "1" ]; then
  echo "== offline dependency check =="
  bash scripts/verify_offline_bundle.sh
  "$PYTHON" -m pip install --no-index --find-links offline/wheels \
    -r offline/requirements/base.txt
else
  echo "== installing dependencies =="
  "$PYTHON" -m pip install -r requirements/base.txt
fi

echo "== checks and migrations =="
"$PYTHON" manage.py check
"$PYTHON" manage.py migrate
"$PYTHON" manage.py makemigrations --check --dry-run

echo
echo "ready. start the app with:"
echo "  $PYTHON manage.py runserver 8000"
