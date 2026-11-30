# Getting Started with DeskFlow

This guide helps new contributors get DeskFlow running locally and understand the development workflow.

## Prerequisites

- Python 3.13 (the project uses `.venv` created from the system Python 3.13)
- Docker Desktop with Docker Compose (PostgreSQL 17 is provided by compose)
- Git
- `ruff` for formatting and linting (not on PATH globally; use `.venv/Scripts/ruff.exe` or `source .venv/bin/activate && pip ruff`)

## 1. Clone and Start Infrastructure

```bash
git clone https://github.com/ehsadev/deskflow.git
cd deskflow
docker compose up -d  # starts PostgreSQL on 127.0.0.1:5433
```

The Docker Compose file also prints harmless warnings: `The "i" variable is not set`.

## 2. Create the Environment File

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# Linux / macOS
cp .env.example .env
```

Generate a Django secret key and set it:

```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
# Paste the output into .env as DJANGO_SECRET_KEY
```

Review the database and application settings in `.env` before continuing.

## 3. Create a Virtual Environment

```powershell
# Windows PowerShell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/dev.txt
```

```bash
# POSIX
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements/dev.txt
```

## 4. Apply Migrations

```bash
python manage.py migrate
```

This applies all migrations, including the initial ones and any phase-specific migrations that are part of the current version.

## 5. Run the Application

```bash
python manage.py runserver 8000
```

Open <http://127.0.0.1:8000/> for the public homepage.

**ASGI option**:

```bash
python -m uvicorn config.asgi:application --reload
```

## 6. Onboarding Flow (after running)

1. **Register** an account with your email address and name.
2. **Open the verification link** sent to that address. Registration does not sign you in.
3. **Sign in** after verifying. An unverified address can sign in but cannot create an organization.
4. **Create an organization** — the creator becomes its owner — or open the invitation link an existing member shares with you.
5. Once you belong to an organization, `/` takes you to its dashboard.

## 7. Running Tests

```bash
# Full test suite (PostgreSQL required)
python manage.py test tests --noinput
```

```bash
# Focused module
python manage.py test tests.test_tasks -v 2
```

```bash
# Django system checks
python manage.py check
```

```bash
# Production configuration validation
python manage.py check --deploy
```

```bash
# Migration consistency
python manage.py makemigrations --check --dry-run
```

```bash
# Format verification
python -m ruff format --check .
python -m ruff check . --select E9,F63,F7,F82
```

## 8. Development Tips

- **Never commit `.env`** or real credentials; it is git-ignored.
- `.env.example` documents every variable — use it as a reference.
- Use `docker compose up -d` to start/stop PostgreSQL.
- The test suite requires PostgreSQL; SQLite is not supported.
- `manage.py check --deploy` validates production configuration; run it before committing.
- `manage.py makemigrations --check --dry-run` ensures no new migrations are needed.
- Query-count guards are on six list/dashboard views; detail pages and the API can still regress silently.

## 9. Directory Layout (relevant parts)

```
deskflow/
├── config/           # project settings, urls, asgi, wsgi
├── apps/             # domain modules (accounts, organizations, etc.)
├── docs/             # this documentation set
├── requirements/     # pinned dependencies
├── static/           # CSS (no JS build step)
├── templates/        # server-rendered UI
├── tests/            # cross-app test suite
├── scripts/          # backup, restore, troubleshooting
└── manage.py         # Django entry point
```