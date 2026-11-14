# Deployment

> **Status: documented, not performed.** DeskFlow has been run locally only.
> Nothing in this document has been executed against a real production host, and
> the application is therefore **not** claimed to be production-ready. Treat this
> as the plan and the checklist, not as evidence.

## Runtime requirements

| Component | Requirement |
|---|---|
| Python | 3.12–3.15 |
| Database | PostgreSQL 15+ (17 verified locally) |
| Application server | Uvicorn (ASGI) |
| Reverse proxy | TLS termination, forwards `X-Forwarded-Proto` |
| Static files | Served by the proxy/CDN from `STATIC_ROOT` |

## Settings

Use `config.settings.production`:

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
```

It enforces:

- `DEBUG = False`
- `ALLOWED_HOSTS` must be set explicitly (`ImproperlyConfigured` otherwise)
- `SECURE_SSL_REDIRECT`, HSTS (1 year, subdomains, preload), `NOSNIFF`,
  `Referrer-Policy: same-origin`
- `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `HttpOnly`
- `X_FRAME_OPTIONS = DENY`
- A restrictive `Content-Security-Policy` (`script-src 'self'`, no inline
  scripts, `frame-ancestors 'none'`); Django admin paths are exempt because the
  admin uses inline script
- An absolute 12-hour session lifetime from sign-in
  (`DJANGO_SESSION_COOKIE_AGE`), enforced by middleware so later session writes
  cannot extend it
- `ManifestStaticFilesStorage` by default (override with
  `DJANGO_STATICFILES_STORAGE`)
- Rotating file log handler in addition to the console

## Required environment variables

| Variable | Required | Notes |
|---|---|---|
| `DJANGO_SECRET_KEY` | yes | Long random value; never reused across environments |
| `DJANGO_ALLOWED_HOSTS` | yes | Comma-separated hostnames |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | yes | `https://app.example.com` |
| `DATABASE_URL` | yes | `postgres://user:pass@host:5432/db` |
| `SITE_BASE_URL` | yes | Used to build absolute links inside notifications |
| `DJANGO_LOG_LEVEL` | no | Default `INFO` |
| `TELEGRAM_BOT_TOKEN` | no | Enables Telegram deliveries when set |
| `WHATSAPP_*` | no | Enables WhatsApp deliveries when all are set |
| `WEBPUSH_VAPID_*` | no | Enables Web Push (also needs `pywebpush`) |
| `NOTIFICATION_MAX_ATTEMPTS` | no | Default 5 |
| `DJANGO_LOGIN_MAX_FAILURES` | no | Failed logins per (email, IP) pair before a lockout; default 5 |
| `DJANGO_LOGIN_IP_MAX_FAILURES` | no | Failed logins per IP before a lockout; default 20 |
| `DJANGO_LOGIN_FAILURE_WINDOW` | no | Counting window in seconds; default 900 |
| `DJANGO_LOGIN_LOCKOUT_DURATION` | no | Temporary lockout in seconds; default 900 |
| `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` | no | Set to `True` only behind a proxy that overwrites the header; default `False` |
| `DJANGO_EMAIL_HOST` | yes | SMTP host used for password recovery |
| `DJANGO_EMAIL_PORT` | no | Default 587 |
| `DJANGO_EMAIL_HOST_USER` | yes | SMTP username |
| `DJANGO_EMAIL_HOST_PASSWORD` | yes | SMTP password; keep it in the environment, never in a file in the repository |
| `DJANGO_EMAIL_USE_TLS` | no | Default `True`; set `False` when using implicit TLS |
| `DJANGO_EMAIL_USE_SSL` | no | Default `False`; mutually exclusive with STARTTLS |
| `DJANGO_DEFAULT_FROM_EMAIL` | no | Sender address; default `DeskFlow <no-reply@deskflow.local>` |
| `DJANGO_PASSWORD_RESET_TIMEOUT` | no | Reset and verification link lifetime in seconds; default 86400 |
| `DJANGO_VERIFICATION_RESEND_MAX` | no | Resend requests per IP/address per window; default 5 |
| `DJANGO_VERIFICATION_RESEND_WINDOW` | no | Resend window in seconds; default 3600 |
| `DJANGO_PASSWORD_RESET_REQUEST_MAX` | no | Reset requests per IP/address per window; default 5 |
| `DJANGO_PASSWORD_RESET_REQUEST_WINDOW` | no | Reset-request window in seconds; default 3600 |
| `DJANGO_SESSION_COOKIE_AGE` | no | Absolute session lifetime in seconds from sign-in; default 43200 |
| `DJANGO_CONTENT_SECURITY_POLICY` | no | Override the built-in CSP; leave unset unless the policy must change |

Generate the key with:

```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

## Deploy procedure

```bash
pip install -r requirements/base.txt
python manage.py check --deploy
python manage.py migrate --noinput
python manage.py collectstatic --noinput
uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --workers 4
```

`--workers` is a starting point, not a tuning result: no load test has been run.

## Database

- Create a dedicated role with only the privileges it needs; the development
  compose file uses a superuser for convenience and must not be copied.
- Run migrations as a discrete step (not on every application start) so a
  failure is visible and rollback is deliberate.
- Backups: `scripts/backup_db.sh` (see `RUNBOOKS/DATABASE_BACKUP.md`).

## Email

Password recovery and email verification are the features that send mail, and
they need a working SMTP relay in production. Set `DJANGO_EMAIL_HOST`, `DJANGO_EMAIL_PORT`,
`DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`, and
`DJANGO_DEFAULT_FROM_EMAIL`. Use either STARTTLS (`DJANGO_EMAIL_USE_TLS=True`,
the default) or implicit TLS (`DJANGO_EMAIL_USE_SSL=True`), never both.
Sending is bounded by `DJANGO_EMAIL_TIMEOUT` (10 seconds).

If mail cannot be delivered, the reset request still returns the same page; the
failure is logged server-side and never discloses whether the address exists.
Verify a real message to a real mailbox before announcing password recovery.

**Invitations and verification.** The application does not email invitations;
the inviter receives the link in the UI and shares it out of band. Acceptance
still requires the account's email to be verified, so verification delivery is a
hard prerequisite: without working SMTP nobody can verify an address and
therefore nobody can accept an invitation or create an organization. Delivery
failure is logged and never marks an address verified — the flow fails closed
towards no new membership. Automated tests use Django's locmem backend and parse
the captured message; a real relay is required before deployment.

Changing a user's email clears their verification, including edits made in
Django admin. Operators should expect the account to lose organization creation
and invitation acceptance until the new address is verified, which again
requires working SMTP.

The response is identical for known and unknown addresses, but only the known
address performs synchronous delivery. That timing difference is measurable and
is **not** eliminated in-process; measure it against the real relay and keep an
edge rate limit. Reset requests themselves are bounded per IP and address
(`DJANGO_PASSWORD_RESET_REQUEST_MAX`, default 5 per hour).

## Notification dispatcher

There is no in-process scheduler. Schedule:

```cron
* * * * * cd /srv/deskflow && .venv/bin/python manage.py dispatch_notifications
15 3 * * * cd /srv/deskflow && .venv/bin/python manage.py purge_throttle_counters --retention-days 7
```

One-minute cadence is fine: retries carry their own `next_attempt_at`. Multiple
concurrent runs are safe because each delivery is locked, but a single runner is
simpler to reason about.

`purge_throttle_counters` deletes only counters whose lockout has ended and
whose last update is older than the retention period; active lockouts are never
removed. It is idempotent, supports `--dry-run`, and exists because failed
logins and resend requests would otherwise accumulate rows indefinitely.

## Health check

`GET /healthz/` returns `{"status":"ok","database":"ok"}` with 200, or
`{"status":"error","database":"unavailable"}` with 503 when the database is
unreachable. Exception detail goes to the server log only. Point the load
balancer at it.

## Login throttling and proxy trust

The application counts failed logins in the database, so it needs no cache
service and behaves the same on every worker. Two deployment notes:

- `X-Forwarded-For` is ignored by default. If the app is behind a proxy, set
  `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR=True` **and** make sure the proxy replaces
  the header rather than appending client-supplied values. Only the last entry
  is used.
- Keep a request-rate limit at the proxy as well. Per-IP counters in the
  application do not stop a distributed attack; they are the inner layer.

## Container strategy (documented, not implemented)

A production image would need: a pinned base image, `requirements/base.txt` only,
`collectstatic` at build time, a non-root user, and a separate migration step.
`compose.yaml` in this repository is a **development** file: it starts only
PostgreSQL and publishes it on loopback.

Do not run `manage.py runserver` in production.

## Configuration status

Separating what the repository can prove from what only a deployment can.

| Area | Status |
|---|---|
| Security headers, secure cookies, HSTS, TLS redirect, CSP | **Implemented in code**; `manage.py check --deploy` is clean with production settings |
| Login throttling, password reset limits, email verification | **Implemented and covered by tests**; mail delivery and reset-response timing are not exercised against a real relay |
| Membership identity gate (verified email before direct add) | **Implemented and covered by HTTP and service regression tests** |
| Project API team scoping | **Implemented and covered by create/update cross-tenant tests** |
| Absolute session lifetime | **Implemented and covered by middleware regression tests** |
| SMTP credentials, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, secret key | **Requires operator configuration** via environment variables |
| `X-Forwarded-For` trust (`DJANGO_LOGIN_TRUST_X_FORWARDED_FOR`) | **Requires operator decision**; only enable behind a proxy that overwrites the header |
| TLS termination, redirect and HSTS behaviour | **Requires a real deployment** to observe |
| `collectstatic` and hashed asset names | **Requires a real deployment** |
| Backup and restore | **Not performed**; a restore has not been rehearsed |
| Notification dispatcher | **Requires a scheduled job** on the host |

## Pre-flight checklist

- [ ] `DEBUG=False` confirmed by response headers / settings dump
- [ ] `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` set to real hostnames
- [ ] TLS active and HTTP redirects verified
- [ ] `manage.py check --deploy` clean
- [ ] `migrate` applied, `makemigrations --check` clean
- [ ] `collectstatic` run, static assets load with hashed names
- [ ] Database credentials are not the development defaults
- [ ] Backups configured **and a restore has been rehearsed**
- [ ] Dispatcher scheduled and its output monitored
- [ ] `purge_throttle_counters` scheduled
- [ ] Production log file collection, retention, and access controls confirmed
- [ ] Password-reset response timing measured against the real relay
- [ ] `/healthz/` wired to monitoring
- [ ] Log destination configured and checked for secret leakage
- [ ] External integrations either configured or intentionally disabled

Until every box is ticked on a real host, describe this deployment as
"prepared", not "production-ready".
