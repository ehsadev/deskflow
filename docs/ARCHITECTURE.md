# Architecture

## Shape

A **modular monolith**: one Django project, one deployment, one database.
Modules are Django apps with a single domain responsibility each. There is no
shared "service layer" abstraction; logic lives in the app that owns the rules.

```
config/                 project configuration only (settings, urls, asgi, wsgi)
apps/
  core/                 TimeStampedModel, health check, home redirect
  accounts/             User, UserManager, EmailBackend, auth views/forms
  organizations/        Organization, Membership, Invitation, roles, tenancy middleware
  teams/                Team, TeamMembership
  projects/             Project, ProjectMembership
  tasks/                Task, state machine, task services
  activity/             Activity ledger + Comment
  tickets/              Ticket, TicketCategory, numbering, state machine
  notifications/        Notification, Delivery, Preference, providers, dispatcher
  dashboard/            read-only aggregation views
  api/                  DRF serializers, viewsets, permissions, pagination
templates/              server-rendered UI
static/                 CSS (no JS build step)
tests/                  cross-app test suite
docs/                   this documentation set
```

### Responsibilities and boundaries

| App | Owns | Must not |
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

### Dependency direction

`config` → apps. Between apps the allowed direction is:

```
accounts ← organizations ← teams
                ↑            ↓
             projects ← tasks ← activity → notifications
                tickets ─────────────┘
```

Key rules actually enforced in code:

- `notifications` never imports `tasks`/`tickets` models. Event helpers in
  `notifications/events.py` receive objects and use duck typing, so a new
  channel never touches task code.
- `activity` imports `notifications.events`, not the reverse.
- `tasks` and `tickets` import `activity.services` and `notifications.events`.
- Only `api` knows about DRF serializers.

## Layering inside an app

```
models.py       data + invariants that the database can enforce
transitions.py  the state machine as data (reusable by forms, views, API)
services.py     transactional use-cases; the only place that mutates state
forms.py        input validation and organization-scoped querysets
views.py        HTTP: authorization, orchestration, messages, redirects
admin.py        operational interface
```

Views never write multi-step state directly; they call a service. Services never
raise HTTP errors; they raise `ValidationError`, which views convert to messages
and the API converts to a 400.

## Why these choices

- **Explicit activity, not signals.** Signals hide control flow, fire on bulk
  operations unpredictably, and cannot express "who did it". Services call
  `record_activity()` directly. See `DECISIONS/ADR-0005-activity-ledger.md`.
- **Denormalized `organization` on Task and Ticket.** Makes isolation a
  one-column filter and keeps indexes useful without joining through projects.
- **Database outbox instead of Celery.** The requirement is a durable, retryable
  delivery log, not distributed fan-out. A table plus a management command is
  simpler, inspectable, and sufficient. See `ADR-0006`.
- **Session-selected organization.** The active organization is stored as an id
  in the session and re-validated against memberships on every request, so a
  forged or stale session value cannot grant access.
- **No JS build step.** Server-rendered templates plus one stylesheet; the only
  client script needed is the optional push subscription, which is isolated.

## Request lifecycle

1. `SecurityMiddleware` → session → CSRF → authentication.
2. `CurrentOrganizationMiddleware` loads the user's active memberships in one
   query, resolves the session's organization id against them, and attaches
   `request.organization`, `request.membership`, and `request.memberships`.
3. The view is wrapped by `organization_required` (tenant context) and, where
   needed, `role_required(minimum)`.
4. Queries are filtered by `request.organization`; object lookups use
   `get_object_or_404(... organization=request.organization)` so a foreign id
   yields 404 rather than a leak.

## Query strategy

- `select_related` on every list of tasks, tickets, memberships, and deliveries.
- `prefetch_related`/annotations (`Count`) for dashboards and lists.
- Pagination on every collection page (25 UI, 20 API default, 100 max).
- Tested indirectly: list views are rendered in `tests/test_smoke_pages.py` and
  asserted in the isolation tests.

## Known architectural limits

- No background worker process by default: the dispatcher runs when
  `manage.py dispatch_notifications` is invoked (cron, systemd timer, or
  manually). Documented in `NOTIFICATIONS.md`.
- Web Push is implemented behind an optional dependency that is not installed;
  see `NOTIFICATIONS.md` for activation.
- No WebSocket/real-time layer.
