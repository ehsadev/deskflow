# Development guide

## Prerequisites

| Tool | Version used | Notes |
|---|---|---|
| Python | 3.13.7 | Django 6.1 supports 3.12–3.15. A system interpreter is used; **uv-managed interpreters are avoided** per project policy. |
| Docker Desktop | 29.9.3 + Compose 5.7.0 | The daemon must be running |
| Git | 2.56 | |

## First-time setup

```bash
git clone <repo> && cd deskflow

# PostgreSQL (host port 5433 — 5432 is deliberately not used)
docker compose up -d
docker compose ps            # expect: healthy

# Environment
cp .env.example .env
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
#   paste the output into DJANGO_SECRET_KEY in .env

# Virtual environment (POSIX)
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements/base.txt

# Windows (Git Bash)
# python -m venv .venv
# ./.venv/Scripts/python.exe -m pip install -r requirements/base.txt

# Schema
python manage.py migrate
python manage.py createsuperuser
```

Then either:

```bash
python manage.py runserver 8000          # WSGI dev server
python -m uvicorn config.asgi:application --reload --port 8000   # ASGI
```

Open <http://127.0.0.1:8000/>. Register an account, create an organization, and
the creator becomes its owner.

## Why port 5433

Port 5432 was already bound by an unrelated PostgreSQL instance on the
development machine. DeskFlow publishes its container on `127.0.0.1:5433` and
`DATABASE_URL` points there, so the two never collide. Change both together if
you move it:

```env
DATABASE_URL=postgres://deskflow:deskflow@127.0.0.1:5433/deskflow
POSTGRES_HOST_PORT=5433
```

The port is bound to loopback only; the database is never exposed to the
network.

## Everyday commands

```bash
python manage.py check                    # system checks
python manage.py makemigrations --check --dry-run   # models and migrations in sync
python manage.py migrate
python manage.py test tests               # full suite (uses PostgreSQL)
python manage.py test tests.test_tasks -v 2         # one module
python manage.py dispatch_notifications   # drain the notification outbox
python manage.py generate_vapid_keys --write-env .env   # Web Push keys
python manage.py shell
```

## Formatting and lint

`ruff==0.17.5` is pinned in `requirements/dev.txt` and the whole tree is
formatted with it:

```bash
python -m ruff format .           # apply
python -m ruff format --check .   # verify (195 files formatted)
```

There is **no** Ruff configuration file yet, so both commands run with defaults
and `python -m ruff check .` reports findings that are not enforced. Do not
reformat unrelated files in a feature commit: run `ruff format` on the files you
changed, and keep repository-wide reformatting in its own `style:` commit.

CI (`.github/workflows/ci.yml`) enforces formatting and a blocking subset of
lint that is always a defect: `ruff check . --select E9,F63,F7,F82` (syntax
errors and undefined names). The full default ruleset still reports advisory
findings — mostly `RUF012` mutable class attributes, plus quoted annotations and
stale `noqa` markers — and runs as a non-blocking step so the count is visible
without disabling whole categories. Advisory findings are not evidence of a
runtime bug; treat new ones in changed files as your responsibility.

## Production configuration checks

Production settings are fail-fast. Export the production values (or use a
secret-injected shell) before running the deploy check:

```bash
DJANGO_SETTINGS_MODULE=config.settings.production python manage.py check --deploy
DJANGO_SETTINGS_MODULE=config.settings.production python manage.py collectstatic --noinput
```

`DJANGO_SECRET_KEY` must be at least 50 characters with at least 5 distinct
characters and no `django-insecure-` prefix; `DJANGO_ALLOWED_HOSTS` must not
contain `*`; `SITE_BASE_URL` must be an HTTPS origin; and the default SMTP
backend requires `DJANGO_EMAIL_HOST` plus a non-placeholder
`DJANGO_DEFAULT_FROM_EMAIL`. See `DEPLOYMENT.md` for the full table. A
`--deploy` check that fails on one of these is reporting a real configuration
defect, not a test problem; do not bypass it with a development value.

Conventions the formatter does not express (double quotes,
`from __future__ import annotations`, explicit type hints on services) follow
the existing files.

## Project conventions

- **Apps are domains, not pages.** Do not create an app for a feature that fits
  an existing domain.
- **Services own state changes.** If an operation touches more than one row or
  must stay consistent, it goes in `services.py` inside `transaction.atomic()`.
- **Views authorize, then delegate.** `organization_required` first, then
  `require_role`, then the service call.
- **Never trust an id.** Always include `organization=request.organization` in
  object lookups.
- **Status changes go through the transition table.** Do not assign
  `task.status = ...` outside `change_task_status()`.
- **No SQLite.** Tests run against PostgreSQL so constraints, partial indexes,
  and locking behave as in production.
- **No new infrastructure without a documented need.** No Celery, Redis, or
  WebSockets unless a requirement makes them unavoidable, and only with an ADR.

## Adding a migration

```bash
python manage.py makemigrations <app_label>
python manage.py migrate
python manage.py makemigrations --check --dry-run
```

Name constraints and indexes explicitly. Keep index names under 30 characters
(PostgreSQL limit; Django raises `models.E034` otherwise).

## Web Push setup

`pywebpush` is pinned in `requirements/base.txt`, so a normal install already has
the dependency. Two steps remain — keys and a browser subscription:

```bash
python manage.py generate_vapid_keys --write-env .env
python manage.py runserver 8000
```

Sign in, open **Notifications → Preferences → Browser notifications**, and press
**Enable browser notifications**. The browser creates a `PushSubscription`; the
server stores it, and the channel becomes eligible for delivery.

Notes:

- Web Push needs a **secure context**: `http://localhost` / `http://127.0.0.1` or
  `https://`. A LAN IP over plain HTTP will not expose `PushManager`.
- `--write-env` updates the three `WEBPUSH_VAPID_*` lines in place and preserves
  the rest of the file. Without it, the command prints the pair to stdout.
- Rotating the key pair invalidates every existing subscription; users must
  enable again.
- `cryptography` ships binary wheels. On a machine without wheels available the
  install needs a compiler, so generate the offline wheelhouse on the target
  platform rather than assuming a portable build.

## Adding a notification channel

1. Add the value to `Channel`.
2. Implement `is_configured()` and `send()` in a provider under
   `apps/notifications/providers/`.
3. Register it in `providers/registry.py`.
4. Add its availability rule in `notifications/availability.py` so the UI and
   the outbox agree, and its destination rule in
   `notifications/preferences.py` (`user_has_channel`).
5. Add a connection flow (single-use token, webhook verification) rather than
   accepting an identifier from a form.
6. Test with a fake provider — never with a live network call.

Nothing in `tasks`, `tickets`, or `activity` changes.

### Adding a WhatsApp provider

Implement the adapter protocol in `providers/whatsapp/base.py`, add its factory
to `providers/whatsapp/registry.py`, and select it with
`WHATSAPP_PROVIDER`. An unknown or misconfigured name makes the channel
unavailable; there is deliberately no fallback. Provider-specific HTTP,
payloads, and error codes stay inside the adapter.

Webhook endpoints need a public HTTPS URL. They are authenticated by the
provider (Telegram's secret header, Meta's HMAC signature), never by a session,
and must remain reachable while the dispatcher runs elsewhere.

## Useful checks before committing

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test tests
git status --short          # confirm .env and artifacts are not staged
```

## Troubleshooting

See [`RUNBOOKS/TROUBLESHOOTING.md`](RUNBOOKS/TROUBLESHOOTING.md). The two most
common issues are the Docker daemon not running and port 5433 already being
taken by another checkout.
