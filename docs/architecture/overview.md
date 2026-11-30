# Architecture Overview

DeskFlow follows a **modular monolith** architecture: a single Django project with one deployment, one database, and distinct domain apps each responsible for a bounded context. No shared "service layer" abstraction exists; logic lives in the app that owns the rules.

## Core Philosophy

- **Explicit activity, not signals**. Signals hide control flow, fire unpredictably on bulk operations, and cannot express "who did it". Services call `record_activity()` directly (see `DECISIONS/ADR-0005-activity-ledger.md`).
- **Denormalized `organization` on Task and Ticket**. Makes isolation a one-column filter and keeps indexes useful without joining through projects.
- **Database outbox instead of Celery**. Durable, retryable delivery log implemented with database rows and a management command; simpler, inspectable, and sufficient for the requirements (see `ADR-0006`).
- **Session-selected organization**. The active organization is stored as an id in the session and re-validated against memberships on every request, so a forged or stale session value cannot grant access.
- **No JS build step**. Server-rendered templates plus one stylesheet; the only client script needed is the optional push subscription, which is isolated.

## App Boundaries and Responsibilities

| App | Responsibility | Must Not |
|---|---|---|
| `config` | Settings, root URLconf, ASGI/WSGI | Contain business rules |
| `core` | Cross-cutting base classes used by ≥2 apps | Become a dumping ground |
| `accounts` | Identity, credentials, sessions | Know about organizations |
| `organizations` | Tenancy, membership, roles, invitations | Own tasks or tickets |
| `teams` | Team membership | Grant organization permissions |
| `projects` | Project lifecycle | Enforce task business rules |
| `tasks` | Task rules and transitions | Send emails directly |
| `activity` | Audit trail, comments | Decide who gets notified |
| `tickets` | Help desk lifecycle | Own notification delivery |
| `notifications` | Channels, deliveries, retries | Know task/ticket rules |
| `dashboard` | Read-only aggregation | Mutate anything |
| `api` | HTTP contract | Hold models |

## Dependency Direction

Between apps the allowed direction is:

```
accounts ← organizations ← teams
                ↑            ↓
             projects ← tasks ← activity → notifications
                tickets ─────────────┘
```

- `notifications` never imports `tasks`/`tickets` models. Event helpers in `notifications/events.py` receive objects and use duck typing.
- `activity` imports `notifications.events`, not the reverse.
- `tasks` and `tickets` import `activity.services` and `notifications.events`.
- Only `api` knows about DRF serializers.

## Request Lifecycle

1. `SecurityMiddleware` → session → CSRF → authentication.
2. `CurrentOrganizationMiddleware` loads the user's active memberships in one query, resolves the session's organization id against them, and attaches `request.organization`, `request.membership`, and `request.memberships`.
3. The view is wrapped by `organization_required` (tenant context) and, where needed, `role_required(minimum)`.
4. Queries are filtered by `request.organization`; object lookups use `get_object_or_404(... organization=request.organization)` so a foreign id yields 404 rather than a leak.

## Known Architectural Limits

- No background worker process by default: the dispatcher runs when `manage.py dispatch_notifications` is invoked (cron, systemd timer, or manually). Documented in `NOTIFICATIONS.md`.
- Web Push is implemented behind an optional dependency that is not installed; see `NOTIFICATIONS.md` for activation.
- No WebSocket/real-time layer.

## Not Implemented

These areas appear in planning material but have **no code** in the current tree. They are not modelled, not routed, and not documented as capabilities:

- **File attachments.** There is no `FileField`/`ImageField`, no attachment model, no upload endpoint, and no storage backend in `apps/`. Tasks and tickets carry text only.
- **Background job queue.** There is no Celery, RQ, or external broker; the only deferred work is the database-backed notification outbox drained by `manage.py dispatch_notifications`.
- **Real-time updates.** No WebSocket or server-sent-event layer exists.