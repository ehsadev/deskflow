# PHASE 01 — Project foundation

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

A Django project that starts cleanly, reads configuration from the environment,
connects to PostgreSQL in Docker, and serves over ASGI — with no business logic
in `config`.

## Implemented

- `config/settings/base.py` — environment-driven settings; `DJANGO_SECRET_KEY`
  is required and raises `ImproperlyConfigured` rather than defaulting.
- `config/settings/development.py` — debug on, permissive hosts, console email,
  non-secure cookies for localhost.
- `config/settings/production.py` — `DEBUG=False`, mandatory `ALLOWED_HOSTS`,
  TLS redirect, HSTS (1 year, preload), secure cookies, `X-Frame-Options: DENY`,
  `ManifestStaticFilesStorage`, rotating file log.
- `config/urls.py` — routing only; each domain app is included by namespace.
- `config/asgi.py` (primary) and `config/wsgi.py`.
- `compose.yaml` — `postgres:17-alpine`, healthcheck, named volume, port bound
  to `127.0.0.1` only.
- `.env.example` — every variable documented; `.env` git-ignored.
- `requirements/base.txt` — exact pins; `requirements/dev.txt` layered on top.
- Logging with `django` and `apps` loggers, level controlled by
  `DJANGO_LOG_LEVEL`.

## Dependencies added

`Django==6.1.3`, `djangorestframework==3.18.3`, `psycopg[binary]==3.3.9`,
`django-environ==0.14.0`, `uvicorn[standard]==0.54.0`.

## Database and infrastructure

- No models yet, therefore no migrations in this phase beyond Django's own.
- **Port decision:** the first `docker compose up` failed with
  `Bind for 127.0.0.1:5432 failed: port is already allocated`. Port 5432 belongs
  to an unrelated PostgreSQL (PID 23888). DeskFlow was moved to **5433** in both
  `DATABASE_URL` and `POSTGRES_HOST_PORT`, and the existing service was left
  untouched. The container reached `healthy` in 4 healthcheck polls.

## Verification (actual output)

```
$ ./.venv/Scripts/python.exe manage.py check
System check identified no issues (0 silenced).

$ ./.venv/Scripts/python.exe manage.py migrate
Applying accounts.0001_initial... OK   (… all apps …)
Applying notifications.0001_initial... OK

$ docker inspect --format '{{.State.Health.Status}}' deskflow-db
healthy
```

ASGI was verified in Phase 15/17: `uvicorn config.asgi:application` served
`/healthz/` with `{"status": "ok", "database": "ok"}`.

## Security considerations

- Secrets have no insecure fallback; the process refuses to start without one.
- Database port is loopback-only, never `0.0.0.0`.
- Production settings refuse to start without `ALLOWED_HOSTS`.

## Limitations

- No Dockerfile for the application (documented as future work in `DEPLOYMENT.md`).
- No lint/format tooling configured.
- Compose uses a superuser database role for local convenience only.

## Decisions

Settings split into exactly three modules — enough separation, no third-party
settings package and no per-environment file explosion.

## Next phase

02 — Identity: the custom user model must exist before any further migrations.
