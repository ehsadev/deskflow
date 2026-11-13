# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning is Semantic Versioning.

## [Unreleased]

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

- Web Push is implemented but inactive: no `pywebpush`, no VAPID keys, no
  service worker.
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
