# REST API

Base path: `/api/v1/`. Versioning is in the path so a future `/api/v2/` can
coexist.

## Authentication and permissions

- Session authentication (`rest_framework.authentication.SessionAuthentication`).
  Browser clients send the session cookie and, for unsafe methods, the CSRF
  token.
- Global default permission: `IsAuthenticated`. Anonymous requests receive 403
  (DRF with session auth returns 403 rather than 401).
- Organization endpoints additionally require an active membership, resolved
  from the `org_slug` path segment. Administrative writes require the `admin`
  role.

**Tenant rule:** the organization is always taken from the URL and checked
against memberships. There is no endpoint that accepts an organization id in the
body, so a client cannot point a request at a tenant it does not belong to.

## Conventions

- JSON in, JSON out. Browsable API available for authenticated users.
- Pagination: `?page=N&page_size=M` (default 20, max 100). Responses are
  `{"count": …, "next": …, "previous": …, "results": […]}`.
- Errors: field-keyed objects from serializers, e.g.
  `{"project": ["Project belongs to another organization."]}`. Domain
  `ValidationError`s are converted to the same shape by
  `apps/api/exceptions.py`.
- Timestamps are ISO 8601 in UTC.
- Unknown or foreign object ids return 404, never 403.

## Endpoints

### Organizations

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/organizations/` | Organizations the caller belongs to |
| GET | `/api/v1/organizations/{slug}/` | One organization |
| GET | `/api/v1/organizations/{org_slug}/members/` | Memberships (read-only) |

### Teams

| Method | Path | Role |
|---|---|---|
| GET | `/api/v1/organizations/{org_slug}/teams/` | member |
| POST | …/`teams/` | admin |
| GET-PATCH-PUT-DELETE | …/`teams/{id}/` | member / admin |

### Projects

| Method | Path | Role |
|---|---|---|
| GET | `…/projects/` | member |
| POST | `…/projects/` | admin |
| GET-PATCH-PUT-DELETE | `…/projects/{id}/` | member / admin |

Filter: `?status=active`.

### Tasks

| Method | Path | Notes |
|---|---|---|
| GET | `…/tasks/` | Filters: `status`, `priority`, `project`, `assignee=me` |
| POST | `…/tasks/` | Creates through `create_task()`; `team_id` is **required**; records activity and notifications |
| GET | `…/tasks/{id}/` | |
| PATCH | `…/tasks/{id}/` | `status` is read-only; `team_id` changes the responsible team |
| GET/POST | `…/tasks/{id}/comments/` | `{"body": "…"}` |
| POST | `…/tasks/{id}/transition/` | `{"status": "todo"}` — validated against the state machine |
| POST | `…/tasks/{id}/assign/` | `{"assignee_id": 7}` or `null`; the assignee must be active on the responsible team |

`PATCH` cannot change `status`; use `transition` so invalid moves are rejected.

**Responsible team (Phase 4).** Creating a task requires `team_id`, and the team
must be connected to the project (`ProjectTeam`). There is no derivation: a
missing team returns `{"team_id": ["A responsible team is required."]}`, and a
disconnected one returns `{"team_id": ["The team is not connected to the selected
project."]}`. A task cannot be moved to a team from another organization (the id
is not resolvable in the organization's scope). An assignee who is not an active
member of the responsible team is rejected with `assignee_id`; assigning a task
that has no team (a pre-Phase-4 row) is rejected with `team_id` until a team is
set. Reading an unreconciled task is unaffected — `team` may be `null` until an
operator assigns one through the reconciliation workflow.

### Tickets

| Method | Path | Notes |
|---|---|---|
| GET | `…/tickets/` | Filters: `status`, `priority`, `scope=mine` |
| POST | `…/tickets/` | Number assigned by the locking service; `requester` = caller |
| GET/PATCH | `…/tickets/{id}/` | `number`, `status`, `requester` read-only |
| POST | `…/tickets/{id}/transition/` | `{"status": "resolved"}` |

### Notifications

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/notifications/` | Caller's notifications only |
| GET | `/api/v1/notifications/{id}/` | 404 for anyone else's |
| POST | `/api/v1/notifications/{id}/read/` | Marks read, returns the object |

## Examples

```bash
# List open tasks in an organization
curl -s -b cookies.txt \
  "http://127.0.0.1:8000/api/v1/organizations/acme/tasks/?status=in_progress"

# Move a task
curl -s -b cookies.txt -X POST \
  -H "Content-Type: application/json" -H "X-CSRFToken: $CSRF" \
  -d '{"status":"in_review"}' \
  "http://127.0.0.1:8000/api/v1/organizations/acme/tasks/12/transition/"
```

## Response shapes

`Task`:

```json
{
  "id": 12,
  "title": "Fix the thing",
  "description": "",
  "project": 3,
  "team": {"id": 4, "name": "Platform"},
  "team_id": null,
  "status": "todo",
  "priority": "high",
  "assignee": {"id": 7, "email": "a@example.com", "full_name": "A"},
  "assignee_id": null,
  "due_date": "2026-12-01",
  "is_overdue": false,
  "completed_at": null,
  "created_at": "2026-11-12T18:00:00Z",
  "updated_at": "2026-11-12T18:00:00Z"
}
```

`assignee_id` is write-only; `assignee` is the expanded read representation.

## Deliberate omissions

- No token or JWT authentication yet: the API is session-based and intended for
  same-origin clients. Add a scheme only with an ADR.
- No OpenAPI schema generation yet (`drf-spectacular` is not installed).
- No write endpoints for comments on tickets, or for membership changes; use the
  HTML UI or the admin.
- No rate limiting at the application layer.

## Tests

`tests/test_api.py` covers: anonymous denial, membership-scoped organization
listing, 403 for foreign tenants, 404 for foreign objects, activity creation on
API task creation, transition validation, service-assigned ticket numbering,
read-only status fields, and recipient-scoped notifications.
