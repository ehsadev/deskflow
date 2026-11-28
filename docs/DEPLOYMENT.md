# Deployment

> **Status: application checks pass locally; deployment is unverified.**
> DeskFlow has not been served from a production host. SMTP delivery, TLS
> termination, a real reverse proxy, and a production backup/restore are
> therefore **not** claimed as working. This document is the supported plan and
> checklist, not deployment evidence.
>
> A backup and restore **were rehearsed locally on 2026-11-15** against
> disposable PostgreSQL databases. The evidence is recorded below.

## Supported topology

```text
client ── HTTPS ──> Nginx (TLS, static files, rate limits)
                         │  loopback HTTP + forwarded headers
                         ▼
                 Uvicorn (ASGI, 127.0.0.1:8000, N workers)
                         │
                         ▼
                 PostgreSQL 17 (private network)
```

Assumptions:

- Nginx terminates TLS. Uvicorn is bound to loopback and is never published
  directly. A client that can reach Uvicorn can choose `X-Forwarded-Proto` and
  defeat the HTTPS redirect, so direct exposure is unsupported.
- Nginx **overwrites** `Host`, `X-Forwarded-For`, and `X-Forwarded-Proto`; it
  does not append client-supplied values. The reference configuration in
  [`deploy/nginx.conf.example`](../deploy/nginx.conf.example) does this.
- `DJANGO_ALLOWED_HOSTS` contains only real hostnames. Wildcards are rejected at
  startup.
- PostgreSQL is reachable only by the application and operational tooling.
- Static files are collected into `STATIC_ROOT` and served by Nginx. There are
  no user-upload fields in the current schema, so `/media/` is deliberately not
  served.
- One application process family is used; there is no in-process scheduler. The
  notification dispatcher and throttle purge run from cron.

## Runtime requirements

| Component | Requirement | Evidence |
|---|---|---|
| Python | 3.13 (3.13.7 tested) | All checks and tests in this repository |
| Django | 6.1.3, pinned | `requirements/base.txt` |
| PostgreSQL | 17.x (17-alpine tested) | Full test suite and restore rehearsal |
| Application server | Uvicorn (ASGI) | `config.asgi:application` |
| Reverse proxy | TLS termination, forwarded headers, static serving | Reference config only; not deployed |

The project declares Python 3.12–3.15 compatibility, but only 3.13.7 has been
executed. PostgreSQL 15/16 have not been tested against this schema; use 17
unless you add verification.

## Settings and fail-fast validation

Use `config.settings.production`:

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
```

It forces `DEBUG = False` regardless of `DJANGO_DEBUG`, then refuses to start
when a production-sensitive value is missing or unsafe:

| Check | Behavior |
|---|---|
| `DJANGO_SECRET_KEY` | Required; at least 50 characters, at least 5 distinct characters, and no `django-insecure-` prefix |
| `DJANGO_ALLOWED_HOSTS` | Required; no empty values; `*` rejected |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Every provided entry must be an HTTPS origin with no path/query/fragment |
| `SITE_BASE_URL` | Required; must be an HTTPS origin with no path/query/fragment |
| Email backend | Console/locmem rejected; SMTP requires `DJANGO_EMAIL_HOST`; STARTTLS and implicit TLS cannot both be enabled |
| `DJANGO_DEFAULT_FROM_EMAIL` | The `deskflow.local` placeholder is rejected |
| Transport | `SECURE_SSL_REDIRECT`, secure session/CSRF cookies, HSTS, `NOSNIFF`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin` |
| Proxy | `SECURE_PROXY_SSL_HEADER` trusts `X-Forwarded-Proto`; only valid with the loopback topology above |

HSTS is one year with `includeSubDomains` and `preload`. Do not submit the domain
to the preload list until every subdomain is HTTPS-only; removing a preload entry
is slow. Override `DJANGO_SECURE_HSTS_SECONDS` only with a deliberate downgrade
decision.

## Environment variables

Never commit real values. `.env` is ignored; `.env.example` contains
placeholders and development defaults.

| Variable | Required | Notes |
|---|---|---|
| `DJANGO_SECRET_KEY` | yes | ≥ 50 random characters with ≥ 5 distinct characters; no `django-insecure-` prefix; unique per environment |
| `DJANGO_ALLOWED_HOSTS` | yes | Comma-separated hostnames, no `*` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | conditional | HTTPS origins; required when browser writes cross an origin boundary |
| `SITE_BASE_URL` | yes | Public HTTPS origin; notification links and Telegram bodies |
| `DATABASE_URL` | yes | PostgreSQL URL; do not reuse development credentials |
| `DJANGO_EMAIL_HOST` | yes for SMTP | Mail relay hostname |
| `DJANGO_EMAIL_PORT` | no | Default 587 |
| `DJANGO_EMAIL_HOST_USER` | depends on relay | Keep out of source |
| `DJANGO_EMAIL_HOST_PASSWORD` | depends on relay | Secret manager/environment only |
| `DJANGO_EMAIL_USE_TLS` | no | Default `True` (STARTTLS) |
| `DJANGO_EMAIL_USE_SSL` | no | Default `False`; mutually exclusive with STARTTLS |
| `DJANGO_DEFAULT_FROM_EMAIL` | yes | Real sender address/domain |
| `DJANGO_PASSWORD_RESET_TIMEOUT` | no | Default 86400 seconds |
| `DJANGO_SESSION_COOKIE_AGE` | no | Default 43200 seconds, absolute from sign-in |
| `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` | no | Set `True` only with the supplied proxy topology |
| `DJANGO_LOGIN_MAX_FAILURES` / `DJANGO_LOGIN_IP_MAX_FAILURES` | no | Defaults 5 / 20 |
| `DJANGO_LOGIN_FAILURE_WINDOW` / `DJANGO_LOGIN_LOCKOUT_DURATION` | no | Defaults 900 / 900 seconds |
| `DJANGO_VERIFICATION_RESEND_*` | no | Per-IP/address resend limits; defaults 5/hour |
| `DJANGO_PASSWORD_RESET_REQUEST_*` | no | Per-IP/address reset limits; defaults 5/hour |
| `DJANGO_LOG_LEVEL` | no | Default `INFO` |
| `DJANGO_LOG_FILE` | no | Rotating file path; default `deskflow.log` |
| `TELEGRAM_BOT_TOKEN` | optional | Enables Telegram; invalid token must not break core requests |
| `WHATSAPP_*` | optional | All required values must be present; no live test performed |
| `WEBPUSH_VAPID_*` | optional | Key pair and `mailto:`/`https:` subject; private key is a credential |
| `NOTIFICATION_MAX_ATTEMPTS` | no | Default 5 |
| `NOTIFICATION_DISPATCH_BATCH_SIZE` | no | Default 50 |

Generate the Django key with:

```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

## Deployment procedure

Run these as a deployment user, not as an application request hook.

```bash
# 1. Install exactly the pinned runtime set.
python -m venv .venv
.venv/bin/python -m pip install -r requirements/base.txt

# 2. Export production values from your secret store; never from a committed file.
export DJANGO_SETTINGS_MODULE=config.settings.production
# ... DATABASE_URL, DJANGO_SECRET_KEY, hosts, SITE_BASE_URL, SMTP, etc.

# 3. Fail before changing anything.
.venv/bin/python manage.py check --deploy
.venv/bin/python manage.py makemigrations --check --dry-run

# 4. Migrations are a separate, observable step. Do not run them on process start.
.venv/bin/python manage.py migrate --noinput

# 5. Produce the manifest/static tree before starting the app.
.venv/bin/python manage.py collectstatic --noinput

# 6. Start the ASGI process on loopback only.
.venv/bin/python -m uvicorn config.asgi:application \
  --host 127.0.0.1 --port 8000 --workers 4

# 7. Install the reference proxy configuration and reload Nginx.
sudo install -m 0644 deploy/nginx.conf.example /etc/nginx/sites-available/deskflow
sudo ln -s /etc/nginx/sites-available/deskflow /etc/nginx/sites-enabled/deskflow
sudo nginx -t && sudo systemctl reload nginx
```

`--workers 4` is a starting point, not a measured tuning result. No load test
has been run.

## Database

- Provision a dedicated PostgreSQL 17 database and a role that can read/write
  the application schema. The development compose file uses a superuser for
  convenience; do not copy that into production.
- Run migrations as a distinct command so a failure is visible and rollback is
  deliberate. The application never migrates at startup.
- Back up before every schema-changing deployment.
- Connection lifetime/health checks come from the database URL options and
  `DATABASE_CONN_MAX_AGE`; confirm they match the proxy/pooler in use.

### Backup and restore rehearsal (performed locally)

On **2026-11-15** the following was executed against the local PostgreSQL 17
container, using the scripts in `scripts/` and disposable database names:

1. `./scripts/backup_db.sh` produced a custom-format dump of 133,978 bytes,
   SHA-256 `5f297e80b03af85733a1e0da88f28132e97badfe8533b11db3c0eb6dc12306e7`;
   `pg_restore --list` read it successfully.
2. A new database `deskflow_restore_rehearsal_20261115` was created. The restore
   completed in approximately 1 second.
3. `manage.py migrate --check` exited 0 (no pending migrations), and
   `manage.py check` was clean against the restored database.
4. Key counts matched the source: users 1, organizations 1, memberships 1,
   tasks 0, tickets 0. `/healthz/` returned 200
   `{"status":"ok","database":"ok"}` and `/` returned 200 using the restored
   database.
5. Only the rehearsal database was dropped and only its dump was deleted. The
   source database was not modified; its counts were rechecked afterwards.

This proves the procedure works for this data set on this host. It does **not**
prove production-scale recovery time, backup encryption, off-host storage, or a
restore performed by another operator. Record those when they are actually
exercised. See `RUNBOOKS/DATABASE_BACKUP.md` and
`RUNBOOKS/DATABASE_RESTORE.md`.

## Email

Password reset, email verification, and resend flows send mail. Production
settings fail fast unless the SMTP backend has a host and a real sender; this
prevents a deployment that silently cannot onboard users.

- Use STARTTLS (`DJANGO_EMAIL_USE_TLS=True`) or implicit TLS
  (`DJANGO_EMAIL_USE_SSL=True`), never both.
- `SITE_BASE_URL` must be the public HTTPS origin. Verification and reset links
  are built from the request's host and scheme, so the proxy must forward the
  correct `Host` and `X-Forwarded-Proto`.
- Invitations are not emailed. The inviter receives the link in the UI and
  shares it out of band. Verification is still a hard prerequisite for
  organization creation and invitation acceptance.
- Delivery failures are logged with the user's primary key, not the token or
  URL, and never mark an address verified.

### Manual SMTP verification (not performed here)

No real message was sent in this session and no SMTP credentials are available.
On staging, with an authorized test mailbox:

1. Configure a test relay in the environment, run `manage.py check --deploy`,
   then `manage.py shell -c "from django.core.mail import send_mail; send_mail('DeskFlow SMTP test', 'test', None, ['controlled@example.com'])"`.
2. Register a disposable account and confirm the verification link arrives over
   the public HTTPS origin, opens the correct host, and verifies once.
3. Request a password reset, complete it, and confirm the old token fails.
4. Inspect SPF/DKIM/DMARC alignment and the message headers for leaks.
5. Remove test credentials and the disposable account when finished.

Until this is done, SMTP is **unverified**.

## Notification dispatcher and providers

Schedule both jobs (adjust paths and user):

```cron
* * * * * cd /srv/deskflow && .venv/bin/python manage.py dispatch_notifications
15 3 * * * cd /srv/deskflow && .venv/bin/python manage.py purge_throttle_counters --retention-days 7
```

The dispatcher claims each delivery under a row lock, records attempt counts,
and backs off exponentially up to `NOTIFICATION_MAX_ATTEMPTS`. It does not run
inside the request transaction, so a provider outage cannot roll back business
data.

- Telegram requires a verified link and a bot token. Tokens are in the request
  URL, so transport logs intentionally record only the hostname.
- WhatsApp sends a pre-approved template and now sends the access token as a
  bearer header, never in the URL. A Meta account/template is not available, so
  live delivery is unverified.
- Web Push requires VAPID keys, `pywebpush`, and an active subscription. Dead
  endpoints are deactivated. Live push-service delivery was not observed.
- Missing provider credentials cause `SKIPPED` deliveries, not retries or
  application errors.

Do not send real messages until the recipient and provider account are
authorized.

## Health checks

| Endpoint | Meaning | Expected |
|---|---|---|
| `GET /healthz/live/` | Process liveness; does not touch the database | 200 `{"status":"ok"}` |
| `GET /healthz/` | Readiness; opens a database connection | 200 `{"status":"ok","database":"ok"}` or 503 |

Both responses are `Cache-Control: no-store`. The readiness failure body does
not include the exception or connection string; diagnostics go to the server
log. Use liveness for process restarts and readiness for routing.

## Logging and secrets

- Console plus a rotating file handler; `DJANGO_LOG_LEVEL` controls the root
  level. Ensure the directory is writable by the service user and readable only
  by operators.
- Never put secrets in `settings`, templates, logs, or exception messages.
  Provider HTTP logging records the hostname and exception class only.
- Backups contain personal data and are not encrypted at rest by these scripts.
  Encrypt anything that leaves the host and restrict backup access.
- SMTP passwords, provider tokens, VAPID private keys, and the Django secret key
  belong in a secret manager or environment injection, not in `.env` in a source
  checkout on the server.

## CI and local gates

`.github/workflows/ci.yml` uses Python 3.13 and PostgreSQL 17, installs the
pinned requirements, runs system/deploy checks, `collectstatic`, migration
drift, the full suite, Ruff formatting, and the blocking Ruff subset. It has
`contents: read` permissions and no deployment credentials.

**The workflow has not run on GitHub for this revision.** The equivalent steps
were executed locally; that is not a remote CI pass. Run them before merging a
release branch:

```bash
python manage.py check
DJANGO_SETTINGS_MODULE=config.settings.production ... python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python manage.py test tests --noinput
python -m ruff format --check .
python -m ruff check . --select E9,F63,F7,F82
```

`ruff check .` still reports 129 advisory findings on the default ruleset; CI
reports them without failing. Do not add new findings silently.

## Upgrade and rollback

1. Take and verify a backup, and test it with `pg_restore --list`.
2. Stop accepting new writes or drain the workers according to your proxy
   strategy.
3. Install the new code in a separate release directory; run `check --deploy`.
4. Run `migrate` as a distinct step. Migrations are forward-only; do not assume
   `migrate <old>` is safe. The access-control migrations (`projects/0003`,
   `tasks/0002`, `tasks/0003`) create a non-concurrent index and update rows
   inside the migration transaction, so on PostgreSQL they hold an
   `ACCESS EXCLUSIVE` lock on the affected table for their duration: run them in
   a maintenance window with task and project writes paused, after the verified
   backup (migration plan §6.10).
5. Run `collectstatic`, then restart Uvicorn workers and reload the proxy.
6. Run the smoke tests below.
7. On failure, restore the previous code release. Restore the database only if
   the migration cannot be left in place and a verified pre-deploy backup is
   available; a restore discards writes made after the backup.

## Release verification (planned, not implemented)

ADR-0007 (`DECISIONS/ADR-0007-build-attestation.md`, accepted 2026-11-27)
decides how a release would be tied to the code that runs: an offline-signed
manifest of the installed tree, verified before Uvicorn starts and again when
Shadow Mode evidence is produced. That architecture also requires an independent,
root-owned trust policy **outside** the release directory, so a signing key can be
revoked without deploying a new release, and a release tree that is read-only for
the service user. The policy carries the reviewed public keys themselves, so the
running process takes no key material from the release it is checking.

None of that exists yet: no signing key, reviewed key table, trust policy,
high-water mark, manifest, signature, verifier or privileged installer, and this
procedure is unchanged by it. `UNATTESTED` therefore still blocks rollout
readiness, and the steps below do not produce an attested release.

Who may write that state is fixed by the same decision. The root-owned policy and
its high-water mark are written only by a privileged administrative installation
procedure, never by the application: runtime verification is strictly read-only
and cannot initialize, repair or advance either file. A policy the mark does not
already record is refused, so an installation that did not complete leaves the
service refused rather than half-trusted. Completing one is still the installer's
job, and only from proof: the active policy must be exactly the pair the mark
records as `previous`, and the candidate exactly the pair it records as `target`.
Every other inconsistent state — including an older policy that merely has a
lower version — needs the separately authorized recovery procedure. A recorded
`target` that turns out to be wrong is not corrected by editing the mark or by
completing it: the installer's authorized abandonment records a new, higher
version as its own generation, and the abandoned pair is never installed.

The same decision makes branch protection on `master` a prerequisite for any of
it: reviewed key definitions count only if they arrived through a pull request
with an independent approval, stale approvals dismissed after new commits, and a
required `django` check that must pass, with direct pushes, force pushes and
administrator bypass refused. The repository does not satisfy that today —
`master` reports `protected=false`, no required status check, and an unsigned
latest commit — so no new key could become trusted even if an installer existed,
and an independently signed offline key registry is not adopted as a substitute.
A revocation is still installable, because the prerequisite gates what becomes
trusted, never what stops being trusted — but only in the shape that removes
trust: the same key IDs, the same definitions, existing tombstones unchanged,
and a recorded `revoked_at` on every revocation. Until protection is enabled
and an installation records that result, `UNATTESTED` is not merely
unimplemented: it is correct.

### Planned emergency revocation procedure (not implemented)

This is the intended procedure once ADR-0007 is implemented. It cannot be
executed today, because no trust policy, high-water mark, verifier or signed
manifest exists. It is written now so that a key compromise is not improvised
later. Do not follow it as a real procedure.

1. Identify the compromised key ID and its purpose (`build-signing` or
   `release-approval`).
2. Revoke it through the privileged installer: it validates the candidate
   against the reviewed key table where a pinned snapshot is available, and
   otherwise as a revocation-only candidate — identical key set and definitions,
   preserved tombstones, `revoked_at` on every revocation — records the new pair
   in the high-water mark first, then installs the exact policy the mark names,
   under an exclusive lock, and records the operator, versions and outcome. The
   application never writes either file. A policy older than the mark is
   refused, restoring an older backup must never lower it, and an interrupted
   installation keeps the service refused until it is completed. A candidate
   that must not be served is never installed: abandonment records a new, higher
   version instead.
3. Confirm an existing manifest, and any existing approval, signed by the
   revoked key now fails with `revoked_signing_key` — not with a path,
   permission or parse error.
4. Drain and stop every Uvicorn worker that may have accepted the previous
   policy, parent and children. A successful policy write is not a worker
   revocation.
5. Restart only after the policy and high-water mark are verified on that host.
   Startup must verify before binding the socket, and must refuse any release
   signed by the revoked key.
6. Serve again only from a release signed offline with an independently trusted
   key.
7. Invalidate evidence produced under the revoked key, recollect it under the
   new build, and record the incident: key ID and purpose, policy version and
   digest, affected release identifiers, per-worker restart results, and the
   reviewer.

If a worker cannot be stopped or its restart cannot be verified, the revocation
is incomplete and no observation from that host may be treated as rollout-ready.

## Post-deployment smoke tests

These have **not** been run against a real host:

```bash
curl -fsS https://app.example.com/healthz/live/
curl -fsS https://app.example.com/healthz/
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' http://app.example.com/
curl -sS -o /dev/null -w '%{http_code}\n' https://app.example.com/api/v1/organizations/  # 403
curl -sSI https://app.example.com/static/css/<from-page>.css                       # 200 + immutable cache
```

Then, in a browser: anonymous `/` is the landing page, `/dashboard/` redirects
to login, register → verify → sign in → create organization works, a task and a
ticket can be created, and a password reset completes. Check the response
headers for `Strict-Transport-Security`, CSP, `X-Frame-Options: DENY`, and
secure cookies. Confirm the proxy access log and `deskflow.log` contain no
tokens, passwords, reset links, or session identifiers.

## Pre-flight checklist

- [ ] `DJANGO_SECRET_KEY` is random, ≥ 50 characters with ≥ 5 distinct
      characters, has no `django-insecure-` prefix, and is unique to this
      environment
- [ ] `DEBUG` is false; response/error pages do not expose tracebacks
- [ ] `ALLOWED_HOSTS` is an explicit hostname list, no wildcard
- [ ] `CSRF_TRUSTED_ORIGINS` contains HTTPS origins only (or is intentionally empty)
- [ ] `SITE_BASE_URL` is the public HTTPS origin
- [ ] `DATABASE_URL` uses a dedicated role, not the development superuser
- [ ] `check --deploy` and migration drift checks are clean
- [ ] `collectstatic` produced hashed assets and Nginx serves them
- [ ] Uvicorn is loopback-only; Nginx overwrites forwarded headers
- [ ] TLS certificate, HTTP→HTTPS redirect, and HSTS behavior verified on the host
- [ ] SMTP test message, verification, and reset completed to a controlled mailbox
- [ ] Dispatcher and throttle purge are scheduled and monitored
- [ ] `/healthz/live/` and `/healthz/` are wired to the right probes
- [ ] Backup stored off-host, encrypted, and a restore rehearsed by an operator
- [ ] Log collection and retention checked for secrets
- [ ] External providers configured or intentionally disabled

## Configuration status

| Area | Status |
|---|---|
| Production settings validation | **Implemented and tested** (wildcard host, short/low-entropy/prefixed secret, HTTPS site/CSRF origins, SMTP sender/host, console backend) |
| Security headers, secure cookies, HSTS, redirect, CSP | **Implemented and checked locally**; no real TLS/proxy observation |
| Static manifest and homepage assets | **Verified locally** with `collectstatic` and production storage |
| Database migrations | **Verified locally**; no migration drift |
| Backup and restore | **Rehearsed locally** on 2026-11-15 with disposable DBs; production-scale/off-host not tested |
| SMTP delivery | **Unverified**; no relay or real message |
| TLS termination, Nginx, forwarded headers | **Documented reference only**; not deployed |
| Notification dispatcher | **Implemented and tested with fakes**; requires a host schedule |
| Telegram / WhatsApp / Web Push | **Implemented; live delivery unverified** |
| GitHub Actions | **Not run remotely**; local equivalents only |

Until the external rows are evidenced on a real host, classify the application as
**application ready, deployment unverified** — not production ready.
