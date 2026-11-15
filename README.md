# DeskFlow

DeskFlow is a modular team workflow and internal help desk platform built as a
single deployable Django application. Organizations get a shared workspace for
teams, projects, tasks, internal support tickets, activity history, dashboards,
and multi-channel notifications.

It is built as a **modular monolith**: one deployment, clear domain boundaries,
PostgreSQL from day one, and authorization enforced on the server.

## Status

| | |
|---|---|
| Version | 0.1.0 |
| Development phase | Foundation through notification delivery + REST API (see `docs/PROJECT_STATUS.md`) |
| Django | 6.1.3 |
| Python | 3.13 |
| Database | PostgreSQL 17 (Docker, host port 5433) |
| Tests | 326 automated tests, all passing |
| Deployment | Not deployed; application checks pass, infrastructure unverified (see `docs/DEPLOYMENT.md`) |

Detailed, always-current status lives in [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md).
That file — not this README — is the source of truth for what works.

## What works today

- A public landing page at `/`; signed-in visitors continue to the dashboard.
- Email-based authentication with a custom user model, registration, profile, password change.
- Organizations with owner/administrator/member roles, invitations, and enforced tenant isolation.
- Teams, projects, tasks with a validated state machine, comments, and an activity ledger.
- Internal help desk tickets with per-organization numbering and validated lifecycle.
- Dashboards with per-user and per-organization aggregates.
- Channel-independent notifications: in-app, plus Web Push / Telegram / WhatsApp delivery records
  through pluggable providers with bounded retries.
- Versioned REST API (`/api/v1/`) reusing the same permission model as the web UI.
- Customized Django admin.

## Quick start

Requirements: Python 3.12–3.15 (3.13 used here), Docker Desktop, Git.

```bash
# 1. Start PostgreSQL (host port 5433; 5432 is intentionally avoided)
docker compose up -d

# 2. Create the environment file and generate a secret key
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
cp .env.example .env        # then paste the key into DJANGO_SECRET_KEY

# 3. Virtual environment and dependencies
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements/base.txt   # Windows
# source .venv/bin/activate && pip install -r requirements/base.txt  # POSIX

# 4. Migrate and run
.venv/Scripts/python.exe manage.py migrate
.venv/Scripts/python.exe manage.py runserver 8000
```

Open <http://127.0.0.1:8000/> for the public homepage, then choose **Get
started** and follow the onboarding flow:

1. **Register** an account with your email address and name.
2. **Open the verification link** sent to that address. Registration does not
   sign you in.
3. **Sign in** after verifying. An unverified address can sign in but cannot
   create an organization.
4. **Create an organization** — the creator becomes its owner — or open the
   invitation link an existing member shares with you.

Once you belong to an organization, `/` takes you to its dashboard.

The ASGI application runs under Uvicorn:

```bash
.venv/Scripts/python.exe -m uvicorn config.asgi:application --reload
```

## Tests

```bash
.venv/Scripts/python.exe manage.py test tests
```

## Documentation

| Document | Purpose |
|---|---|
| [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md) | What the product does |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Module boundaries and layering rules |
| [`docs/SYSTEM_DESIGN.md`](docs/SYSTEM_DESIGN.md) | Main workflows end to end |
| [`docs/DATABASE_DESIGN.md`](docs/DATABASE_DESIGN.md) | Models, relationships, constraints |
| [`docs/SECURITY.md`](docs/SECURITY.md) | Authentication, authorization, isolation |
| [`docs/DEVELOPMENT_GUIDE.md`](docs/DEVELOPMENT_GUIDE.md) | Local development workflow |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Production requirements |
| [`docs/OFFLINE_DEVELOPMENT.md`](docs/OFFLINE_DEVELOPMENT.md) | Working without internet access |
| [`docs/API.md`](docs/API.md) | REST API conventions and endpoints |
| [`docs/NOTIFICATIONS.md`](docs/NOTIFICATIONS.md) | Notification architecture |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Phases and remaining work |
| [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) | Current, verified status |
| [`docs/CHANGELOG.md`](docs/CHANGELOG.md) | Notable changes |
| [`docs/DECISIONS/`](docs/DECISIONS) | Architecture Decision Records |
| [`docs/PHASE_REPORTS/`](docs/PHASE_REPORTS) | Per-phase implementation reports |
| [`docs/RUNBOOKS/`](docs/RUNBOOKS) | Setup, backup, restore, troubleshooting |

## Principles

- PostgreSQL is the only supported database; SQLite is not used, even for tests.
- No Redis or Celery. Notification durability is a database outbox drained by a
  management command; that is sufficient and observable.
- Secrets live in `.env`, which is git-ignored. `.env.example` documents every variable.
- Nothing is reported as working until a test or a real request proves it.

## License

Proprietary. All rights reserved.
