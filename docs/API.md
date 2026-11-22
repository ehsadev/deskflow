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
must be connected to the project (`ProjectTeam`). There is no derivation.
`team` is the read-only nested representation; `team_id` is write-only and never
appears in a response, and `assignee_id` is write-only in the same way.

```bash
# Create a task with an explicit responsible team
curl -s -b cookies.txt -X POST \
  -H "Content-Type: application/json" -H "X-CSRFToken: $CSRF" \
  -d '{"title":"Fix the thing","project":"<project-uuid>","team_id":"<team-uuid>","priority":"high"}' \
  "http://127.0.0.1:8000/api/v1/organizations/acme/tasks/"
```

Actual error payloads (field-keyed, HTTP 400):

| Case | Response |
|---|---|
| `team_id` omitted or `null` | `{"team_id": ["A responsible team is required."]}` |
| team belongs to another organization | `{"team_id": ["Invalid pk \"…\" - object does not exist."]}` — the field's queryset is tenant-scoped |
| team not connected to the project | `{"team_id": ["The team is not connected to the selected project."]}` |
| new assignee outside the responsible team | `{"assignee_id": ["Assignee must be an active member of the responsible team."]}` |
| new assignee outside the organization | `{"assignee_id": ["Assignee must be an active member of the organization."]}` |

`PATCH` that omits `team_id` keeps the current team; `{"team_id": null}` is
refused. Reading an unreconciled task is unaffected: `team` may be `null` until
an operator assigns one through the reconciliation workflow.

**Assignee eligibility is checked on assignment, not on every write.** A person
who has left the responsible team (or the organization) keeps the tasks they
already hold: transitions, comments and unrelated `PATCH`es still work and the
assignee is preserved. Assigning them a task, or moving the task to a team they
are not on without clearing or replacing them, is still refused. An assignee
field that re-submits the current value is not treated as a new assignment.

Eligibility has **two** conditions — an active membership in the task's
organization and an active membership on the responsible team — and a `PATCH`
that changes `team_id` re-validates both for the assignee it retains. Moving the
task under an assigned person whose organization membership has been revoked is
therefore refused with
`{"assignee_id": ["Assignee must be an active member of the organization."]}`,
even when their assignment on the new team is still active; clearing or
replacing the assignee in the same `PATCH` remains the explicit way through.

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
  "http://127.0.0.1:8000/api/v1/organizations/acme/tasks/<task-uuid>/transition/"
```

## Response shapes

`Task` (identifiers are UUIDs; `team` and `assignee` are the nested read
representations, and the write-only `team_id`/`assignee_id` never appear):

```json
{
  "id": "01a1f4c2-9b6e-7c31-8a4d-2f0e6b7c9d10",
  "title": "Fix the thing",
  "description": "",
  "project": "01a1f0aa-3c72-7d55-9e21-6b8f0a1c2d34",
  "team": {"id": "01a1f21b-4d18-7a02-b3c7-8e5f9a0b1c22", "name": "Platform"},
  "status": "todo",
  "priority": "high",
  "assignee": {
    "id": "01a1f30c-5e29-7f43-a1b8-7d6e4c2a9f01",
    "email": "a@example.com",
    "full_name": "A"
  },
  "due_date": "2026-12-01",
  "is_overdue": false,
  "completed_at": null,
  "created_at": "2026-11-12T18:00:00Z",
  "updated_at": "2026-11-12T18:00:00Z"
}
```

`team_id` and `assignee_id` are write-only; `team` and `assignee` are the
expanded read representations. `team` is `null` only for a task that pre-dates
Phase 4 and has not been reconciled.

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
