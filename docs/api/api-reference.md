# API Reference

DeskFlow provides a versioned REST API under `/api/v1/` using Django REST Framework. The API reuses the same permission model and organization scoping as the web UI, ensuring consistent authorization boundaries.

## Base Information

- **Base URL**: `/api/v1/`
- **Authentication**: Session authentication (same as web UI)
- **Permission**: Organization-member gate + scoped codes (`IsOrganizationMember`, `HasPermission`)
- **Response format**: JSON
- **Error format**: `{"detail": "..."}` with appropriate HTTP status codes
- **Pagination**: API default 20 per page, 100 max; UI 25 per page

## Authentication & Tenancy

All API endpoints require the user to be a member of the target organization. The `CurrentOrganizationMiddleware` resolves `request.organization` from the session, and all views filter querysets accordingly.

## Endpoints

### Organizations

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/` | `organization-list` | List organizations the user is a member of |
| GET | `/api/v1/organizations/<slug:slug>/` | `organization-detail` | Retrieve organization details |
| POST | `/api/v1/organizations/` | `organization-list` | Create organization (owner becomes creator) |
| GET | `/api/v1/organizations/<slug:org_slug>/members/` | `membership-list` | List organization members |
| POST | `/api/v1/organizations/<slug:org_slug>/teams/` | `team-list` | List or create teams |

### Organization Detail (nested)

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<slug:org_slug>/projects/` | `project-list` | List projects in organization |
| POST | `/api/v1/organizations/<slug:org_slug>/projects/` | `project-list` | Create project |
| GET | `/api/v1/organizations/<slug:org_slug>/tasks/` | `task-list` | List tasks in organization |
| GET | `/api/v1/organizations/<slug:org_slug>/tickets/` | `ticket-list` | List tickets in organization |

### Teams

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<org_slug>/teams/` | `team-list` | List teams in organization |
| POST | `/api/v1/organizations/<org_slug>/teams/` | `team-list` | Create team |
| GET | `/api/v1/organizations/<org_slug>/teams/<uuid:pk>/` | `team-detail` | Retrieve team |
| PUT/PATCH | `/api/v1/organizations/<org_slug>/teams/<uuid:pk>/` | `team-detail` | Update team |
| DELETE | `/api/v1/organizations/<org_slug>/teams/<uuid:pk>/` | `team-detail` | Delete team |

### Projects

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<org_slug>/projects/` | `project-list` | List projects |
| POST | `/api/v1/organizations/<org_slug>/projects/` | `project-list` | Create project |
| GET | `/api/v1/organizations/<org_slug>/projects/<uuid:pk>/` | `project-detail` | Retrieve project |
| PUT/PATCH | `/api/v1/organizations/<org_slug>/projects/<uuid:pk>/` | `project-detail` | Update project |
| DELETE | `/api/v1/organizations/<org_slug>/projects/<uuid:pk>/` | `project-detail` | Delete project |

### Tasks

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<org_slug>/tasks/` | `task-list` | List tasks |
| POST | `/api/v1/organizations/<org_slug>/tasks/` | `task-list` | Create task |
| GET | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/` | `task-detail` | Retrieve task |
| PATCH | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/` | `task-detail` | Partial update |
| POST | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/transition/` | `task-transition` | Transition status |
| POST | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/assign/` | `task-assign` | Assign to assignee |

### Task Comments

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/comments/` | `task-comments` | List comments |
| POST | `/api/v1/organizations/<org_slug>/tasks/<uuid:pk>/comments/` | `task-comments` | Create comment |

### Tickets

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/organizations/<org_slug>/tickets/` | `ticket-list` | List tickets |
| POST | `/api/v1/organizations/<org_slug>/tickets/` | `ticket-list` | Create ticket |
| GET | `/api/v1/organizations/<org_slug>/tickets/<uuid:pk>/` | `ticket-detail` | Retrieve ticket |
| PATCH | `/api/v1/organizations/<org_slug>/tickets/<uuid:pk>/` | `ticket-detail` | Partial update |
| POST | `/api/v1/organizations/<org_slug>/tickets/<uuid:pk>/transition/` | `ticket-transition` | Status transition |

### Notifications

| Method | Endpoint | Name | Description |
|---|---|---|---|
| GET | `/api/v1/notifications/` | `notification-list` | List notifications for authenticated user |
| GET | `/api/v1/notifications/<uuid:pk>/` | `notification-detail` | Retrieve notification |
| POST | `/api/v1/notifications/<uuid:pk>/read/` | `notification-read` | Mark notification as read |

## Permission Classes

### `IsOrganizationMember`

- **Message**: "You are not a member of this organization."
- **Logic**: Checks for active internal membership + session authorization version gate.
- **Refused if**: external membership, no membership, stale session.

### `IsOrganizationAdmin`

- **Message**: "This action requires an administrator role."
- **Logic**: `IsOrganizationMember` + `role_at_least(membership.role, Role.ADMIN)`.

### `HasPermission`

- **Message**: "Your role does not allow this action."
- **Logic**: Delegates to `decision(request, code, project, team, legacy)` from `apps/access/integration.py`.
- **Scope**: `"organization"` or `"project"` or `"team"`.
- **Codes**: catalog codes like `"project.update"`, `"task.assign"`, etc.

### `IsRecipient`

- **Logic**: `obj.recipient_id == request.user.pk`.
- **Use case**: Object-level checks for personal resources (notifications).

## Scoped Permission Example

```http
POST /api/v1/organizations/org-slug/tasks/
Authorization: Session auth
Content-Type: application/json

{
  "title": "Design homepage",
  "project": "proj-uuid",
  "team": "team-uuid",
  "priority": "high",
  "assignee": "user-uuid"
}
```

The view calls `HasPermission("task.create", scope="project", ...)` which resolves the project and team from `get_permission_project()` and `get_permission_team()` hooks, then calls `decision()` with the resolved objects. The API must never be the weaker door — the same `decision()` function is used by HTML views.

## API Error Codes

| HTTP Status | Meaning |
|---|---|
| 400 | Bad request — validation error, invalid data |
| 403 | Forbidden — permission denied, not a member, wrong scope |
| 404 | Not found — organization, project, task, ticket, etc. |
| 429 | Too many requests — throttle limit exceeded |
| 500 | Internal server error — unexpected condition |

## API Throttling

The API inherits the same login throttling as the web interface (`accounts.throttling`), but since it uses session authentication, the counters are per (email, IP) pair and per IP. The `X-Forwarded-For` handling is the same as the web interface.

## API Versioning

The API is versioned under `/api/v1/`. Future versions would be `/api/v2/`, etc. There is no formal deprecation scheme yet; breaking changes would require a new version prefix.