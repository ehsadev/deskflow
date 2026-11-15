# Phase 20 — Final review and security remediation

Date: 2026-11-15
Starting revision: `b61d7d6`
Environment: Windows 11, Python 3.13.7, Django 6.1.3, PostgreSQL 17 in Docker
(host port 5433), Ruff 0.17.5.

## Scope

A final review of authentication, tenancy, membership, invitations, project and
task workflows, help desk, notifications, REST API, admin, dashboard,
migrations, offline setup, backup/restore, production configuration, and
documentation. The work started from `docs/SECURITY_VERIFICATION.md`, which
reproduced two findings that block production, and re-checked each finding
against the code rather than trusting the report.

## Security remediation

### SV-01 — unverified email claims acquired membership

**Root cause.** `add_or_invite_member()` added any existing account directly,
regardless of `email_verified_at`. Registering a victim's address before an
administrator added it therefore granted the attacker the intended access.

**Fix.** Direct addition now requires `user.is_email_verified`. An unverified
existing account is treated exactly like an unknown address: a pending
invitation is created, and membership requires the token delivered to the
mailbox. Role assignment, duplicate handling, and the invitation flow are
unchanged.

**Tests** (`tests/test_security_regressions.py`):

- unverified existing account produces an invitation, not a membership;
- that account receives 403 on the organization detail page;
- the invite view reports "Invitation created" and creates no membership;
- a verified account is still added directly with the requested role;
- accepting the invitation token still creates the membership;
- revoked memberships remain denied.

**Follow-up (2026-11-15).** The first remediation assumed the invitation token
proved mailbox ownership. That was wrong: the invite view shows the link to the
inviter for sharing and no invitation email is sent, so a token can reach an
account that never proved the address. `Invitation.accept()` checked only an
email match, and a regression test asserted that vulnerable behaviour, which is
why the suite stayed green.

Acceptance now requires `user.is_email_verified` as well as a matching address.
The check runs before locking and is re-read with `refresh_from_db()` inside the
locked transaction, so a stale instance or a concurrent change cannot bypass
it. The HTTP view redirects an unverified user to the verification-pending page;
the service raises `ValidationError`, which leaves the invitation pending.

Tests: unverified service and HTTP acceptance create no membership and leave
the invitation pending; revoked and already-accepted invitations are rejected;
verified matching acceptance still works; two concurrent acceptances produce
exactly one membership. Full suite: 288 tests, OK.

### SV-02 — project API attached a foreign team

**Root cause.** `ProjectSerializer` exposed `team` with an unscoped queryset,
and serializer saves never call `Project.clean()`.

**Fix.** `ProjectSerializer.validate_team()` rejects a team whose
`organization_id` differs from the serializer context organization. DRF runs
field validators on both create and update, so both paths return 400. The model
invariant remains as a second line of defence.

**Tests:**

- create with a foreign team → 400, no project row;
- update with a foreign team → 400, team unchanged;
- create and update with a same-organization team → 201 / 200.

### SV-03 — session writes extended the session

**Root cause.** Django recomputes the session expiry on every save, so switching
organizations moved the deadline past the documented twelve hours.

**Fix.** `AbsoluteSessionTimeoutMiddleware` plus a `user_logged_in` signal stamp
`_session_started_at` at sign-in. Requests older than `SESSION_COOKIE_AGE` are
logged out and redirected to login with `next`; later writes cannot move the
stamp. Sessions created before the stamp existed adopt the current time once.

**Tests:** an expired stamped session is logged out and de-authenticated; an
organization switch leaves the stamp unchanged; a fresh session still renders
the dashboard.

### SV-04 — concurrent resends bypassed admission

**Root cause.** The allowance was read and then incremented in separate
transactions, so concurrent callers all observed "allowed".

**Fix.** `consume_attempts()` performs the admission check and both increments
inside one transaction with `select_for_update()` on every scope, locked in
sorted order. `verification_resend_allowed()` and the new
`password_reset_allowed()` both use it.

**Tests:** eight concurrent callers at a limit of two produce exactly two
`True` results against PostgreSQL; sequential calls allow two and deny the
third.

### SV-05 — expired throttle rows accumulated

**Fix.** `manage.py purge_throttle_counters --retention-days 7 [--dry-run]`
deletes only counters whose lockout has ended and whose last update predates the
retention window. Active lockouts are never removed. The command is idempotent
and documented in the deployment cron.

**Tests:** expired row deleted, active row kept, dry run deletes nothing.

### SV-06 — password reset had no request limit and leaked timing

**Fix.** Reset requests consume the same atomic allowance per IP and address
(`DJANGO_PASSWORD_RESET_REQUEST_MAX`, default 5 per hour). Over-limit requests
still redirect to the same success page and send no mail.

**Residual.** Known addresses perform synchronous SMTP delivery while unknown
addresses do not, so response timing still differs. Closing that requires
delivery off the request path, which was not introduced here. This is recorded
in `SECURITY.md` and `DEPLOYMENT.md` as a deployment measurement item.

**Tests:** three submissions with a limit of two send exactly two messages and
all redirect identically; unknown addresses consume allowance and look the same;
known and unknown responses match.

### SV-07…SV-09

- **SV-07 (CSP exemption):** unchanged by design. Admin compatibility was not
  exercised in a browser; narrower exemptions need that evidence.
- **SV-08 (throttle fail-open):** unchanged. Reads and writes still fail open
  with a log entry; the edge rate limit remains required.
- **SV-09 (log routing):** production now attaches the rotating file handler to
  the `apps`, `django`, and `django.db.backends` loggers, which set
  `propagate = False` and previously reached only the console.

### SV-10 — quality gates

- `.github/workflows/ci.yml` runs PostgreSQL 17, Django checks, `check --deploy`,
  migration drift, the full suite, `ruff format --check`, and a blocking
  `ruff check --select E9,F63,F7,F82`. The full default ruleset runs
  non-blocking because 129 advisory findings remain (mostly `RUF012`); the
  policy is documented instead of suppressing rules.
- The workflow has **not** run on GitHub in this session. Each command it
  executes was run locally.

## Offline reliability

`setup_local.sh --offline` previously started Compose before verifying the
bundle. It now:

1. runs `verify_offline_bundle.sh --checksums-only`;
2. checks `docker image inspect postgres:17-alpine` and loads the bundled
   archive only if it is absent;
3. starts Compose with `--pull never`;
4. installs wheels with `--no-index` and runs the full verification (including
   pip resolution) once the venv exists.

Missing or invalid artifacts fail before the database is touched; there is no
silent registry fallback. Verified end to end with
`VENV_DIR=/tmp/deskflow-p20-venv OFFLINE=1 scripts/setup_local.sh` (exit 0).

## Verification

| Command | Result |
|---|---|
| `manage.py check` | No issues, 0 silenced |
| `manage.py makemigrations --check --dry-run` | No changes detected |
| `DJANGO_SETTINGS_MODULE=config.settings.production manage.py check --deploy` | No issues |
| `manage.py test tests --noinput` | **284 tests, OK**, exit 0, 261.324 s |
| `ruff format --check .` | 191 files formatted |
| `ruff check . --select E9,F63,F7,F82` | All checks passed |
| `ruff check .` | 129 advisory findings (unchanged policy) |
| `bash -n scripts/*.sh` | All parse |
| Offline setup (fresh venv) | exit 0, image already present, no pull |

## Remaining, not verified

- No real deployment: TLS, HSTS at the proxy, SMTP delivery, trusted-proxy
  behaviour, durable log collection, and a production restore remain
  unexercised and are marked NOT VERIFIED in `DEPLOYMENT.md`.
- Reset-response timing against a real relay was not measured.
- CSP behaviour on admin pages was not exercised in a browser.
- GitHub Actions has not executed the new workflow.
- Linux/macOS offline bundles still require generation on those platforms.

## Decisions

- Invitation tokens are **not** proof of mailbox ownership: the inviter shares
the link. Acceptance therefore requires a verified, matching address (see the
SV-01 follow-up above).
- The membership gate lives in the service, so the HTML view, admin action, and
  any direct service caller share it. Django admin remains an operator-trusted
  path.
- Session expiry is enforced in middleware rather than by lengthening
  `SESSION_COOKIE_AGE`; this keeps the policy absolute without a per-request
  session write on read-only pages.

## Master audit follow-up (2026-11-15)

A full independent audit at `41d6c4b` found five further issues. Details and
evidence are also in `SECURITY_VERIFICATION.md` section H.

- **F-01 (High), email change kept verification.** `User.save()` normalised the
  address but never touched `email_verified_at`, so an admin edit marked an
  unproven address verified. `save()` now clears verification whenever the
  stored address changes, including when `update_fields` names `email`.
- **F-02 (Medium), acceptance race.** `Invitation.accept()` re-read only the
  verification timestamp. It now locks the account row and re-checks both the
  address and its proof inside the transaction, so a stale instance or a
  concurrent email change cannot pass.
- **F-03 (Medium), organization service bypass.** `create_organization()`
  trusted its caller while only the view enforced verification. The service now
  requires a verified owner.
- **F-04 (Low), comment target isolation.** `add_comment()` did not compare the
  task/ticket organization with its own argument. It now rejects a mismatch
  before writing anything.
- **F-05 (Low), API/HTML parity.** API project creation omitted the creator's
  lead membership; both paths now add it.

Accepted or deferred: Django admin can still create memberships directly
(operator-trusted, documented), registration discloses an existing address by
design, and real SMTP remains a deployment prerequisite.

Verification: `manage.py check` clean; migrations clean; full suite **296 tests,
OK** in 285.405 s; formatting clean; the 129 advisory Ruff findings are
unchanged and still outside the blocking subset.

### Follow-up: mutation and transaction gaps (2026-11-15)

- `UserQuerySet.update()` and `bulk_update()` now clear verification when they
  write `email`; these bypass `save()` and previously bypassed the invariant.
- `create_organization()` re-reads the owner with `select_for_update()` inside
  the transaction, so a stale verified instance cannot create an owner
  membership after the address or verification changed.
- API project creation and the HTML form both create the project and the
  creator's lead membership in one transaction; a failed membership write rolls
  the project back.

Full suite: **303 tests, OK**. No migrations. The transaction lock order remains
account-only for organization creation and invitation→account for acceptance, so
the two cannot deadlock.
