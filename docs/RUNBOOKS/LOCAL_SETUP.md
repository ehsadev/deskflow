# Runbook — local setup

Target: a working DeskFlow instance on a development machine, from a clean clone.

## 0. Preconditions

```bash
python --version            # 3.12 – 3.15
docker --version            # Docker Desktop installed
docker info                 # daemon must respond; start Docker Desktop if not
git --version
```

> This machine already runs an unrelated PostgreSQL on 5432. DeskFlow uses
> **5433**. Never stop the other service to free 5432.

## 1. Clone and start the database

```bash
git clone <repo> deskflow && cd deskflow
docker compose up -d
docker compose ps
```

Wait for `healthy`:

```bash
docker inspect --format '{{.State.Health.Status}}' deskflow-db
```

If it says `port is already allocated`, edit both `DATABASE_URL` and
`POSTGRES_HOST_PORT` in `.env` (and `.env.example` if you are changing the
project default).

## 2. Configure the environment

```bash
cp .env.example .env
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
# paste the value into DJANGO_SECRET_KEY in .env
```

Never commit `.env`. `git status` must not show it (it is ignored).

## 3. Virtual environment

```bash
python -m venv .venv
# Windows:
./.venv/Scripts/python.exe -m pip install -r requirements/base.txt
# POSIX:
source .venv/bin/activate && pip install -r requirements/base.txt
```

Note: the `python` on PATH here is a uv-managed interpreter. Project policy is
not to use uv tooling; a plain system Python 3.13 is the intended target.

## 4. Schema

```bash
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py createsuperuser
```

## 5. Run

```bash
.venv/Scripts/python.exe manage.py runserver 8000
# or
.venv/Scripts/python.exe -m uvicorn config.asgi:application --port 8000 --reload
```

Verify:

```bash
curl -s http://127.0.0.1:8000/healthz/
# {"status": "ok", "database": "ok"}
```

## 6. First use

1. Open <http://127.0.0.1:8000/>.
2. Register an account (registration grants no organization access).
3. Create an organization — you become its owner.
4. Create a project, then a task; create a ticket.
5. Visit `/notifications/preferences/` to see the channel matrix.

## 7. Verify the installation

```bash
.venv/Scripts/python.exe manage.py check
.venv/Scripts/python.exe manage.py makemigrations --check --dry-run
.venv/Scripts/python.exe manage.py test tests
```

Expect `System check identified no issues` and a passing suite.
