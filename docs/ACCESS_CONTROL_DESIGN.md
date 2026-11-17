# Access control design

**Status:** design only — nothing in this document is implemented.
**Document revision:** 3 — Phase 23.2 corrections (the complete
`convert_membership_type` contract in both directions, direction-specific
notification-preference handling, and an explicit notification transport/content
scope boundary).
**Audited revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2` (2026-11-17);
documents reviewed at `8bc37002ca12575a98df49b2f9bc2945255fb5ba`.
**Companion documents:** `ACCESS_CONTROL_AUDIT.md` (evidence for the current
state) and `ACCESS_CONTROL_MIGRATION_PLAN.md` (how to get from here to there).

This document uses four labels throughout, and they are not interchangeable:

- **FACT** — verified in the repository at the audited revision.
- **REQUIREMENT** — approved product decision; not negotiable in this phase.
- **DECISION** — proposed architecture in this document. Implementable, but may
  still be revised during review.
- **OPEN** — genuinely unresolved; blocks something specific, named inline.

---

## 1. Goals and non-goals

### 1.1 Goals

1. Replace the three disjoint role vocabularies (organization, project, team)
   with one Role/Permission/Scope model that organizations can extend without
   changing code.
2. Make every authorization decision derive from one resolver, used identically
   by HTML views, DRF viewsets, QuerySets, template context, and services.
3. Introduce external (client) memberships whose access is limited to
   explicitly published content of explicitly assigned projects.
4. Make publishing a permissioned, audited state transition with an
   independently stored client-facing projection.
5. Give every Task exactly one responsible Team, and constrain assignment to
   active members of that Team.
6. Make organization-wide administrative access explicit and bounded by the
   tenant, instead of an implicit consequence of a ranked role.
7. Convert today's implicit "any member sees everything in the organization"
   into explicit, testable visibility rules at the QuerySet level.

### 1.2 Non-goals

- No ABAC engine, policy DSL, external policy service, OPA/Cedar, or
  attribute-based evaluation. Permissions are rows; scopes are rows; the
  resolver is Python.
- No microservice, message broker, Celery, Redis, or new infrastructure.
- No per-object ACL table for individual tasks or comments. Scope + visibility
  is sufficient; per-object grants would multiply authorization joins without a
  product requirement.
- No client-specific User model. **REQUIREMENT.** `apps.accounts.models.User`
  is reused; a client is a `Membership` with `membership_type=external`.
- No multi-tenant authorization caching in Redis or the session. See §14.
- No changes to authentication, session lifetime, throttling, or email
  verification.
- No changes to notification **transport**: the outbox, dispatcher, retry and
  backoff policy, provider adapters, credentials, delivery schedule and channel
  set stay exactly as they are. Notification **content, audience and
  render-time authorization** are in scope (Phases 5 and 7, §10.2): generic
  payloads, reference-only storage, legacy-row safety, and the subscription
  handling of a membership-type transition. §10.2(f) draws the boundary; this is
  a content and authorization change on top of the existing delivery
  architecture, not a delivery redesign.

---

## 2. Approved product decisions (verbatim requirements)

**REQUIREMENT.** Each organization defines its own custom Roles; roles contain
only known system Permissions; the permission catalog is application-owned;
system and custom roles are distinguishable; a custom role from one
organization is never usable in another.

**REQUIREMENT.** Clients use the existing `User` identity. A client is an
external Organization Membership with `organization_role = NULL`; the read-only
`Observer` role is held on that client's `ProjectMembership` rows and never on
the Organization membership. External membership grants no organization
permission at all. Observer access is limited to explicitly authorized Project
Memberships, is read-only, and sees only Tasks explicitly published for client
visibility. Observer must not gain access via Organization Admin inheritance or
internal Team Membership.

**REQUIREMENT.** A Project may contain multiple Teams; every Task has exactly
one responsible Team; an assignee must be an active member of that Team; the
Team must belong to the same Organization as the Project and be connected to
that Project; a Task is never assigned to an unrelated Team.

**REQUIREMENT.** Organization Owner and Admin have administrative access to all
Projects of their own Organization, bounded by the tenant. External memberships
and Observers never inherit that access. Ordinary organization members do not
automatically get access to every project: their Organization role grants no
project or team permission and no project or team admission, so project and
team access exists only where an explicit `ProjectMembership` or
`TeamMembership` row grants it.

**REQUIREMENT.** Publishing requires the dedicated permission
`visibility.publish`; unpublishing requires `visibility.unpublish`. Authorship,
task editing, commenting, and leading the project confer none of them: the
default `project_lead` preset does not hold `visibility.publish` (§7.2), and an
organization grants it by customizing a role. Publishing is a controlled service
operation; publish and unpublish are auditable; client-visible content exposes
no internal metadata, private comments, credentials, internal identifiers,
stack traces, or operational detail.

---

## 3. Terminology

| Term | Meaning in DeskFlow |
|---|---|
| **Permission** | A named capability from the application-owned catalog, e.g. `task.assign`. Never organization-defined. |
| **Role** | A named set of permissions with exactly one `scope_type`. System role (`organization IS NULL`) or organization-custom. |
| **Scope** | The level a role and permission apply at: `organization`, `project`, `team`. A role grants nothing outside its scope. |
| **Membership** | A user's relationship with an Organization (`Membership`), with `membership_type` internal or external. |
| **Project assignment** | `ProjectMembership` — a user's relationship with one Project, carrying a project-scoped role. |
| **Team assignment** | `TeamMembership` — a user's relationship with one Team, carrying a team-scoped role. |
| **Visibility** | Whether a specific record may be shown to a given audience. Orthogonal to permission: a permission says *may view tasks*; visibility says *which tasks*. |
| **Publication** | The audited transition that makes a record part of the client-visible projection. Requires `visibility.publish`. |
| **Internal member** | `Membership.membership_type = internal`. May hold organization-scoped permissions. |
| **External member** | `Membership.membership_type = external`. Holds no organization permissions, never receives team-derived capability, and is always subject to the published-only audience filter. |
| **Observer** | System, project-scoped role: read-only. Held on a `ProjectMembership`, never on an Organization membership. |
| **Organization role** | `Membership.organization_role` — the only role an Organization membership carries, and only when `membership_type=internal`. `NULL` for external memberships. |
| **Admission** | Whether the actor has an authorized *path* into a Project or Team at all: an active membership row in that scope, or an explicit organization-scope `access_all_*` grant (§8.1). Admission is a separate gate from permission, and both are required. |
| **Action permission** | A permission that authorizes an operation *inside* an already-admitted scope (`task.assign`, `project.update`, …). It never creates admission, and it never creates a membership row. |
| **Type transition** | An authorized change of `Membership.membership_type`, performed only by `convert_membership_type` (§9.5), recorded in `MembershipTransition` (§5.12). |

---

## 4. Conceptual architecture (DECISION)

Six separate concepts, deliberately not collapsed into a rank:

```
Role ──< RolePermission >── Permission
 │                              │
 │ scope_type                   │ applies at scope
 ▼                              ▼
Membership (Organization)   ProjectMembership   TeamMembership
 organization_role (null)      role FK              role FK
 membership_type                                    internal only
        │                        │                    │
        ▼                        ▼                    ▼
   Organization ──────────── Project ──< ProjectTeam >── Team
                                 │                      │
                                 ▼                      ▼
                                Task ──────────────── team FK
                                  │
                        Comment / Activity / Notification
```

**DECISION — no numeric role ranking in the new model.** `Role.rank` is not
introduced. A rank encourages "at least this role" checks that cannot express
"publish but not manage members", and it recreates the ambiguity this redesign
removes. The existing `ROLE_RANK` in `apps/organizations/roles.py:18-32` is
retained only as a compatibility shim during migration (see the migration plan)
and deleted at cutover.

**DECISION — one resolver, many call sites.** `apps/organizations/permissions.py`
becomes the single entry point (`permissions_for`, `has_permission`,
`require_permission`) and `apps/access/policies.py` holds the QuerySet-level
filters. Views and serializers never compare role strings again.

---

## 5. Data model

### 5.1 Entity–relationship diagram

```mermaid
erDiagram
    User ||--o{ Membership : "belongs to"
    Organization ||--o{ Membership : "has members"
    Organization ||--o{ Role : "defines (custom)"
    Role ||--o{ RolePermission : "grants"
    Permission ||--o{ RolePermission : "granted by"
    Membership }o--o| Role : "organization_role (null when external)"
    Membership ||--o{ MembershipTransition : "records"

    Organization ||--o{ Project : "owns"
    Organization ||--o{ Team : "owns"
    Project ||--o{ ProjectTeam : "connected to"
    Team ||--o{ ProjectTeam : "participates in"
    Project ||--o{ ProjectMembership : "assigns"
    ProjectMembership }o--|| Role : "project role"
    Project ||--o{ Task : "contains"

    Team ||--o{ TeamMembership : "has members"
    TeamMembership }o--|| Role : "team role"
    Team ||--o{ Task : "responsible for"

    Task ||--o{ Comment : "has"
    Task ||--o{ Activity : "recorded on"
    Task ||--o{ Notification : "referenced by"

    Role {
        uuid id PK
        uuid organization FK "null = system role"
        string key
        string name
        string description
        string scope_type
        bool is_system
        bool is_active
        datetime created_at
        datetime updated_at
    }
    Permission {
        string code PK
        string description
        string category
        string scope_type
    }
    RolePermission {
        uuid id PK
        uuid role FK
        string permission FK
    }
    Membership {
        uuid id PK
        uuid organization FK
        uuid user FK
        uuid organization_role FK "null when external"
        string membership_type
        int authorization_version
        bool is_active
    }
    MembershipTransition {
        uuid id PK
        uuid membership FK
        uuid organization FK
        uuid user FK
        uuid actor FK
        uuid granted_role FK "external → internal only"
        string previous_type
        string new_type
        json revoked_assignments
        string reason
        datetime created_at
    }
    ProjectMembership {
        uuid id PK
        uuid project FK
        uuid user FK
        uuid role FK
        bool is_active
    }
    TeamMembership {
        uuid id PK
        uuid team FK
        uuid user FK
        uuid role FK
        bool is_active
    }
    ProjectTeam {
        uuid id PK
        uuid project FK
        uuid team FK
        datetime created_at
    }
    Task {
        uuid id PK
        uuid organization FK
        uuid project FK
        uuid team FK
        uuid assignee FK
        string visibility
        datetime published_at
        uuid published_by FK
        string client_title
        text client_summary
    }
    Comment {
        uuid id PK
        uuid task FK
        string visibility
        datetime published_at
        uuid published_by FK
    }
    Activity {
        uuid id PK
        string verb
        jsonb metadata
        bool is_client_visible
        string client_summary
    }
    Notification {
        uuid id PK
        uuid recipient FK
        string event_type
        string audience
        string object_type
        uuid object_id
        bool payload_safe
    }
```

### 5.2 `Role`

| Field | Type | Notes |
|---|---|---|
| `id` | UUID pk | `uuid7` for index locality, matching `apps.core.identifiers`. |
| `organization` | FK → Organization, null | `NULL` = system role. |
| `key` | slug, ≤64 | Stable identifier used by code and exports. |
| `name`, `description` | text | Editable for custom roles; fixed for system roles. |
| `scope_type` | `organization` \| `project` \| `team` | Immutable after creation. |
| `is_system` | bool | Set from `organization IS NULL` by the service; not client-settable. |
| `is_active` | bool | Deactivating stops new assignments; see §9. |

**DECISION — nullable `organization` rather than a separate system-role table.**
A second table would give every membership two nullable FKs and force every
resolver query into a `UNION`, or a polymorphic FK with no referential
integrity. One table plus database constraints is safer *if* the constraints are
real, so the model carries all three:

```python
UniqueConstraint(fields=["organization", "key"],
                 condition=Q(organization__isnull=False),
                 name="unique_role_key_per_organization")
UniqueConstraint(fields=["key"], condition=Q(organization__isnull=True),
                 name="unique_system_role_key")
CheckConstraint(
    condition=(Q(is_system=True, organization__isnull=True)
               | Q(is_system=False, organization__isnull=False)),
    name="role_system_matches_organization",
)
CheckConstraint(condition=Q(scope_type__in=["organization", "project", "team"]),
                name="role_scope_type_valid")
```

The two partial unique constraints are the security boundary that makes a
custom role from organization A unassignable in organization B: the resolver
rejects any role where `role.organization_id not in (None, membership.organization_id)`,
and the model `clean()` raises first. A cross-organization assignment is
therefore a validation error in the service *and* an invariant the resolver
never trusts.

**DECISION — `scope_type` is part of the role, and assignment validates it.**
`Membership.organization_role.scope_type` must be `organization`;
`ProjectMembership.role` must be `project`; `TeamMembership.role` must be `team`. This single rule is
what prevents "use the org Owner role as a project role" confusion.

### 5.3 `Permission`

Application-owned catalog, seeded by data migration from a Python constant, not
created by tenants.

| Field | Notes |
|---|---|
| `code` | `scope.entity.action`, e.g. `task.assign`. Primary key, stable, never reused. |
| `description` | Human sentence. |
| `category` | Grouping for the role editor UI. |
| `scope_type` | The scope at which the permission can be granted. |

**DECISION — `Permission` rows are immutable at runtime.** They are seeded and
updated by migration only. No admin, no form, no API can create a permission
code. That is the direct implementation of "organizations cannot define
arbitrary executable Permission codes".

### 5.4 `RolePermission`

`role` FK, `permission` FK, `UniqueConstraint(role, permission)`.

**DECISION — scope *reach* rule, not scope equality.** A role may grant a
permission at its own scope or at a narrower one, never a wider one:

```
REACH = {"organization": 3, "project": 2, "team": 1}
valid(role, permission) := REACH[permission.scope_type] <= REACH[role.scope_type]
```

This is what makes an organization-scoped administrative role able to hold
`project.view`, `task.update` and the rest of the project and team catalogue
**for every project of that organization** while still being unable to reach
another tenant, and it is what stops a project role from carrying
`organization.manage`. A team role can grant only team permissions. Reach alone
does not open a project: §8.1 requires *admission* as well, so the `owner` and
`admin` presets also carry `organization.access_all_projects` and
`organization.access_all_teams` explicitly (§6.1, §7.1). The rule is enforced in
`RolePermission.clean()` and in `apps/access/services.py`; it is cross-table and
therefore not a `CHECK` constraint. Requirement 2.4 (admin reaches all projects)
and 2.6 (publishing is a distinct capability) are both expressed as *rows in the
administrative role's permission set*, not as a hidden bypass — which is the
property that makes the matrix in §7 readable.

The narrower reading — a role may grant only permissions of exactly its own
scope — was rejected: it makes organization-level administration inexpressible
without a separate bypass constant, and that constant is precisely the kind of
implicit inheritance requirement 4 forbids.

### 5.5 `Membership` (Organization)

The Organization membership carries **one** role, and only an internal member
carries one:

| Field | Type | Notes |
|---|---|---|
| `membership_type` | `internal` \| `external` | Default `internal`. Not a generic form field: changed only by `convert_membership_type` (§9.5). |
| `organization_role` | FK → Role, **nullable** | `NULL` iff `membership_type = "external"`. Must be organization-scoped and belong to this organization (or be a system role). |
| `authorization_version` | int, default 0 | Incremented by a type transition; the session stores the value it was issued with, so a transition invalidates existing sessions for that user in that organization (§9.5). |
| `is_active` | bool | Unchanged. |

**DECISION — the generic `role` field is not reused across scopes.** The
Organization membership has exactly one role and names it for its scope
(`organization_role`). `ProjectMembership.role` and `TeamMembership.role` are
different fields on different models with different scope constraints. A single
polymorphic `role` column shared by all three was rejected: it turns "at which
scope is this role evaluated?" into a runtime question, which is the ambiguity
this redesign exists to remove.

Invariants:

| Invariant | Kind | Where |
|---|---|---|
| `membership_type` ∈ {`internal`, `external`} | local fields | `CHECK membership_type_valid` |
| `internal` ⇒ `organization_role IS NOT NULL`; `external` ⇒ `organization_role IS NULL` | local fields | `CHECK membership_role_matches_type` — **database-enforced**, because both columns are on this row |
| `organization_role.scope_type == "organization"` | cross-table | `clean()` + `apps/organizations/services.py` |
| `organization_role.organization_id ∈ {None, membership.organization_id}` | cross-table | `clean()` + service + resolver re-check |
| `organization_role.is_active` | cross-table | resolver denies a deactivated role (§8.4) |
| An external membership holds no `TeamMembership` | cross-table | `add_team_member` service + resolver (§8.1) |
| An external membership holds only client-safe project roles | cross-table | `add_project_member` service + resolver (§9.3) |
| `UniqueConstraint(organization, user)` | local fields | unchanged (`apps/organizations/models.py:118-127`) |

**REQUIREMENT.** An external membership has `organization_role = NULL`, so its
`ORG_PERMS` is empty *by construction* rather than by a filter that could be
forgotten. External access exists only through explicit `ProjectMembership`
rows.

**REQUIREMENT.** Internal and external are not interchangeable states on a
form. `convert_membership_type` is the only writer of `membership_type`, and it
does the permissions cleanup in the same transaction (§9.5). A direct
`UPDATE ... SET membership_type` is prevented by the service being the only
intended writer, by the audit record it must produce, and by the CHECK
constraint refusing the intermediate states that a careless conversion would
create.

**Consequence of `UniqueConstraint(organization, user)`, unchanged:** a user
cannot be an external member of one organization and an internal member of the
same organization under different rows. The user is external or internal for
that tenant, never both; see §8.4.

**Migration.** Existing rows carry a `role` string; they are converted to system
organization roles and `membership_type="internal"` (no external member exists
today). See `ACCESS_CONTROL_MIGRATION_PLAN.md` §5.

**DECISION — keep `Membership` in `apps/organizations`.** Moving it to a new app
would be a destructive rename with no product value.

### 5.6 `ProjectMembership`

Keeps `project`, `user`, and the `(project, user)` unique constraint. Replaces
`role CharField` with a project-scoped `role` FK, and adds `is_active` so
revocation is auditable and reversible without deleting the row.

- `role.scope_type` **must** be `project`; cross-table, so `clean()` and the
  service enforce it, and the resolver refuses a role of the wrong scope.
- The user must hold an active Organization membership in the project's
  organization; the row means nothing otherwise, and both the service and the
  resolver reject it.
- For an **internal** member any project role is assignable.
- For an **external** member only a role whose permission set is a subset of
  `EXTERNAL_PERMISSION_ALLOWLIST` is assignable — in practice `observer`, or a
  custom client-safe clone. `project_lead` and `project_contributor` are
  rejected for external members because they carry `task.create`, `task.update`,
  `comment.create` and `report.view`, none of which a client may hold.

**REQUIREMENT — this row is the only way into a project, for both membership
types.** Being an Organization member creates no project access; being an
internal colleague creates no project access. The role supplies the capability,
the row supplies the admission (§8.1). A row exists because a human granted it
— never because a role was assigned somewhere else.

**DECISION — `is_active` rather than `delete()`.** Deleting destroys the audit
trail and makes "was this access revoked or never granted?" unanswerable, which
is exactly what a client-access review needs.

### 5.7 `TeamMembership`

Keeps `team`, `user`, unique `(team, user)`. Replaces `role CharField` with a
team-scoped `role` FK and adds `is_active`.

- `role.scope_type` must be `team`.
- **REQUIREMENT — internal memberships only.** The user must hold an active
  **internal** Organization membership in the team's organization. An external
  member cannot be given a `TeamMembership` at all, so a client cannot climb
  into task or project access through a team.

**DECISION — the service rejects the row and the resolver also ignores team
grants for external members.** Requirement 2.2: Observer must not gain access
through internal Team Membership. Rejecting the row (rather than only ignoring
it) makes the rule visible; ignoring it again in the resolver is defence in
depth, so a legacy or admin-created row is harmless.

### 5.8 `ProjectTeam`

```python
class ProjectTeam(TimeStampedModel):
    id = UUIDField(pk, default=uuid7)
    project = FK(Project, CASCADE, related_name="team_links")
    team = FK(Team, CASCADE, related_name="project_links")

    class Meta:
        constraints = [UniqueConstraint(fields=["project", "team"],
                                        name="unique_project_team")]
        indexes = [Index(fields=["team", "project"], name="projectteam_team_idx")]
```

`created_by` is **not** added. It is not needed by any product requirement, the
creation is already captured in `Activity`, and an unused audit column is
exactly the "over-engineering" the brief warns against.

**DECISION — replace `Project.team` with `ProjectTeam`; do not keep both as
live fields.** `Project.team` is a `SET_NULL` FK (`apps/projects/models.py:47-53`),
so deleting a team silently severs every project from its only team. During
migration the column is retained (read-only, unused by code) until a later
release drops it; see `ACCESS_CONTROL_MIGRATION_PLAN.md` §4 and §10.

**Integrity:** `ProjectTeam.clean()` requires `team.organization_id == project.organization_id`.
This cannot be a plain FK constraint, because the pair crosses two tables; it is
service/`clean()`-enforced, and Phase 2 adds a periodic consistency check.

### 5.9 `Task.team`

`team = FK(Team, on_delete=PROTECT, related_name="tasks")`, required in the
final state. `PROTECT` (not `SET_NULL`, not `CASCADE`) is the direct encoding of
"a Team cannot be removed while referenced by Tasks unless a controlled
reassignment occurs": deletion raises `ProtectedError`, and the only path
forward is the explicit reassignment service.

### 5.10 Visibility fields

`Task`:

| Field | Purpose |
|---|---|
| `visibility` | `internal` \| `project` \| `client`, default `internal`. |
| `published_at` | Null until published to clients. |
| `published_by` | FK user, `SET_NULL`. |
| `client_title` | The only title a client ever sees. Required to publish. |
| `client_summary` | Optional client-facing description. |

`Comment`: `visibility` (`internal` \| `client`, default `internal`),
`published_at`, `published_by`.

`Activity`: `is_client_visible` (default `False`) and `client_summary`
(nullable text). **No** publishing of raw `Activity.metadata`.

`published_at IS NOT NULL` — not the `visibility` string — is the authoritative
test for "a client may see this". Setting `visibility="client"` alone must never
be enough, because that is a single field edit away from leaking content.

### 5.11 Invariants: database vs. application

| Invariant | Enforceable in PostgreSQL? | Where |
|---|---|---|
| `Role.scope_type` valid; system/custom ownership consistency | Yes | `CHECK` constraints (§5.2) |
| Role key unique per organization / globally for system roles | Yes | two partial unique constraints |
| `RolePermission(role, permission)` unique | Yes | unique constraint |
| `REACH[permission.scope_type] <= REACH[role.scope_type]` (scope reach, §5.4) | No (cross-table) | `RolePermission.clean()` + `apps/access/services.py` |
| A custom role's organization matches the assignee's organization | No (cross-table) | `clean()` on each membership model + resolver re-check |
| `Task.team` and `Task.project` share one organization | No (cross-table) | service + `clean()` + consistency check |
| `Task.team` is connected to `Task.project` | No (cross-table) | service + `clean()` + consistency check |
| Assignee is an active member of the responsible team | No (cross-table, time-dependent) | `assign_task()` service only |
| `Task.team` not null | Yes | `NOT NULL` in the final phase |
| Team cannot be deleted while Tasks reference it | Yes | `on_delete=PROTECT` |
| `ProjectTeam(project, team)` unique | Yes | unique constraint |
| `published_at` is set iff content is client-visible | Yes | `CHECK (visibility = 'client') = (published_at IS NOT NULL)`; **DECISION** to add, since it eliminates the half-published state entirely |
| `client_title` non-empty when published | Yes | `CHECK` paired with the above |
| Membership active ⇒ organization active | No (cross-table) | resolver treats inactive org as deny-all (defence in depth; existing `Membership.clean()` stays) |
| `membership_type` ⇔ `organization_role` nullability (§5.5) | Yes | `CHECK membership_role_matches_type` |
| Organization role is organization-scoped and belongs to the membership's organization | No (cross-table) | `clean()` + service + resolver re-check |
| `ProjectMembership.role` is project-scoped; `TeamMembership.role` is team-scoped | No (cross-table) | `clean()` + service + resolver |
| A client-safe project role for external members; no `TeamMembership` for external members | No (cross-table) | `add_project_member` / `add_team_member` services + resolver |
| Every membership-type transition is recorded with actor, reason and revoked ids | No | `MembershipTransition`, written in the transition transaction (§5.12) |

The deliberately *unchosen* option: denormalizing "assignee is a team member"
onto `Task` as a boolean. It would go stale on every team change and turn a
membership edit into a task migration. Validation at assignment time plus a
periodic report is correct here.

### 5.12 `MembershipTransition`

The append-only audit record for a membership-type change (§9.5). One row per
authorized transition, written in the same transaction.

| Field | Notes |
|---|---|
| `id` | UUID pk. |
| `membership` | FK → `Membership`, `PROTECT`, `related_name="transitions"`. |
| `organization`, `user` | Denormalized from the membership so the history is queryable without a join and survives a membership edit. |
| `actor` | FK user, `SET_NULL`; the operator who performed the transition. |
| `granted_role` | FK → `Role`, `PROTECT`; the organization role supplied by an external → internal transition. `NULL` for internal → external, where no role is granted. A `CHECK` ties nullability to `new_type`. |
| `previous_type`, `new_type` | `internal` \| `external`; a `CHECK` forbids equality, so a "transition" always changes something. |
| `revoked_assignments` | JSON: `{"project_memberships": [uuid, …], "team_memberships": [uuid, …]}` — exactly what the transition switched off. |
| `reason` | Text; required by the service for any transition that revokes access. |
| `created_at` | Auto. |

Rows are never updated or deleted. This is the answer to "why did this client
lose project access, and who did it?" — a question `Activity` cannot answer,
because `Activity` hangs off a Task and a membership change belongs to the
Organization.

---

## 6. Permission catalog

**FACT.** No permission catalog exists at the audited revision. Authorization
is `ROLE_RANK` comparisons in `apps/organizations/roles.py:18-32`.

**DECISION.** The catalog below. `scope` is the scope at which the permission may
be granted. The last column marks whether a current DeskFlow surface needs it.

### 6.1 Organization scope

| Code | Category | Needed by |
|---|---|---|
| `organization.view` | Organization | `organizations:detail` |
| `organization.update` | Organization | organization rename/edit (**no surface today** — `OrganizationForm` exists, no edit view) |
| `organization.deactivate` | Organization | future; reserved |
| `organization.view_members` | Organization | `MembershipViewSet` (`apps/api/views.py:89-99`) |
| `organization.manage_members` | Organization | invite/remove/role change (`apps/organizations/views.py:109,147,169`) |
| `organization.manage_roles` | Organization | role editor (new) |
| `organization.transfer_ownership` | Organization | owner promotion (`MembershipRoleForm`) |
| `organization.manage_teams` | Organization | `teams:create`, team deletion |
| `organization.manage_projects` | Organization | `projects:create` |
| `organization.access_all_projects` | Admission | admission to **every** Project of the organization (a project or task action still needs its own action permission) |
| `organization.access_all_teams` | Admission | admission to every Team of the organization |

`organization.manage_teams` / `manage_projects` exist because *creating* a
project or team is not an operation on an existing project/team, so there is no
project scope to check. They are organization-scoped by necessity.

`organization.access_all_projects` and `organization.access_all_teams` are the
**only** way an Organization role reaches inside a Project or Team, and they are
a different kind of row from the action permissions the same role carries. They
exist for three reasons:

1. "Administrators reach every project of their organization" becomes a named
   row instead of an implicit consequence of a role key (requirement 2.4 with a
   visible control, not a hidden bypass).
2. Removing them from a custom administrative role revokes organization-wide
   reach without touching any action permission — the two concerns are
   separately reviewable.
3. They make the admission gate in §8.1 expressible at all: a permission says
   *what*, never *where*.

Only `owner` and `admin` receive them (§7.1).

### 6.2 Project scope

| Code | Category | Needed by |
|---|---|---|
| `project.view` | Project | `projects:list`, `projects:detail`, `ProjectViewSet` |
| `project.view_members` | Project | project member list |
| `project.update` | Project | `projects:update` |
| `project.manage_members` | Project | `projects:add_member` |
| `project.manage_teams` | Project | `ProjectTeam` changes |
| `project.change_status` | Project | archive/complete (today folded into `project.update`) |
| `task.view` | Task | task list/detail, API list |
| `task.create` | Task | `tasks:create` |
| `task.update` | Task | `tasks:update`, `TaskViewSet.update` |
| `task.assign` | Task | `tasks:assign`, `assign_task` |
| `task.change_status` | Task | `tasks:change_status` |
| `task.change_priority` | Task | priority changes via edit |
| `task.delete` | Task | archived-project purge; **no delete surface today** |
| `comment.view` | Comment | task comments |
| `comment.create` | Comment | `tasks:comment` |
| `comment.manage` | Comment | moderation/delete; **no surface today**, reserved |
| `activity.view` | Activity | task detail timeline |
| `report.view` | Report | future project reporting |
| `report.export` | Report | future export; **no export surface exists** (audit AC-19) |
| `visibility.publish` | Visibility | publish to client |
| `visibility.unpublish` | Visibility | retract |

### 6.3 Team scope

| Code | Category | Needed by |
|---|---|---|
| `team.view` | Team | `teams:list`, `teams:detail` |
| `team.update` | Team | team metadata (`TeamForm` edit) |
| `team.manage_members` | Team | `teams:add_member`, role change, remove (`apps/teams/views.py:95-146`) |
| `team.delete` | Team | reserved |

### 6.4 Deliberately absent

- `ticket.*` organization-scoped permissions: tickets have no project or team
  and are handled inside one organization. Adding `ticket.view` etc. would be
  harmless but is not needed by the redesign; **OPEN-1** decides whether tickets
  become project-scoped. Until then, internal members keep their current ticket
  access through organization membership, and external members have **no**
  ticket access at all.
- `attachment.*`: no attachment surface exists (audit AC-18).
- `notification.*`: a notification is a personal record; ownership check, not a
  role permission. Recipient scoping stays as it is.
- `organization.manage_billing`: no billing feature.

---

## 7. Role presets

**DECISION.** System roles (`organization IS NULL`) are seeded; organizations
may add custom roles at any scope. `●` = granted.

### 7.1 Organization scope

| Permission | owner | admin | member |
|---|:--:|:--:|:--:|
| `organization.view` | ● | ● | ● |
| `organization.update` | ● | ● | |
| `organization.view_members` | ● | ● | ● |
| `organization.manage_members` | ● | ● | |
| `organization.manage_roles` | ● | ● | |
| `organization.transfer_ownership` | ● | | |
| `organization.deactivate` | ● | | |
| `organization.manage_teams` | ● | ● | |
| `organization.manage_projects` | ● | ● | |
| `organization.access_all_projects` | ● | ● | |
| `organization.access_all_teams` | ● | ● | |
| `project.view` | ● | ● | |
| `task.view` | ● | ● | |
| `comment.view` | ● | ● | |
| `activity.view` | ● | ● | |
| `team.view` | ● | ● | |
| `visibility.publish` | ● | ● | |
| `visibility.unpublish` | ● | ● | |

**Read the block below `organization.*` as administrative reach, not as a
bypass.** The first two rows are admission; the rest are project- and team-scoped
permissions held at **organization reach** (the §5.4 reach rule). An `owner` or
`admin` exercises them only because *both* halves are present: `access_all_*`
admits to every project and team of the tenant, and `project.view`/`task.view`/
`visibility.publish`/… say what may be done there. Delete either half from a
custom administrative role and the capability is gone — which is precisely what
makes requirement 2.4 a reviewable control instead of a hard-coded branch.

**`member` holds nothing below `organization.*`.** This is the fix to the
previous revision's matrix, which listed `project.view`, `task.view`,
`comment.view`, `activity.view` and `team.view` as granted to `member` while the
prose said the opposite. The prose was right; the matrix is now consistent with
it:

- an ordinary Organization member sees **no project, task, comment, activity or
team** until an explicit `ProjectMembership` or `TeamMembership` exists;
- the row supplies admission, the project or team role supplies the action
  permission, and neither substitutes for the other (§8.1);
- a Role permission never creates a membership row, and no migration creates one
  automatically (`ACCESS_CONTROL_MIGRATION_PLAN.md` §8.2);
- `member` keeps `organization.view` and `organization.view_members`, because
  those are Organization-scope capabilities the organization detail page and the
  assignee picker already rely on.

**Access versus action, stated once.** *Access to a scope* is admission: a
membership row, or an `access_all_*` grant. *Permission inside a scope* is an
action permission: `task.assign`, `project.update`, `team.manage_members`. A
matrix cell means "this role holds this permission at this scope"; it never
means "this role's holders are members of the object".

**Administrative and publishing capabilities are separate rows.** Requirement
2.6 says publishing needs a dedicated permission and authors do not get it
implicitly. If administrative access were an implicit "allow everything"
bypass, admins would publish without holding `visibility.publish`. **DECISION:**
there is no implicit bypass — `owner` and `admin` hold
`visibility.publish`/`visibility.unpublish` explicitly, as rows in the table
above, and `project_lead` does **not** (§7.2). The capability is real for
administrators, visible in the role matrix, and removable from a custom
administrative role.

### 7.2 Project scope

| Permission | lead | contributor | observer |
|---|:--:|:--:|:--:|
| `project.view` | ● | ● | ● |
| `project.view_members` | ● | ● | |
| `project.update` | ● | | |
| `project.change_status` | ● | | |
| `project.manage_members` | ● | | |
| `project.manage_teams` | ● | | |
| `task.view` | ● | ● | ● |
| `task.create` | ● | ● | |
| `task.update` | ● | ● | |
| `task.assign` | ● | ● | |
| `task.change_status` | ● | ● | |
| `task.change_priority` | ● | ● | |
| `task.delete` | ● | | |
| `comment.view` | ● | ● | ● |
| `comment.create` | ● | ● | |
| `comment.manage` | ● | | |
| `activity.view` | ● | ● | ● |
| `report.view` | ● | ● | |
| `visibility.publish` | | | |
| `visibility.unpublish` | | | |

`observer` is read-only by construction: it holds exactly the four `*.view`
permissions. It cannot create, edit, assign, transition, comment or publish at
any membership type, and it deliberately does **not** hold
`project.view_members` — a client must never enumerate the internal roster
(§10).

**DECISION — no project preset holds `visibility.publish` or
`visibility.unpublish`.** Publishing is a separate capability, not a property of
running a project:

- `project_lead` manages the project record, its members and its tasks. Showing
the project to a client is a different decision and is granted deliberately.
- An organization that wants its leads to publish clones `project_lead` into a
  custom role and adds `visibility.publish` (and `visibility.unpublish` if it
  wants symmetric control). The role editor supports it, the anti-amplification
  rule in §7.4 still applies, and the requirement 2.6 control keeps working
  because the capability is still an explicit row.
- A dedicated "client publisher" preset is **not** added. It would be exactly
  `project_lead` plus one permission; a preset that saves one checkbox is noise
  in the role picker, and the clone path already exists.
- `owner` and `admin` keep both permissions explicitly (§7.1), so every
  organization has a working publishing path without a custom role.
- `visibility.unpublish` is independent of `visibility.publish` everywhere: a
  role may hold one without the other (`unpublish` without `publish` is a valid
  reviewer role; `publish` without `unpublish` is a valid contributor-to-clients
  role).

The previous revision granted both to `project_lead` here and recorded the
stricter option as open question OPEN-2. That question is now closed: the
default lead cannot publish. See §16.

### 7.3 Team scope

| Permission | manager | member |
|---|:--:|:--:|
| `team.view` | ● | ● |
| `team.update` | ● | |
| `team.manage_members` | ● | |
| `team.delete` | | |

**DECISION — team roles grant no task or project permission.** Team scope
answers "who runs this team", not "who sees which task". Task visibility is
project-scoped (§8.1). This deliberately preserves the existing audit finding
AC-09: today `can_manage_team` is also the only team capability, and the
redesign keeps that boundary instead of widening it.

### 7.4 Role editing rules

An actor may create, edit, deactivate, or assign a custom role only if:

1. they hold `organization.manage_roles` at the organization, and
2. the role's `scope_type` is one they can administer, and
3. **every permission in the proposed role is one the actor currently holds at
   that scope** (no privilege amplification), and
4. the role belongs to the actor's organization.

Rule 3 is the anti-escalation control that a permission-set model needs and a
ranked model did not have. Without it, an organization admin could compose a
role granting a capability they cannot exercise themselves, and hand it out.
`organization.transfer_ownership` is additionally owner-only, enforced by
`MembershipRoleForm.clean_role` today (`apps/organizations/forms.py:63-75`) and
kept in the new service.

5. `organization.access_all_projects` and `organization.access_all_teams` are
   covered by rule 3 by construction: only holders may grant them, so a role
   author cannot manufacture organization-wide reach from a narrower position.
   The same applies to `visibility.publish` and `visibility.unpublish`.

**System role identity is not authorization.** `Role.key` (`owner`, `admin`, …)
may be read for three purposes only: seeding, the role-management UI, and
migration mapping. No `has_permission`, policy, view, serializer or template may
branch on a role key (§12). A custom role with the same `RolePermission` rows
behaves exactly like the system role of the same name, and a system role with a
row removed behaves exactly like a custom role without it.

**DECISION — system roles are not editable.** `is_system=True` roles reject
update/deactivate in the service; an organization customizes by cloning into a
custom role. Changing a system role's permission set would silently change the
meaning of every existing membership.

---

## 8. Scope resolution

### 8.1 Permission sets, admission, and the two gates

For a request in organization `O`, user `U`, active `Membership M`:

```
ORG_PERMS        = perms(M.organization_role) if M.membership_type == internal else EMPTY
                   # M.organization_role is NULL for external members (§5.5)
PROJECT_PERMS(P) = union of perms(PM.role) over active ProjectMembership(P, U)
                   where PM.role.scope_type == "project"
                     and PM.role.organization_id in {None, O.pk}
TEAM_PERMS(T)    = union of perms(TM.role) over active TeamMembership(T, U)
                   where TM.role.scope_type == "team"
                   (EMPTY when M.membership_type == external)
```

**DECISION — access to a scope and permission inside a scope are two gates.** A
role permission says *what may be done*; it never says *where*. Admission comes
from a membership row or from an explicit organization-scope grant:

```
ADMITTED(P) := active ProjectMembership(P, U) exists
               OR "organization.access_all_projects" in ORG_PERMS
ADMITTED(T) := active TeamMembership(T, U) exists
               OR "organization.access_all_teams" in ORG_PERMS
```

Consequences, all intended and all testable:

- Holding `task.view` in a project role without a `ProjectMembership` row admits
  nobody: `ADMITTED(P)` is false, so `PROJECT_PERMS(P)` is unreachable. **A role
  permission cannot create a membership.**
- Holding `organization.access_all_projects` admits an administrator to every
  project of the organization, but they still need the action permission
  (`project.view`, `task.update`, …) to do anything there. Admission without a
  permission is equally inert.
- A plain `member` has neither: no project rows and no `access_all_*`. Project
  work therefore requires a deliberate grant.
- `ADMITTED` is only ever asked about an object whose `organization_id == O.pk`,
  so no admission path crosses a tenant.

**There is no separate administrative bypass constant, and no role-name test.**
The organization role is the reach: `owner`/`admin` carry the admission
permissions *and* the administrative action permissions (§7.1), so `ORG_PERMS`
answers "administrator of every project of this organization" without ever
comparing `role.key`. Two consequences follow, and both are intended:

- The administrator's reach is a set of **rows** in a role, reviewable in the
  UI, and removable by editing a custom role.
- An external membership has `organization_role = NULL`, so `ORG_PERMS` is empty
  and neither gate can open — even if somebody assigned a project role by
  mistake.

Evaluation (the normative eight steps are in §12):

```
has_permission(U, O, code, project=None, team=None, obj=None):
    if not U.is_authenticated or not U.is_active: deny
    if M is None or not M.is_active or not O.is_active: deny
    if code.scope_type == "organization":
        return M.membership_type == internal and code in ORG_PERMS
    if code.scope_type == "project":
        if project is None or project.organization_id != O.pk: deny
        if not ADMITTED(project): deny
        return code in ORG_PERMS or code in PROJECT_PERMS(project)
    if code.scope_type == "team":
        if team is None or team.organization_id != O.pk: deny
        if M.membership_type == external: deny
        if not ADMITTED(team): deny
        return code in ORG_PERMS or code in TEAM_PERMS(team)
    deny
```

Notes that matter:

- Requirement 2.4 is bounded to the own organization by the membership lookup
  and by the `organization_id` check on the object; nothing here reaches another
  tenant.
- `ORG_PERMS` is empty for an external membership, and `TEAM_PERMS` refuses one.
  Both are explicit, not a side effect of role choice.
- There is **no inheritance** from an organization role to a project role in the
  sense of project rows: a plain `member` holds no project permission, no
  admission grant, and gets neither from `Membership`. An administrator's
  organization-wide capability is a pair of explicit rows (`access_all_*` plus
  the action permission), not a derivation from the member case.
- `visibility.publish` is in `ORG_PERMS` for `owner`/`admin` only because §7.1
  lists it there, and it is **absent from every project preset** (§7.2). Remove
  it from a custom administrative role and that organization's administrators
  cannot publish — the requirement 2.6 control keeps working for administrators
  too.

### 8.2 Precedence

Ordered, first match wins:

1. **Identity** — unauthenticated or inactive user, or a session whose stored
   `authorization_version` no longer matches the membership (§9.5) → deny.
2. **Tenant** — no active membership in the owning organization, inactive
   organization, or an object whose `organization_id` differs from the active
   one → deny (404 at the object layer; never a cross-tenant 403 that confirms
   existence).
3. **Admission** — an active membership row in the object's scope, or an
   explicit `organization.access_all_projects` / `access_all_teams` grant from
   the organization role (§8.1). No row and no grant ⇒ deny, whatever
   permissions the role holds.
4. **External audience** — `membership_type=external` ⇒ the object must be
   client-published and inside one of the client's assigned projects, regardless
   of any permission the role holds.
5. **Explicit permission** — the resolved action permission for the object's
   scope: `ORG_PERMS` ∪ `PROJECT_PERMS` / `TEAM_PERMS`, with each role validated
   for scope, organization and `is_active`.
6. **Otherwise deny.**

There is no step where a stronger role in one scope weakens a restriction in
another, and no step that reads a role key. In particular, an internal
administrative membership in project A does not make an external-restricted
project B readable: step 4 is evaluated for the membership actually used for the
object.

### 8.3 Visibility gate (applies on top of permissions)

```
task_visible(ctx, task):
    if ctx.M.membership_type == "external":
        return (task.visibility == "client"
                and task.published_at is not None
                and ADMITTED(task.project))
    if "organization.access_all_projects" in ctx.org_perms:  # requirement 2.4,
        return task.visibility in {"internal", "project", "client"}  # as a row
    if ADMITTED(task.project):
        return task.visibility in {"internal", "project"} or task.published_at
    return False
```

The second arm is a **permission**, never `role.key in {"owner", "admin"}`. An
organization that removes `organization.access_all_projects` from a custom
administrative role gives up the blanket read along with organization-wide
project management — that is the intended coupling, and it is why the capability
is a row and not a name.

`project` visibility means "visible to project members but not clients".
`client` visibility additionally requires publication. A published task remains
readable by internal members even if its visibility was set to `client`.

For an internal user who is a member of the project, the `project` arm applies;
for an internal user who is not a project member, only an organization role that
grants `task.view` at organization reach (the `owner`/`admin` presets) allows
access. **This is the behaviour change that makes "being an Organization Member
is not sufficient" true.** It is a deliberate product change and is called out as
such in the migration plan (Phase 6), since it narrows today's access.

### 8.4 Multiple memberships and roles

| Scenario | Resolution |
|---|---|
| Different roles in different projects | Union of `PROJECT_PERMS` per project. `has_permission` is always asked about one object; no global "best role". |
| Team lead in one team, contributor in another | `TEAM_PERMS` is computed per team. Team scope grants no task rights, so the two do not mix. |
| Observer in project A, contributor in project B, same organization | Permitted for an **internal** member: `ProjectMembership` rows are independent. In A they read all internal tasks read-only; in B they act as contributor. For an **external** member this combination is rejected — `project_contributor` is not client-safe, so the assignment fails validation (§5.6, §9.3). |
| Membership converted internal → external (§9.5) | Every project and team assignment in that organization is deactivated, `organization_role` becomes `NULL`, `authorization_version` increments. The user's next request is treated as signed out for that tenant; re-granted project memberships are `observer` only. |
| External member of org A and internal member of org B | Permitted. `Membership` is per organization; nothing is global. |
| External and internal in the **same** organization | Not representable: `UniqueConstraint(organization, user)` permits one row. The user is external or internal for that tenant, never both. This is the resolution the brief asked for, and it is a constraint that already exists (`apps/organizations/models.py:118-127`). |
| Organization membership deactivated, project/team rows remain | Deny everything: step 2 precedes every project/team lookup. Rows are retained for audit and reactivation but grant nothing while `is_active=False`. |
| Role deactivated while users hold it | Existing assignments keep their current permission set? **DECISION: no.** A deactivated role resolves to an empty permission set immediately; affected users see a denied state rather than a silently shrinking role. Deactivation is blocked if it would leave an organization with nobody holding `organization.transfer_ownership`; the service reports affected membership counts before saving. |
| User removed from a team but still assigned its tasks | The task remains visible to project members; the *assignee* violates the team-membership invariant. `remove_team_member` must run a check and refuse, or offer reassignment, when the user has open tasks in that team (§11.3). |

**DECISION — no role ranking anywhere in the new resolver.** The table above is
the reason: "highest role wins" cannot answer any row correctly.

---

## 9. Organization Admin and Observer behaviour

### 9.1 Owner and Admin

- Hold `organization.manage_projects`, so they can create projects.
- Hold `organization.access_all_projects` and `organization.access_all_teams`,
  which **admit** them to every project and team of their own organization
  (§8.1). Without these rows no action permission inside a project can be used,
  so reach is a grant, not a bypass.
- Hold the project and team action permissions listed in §7.1 at organization
  reach, so once admitted they can read and act.
- Hold `visibility.publish`/`visibility.unpublish` as rows in that role; if a
  custom administrative role omits them, those administrators cannot publish.
  The default `project_lead` role does not hold them either (§7.2), so
  publishing is always an explicit grant.
- Are still subject to tenant checks: the resolver loads the organization from
  the request's validated membership, never from a submitted id.
- Never gain anything in another organization: `access_all_*` is consulted only
  after the tenant check, and only against objects whose `organization_id` is
  the active organization.
- Are bound by the audience filter for client data too: an administrator can
  read an unpublished task, but client-visible projections are still produced by
  the client serializer, not by their broader permission set.

### 9.2 Internal Observer

An internal member holding the `observer` project role can read the project and
its internal tasks, comments, and activity, and can do nothing else. The audience
filter does not apply, because the membership is internal.

### 9.3 External Observer

**REQUIREMENT** and **DECISION** mechanics:

- `Membership.membership_type = external` with `organization_role = NULL`; the
  read-only `observer` role lives on the client's `ProjectMembership` rows (or a
  custom client-safe role whose permission set ⊆ `{project.view, task.view,
  comment.view, activity.view}`). The allowlist is a service constant,
  `EXTERNAL_PERMISSION_ALLOWLIST`, and it deliberately excludes
  `project.view_members`: a client never sees the internal roster.
- Must have an active `ProjectMembership` for the project. That row is the
  admission (§8.1); an Organization membership, a team membership, an assignee
  relationship or a role holding `task.view` grants nothing.
- Sees only tasks with `visibility="client"` **and** `published_at IS NOT NULL`.
- Sees only comments with `visibility="client"` and `published_at IS NOT NULL`
  on those tasks.
- Sees only activity rows with `is_client_visible=True`, and only the stored
  `client_summary` — never `metadata`, never `summary`, never actor email
  beyond a display name the publisher chose to include.
- Cannot see: internal task title/description (it sees `client_title` /
  `client_summary`), project description (only `name` and status), other project
  members' emails, team membership rosters, tickets, reports, exports, the
  organization member directory, or notification bodies derived from internal
  events.
- Cannot publish or unpublish (no `visibility.*` in the allowlist), and cannot
  be given a `TeamMembership` at all (§5.7).
- Every external request re-checks the active `ProjectMembership`; revocation
  takes effect on the next request.

### 9.4 What an external user's `request.membership` must not do

`CurrentOrganizationMiddleware` (`apps/organizations/middleware.py:26-62`) sets
`request.organization` from the session and today every view trusts it. For an
external member, `request.membership` still exists (it is a real membership), so
`organization_required` would pass. **DECISION:** `organization_required` gains
one rule — an external membership is redirected to a client project picker
unless the view is external-safe. Without that, every internal view would be one
missing permission check away from exposing data. This is the single most
important defensive change in the design, because there are ~20 internal views
and only one middleware gate.

### 9.5 Membership-type transitions (internal ⇄ external)

**REQUIREMENT — a membership type is not a form field.** It changes only through

```
convert_membership_type(*, membership, new_type, actor, reason, organization_role=None)
```

in `apps/organizations/services.py`, in one transaction, recorded in
`MembershipTransition` (§5.12). A typed command object carrying the same five
inputs is equally acceptable; the non-negotiable part is that the organization
role is **required** for `external → internal` and **forbidden** for `internal →
external`. Arbitrary direct edits between the two states are forbidden.

**Contract.** `new_type` is `internal` or `external`; `organization_role` accepts
a `Role` or a role id.

| Rule | `internal → external` | `external → internal` |
|---|---|---|
| `organization_role` argument | must be omitted or `None`; a supplied role is rejected | required; missing or `None` is rejected |
| role validation | — | active, organization-scoped, belongs to the membership's organization, and grantable by the actor (§7.4) |
| `Membership.organization_role` | cleared to `NULL` | set to the supplied role |
| project assignments | every active row deactivated, ids recorded | every active row deactivated, never promoted |
| team assignments | every active row deactivated, ids recorded | none created or restored |
| `MembershipTransition` | one row, `granted_role = NULL` | one row, `granted_role` = the supplied role |
| `authorization_version` | incremented | incremented |

**Same type is a no-op.** Once the actor is authorized,
`new_type == membership.membership_type` returns without writing anything: no
`MembershipTransition`, no `authorization_version` bump, no assignment change and
no notification-preference change. It is not an error (the call is idempotent
from an authorized caller's point of view), but it is not a transition and is
not audited as one. Authorization comes first, so an unauthorized caller cannot
use the no-op as a probe. A `new_type` outside the two values raises
`ValidationError`.

**Validate before mutating.** The service locks the `Membership` row with
`select_for_update`, then runs every check — recognized type, actor permission,
same-type, self-conversion refusal, reason, role ownership/scope/activity, and
the actor's authority to grant that role — before writing anything. The first
failure raises `ValidationError` and the transaction rolls back, so a rejected
call deactivates no assignment, clears no role and writes no transition row.

**Internal → external.** In one transaction, in this order:

1. **Authorize.** The actor holds `organization.manage_members` and is an
   internal member of the same organization. An external member can never perform
   a transition, and nobody converts their own membership.
2. **Revoke project assignments.** Deactivate **every** active
   `ProjectMembership` of the target in that organization and record the ids.
   They are not preserved: an internal project role is not a client role, and
   silently keeping `project_contributor` would carry write capability into a
   client account.
3. **Revoke team assignments.** Deactivate every `TeamMembership` of the target
   in that organization and record the ids. An external member cannot hold a
   team assignment at all (§5.7).
4. **Remove the organization role.** Set `organization_role = NULL` and
   `membership_type = external`. The CHECK constraint in §5.5 refuses any other
   intermediate state, which is why steps 2–4 must be atomic.
5. **Re-grant deliberately.** Client `ProjectMembership` rows are created only
   if the operator explicitly adds them, one project at a time, with an
   `observer` (or other client-safe) role. There is no "convert my project
   memberships" shortcut and no default project.
6. **Disable internal notifications.** Increment `authorization_version` and
   write disabled `NotificationPreference` rows for every internal event type on
   every channel (§10.2e). `PushSubscription`, `TelegramLink` and `WhatsAppLink`
   records are **kept**: they are transport identities, not authorization, and
   `notify()` already refuses internal event types to external recipients. The
   inbox survives.
7. **Record.** Write the `MembershipTransition` row: actor, target user,
   organization, previous and new type, both revoked id lists, reason,
   timestamp, and `granted_role = NULL` (no role was granted).
8. **Take effect.** The next request by the target fails the middleware's
   `authorization_version` comparison and is treated as signed out for that
   tenant; a fresh sign-in lands on the client project picker. No stale internal
   permission survives, even with a session that was open before the transition.

**External → internal.** The reverse direction is not a restore:

1. **Authorize.** The same rule as above: the actor holds
   `organization.manage_members`, is an internal member of the same
   organization, and is not the target.
2. **Require an explicit role.** `organization_role` must be supplied; it is
   never inferred from history. The role must belong to the same organization,
   be active, and be organization-scoped. Granting a role that contains
   `organization.manage_members` or `organization.transfer_ownership` requires
   the actor to hold it (§7.4). A role from another organization, an inactive
   role, a project- or team-scoped role, or a role the actor may not grant is
   rejected before any write.
3. **Revoke the client assignments.** Every active `ProjectMembership` is
   **deactivated**, not promoted: an external `observer` row is not an internal
   role, and promoting it would carry a client-safe role into an internal
   account. A new internal member starts with no project assignments, like any
   other.
4. **Restore no team assignment.** A `TeamMembership` is added later only
   through `add_team_member`; a historical row is not reactivated.
5. **Do not restore notification preferences.** The explicit opt-outs written by
   the earlier internal → external conversion remain in force. The user turns
   channels back on in notification preferences; nothing is re-enabled
   silently (§10.2e).
6. **Set type and role together.** `membership_type = internal` and
   `organization_role = <supplied role>` in one `save()`, so the CHECK never sees
   an inconsistent pair.
7. **Record and invalidate.** Increment `authorization_version` and write the
   `MembershipTransition` row with `granted_role` set, the revoked project ids,
   an empty team list, the reason and the timestamp.

**No stale permissions, anywhere.** The middleware re-validates the membership on
 every request (audit §4.1) and additionally compares `authorization_version`;
 the resolver reads `membership_type` and the nullable role from the database on
 every request, with no cross-request cache (§14.5). A converted membership
 cannot use a permission it held a moment earlier.

**What is not attempted.** Delivered outbound messages are not recalled (§10.2);
 `Activity` rows keep naming the user as a historical actor; no audit row is
 rewritten or deleted.

---

## 10. Visibility matrix

`I` = internal member with project access, `A` = org owner/admin, `O` = external
Observer with project assignment. `—` = not available at all.

| Surface | I | A | O |
|---|---|---|---|
| Project name, status | yes (assigned) | yes (all) | yes (assigned, name + status only) |
| Project description | yes (assigned) | yes | **no** (internal planning text) |
| Project member roster (names, emails) | yes | yes | **no** (only "someone is assigned") |
| Task title / description | internal title/description | yes | `client_title` / `client_summary` only |
| Task status, priority, due date | yes | yes | status only; priority and due date are internal planning data → **no** |
| Task assignee identity | name | name | **no** (show "Assigned" / unassigned) |
| Task comments | all | all | `visibility=client` + published only |
| Comment author | name + email | name + email | display name only |
| Activity | all rows, `summary` | all rows | `is_client_visible` rows, `client_summary` only |
| `Activity.metadata` | yes (internal only) | yes | **never** |
| Attachments / files | — (no surface) | — | — |
| Reports | `report.view` | yes | **no** |
| Exports | `report.export` (reserved) | yes | **no** |
| Notifications | own notifications | own | own, and only client-safe event types (§10.1) |
| Search (task list `q`) | within visible tasks | within org | within published-client tasks only |
| Dashboard aggregates | org-wide counts today → project-scoped counts | org-wide | client dashboard: published tasks of assigned projects only |
| API detail endpoint | permission + visibility | same | same, client projection serializer |
| API list endpoint | QuerySet-filtered | same | QuerySet-filtered |

**DECISION — a separate client serializer, not conditional field logic.** A
`ClientTaskSerializer` exposes `id`, `client_title`, `client_summary`, `status`,
`project.name`, `published_at`. Conditional omission inside `TaskSerializer` is
rejected: one forgotten condition is a leak, whereas a separate serializer that
starts from an allowlist cannot accidentally include a new internal field.

### 10.1 Notifications

- Existing event types are internal: `task.assigned`, `task.status_changed`,
  `task.commented`, ticket events, `membership.changed`
  (`apps/notifications/models.py:39-50`). Their titles and bodies embed task
  titles, project names, priorities and comment excerpts
  (`apps/notifications/events.py:24-45,85-120`).
- **REQUIREMENT — a recipient relationship is not authorization.** Delivery is a
  historical fact; reading is a current decision. Every surface that renders a
  notification re-evaluates the recipient's current access to the referenced
  object (§10.2).
- **DECISION:** external members are never recipients of internal event types.
  `notify()` refuses a recipient whose organization membership is external
  unless the event type is in `CLIENT_SAFE_EVENTS` (initially: none, and §10.2
  defines what such an event may contain). Publishing does not fan out
  notifications in the first implementation; a client-visible event type is
  added only when a client-facing notification design exists.
- `open_notification` must re-check object access after the redirect target is
  parsed, because a notification can outlive access. Today it checks only that
  the *organization* still has an active membership
  (`apps/notifications/views.py:100-118`). Required change: resolve the target
  object through the same policy the destination view uses; on failure, show the
  existing informational message and stay in the inbox.
- Notifications are **never deleted** when content is unpublished or when a
  membership changes type: deletion destroys the audit trail and cannot undo what
  was already delivered. They become unreadable instead (§10.2).

### 10.2 Notification payloads, revocation, and delivery channels

Three separate problems with three separate controls.

**(a) New notifications store a reference, not content.**

| Field | Example |
|---|---|
| `event_type` | `task.assigned` |
| `audience` | `internal` \| `client` — the recipient's membership type at delivery |
| `object_type`, `object_id` | `task`, uuid |
| `title` | generic: "New activity on a task" |
| `body` | generic: "Open DeskFlow to see the current details." |
| `payload_safe` | `True` |

`object_id` is not a capability: opening the notification authorizes the target
exactly as the destination view does. No task title, project name, priority,
comment excerpt, assignee name or `Activity.metadata` is stored in a new
notification, in any channel.

**(b) Legacy rows.** Rows written before this design contain internal text in
`title`/`body`. They are neither deleted nor rewritten with guessed content: the
migration adds `audience` (from the recipient's membership type at migration
time) and `payload_safe = False`, and the renderer applies one rule:

- if the recipient currently resolves `can(...)` for the referenced object, the
  stored text may be shown — they can already read that text at the source;
- otherwise the notification renders as "You have an earlier notification that
  is no longer available", with no title, body, project name or actor, and the
  link is not followed.

`payload_safe` is stored rather than computed in the template because the answer
depends on the row, not on the view, and a template condition is one `{% if %}`
away from showing the text.

**(c) Delivery channels.**

| Channel | Content | Recall |
|---|---|---|
| In-app inbox | Rendered per request through (a)/(b) | Full: the next render reflects the current decision |
| Web Push | Built at send time from the generic template only | None; the payload lives on the device |
| Telegram | Generic template only | Partial: a bot may `editMessageText`/`deleteMessage` inside the provider's window, but the message also exists on the user's device and in the provider's history |
| WhatsApp | Generic template only | None; template messages cannot be recalled |

**Limitation, stated plainly: content already delivered to a device or to an
external messaging provider cannot be revoked, edited, or guaranteed deleted.**
The control is therefore preventive — outbound payloads never carry internal
content — not corrective. This is also why §10.1 refuses internal event types for
external recipients: a downgraded membership must not receive future internal
payloads at all.

**(d) After an unpublish.** Unpublishing changes the object, not the
notification. Opening a notification for an unpublished task re-checks
visibility (§10.1) and lands on the inbox message; the stored row keeps its text
but is rendered through (b). A client-visible notification must never display a
`client_title` taken from its payload, because (a) is what removed it: the title
is resolved from the task at render time, under current authorization, and is
absent entirely once the task is unpublished.

**(e) Subscriptions during a membership-type transition.**
`NotificationPreference` is the only consent record the application has: an
explicit row disables a channel for an event type, and absence of a row means
enabled (`apps/notifications/models.py`). The transition therefore changes
preferences, not transport records:

- **Internal → external:** the service writes `enabled=False` preference rows for
  every internal event type on every channel, in the same transaction as the
  type change. It deletes nothing. `PushSubscription`, `TelegramLink` and
  `WhatsAppLink` rows stay as they are — a browser endpoint or a verified chat
  id is a transport identity, the same for client-safe events, and carries no
  authorization. `notify()` already refuses internal event types to an external
  recipient (§10.1), so the preference rows are a second, consent-shaped layer,
  not the only one.
- **External → internal:** the service **does not** re-enable anything, does not
  recreate a deleted subscription, and does not read historical preference
  state. The opt-outs written by the conversion remain until the user changes
  them in notification preferences. Silent restoration is rejected: a channel the
  user deliberately turned off (or that was turned off on their behalf when they
  became a client) must not start delivering again because their membership
  type changed.
- **Already-delivered messages are unaffected.** Revoking a subscription stops
  future delivery only; it cannot recall a Web Push, Telegram or WhatsApp
  message that already left the application (c).

**(f) In scope and out of scope for notification delivery.**

| In scope (Phases 5 and 7) | Out of scope (unchanged) |
|---|---|
| `audience`, `object_type`, `object_id`, `payload_safe` fields and their migration | The transactional outbox and `NotificationDelivery` rows |
| Generic titles/bodies built by `payloads.py`; no object text in any channel | `dispatch_notifications`, batching, retry/backoff, `NOTIFICATION_MAX_ATTEMPTS` |
| `notify()` audience guard and `CLIENT_SAFE_EVENTS` | Provider adapters, credentials, webhook protocols, delivery receipts |
| Render-time access check for inbox, API list and `open_notification` | Channel set and availability rules; no new channel |
| Legacy-row `payload_safe=False` handling | A queue, broker, Celery or any new delivery infrastructure |
| Disabled preference rows written by a membership-type transition | Notification deletion or rewriting as a revocation mechanism |

**DECISION.** The access-control work changes *what* may be delivered and *what
may be rendered*, never *how* it travels. This is why §1.2 rules out transport
changes while §10.1–10.2 impose content and authorization requirements; the two
statements describe different layers, not contradictory scopes.

---

## 11. Publishing workflow

### 11.1 Publish

`publish_task(task, actor, client_title, client_summary="")` in
`apps/tasks/services.py`, called only from views/APIs:

```
@transaction.atomic
def publish_task(...):
    locked = Task.objects.select_for_update().select_related("project").get(pk=task.pk)
    assert_tenant(actor, locked.organization)
    require_permission(actor, "visibility.publish", project=locked.project)
    if locked.project.status in CLOSED_PROJECT_STATUSES and ...:  # see OPEN-3
        ...
    if not client_title.strip():
        raise ValidationError("A client title is required to publish.")
    locked.visibility = "client"
    locked.published_at = timezone.now()
    locked.published_by = actor
    locked.client_title = client_title.strip()
    locked.client_summary = client_summary
    locked.save(update_fields=[...])
    record_activity(verb=ActivityVerb.PUBLISHED,
                    summary=f"{actor.display_name} published “{client_title}”",
                    is_client_visible=True,
                    client_summary=f"Published to the client",
                    metadata={"task_id": str(locked.pk)})   # internal only
```

- `client_title` is mandatory and is **not** copied from the internal title. The
  publisher writes what the client may see. No defaulting, no "if empty use
  title" fallback.
- The transaction is the service's; views add nothing.
- The `Activity` row is the publication audit record.

### 11.2 Unpublish

`unpublish_task(task, actor, reason="")` requires `visibility.unpublish` on the
project, sets `visibility="internal"`, `published_at=None`,
`published_by=None`, keeps `client_title`/`client_summary` as a draft so
republishing does not lose the text, and writes a `PUBLISHED`/`UNPUBLISHED`
activity row with actor, timestamp and reason. Clients lose access on their next
request. **No** notification is deleted.

### 11.3 Questions the brief requires answered

| Question | Answer |
|---|---|
| Who can publish? | Holder of `visibility.publish` at the task's project scope — a customized lead role, or a dedicated publisher role — plus `owner`/`admin` of the organization, whose role includes it. **Not** the default `project_lead`, not contributors, not authors, not editors, not commenters as such (§7.2). |
| Who can unpublish? | Holder of `visibility.unpublish` at project scope, or `owner`/`admin`. Independent of `visibility.publish`: a role may hold either alone, and the default project lead holds neither. |
| Publisher loses the permission | Existing publications stay published. A permission is a capability to act, not a continuous warrant over past actions. Revocation is an owner/admin decision and is itself an audited unpublish. **OPEN-4** records the stricter alternative. |
| Project membership deactivated | Next request: deny. Published content remains in the database and visible to internal users. |
| Task unpublished | Client 404 on detail, absent from client lists and aggregates; notification links fall back to the inbox with a message. |
| Already-created notifications | Retained; never rewritten or deleted. `open_notification` re-checks access. |
| Independently stored client summaries? | Yes — `client_title` and `client_summary` on `Task`, `client_summary` on `Activity`. Requirement 2.6 forbids exposing internal text, so a projection is mandatory. |
| Published task edited internally | Internal fields change; the client projection does not. Republishing (which overwrites the projection) is a separate authorized action. This is the property that makes internal editing safe. |
| Publication history | `Activity` rows (`published`, `unpublished` verbs) are the audit record for the first implementation. A dedicated `TaskPublication` entity is **not** introduced: it would duplicate current state, add a join on every client read, and require a second lifecycle. Revisit only if publication needs its own comments, approvals, or scheduled release — **OPEN-5**. |

### 11.4 What publishing must never do

- Change `Task.description` or `Task.title`.
- Publish a `Comment` implicitly.
- Copy `Activity.metadata` into any client field.
- Notify external users with internal event text.
- Run outside a transaction or outside `apps/tasks/services.py`.

---

## 12. Authorization evaluation algorithm (normative)

One entry point, one context, eight steps. `apps/organizations/permissions.py`
exposes:

```
has_permission(user, code, organization, *, project=None, team=None, obj=None)
```

called by views, DRF permission classes, template-context builders and services.
Nothing else answers an authorization question, and nothing outside this module
reads a role key.

The call performs these steps in order and returns `False` at the first failure:

1. **Identity.** `user.is_authenticated and user.is_active`; otherwise deny.
2. **Active Organization membership.** Load the active `Membership(user,
   organization)` with `select_related("organization_role")`. Missing, inactive,
   or a session `authorization_version` mismatch ⇒ deny. An external membership is
   not rejected here; it is confined by steps 3 and 6.
3. **Internal-only capabilities.** If `code` is in `INTERNAL_ONLY_PERMISSIONS`
   (all `organization.*` and `team.*` codes, plus `project.manage_*`,
   `task.assign`, `report.*`, `visibility.*`) and `membership_type ==
   "external"` ⇒ deny.
4. **Tenant.** The object's `organization_id` must equal `organization.pk`,
   which came from the middleware and never from a body or query parameter.
   Mismatch ⇒ deny (404 at the object layer).
5. **Admission.** `ADMITTED(project)` / `ADMITTED(team)` (§8.1): an active
   membership row in that scope, or the matching `organization.access_all_*`
   grant. Failure ⇒ deny, regardless of permissions.
6. **Permission.** `code in ORG_PERMS`, or `code in PROJECT_PERMS(scope)` /
   `TEAM_PERMS(scope)`, with every role validated (scope match, organization
   match, `is_active`, and — for external members — the
   `EXTERNAL_PERMISSION_ALLOWLIST`). Failure ⇒ deny.
7. **Object visibility.** For a Task, Comment, Activity or client projection
   apply §8.3 and §10. A permission never overrides the audience filter, and the
   audience filter never grants a permission.
8. **Deny by default.** An unknown code, unknown scope, missing context object or
   any exception inside a policy returns `False`. There is no permissive
   fallback and no exception swallowing.

```
resolve(U, O):                                    # per request only
    M = active membership (U, O)                  # 1 query with organization_role
    if M is None or not O.is_active: return None
    if session.authorization_version != M.authorization_version: return None
    org_perms = set() if M.membership_type == "external" else perms(M.organization_role)
    return Context(U=U, O=O, M=M, org_perms=org_perms,
                   project_cache={}, team_cache={})

admitted(ctx, scope):
    if scope is a Project:
        return active ProjectMembership(scope, ctx.U).exists() \
               or "organization.access_all_projects" in ctx.org_perms
    if scope is a Team:
        return active TeamMembership(scope, ctx.U).exists() \
               or "organization.access_all_teams" in ctx.org_perms

project_perms(ctx, P):
    if P.pk in ctx.project_cache: return cached
    if P.organization_id != ctx.O.pk: return EMPTY        # tenant boundary
    if not ctx.M.is_active or not admitted(ctx, P): return EMPTY
    perms = set()
    for pm in active ProjectMembership(P, ctx.U).select_related("role"):
        perms |= role_perms(pm.role)                      # scope + organization + is_active
    ctx.project_cache[P.pk] = perms
    return perms

team_perms(ctx, T):
    if ctx.M.membership_type == "external": return EMPTY  # requirement 2.2
    if T.organization_id != ctx.O.pk: return EMPTY
    if not admitted(ctx, T): return EMPTY
    ... active TeamMembership rows ...

can(ctx, code, *, project=None, team=None, obj=None):
    perm = CATALOG[code]
    if perm.scope == "organization":
        return perm in ctx.org_perms
    if perm.scope == "project":
        return perm in ctx.org_perms or perm in project_perms(ctx, project)
    if perm.scope == "team":
        return perm in ctx.org_perms or perm in team_perms(ctx, team)
```

Complexity: one membership query per request, one role-permission join, at most
one admission query and one role query per distinct project/team touched.
`RolePermission` is tiny (tens of rows per role); the join is cached in the
request context object, which lives exactly as long as the request. This
satisfies "no stale caches" trivially: there is nothing to invalidate.

**DECISION — QuerySet filters, not Python post-filtering.** List endpoints must
never load rows and discard them:

```
Task.objects.visible_to(actor, organization=O)     # replaces the dead method
    .filter(project__team_links__team__memberships__user=actor, ...)
```

The filter is built from the same primitives as `can()`, in
`apps/access/policies.py`, and every list view/ViewSet/dashboard aggregate calls
it. Detail views use an object-level check that raises `Http404`, so existence
is not confirmed to a non-member.

---

## 13. Service boundaries and module responsibilities

### 13.1 New module `apps/access`

| File | Responsibility | May import |
|---|---|---|
| `catalog.py` | `PermissionCode` constants, catalog metadata, `EXTERNAL_PERMISSION_ALLOWLIST`, `INTERNAL_ONLY_PERMISSIONS` | stdlib only |
| `models.py` | `Role`, `Permission`, `RolePermission`, `RoleQuerySet` | `apps.core` only |
| `services.py` | role CRUD, permission-set validation, anti-escalation rule | `apps.access.models`, lazy `apps.organizations` |
| `policies.py` | `visible_to` QuerySets for Task/Comment/Activity; object predicates | models via lazy import |

`apps/access` must not import `apps.organizations` at module import time, or the
mutual FK becomes an import cycle as well. `Role.organization` is declared with
the string `"organizations.Organization"`, and every function that needs an
Organization imports it inside the function — the pattern already used for
cross-app validation (`apps/teams/models.py:79-84`).

**DECISION — the migration *history* is staged even though the *model* is not.**
`access` and `organizations` reference each other, so a single
`CreateModel(Role, organization=FK(Organization))` cannot be the first migration
of either app. The final models keep ordinary FKs; only the order in which their
migrations are authored is split (§1.3 of the migration plan). No application
code is aware of the staging.

### 13.2 Existing modules

| Module | Change |
|---|---|
| `apps.organizations.permissions` | Becomes the resolver and `@permission_required` decorator; `role_required`/`ROLE_RANK` deprecated then removed. |
| `apps.organizations.services` | Membership writes validate role scope/type and organization ownership; `remove_member` deactivates project/team assignments; `convert_membership_type` is the only writer of `membership_type`; it requires an explicitly supplied organization role for external → internal, forbids one for internal → external, and writes the `MembershipTransition` row (§9.5). |
| `apps.projects.services` (new) | `create_project`, `update_project`, `add_project_member`, `connect_team`, `disconnect_team` — currently project writes live in views (`apps/projects/views.py:48-125`), which violates the "business rules in services" constraint. |
| `apps.tasks.services` | `create_task`/`update_task`/`assign_task` gain team + visibility validation and `publish_task`/`unpublish_task`. |
| `apps.teams.services` (new) | membership add/remove with task-assignment checks. |
| `apps.api.permissions` | `HasPermission(code, scope)` replaces `IsOrganizationAdmin` comparisons. |
| `apps.notifications.events` | `notify()` refuses external recipients for internal events and builds payloads from the generic templates only. |
| `apps.notifications.payloads` (new) | One function per event type returning a reference-only payload (§10.2a); the single place where an outbound body may be composed. |
| `apps.dashboard.views` | Aggregates call the visibility QuerySet, not `organization=` alone. |

**DECISION — views keep no business rules.** The existing task/ticket edit
services (`apps/tasks/services.py:168`, `apps/tickets/services.py`) already
establish the pattern; projects and teams are brought in line because the new
invariants (team connection, external assignment) would otherwise be duplicated
in HTML and API.

---

## 14. Tenant isolation and security considerations

1. **Tenant source of truth.** Organization comes from
   `CurrentOrganizationMiddleware`, which re-validates the session id against
   active memberships on every request (`apps/organizations/middleware.py:26-62`).
   The new resolver does not add a second source and never accepts an
   organization id from a body or query string.
2. **Two-key scoping.** Every object query filters on the organization *and*
   the object's project/team scope; `get_object_or_404` keeps 404 semantics
   (`apps/tasks/views.py:81-86`, `apps/projects/views.py:68-72`).
3. **Custom-role confinement.** Two partial unique constraints plus a
   `role.organization_id ∈ {None, membership.organization_id}` re-check on every
   resolution. A cross-tenant role assignment is rejected at write time and
   denied at read time.
4. **No privilege escalation through role authoring.** Rule 3 in §7.4 (grantor
   must hold every granted permission), the reach rule (§5.4), and the
   admission gate (§8.1): a role cannot grant itself admission, because
   `ADMITTED` is a membership row or an `access_all_*` grant that the author must
   already hold.
5. **No stale permissions.** No permission cache outside the request. Removing a
   membership, deactivating a role, or unpublishing content is effective on the
   next request. This is a hard requirement: the session-stored organization id
   is the only persisted state, and it is re-validated.
6. **Defence in depth for external users.** Middleware marks external
   memberships; `organization_required` refuses internal views for them; the
   audience filter applies independently; serializers start from an allowlist.
   Three independent mechanisms, so one omission is not a leak.
7. **Publication is not a flag flip.** `visibility` and `published_at` are
   CHECK-constrained together; `client_title` is mandatory; the service is the
   only writer.
8. **Auditability.** Role create/update/deactivate, membership type changes,
   membership removal, task publish/unpublish, and team reassignment all write
   `Activity` rows in the same transaction as the state change.
9. **Transactionality.** Membership, assignment, publication, and reassignment
   services use `@transaction.atomic` and `select_for_update` on the row whose
   invariants are being checked, matching the existing convention in
   `apps/tasks/services.py:90-100`.
10. **No new infrastructure.** Roles and permissions are two tables in the
    existing PostgreSQL database.
11. **Notification content, not transport, is in scope.** The inbox and Django
    admin are the two surfaces most likely to leak after the model changes; both
    have explicit requirements (§10.1, audit AC-13). The outbox, dispatcher,
    providers and channel set are untouched (§10.2f).
12. **Notification content is never authorization.** A new notification stores
    references and generic text only; a legacy row is rendered through the
    current access decision (§10.2). Outbound push and messaging payloads never
    contain object text, because they cannot be recalled.
13. **Type transitions are authorized, atomic and audited.** `membership_type`
    has one writer. Converting to external revokes project and team assignments
    and clears the organization role; converting to internal requires an
    explicitly supplied, validated organization role and restores nothing. Both
    bump `authorization_version` and record a `MembershipTransition` (§9.5).

### 14.1 Threat model additions

| Threat | Control |
|---|---|
| Organization admin of A requests a task in B by UUID | Tenant filter before permission lookup → 404 |
| External client requests an unpublished task by UUID | Audience filter in the detail queryset → 404 |
| Client guesses a `client_title` id from another project | Project assignment check |
| Admin crafts a role granting themselves `organization.transfer_ownership` | Ownership is owner-only and not grantable by role authoring |
| Member edits `visibility` via `PATCH` | Not a writable serializer field; publish is a dedicated action |
| Stale session after removal | Middleware re-validation, no cached permission set |
| Unpublish while a client page is open | Next request re-checks; no client-side cache is authoritative |
| Permission held without admission (no membership row) | Admission gate runs before the permission check (§8.1, §12 step 5) |
| `role.key == "admin"` reintroduced as a shortcut | Forbidden by §5.4/§7.4/§12; a test asserts a custom role with the same rows behaves identically to the system role |
| Internal membership converted to external with an old session open | `authorization_version` in the session plus per-request re-resolution (§9.5) |
| Notification payload replayed after access is revoked | Render-time re-check; payloads contain no object content (§10.2a–b) |
| Internal text already delivered to a device or messaging provider | Cannot be recalled — preventive payload rules only (§10.2c), stated as a limitation |

---

## 15. Real scenarios

**S1 — Internal contributor.** Ana is `member` of Acme, `contributor` on
"Website". She sees Website tasks and the tasks of any project she is added to;
she cannot see "Payroll" (no `ProjectMembership`), cannot publish, cannot add
members, and cannot list Acme's members beyond `organization.view_members`.
Her organization role `member` grants no `project.view` or `task.view`, so
project access comes only from `ProjectMembership` or an administrative role.
*(This is the sharpest consequence of the design and is why Phase 6 is a
deliberate, tested narrowing.)*

**S2 — Publication is a granted capability.** Ben leads "Website". He assigns a
task to Cleo, who is a member of the team connected to Website, and can rename,
edit and transition it. He **cannot** publish: the default `project_lead` preset
holds no `visibility.publish` (§7.2). The organization owner either publishes
with her own `owner` role, or clones `project_lead` into a "Website publisher"
role and grants it to Ben. Either way the publisher writes
`client_title="Login page redesign"` and a summary; the internal title
"Refactor auth view, remove legacy session shim" never reaches the client, and
the `PUBLISHED` activity row records who published and when.

**S3 — Client observer.** Dana is an external member of Acme with `observer` on
"Website". She sees the published tasks of Website only, their client titles and
summaries, and client-visible comments. She cannot see that Ben is the lead, the
internal priority, the due date, the team roster, or the description. She
cannot open tickets, and `/dashboard/` redirects her to the client view.

**S4 — Revocation.** Dana's `ProjectMembership` is deactivated. Her next request
404s; her inbox still lists past notifications, and clicking one lands in the
inbox with "that content is no longer available to you".

**S5 — Team lead boundary.** Eli is `manager` of "Platform". He can add and
remove Platform members. He is not a member of "Website", so he sees no Website
task even though he is an Acme member. He cannot edit team metadata for a team
in another organization even by UUID.

**S6 — Organization admin.** Farah is `admin` of Acme. She can open any Acme
project, including ones she is not assigned to, because the `admin` role holds
`organization.access_all_projects` (admission) **and** `project.view`/`task.view`
(action) at organization reach — either half alone would not be enough. She
cannot open a project in Globex. She can publish because the same role holds
`visibility.publish`; a custom administrative role that omits it, or omits
`access_all_projects`, removes the capability without any code change.

**S7 — Assignee leaves the team.** Gus is assigned task T in team Platform. The
Platform manager removes him. The removal is refused while T is open and
assigned to him, with a message naming T and offering reassignment; the manager
reassigns to Hana, then removes Gus.

**S8 — Legacy task with no team.** A task created before Phase 4 has
`team=NULL`. It appears in the reconciliation report owned by its project lead,
who assigns the responsible team through a dedicated form; the assignment is
recorded as activity. No automatic assignment happens.

**S9 — Client conversion.** Acme's owner converts Dana, an internal contractor,
to an external membership. The service deactivates her two project memberships
and her team membership, clears `organization_role`, bumps
`authorization_version`, writes the `MembershipTransition` row with the affected
ids and a reason, and disables her internal-event notification preferences (her
push endpoint and messaging links are kept, §10.2e). Dana's next
click is signed out for Acme; after signing in she gets the client project
picker for the projects the owner explicitly re-granted, and sees only published
tasks. Her inbox renders earlier internal notifications through the access
re-check, so they show no title or body. Nothing was silently preserved: her
`project_contributor` role is gone, not carried over.

**S10 — Notification outlives publication.** Ben publishes task T. A Web Push
goes out containing only the generic body. The client opens the app later; T was
unpublished in the meantime. The inbox row renders through §10.2(b), the detail
link resolves through the same policy as `tasks:detail` and lands on the inbox
message, and nothing about T's content — not the client title either — is shown.
The already-delivered push message on the device said nothing that needed
recalling.

---

## 16. Open decisions

**OPEN-2 was resolved in document revision 2.** §7.2 no longer grants
`visibility.publish`/`visibility.unpublish` to the default `project_lead`; the
numbering is kept only so that earlier references do not dangle, and nothing
blocks the role seed migration on it any more.

- **OPEN-1 — Do tickets become project-scoped?** Tickets currently have an
  organization and no project (`apps/tickets/models.py:76-120`). The design
  leaves them organization-scoped and inaccessible to external members. Making
  them project-scoped would let clients file tickets, which the requirements do
  not ask for. *Blocks:* nothing in the core plan; it only decides whether
  `ticket.*` enters the catalog.
- **OPEN-3 — Publishing inside a completed/archived project.** Phase 21 of the
  roadmap made closed projects read-only-in-place. Publishing is a client
  visibility change, not content creation; the recommendation is to **permit**
  it (so a completed project can be shown to a client) but to record a
  `project.status` note in the audit row. *Blocks:* one branch in
  `publish_task`.
- **OPEN-4 — Retroactive unpublish when the publisher loses permission.**
  §11.3 keeps publications. The alternative is an automatic unpublish on role
  change, which would let an administrator silently retract client content.
  *Blocks:* nothing; the decision is recorded here.
- **OPEN-5 — Dedicated publication entity.** Deferred; `Activity` is sufficient
  for the first implementation. Revisit if publication needs approval steps.
- **OPEN-6 — Composite foreign key for `Task(project, organization)`.** Django
  6.1 may allow a composite FK to a `UniqueConstraint`, which would move the
  same-organization invariant into PostgreSQL. Requires a spike on the exact
  Django version before committing; until then the invariant is
  service-enforced. *Blocks:* whether Phase 4 adds a DB constraint or only a
  consistency check.

None of these blocks starting the migration plan; OPEN-3 must be answered before
Phase 7 (the publish service). OPEN-2 no longer needs an answer: the default
project lead cannot publish, and organizations extend that by cloning the role
(§7.2).
