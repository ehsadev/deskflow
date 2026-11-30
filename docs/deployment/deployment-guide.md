# Deployment Guide

DeskFlow contains production settings, deployment checks, reference Nginx configuration, health endpoints, and backup/restore runbooks. However, production deployment is not yet verified.

## Current Status

- **Production deployment**: unverified. The application runs correctly in local development with Docker Compose, but real-host deployment has not been exercised.
- **Application checks pass**: `manage.py check --deploy` with CI-style env is clean.
- **Static files**: `manage.py collectstatic --noinput` copies 161 files; homepage references hashed `app.<hash>.css` and `home.<hash>.css`; HSTS header present.
- **Health endpoints**: `/healthz/live/` 200 without DB access; `/healthz/` 200 with DB; both `Cache-Control: no-store`.
- **Docker Compose**: PostgreSQL provided locally on host port `5433`; the other PostgreSQL on `5432` belongs to another project.

## Required Infrastructure

### 1. Reverse Proxy (Nginx)

Reference configuration is in the repository but not yet deployed. Key requirements:

- **TLS termination** at the proxy; the application must remain loopback-only.
- **Forwarded headers**: `X-Forwarded-Proto`, `X-Forwarded-For` must be handled carefully.
- **Do not expose directly**: direct exposure lets a client spoof `X-Forwarded-Proto`.
- **Proxy trust**: `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` must be enabled only for a trusted proxy that overwrites the header; only the last entry is used.

### 2. SMTP Delivery

- Configuration via environment variables: `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`.
- Django's `send_mail()` with `fail_silently=False`; delivery failures are logged but must not turn registration or password reset into 500 errors.
- Production SMTP delivery has not been exercised.

### 3. Database

- PostgreSQL 17, host port **5433** (Docker Compose default).
- The other PostgreSQL on port **5432** belongs to another project — do not stop it.
- Backups: `scripts/backup_db.sh` creates a dump; restore verified into a disposable PostgreSQL 17 DB.

### 4. Notification Providers

- **Web Push**: optional dependency; not installed by default. See `NOTIFICATIONS.md` for activation.
- **Telegram**: bot token, webhook URL; live delivery unverified.
- **WhatsApp**: Meta Cloud adapter, phone number, approved template; live delivery unverified.

## Deployment Checklist

| Item | Status | Action Required |
|---|---|---|
| Reverse proxy (Nginx) with TLS | `NOT DEPLOYED` | Configure TLS, forward `X-Forwarded-Proto` |
| SMTP delivery | `NOT DEPLOYED` | Configure SMTP credentials, test mail delivery |
| Database migration (production) | `NOT DEPLOYED` | Run `manage.py migrate` on production PostgreSQL |
| Backup and restore rehearsal | `LOCAL ONLY` | Run `scripts/backup_db.sh` on production host |
| Notification provider setup | `PARTIAL` | Telegram bot, WhatsApp Meta account, phone numbers |
| Health endpoint verification | `VERIFIED locally` | Test `/healthz/` on production host |
| Static file collection | `VERIFIED locally` | Run `collectstatic --noinput` |
| Production secrets management | `NOT DEPLOYED` | Use environment variables or secret manager; never commit `.env` |
| CSP and cookie hardening | `LOCAL ONLY` | Inline `style` keeps `style-src` permissive; pending browser-verified compatibility |
| Branch protection on `master` | `NOT CONFIGURED` | Required for build attestation (ADR-0007) |

## Local Rehearsal (already completed)

```bash
# Start infrastructure
docker compose up -d

# Apply migrations
.venv/bin/python manage.py migrate

# Collect static
.venv/bin/python manage.py collectstatic --noinput

# Verify health
curl http://127.0.0.1:8000/healthz/
curl http://127.0.0.1:8000/healthz/live/

# Backup rehearsal
bash scripts/backup_db.sh  # creates dump, verify with pg_restore --list
```

## Production Checklist (not yet exercised)

- [ ] Run full `manage.py check --deploy` on production-host env
- [ ] Test SMTP delivery: send a test email from production
- [ ] Test notification delivery: enable one channel (in-app, then Web Push/Telegram/WhatsApp) and send a test message
- [ ] Run `manage.py test tests --noinput` on production DB and verify all pass
- [ ] Verify health endpoints return 200 with expected bodies
- [ ] Verify `/healthz/live/` 200 without DB access and `/healthz/` 200 with DB
- [ ] Confirm `Cache-Control: no-store` on health responses
- [ ] Test backup and restore on a disposable DB, verify row counts and migration state
- [ ] Confirm no secrets in source code or deployed artifacts
- [ ] Set up branch protection on `master` if build attestation (ADR-0007) is required
- [ ] Deploy reverse proxy with TLS and verify all URLs resolve correctly

## Rollback

- Backups are created via `scripts/backup_db.sh` and stored as git-ignored dump files.
- Restore: `psql -h 127.0.0.1 -p 5433 -U deskworld deskworld < deskflow_backup_YYYYMMDD.dump`
- The local rehearsal removes the disposable database and dump after restore verification.
- Production rollback would use the same procedure on the production host.