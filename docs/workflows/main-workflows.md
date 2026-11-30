# Main Workflows

DeskFlow's core workflows span the application's domain modules. Each workflow is request-scoped and authorized by the middleware-resolved membership.

## 1. Onboarding Workflow

```mermaid
flowchart TD
    A[Anonymous visitor lands on /] --> B{Register}
    B -->|valid email, strong password| C[create_user]
    C --> D[Account created, unverified]
    D --> E[Verification link sent via email]
    E -->|User opens link| F[email_verified_at set]
    F --> G[Account now verified]
    G --> H{Sign in}
    H -->|credentials match| I[Session created, redirect to onboarding]
    H -->|fail| G
    I --> J[Create organization or accept invitation]
    J -->|creator becomes owner| K[Organization founded]
    J -->|invitee accepts| L[Membership created internal]
    L --> M[Dashboard visible]
```

**Entry point**: Public homepage at `/`.
**Prerequisites**: Email address, strong password (validated by Django password validators).
**Outcome**: Signed-in user can create an organization or accept an invitation.

## 2. Task Lifecycle Workflow

```mermaid
flowchart TD
    A[create_task: form + organization + project + team] --> B[clean(): team ∈ organization ∧ team ↔ project]
    B -->|valid| C[Task saved with status=backlog]
    C --> D[Activity.record(): "task created"]
    C --> E[ProjectTeam.get_or_create]
    D --> F[Response 201]
    
    style C fill:#c8e6c9,stroke:#2e7d32
    style F fill:#c8e6c9,stroke:#2e7d32
    
    G[assign_task: new assignee] --> H[eligibility: active Membership in org ∧ active TeamMembership on responsible team]
    H -->|pass| I[Task assignee set]
    H -->|fail| J[ValidationError]
    I --> J[Activity.record(): "task assigned"]
    
    K[update_task: status change] --> L[lifecycle transition table]
    L -->|valid transition| M[status updated]
    L -->|invalid transition| N[ValidationError]
    M --> J[Activity.record(): "status changed"]
    
    O[complete_task] --> P[status → done]
    P --> Q[completed_at set if transitioning from in_progress]
    Q --> R[Activity.record(): "task completed"]
```

**Entry point**: `POST /api/v1/tasks/` or HTML task form.
**Authorization**: `organization_required` middleware; `role_required(minimum)` where needed.
**Key rules**:
- Responsible team is required for new tasks; team must belong to same organization as project.
- `ProjectTeam` link created automatically on task save when `team` field is set.
- Assignee eligibility validated at assignment time: active membership in org + active team membership on responsible team.
- Status transitions enforced by lifecycle table; invalid transitions return 400.
- Assignee cannot be changed by simply editing the task; re-validation occurs through the assignment path.

## 3. Ticket Lifecycle Workflow

```mermaid
flowchart TD
    A[create_ticket: form + organization] --> B[clean(): organization ∈ valid scope]
    B -->|valid| C[Ticket saved with sequential number]
    C --> D[next number from organization counter (row lock)]
    D --> E[Activity.record(): "ticket created"]
    D --> F[Response 201]
    
    G[transition: open → in_progress] --> H[lifecycle table: OPEN → IN_PROGRESS valid]
    H -->|valid| I[status updated]
    H -->|invalid| J[ValidationError]
    I --> K[Activity.record(): "status changed"]
    
    L[resolve_ticket] --> M[status → resolved]
    M --> N[Activity.record(): "ticket resolved"]
    
    O[close_ticket] --> P[status → closed]
    P --> Q[Activity.record(): "ticket closed"]
```

**Entry point**: `POST /api/v1/tickets/` or HTML ticket form.
**Key points**:
- Ticket `number` is sequential per organization, assigned under a row lock on the organization.
- Lifecycle: open → in_progress → waiting_on_requester → resolved → closed.
- Every state change writes an `Activity` row.

## 4. Organization Membership Workflow

```mermaid
flowchart TD
    A[add_or_invite_member(user, organization)] --> B{user.is_email_verified?}
    B -->|yes| C[Membership created internal with role]
    B -->|no| D[Invitation created, email bound]
    D --> E[Invitation sent to address (app does not email it)]
    E --> F[Invitee signs in with matching address]
    F -->|re-verifies| G[Membership created internal, invitation consumed]
    G --> H[Authorization version registered via add_authorization_version]
    H --> I[Session updated]
    
    I[accept_invite(user, invitation)] --> J{invitation actionable?}
    J -->|no (expired/revoked)| K[ValidationError]
    J -->|yes| L{user.email matches invitation.email?}
    L -->|no| M[ValidationError: email mismatch]
    L -->|yes| N{user is_email_verified?}
    N -->|no| O[ValidationError: email unverified]
    N -->|yes| P[Membership created internal, invitation consumed]
    P --> Q[Authorization version registered]
    Q --> R[Session updated]
```

**Entry point**: `apps/organizations/services.py::add_or_invite_member()` or invitation acceptance view.
**Key points**:
- `add_or_invite_member()` requires the account's email to be verified; if not, an invitation is created instead.
- Invitation acceptance requires: matching address, verified address, inviter still active and permitted.
- The invitation link is shared by the inviter, not delivered by the application; holding the token does not prove mailbox ownership.
- Authorization version is registered inside the membership transaction and assigned after commit.

## 5. Dashboard Aggregation Workflow

```mermaid
flowchart TD
    A[GET /dashboard/] --> B{organization_required middleware}
    B --> C[resolve request.organization from session]
    C --> D[single SQL aggregate query]
    D -->|6 conditional COUNTs| E[task_totals + ticket_totals]
    E --> F[priority-ranked task list (10 items)]
    F --> G[overdue tasks (10 items)]
    G --> H[recent activity (12 items)]
    H --> I[Render template dashboard/index.html]
    I --> J[HTTP 200]
```

**Key points**:
- All figures are scoped to the active organization.
- The six headline figures come from two SQL statements (task aggregates + ticket aggregates).
- Priority ranking uses `Case/When` to enforce declared order (urgent > high > medium > low).
- Recent activity uses `visible_activities(request)` for authorization-filtered results.
- Query count is fixed regardless of data volume.

## 6. API Authorization Workflow

```mermaid
flowchart TD
    A[POST /api/v1/tasks/] --> B[DRF viewset create()]
    B --> C[permission_classes: [IsOrganizationMember, HasPermission]]
    C --> D[IsOrganizationMember.has_permission()]
    D -->|active internal membership ∧ session gate| E[proceed]
    D -->|denied| F[403 Forbidden]
    C --> E[HasPermission.has_permission()]
    E -->|decision(request, code, project, team, legacy)| G[allowed]
    E -->|denied| F[403 Forbidden]
    G --> H[Serializer.save() under transaction]
    H --> I[Task saved, ProjectTeam link created]
    I --> J[Activity recorded]
    J --> K[201 Created]
```

**Key points**:
- API permissions reuse the same gate as HTML views (`decision()` from `apps/access/integration.py`).
- Scope codes: `HasPermission("project.update", scope="project")`, `HasPermission("task.assign", scope="task")`.
- The API must never be the weaker door; the same `decision()` function is used.
- Project and team are resolved from the view's `get_permission_project()` / `get_permission_team()` hooks, never from request input.