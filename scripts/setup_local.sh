#!/usr/bin/env bash
# Bootstrap a local DeskFlow environment. Safe to re-run.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-./.venv/Scripts/python.exe}"

echo "== checking Docker =="
docker info >/dev/null 2>&1 || { echo "error: start Docker Desktop first" >&2; exit 1; }

echo "== checking .env =="
if [ ! -f .env ]; then
  cp .env.example .env
  if command -v python >/dev/null 2>&1; then
    key="$(python -c 'from django.core.management.utils import get_random_secret_key as k; print(k())' 2>/dev/null || true)"
  fi
  if [ -n "${key:-}" ]; then
    # Replace the placeholder without printing the key.
    python - "$key" <<'PY'
import pathlib, sys
path = pathlib.Path(".env")
path.write_text(path.read_text().replace("DJANGO_SECRET_KEY=change-me", f"DJANGO_SECRET_KEY={sys.argv[1]}"))
PY
    echo "generated DJANGO_SECRET_KEY in .env"
  else
    echo "warning: .env created but DJANGO_SECRET_KEY is still 'change-me'; set it manually" >&2
  fi
fi

echo "== starting PostgreSQL =="
docker compose up -d
for _ in $(seq 1 30); do
  [ "$(docker inspect --format '{{.State.Health.Status}}' deskflow-db 2>/dev/null || echo missing)" = "healthy" ] && break
  sleep 2
done
[ "$(docker inspect --format '{{.State.Health.Status}}' deskflow-db 2>/dev/null || echo missing)" = "healthy" ] \
  || { echo "error: database did not become healthy" >&2; exit 1; }

echo "== virtual environment =="
if [ ! -x "$PYTHON" ]; then
  python -m venv .venv
  "$PYTHON" -m pip install --upgrade pip -q
  "$PYTHON" -m pip install -r requirements/base.txt
fi

echo "== checks and migrations =="
"$PYTHON" manage.py check
"$PYTHON" manage.py migrate

echo
echo "ready. start the app with:"
echo "  $PYTHON manage.py runserver 8000"
