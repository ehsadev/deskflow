# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

DeskFlow is a modular Django monolith: one deployment, one PostgreSQL database, and clear domain boundaries between organizations, teams, projects, tasks, tickets, activity, notifications, dashboard, and a versioned REST API. It combines lightweight project management, a team directory, and an internal help desk under a single tenancy model — every request is scoped to the user's active organization.

- Product: `README.md` and `docs/PROJECT_OVERVIEW.md`
- Current verified status: `docs/PROJECT_STATUS.md` (the single source of truth when documents disagree)
- Architecture & layering rules: `docs/ARCHITECTURE.md`
- Database model/constraints: `docs/DATABASE_DESIGN.md`
- Security (auth, authorization, isolation): `docs/SECURITY.md`
- Notification architecture: `docs/NOTIFICATIONS.md`
- API conventions: `docs/API.md`
- ADRs: `docs/DECISIONS/`

## Commands

All commands run from the repository root (`deskflow/`). Python 3.13.7 is the system interpreter; **uv-managed interpreters are avoided per project policy** — do not use `uv`, `uv pip`, or `uv run`. The virtualenv lives at `.venv/`.

### First-time setup

```bash
# 1. Start PostgreSQL (Docker Compose; publishes on host port 5433, never 5432)
docker compose up -d
docker compose ps            # expect: healthy

# 2. Environment
cp .env.example .env
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
#   paste the output into DJANGO_SECRET_KEY in .env

# 3. Dependencies (Windows PowerShell example)
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements/base.txt

# 4. Schema
python manage.py migrate
python manage.py createsuperuser
```

### Everyday development

```bash
# Dev server (WSGI)
python manage.py runserver 8000

# ASGI under Uvicorn
python -m uvicorn config.asgi:application --reload --port 8000

# System checks
python manage.py check

# Migrations in sync (must be clean before committing)
python manage.py makemigrations --check --dry-run

# Tests (full suite runs against PostgreSQL)
python manage.py test tests

# One module / one test
python manage.py test tests.test_tasks -v 2
python manage.py test tests.test_tasks -k test_create_task -v 2

# Drain the notification outbox (no in-process scheduler)
python manage.py dispatch_notifications

# Django shell
python manage.py shell

# Generate Web Push VAPID keys and persist to .env
python manage.py generate_vapid_keys --write-env .env
```

### Formatting and lint

`ruff==0.17.5` is pinned in `requirements/dev.txt`. There is **no** `[tool.ruff]` config file, so lint runs on defaults and its findings are not enforced. Do not reformat unrelated files in a feature commit — run `ruff format` only on files you changed, and keep repository-wide reformatting in its own `style:` commit.

```bash
python -m ruff format .           # apply
python -m ruff format --check .   # verify
python -m ruff check .            # defaults, not enforced
```

### Before committing

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test tests
git status --short          # confirm .env and artifacts are not staged
```

## Architecture

### Shape

A modular monolith — one Django project, `config/` holds settings/urls/ASGI/WSGI only, and business logic lives in Django apps under `apps/`:

- `core` — `TimeStampedModel`, health check, home redirect
- `accounts` — custom email user model, auth views/forms
- `organizations` — tenancy, membership, roles, invitations
- `teams` — team membership
- `projects` — project lifecycle
- `tasks` — task rules, state machine, services
- `activity` — activity ledger + comments
- `tickets` — help desk lifecycle, sequential per-organization numbering
- `notifications` — channels, deliveries, retries, providers, dispatcher
- `dashboard` — read-only aggregation views
- `api` — DRF serializers, viewsets, permissions, pagination
- `templates/` — server-rendered UI; `static/` — CSS, no JS build step

### Layering inside an app (enforced by convention)

```
models.py       data + database-enforced invariants
transitions.py  state machine as data (reused by forms, views, API)
services.py     transactional use-cases; the only place that mutates state
forms.py        input validation + organization-scoped querysets
views.py        HTTP: authorization, orchestration, messages, redirects
admin.py        operational interface
```

- Views never write multi-step state directly; they call a service.
- Services never raise HTTP errors; they raise `ValidationError`, which views convert to messages and the API converts to a 400.
- All state changes for a domain funnel through `services.py` inside `transaction.atomic()`.

### Dependency direction

`config` → apps. Between apps the allowed direction is:

```
accounts ← organizations ← teams
                ↑            ↓
             projects ← tasks ← activity → notifications
                tickets ─────────────┘
```

Key rules enforced in code:
- `notifications` never imports `tasks`/`tickets` models; event helpers receive objects and use duck typing.
- `activity` imports `notifications.events`, not the reverse.
- `tasks` and `tickets` import `activity.services` and `notifications.events`.
- Only `api` knows about DRF serializers.

### Tenancy and request lifecycle

1. `SecurityMiddleware` → session → CSRF → authentication.
2. `CurrentOrganizationMiddleware` loads the user's active memberships in one query, resolves the session's organization id against them, and attaches `request.organization`, `request.membership`, `request.memberships`.
3. Views are wrapped by `organization_required` (tenant context) and, where needed, `role_required(minimum)` — roles are `owner`, `admin`, `member`, read as "at least admin".
4. Queries are filtered by `request.organization`; object lookups use `get_object_or_404(..., organization=request.organization)` so a foreign id yields 404 rather than a data leak. Never trust an id — always include `organization=request.organization` in lookups.
5. Status changes go through the transition table (`change_task_status()`); do not assign `task.status = ...` outside it.

## Conventions

### Commit messages (from AGENTS.md — the project's own agent instructions)

Commits carry **no tool attribution**: no `Co-Authored-By`, `Signed-off-by`, `Generated-by`, bot signatures, promotional footers, emoji, or filler lines such as "Generated with …".

Format — Conventional Commits matching existing history:

```
feat(scope): subject
fix(scope):  subject
test(scope): subject
style:       subject
docs(scope): subject
chore(scope): subject
```

- Subject in the imperative mood, lower-case after the colon, no trailing period.
- Body only when it earns its place: why the change was made, reasoning a reader cannot recover from the diff, trade-offs/limitations. Stop at the last line of that explanation — nothing follows it.

Git signing configuration is out of scope: do not change it or disable cryptographic commit signing.

### Project conventions (from docs/DEVELOPMENT_GUIDE.md)

- Apps are domains, not pages — do not create an app for a feature that fits an existing domain.
- Services own state changes.
- Views authorize, then delegate: `organization_required` first, then `require_role`, then the service call.
- No SQLite — tests run against PostgreSQL so constraints, partial indexes, and locking behave as in production.
- No new infrastructure without a documented need: no Celery, Redis, or WebSockets unless a requirement makes them unavoidable, and only with an ADR.
- Name constraints and indexes explicitly; keep index names under 30 characters (PostgreSQL limit; Django raises `models.E034` otherwise).
- Line endings are normalized via `.gitattributes` (`eol=lf`); a fresh clone is clean.

## Environment notes

- PostgreSQL on host port **5432** belongs to another project — DeskFlow uses **5433**; do not stop the other service.
- Docker Desktop must be running; `.env` is git-ignored and `.env.example` documents every variable.
- Local environment only: `.venv/Lib/site-packages/django/contrib/auth/password_validation.py` has been edited to discard every validator error. Password strength checks do not run here until restored from the pinned wheel; application code and tests assume stock behaviour.
- `manage.py check --deploy` is clean with production settings; the app has been run locally only and is not claimed production-ready (see `docs/DEPLOYMENT.md`).
