# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning is Semantic Versioning.

## [Unreleased]

### Fixed

- **Phase 4 review findings (access control).** Assignee eligibility is enforced
  by the operations that introduce an assignment (`create_task`, `assign_task`, a
  team change through the services, the HTML form, the API serializer and the
  admin form) instead of `Task.clean()`. A person who leaves a team no longer
  freezes the tasks they hold: status transitions, edits and comments keep
  working and the existing assignee is preserved. New assignments to a departed
  member are still refused. A team change that retains the assignee re-decides
  eligibility under the same membership locks, so it is refused when the
  organization membership is gone even if the new team's assignment is active,
  and both conditions are checked by every write path. Task writes and
  `disconnect_team_from_project()` now
  serialize on the project row, and a new assignment locks the membership rows,
  closing the races that could leave a task pointing at a disconnected team or
  assign a member whose access was just revoked. `Project.save()` honours
  `update_fields` when mirroring the legacy team column, `project_update` is
  atomic with its mirror, `TEAM_ASSIGNED` metadata distinguishes a cleared,
  replaced and retained assignee, and `POST
  /projects/<id>/teams/<team>/disconnect/` is the organization-admin-only unlink
  surface. `report_task_teams` now considers organization membership, never calls
  a foreign-only candidate reconcilable, and loads only the memberships in scope.
  No API contract change beyond the documentation corrections.

### Added

- **Task responsible team (access control phase 4).** Every task now has one
  responsible team (`Task.team`, `PROTECT`). A new task cannot be created without
  one through the HTML form, the API or the admin; the team must belong to the
  task's organization and be connected to its project through `ProjectTeam`. An
  assignee must be an active member of that team, and changing the team refuses
  to drop an ineligible assignee unless the caller clears them explicitly.
  `Project.save()` mirrors the legacy `team` column into a `ProjectTeam` link and
  `connect_team_to_project()`/`disconnect_team_from_project()` are the explicit
  association services. `manage.py report_task_teams` is a read-only
  reconciliation report; `tasks/0003` backfills a team only when the project
  declares exactly one, and logs what it assigned so its reverse is honest.
  **Breaking for API clients that create tasks:** `team_id` is required.

- **Public homepage.** Anonymous visitors now see a landing page at `/` that
  describes the implemented capabilities, the email-verification onboarding
  flow, a dashboard-style product preview, and the application's security
  properties. Signed-in visitors continue to redirect to `/dashboard/`; login,
  registration, verification, and organization onboarding are unchanged. The
  page needs no JavaScript and was checked at desktop and mobile widths.
- **Login abuse protection.** Failed authentication is counted in the database
  per (email, IP) pair and per IP, with a temporary lockout and no email-only
  lockout. `X-Forwarded-For` is ignored unless explicitly trusted.
- **Password recovery.** Django reset views with single-use, expiring tokens,
  SMTP settings from the environment, and session invalidation.
- **Email verification.** Registration no longer signs the user in; a single-use
  link verifies the address, and unverified accounts cannot create an
  organization. Resends are throttled.
- **Production hardening.** Restrictive CSP, a 12-hour session lifetime,
  JSON-only API rendering, sanitized `/healthz/`, and same-origin validation of
  request-supplied redirect targets.
- **Operational administration (Phase 16).** Staff-only pages under `/admin/ops/`:
  an overview of platform totals, status breakdowns, and recent activity; task,
  ticket, and notification-delivery reports with filters and pagination; and five
  internal help pages. All are `GET`-only, so no report can change a record.
- 35 tests in `tests/test_admin_ops.py`, including exact query-count assertions at
  two data volumes; suite is now 205 tests.

### Security

- **Production configuration fails closed.** The production settings now reject
  a wildcard `ALLOWED_HOSTS`, a secret key shorter than 50 characters or with
  fewer than 5 distinct characters (or a `django-insecure-` prefix), a
  non-HTTPS `SITE_BASE_URL` or CSRF origin, the console/locmem email backend,
  SMTP without a host, and the placeholder sender. These are deployment
  mistakes that would otherwise surface only when a user tries to onboard.
- **Provider transport no longer logs capability URLs.** Telegram embeds its bot
  token in the request path, so HTTP failure logging records only the hostname
  and exception class. WhatsApp now sends its access token as a bearer header
  instead of omitting authentication entirely.
- The activity ledger is now immutable through the admin:
  `ActivityAdmin.has_delete_permission()` returns `False`, so audit rows can no
  longer be deleted. Add and change were already refused.

### Fixed

- **WhatsApp provider authentication.** The Cloud API request now carries the
  configured access token as `Authorization: Bearer …`; it was previously sent
  without credentials and could never have been accepted. Live delivery remains
  unverified because no Meta account/template is available.
- **Generator-safe bulk email updates.** `UserQuerySet.bulk_update()` iterated a
  generator to clear email verification and then passed the exhausted iterator
  to Django, so nothing was written. The iterable is materialized once; a
  regression test covers a two-account generator.
- **Dashboard open-task count.** `backlog` was treated as open everywhere except
  the organization-wide figure, which carried its own status list and omitted it,
  so the dashboard under-counted by every backlog task. Open/closed is now
  defined once in `apps.tasks.models` and shared by the queryset, the lifecycle
  constant, and the dashboard. `tests/test_dashboard.py` asserts the actual
  values for all seven statuses instead of only counting queries.
- **VAPID subject validation** now matches RFC 8292: `normalize_subject()`
  accepted `http://`, which the documentation and the provider's own error
  message both excluded. `http:` is now rejected, along with malformed
  `mailto:` addresses (no `@`, or carrying a query/fragment) and `https:`
  values without a host. `generate_vapid_keys --subject` uses the same
  validator, so the command and the provider cannot disagree again.
- Documentation reconciled with the repository: the `ruff format` pass is
  committed (`08f960c`, `f955558`) rather than pending, `requirements/dev.txt`
  pins `ruff==0.17.5` instead of being a placeholder, and the commit history
  table reflects the actual recent commits.

### Added

- **Web Push completed (Phase 12).** `pywebpush` 2.5.0 and its direct
  dependencies are pinned, closing the last optional channel.
- `manage.py generate_vapid_keys` — generates a VAPID pair, can write it into an
  env file in place, and never prints the private key.
- `static/js/sw.js` served at `/sw.js` (`Service-Worker-Allowed: /`, `no-store`):
  renders push payloads, tolerates malformed ones, and opens only same-origin
  URLs from `notificationclick`.
- `static/js/push.js` + a "Browser notifications" panel on
  `/notifications/preferences/` with permission state, enable/disable, feedback,
  and silent re-sync of an existing subscription.
- `WEBPUSH_TTL` and `WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER` settings.
- 34 tests in `tests/test_webpush.py`; suite is now 148 tests.

### Performance

- **Query-count regression guards.** `tests/test_query_counts.py` asserts exact
  measured counts for the dashboard, task, project, ticket, team and notification
  lists — at 4 tasks and at 40, on an empty organization, on page 2, and from a
  second tenant. Cost no longer depends on row count, and any new query fails a
  test.
- **Dashboard aggregate consolidation.** Six separate `COUNT(*)` statements
  became two `aggregate()` calls rendered as `COUNT(...) FILTER (...)`, taking the
  page from 15 queries to 11 with identical figures.
- **Measured plans.** `EXPLAIN (ANALYZE, BUFFERS)` confirms the dashboard uses
  `task_org_status_idx`, and that the status breakdown is a `GroupAggregate` over
  that index with no sort step.

### Changed

- `push_subscribe` returns `200` when it updates an existing endpoint and `201`
  when it creates one; subscriptions carry the real user agent.
- `push_unsubscribe` accepts JSON (used by the client) as well as form posts.
- `WebPushProvider` records `last_success_at`, isolates per-subscription
  failures, trims oversized payloads, and validates the VAPID subject.

### Security

- A subscription endpoint owned by another account is refused with `403`
  instead of being reassigned.
- Subscription payloads are validated (https, host, length, base64url keys) and
  capped per user.
- Service worker URL handling prevents open redirects from push payloads.

### Known limitations (added)

- Real push delivery to a browser has **not** been observed: it needs a reachable
  push service and a browser with notifications allowed. Only automated tests and
  a stubbed in-browser flow have been run.

## [0.1.0] — 2026-11-12

First working version. Built in a single session on an empty repository.

### Added

**Foundation**
- Django 6.1.3 project with `config` split into `base` / `development` /
  `production` settings, loaded from environment variables via django-environ.
  Missing `DJANGO_SECRET_KEY` fails fast.
- PostgreSQL 17 in Docker Compose with a healthcheck and a loopback-only port.
  Runs on host port **5433** because 5432 is occupied by another local service.
- ASGI entrypoint served by Uvicorn; WSGI kept for tooling.
- `.env.example` documenting every variable; `.env` git-ignored.
- Logging configuration with per-app loggers.

**Identity**
- Custom user model keyed on a unique, normalized email, created before the
  first migration (ADR-0003).
- Case-insensitive authentication backend with a dummy hash for unknown emails.
- Registration, login, logout (POST-only), profile editing, password change.
- Password validators with a 10-character minimum.

**Tenancy**
- `Organization`, `Membership`, `Invitation` with ranked roles and partial
  unique constraints.
- `CurrentOrganizationMiddleware` resolving and re-validating the active
  organization on every request.
- Owner/admin/member authorization helpers and view decorators.
- Invitation acceptance bound to the invited email address, under a row lock.

**Work management**
- Teams with organization-membership validation and team-level roles.
- Projects with status, optional team, members, and date validation.
- Tasks with a seven-state machine enforced through `change_task_status()`,
  reassignment, filters, pagination, and overdue detection.
- Comments (exactly one target, enforced by a CHECK constraint) and an
  append-only activity ledger written explicitly by services.

**Help desk**
- `Ticket` with per-organization sequential numbering assigned under
  `SELECT … FOR UPDATE` on the organization row.
- Validated open → in progress → waiting → resolved → closed lifecycle with
  resolution and closure timestamps.

**Notifications**
- `Notification`, `NotificationDelivery`, `NotificationPreference`,
  `PushSubscription`, `TelegramLink`, `WhatsAppLink`.
- Transactional outbox: no network I/O during business transactions.
- Dispatcher command with bounded exponential backoff, idempotency constraint,
  and non-retryable failure handling.
- Provider interface with in-app, Web Push, Telegram, and WhatsApp
  implementations. Unconfigured providers report `SKIPPED`.

**Interfaces**
- Dashboards with organization-scoped aggregates and a fixed query count.
- `/api/v1/` REST API with session authentication, slug-scoped tenants,
  transition and comment actions, pagination, and normalized errors.
- Customized Django admin, including a read-only activity ledger.

**Operations and documentation**
- Backup, restore, offline-bundle, and setup scripts.
- Architecture, system design, database, security, API, notification,
  deployment, and offline documentation; six ADRs; four runbooks.
- 114 automated tests.

### Fixed

- A newly registered account was redirected to `/dashboard/` and shown a bare
  **403**, because no organization was active yet. `organization_required` now
  redirects such users to the organization list (create or await an invitation),
  and registration lands there directly. Isolation is unchanged — there is no
  tenant data to scope to without a membership.

### Known limitations

- Web Push was implemented but inactive at this version: no `pywebpush`, no
  VAPID keys, no service worker. (Completed under Unreleased.)
- Telegram and WhatsApp are implemented and tested only against fake providers;
  no live credentials were available.
- No password reset, email verification, or rate limiting.
- Production deployment documented but never performed.

### Notes

- One deliberate deviation from the phase workflow: because the repository
  started empty and all phases were implemented in one session, history is
  grouped by artifact (implementation, tests, documentation) rather than one
  commit per phase. Each phase still has its own report, and the final tree is
  the verified one.

[Unreleased]: https://example.invalid/deskflow/compare/v0.1.0...HEAD
[0.1.0]: https://example.invalid/deskflow/releases/tag/v0.1.0
