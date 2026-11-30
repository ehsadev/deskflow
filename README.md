# DeskFlow

**DeskFlow** is a modular team workflow and internal help desk platform built with Django and PostgreSQL. It combines project management, team collaboration, and internal support ticketing into a single deployable application with explicit domain boundaries, transactional business services, and server-side authorization.

## Problem Designed For

Organizations need a unified workspace where teams can coordinate projects, track tasks, and manage internal help desk requests — all within a single tenant-isolated environment. DeskFlow eliminates the need for disjointed tools by providing shared visibility into who is working on what, while keeping organization data strictly partitioned.

---

## Key Features

| Feature | Status | Verified |
|---|---|---|
| Custom email-based authentication with case-insensitive lookup | Implemented | ✅ |
| Organization tenancy with owner/admin/member roles | Implemented | ✅ |
| Teams with organization-membership validation | Implemented | ✅ |
| Projects with status, team assignment, and member tracking | Implemented | ✅ |
| Task lifecycle with seven-state machine, priorities, and assignees | Implemented | ✅ |
| Internal help desk tickets with sequential per-organization numbering | Implemented | ✅ |
| Dashboard with per-user and per-organization aggregates | Implemented | ✅ |
| Notification system: in-app, Web Push, Telegram, WhatsApp | Partially implemented | ⚠️ |
| Versioned REST API (`/api/v1/`) with session authentication | Implemented | ✅ |
| Customized Django admin with operational pages | Implemented | ✅ |
| Database-backed login throttling with per-pair and per-IP counters | Implemented | ✅ |
| Email verification gating organization creation and membership | Implemented | ✅ |
| Access control migration (phases 1–5 complete, phase 6 implemented, not observed) | See `docs/SECURITY.md` | — |
| UUIDv7 primary keys on all first-party models | Implemented | ✅ |

---

## Architecture

DeskFlow is a **modular monolith**: one Django project, one deployment, one database. Domain logic resides in Django apps with a single responsibility each. No shared "service layer" abstraction; each app owns its rules.

```
config/                 project configuration only (settings, urls, asgi, wsgi)
apps/
  core/                 TimeStampedModel, health check, home redirect
  accounts/             User, authentication, sessions, credentials
  organizations/        Organization, membership, roles, tenancy middleware
  teams/                Team, team membership
  projects/             Project, project membership
  tasks/                Task, state machine, transactional services
  activity/             Activity ledger, comments
  tickets/              Help desk lifecycle, ticket numbering
  notifications/        Notification events, preferences, providers, dispatcher
  dashboard/            Read-only aggregation views
  api/                  DRF serializers, viewsets, permissions, pagination
templates/              server-rendered UI
static/                 CSS (no JS build step)
tests/                  cross-app test suite
docs/                   this documentation set
```

**Dependency direction** (allowed directions only):

```
accounts ← organizations ← teams
                ↑            ↓
             projects ← tasks ← activity → notifications
                tickets ─────────────┘
```

Key rules enforced in code:
- `notifications` never imports `tasks`/`tickets` models. Event helpers in `notifications/events.py` use duck typing.
- `activity` imports `notifications.events`, not the reverse.
- `tasks` and `tickets` import `activity.services` and `notifications.events`.
- Only `api` knows about DRF serializers.

---

## Technology Stack

| Component | Version | Verified |
|---|---|---|
| Python | 3.13.7 | yes |
| Django | 6.1.3 | yes |
| Django REST Framework | 3.18.3 | yes |
| psycopg | 3.3.9 (binary) | yes |
| django-environ | 0.14.0 | yes |
| Uvicorn | 0.54.0 | yes |
| PostgreSQL | 17-alpine in Docker, host port **5433** | yes (healthy) |

---

## Installation & Setup

### 1. Clone and start infrastructure

```bash
git clone https://github.com/ehsadev/deskflow.git
cd deskflow
docker compose up -d  # starts PostgreSQL on 127.0.0.1:5433
```

### 2. Create the environment file

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# Linux / macOS
cp .env.example .env
```

Generate a Django secret key:

```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
# Then paste the key into .env as DJANGO_SECRET_KEY
```

Review the database and application settings before continuing.

Never commit `.env` or real credentials.

### 3. Create a virtual environment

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

### 4. Apply migrations

```bash
python manage.py migrate
```

### 5. Run the application

```bash
python manage.py runserver 8000
```

Open <http://127.0.0.1:8000/> for the public homepage.

**ASGI option**:

```bash
python -m uvicorn config.asgi:application --reload
```

---

## Testing

```bash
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
# Migration consistency
python manage.py makemigrations --check --dry-run
```

```bash
# Production configuration validation
python manage.py check --deploy
```

```bash
# Format verification
python -m ruff format --check .
python -m ruff check . --select E9,F63,F7,F82
```