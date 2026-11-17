# Access control design

**Status:** design only — nothing in this document is implemented.
**Audited revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2` (2026-11-17).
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
- No changes to authentication, session lifetime, throttling, email
  verification, or notification delivery in this phase.

---

## 2. Approved product decisions (verbatim requirements)

**REQUIREMENT.** Each organization defines its own custom Roles; roles contain
only known system Permissions; the permission catalog is application-owned;
system and custom roles are distinguishable; a custom role from one
organization is never usable in another.

**REQUIREMENT.** Clients use the existing `User` identity. A client is an
external Organization Membership holding a project-scoped `Observer` role.
External membership grants no ordinary internal organization permissions.
Observer access is limited to explicitly authorized Project Memberships, is
read-only, and sees only Tasks explicitly published for client visibility.
Observer must not gain access via Organization Admin inheritance or internal
Team Membership.

**REQUIREMENT.** A Project may contain multiple Teams; every Task has exactly
one responsible Team; an assignee must be an active member of that Team; the
Team must belong to the same Organization as the Project and be connected to
that Project; a Task is never assigned to an unrelated Team.

**REQUIREMENT.** Organization Owner and Admin have administrative access to all
Projects of their own Organization, bounded by the tenant. External memberships
and Observers never inherit that access. Ordinary organization members do not
automatically get access to every project.

**REQUIREMENT.** Publishing requires the dedicated permission
`visibility.publish`; unpublishing requires `visibility.unpublish`. Authorship,
task editing, and commenting confer neither. Publishing is a controlled service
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
| **Observer** | System, project-scoped role: read-only. Its effective reach depends on membership type (see §9). |

---

## 4. Conceptual architecture (DECISION)

Six separate concepts, deliberately not collapsed into a rank:

```
Role ──< RolePermission >── Permission
 │                              │
 │ scope_type                   │ applies at scope
 ▼                              ▼
Membership (Organization)   ProjectMembership   TeamMembership
   membership_type             role FK              role FK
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
    Membership }o--|| Role : "organization role"
    Membership ||--o{ ProjectMembership : "implies (internal only)"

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
        uuid role FK
        string membership_type
        bool is_active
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
`Membership.role.scope_type` must be `organization`; `ProjectMembership.role`
must be `project`; `TeamMembership.role` must be `team`. This single rule is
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

This is what makes an organization-scoped `admin` role able to grant
`project.view` **across every project of that organization** while still being
unable to reach another tenant, and it is what stops a project role from
carrying `organization.manage`. A team role can grant only team permissions. The
rule is enforced in `RolePermission.clean()` and in
`apps/access/services.py`; it is cross-table and therefore not a `CHECK`
constraint. Requirement 2.4 (admin reaches all projects) and 2.6 (publishing is
a distinct capability) are both expressed as *rows in the admin role's
permission set*, not as a hidden bypass — which is the property that makes the
matrix in §7 readable.

The narrower reading — a role may grant only permissions of exactly its own
scope — was rejected: it makes organization-level administration inexpressible
without a separate bypass constant, and that constant is precisely the kind of
implicit inheritance requirement 4 forbids.

### 5.5 `Membership` (Organization)

Adds `membership_type` (`internal` | `external`, default `internal`) and
replaces `role CharField` with `role FK → Role`. `is_active` stays.

Invariants:

- `role.scope_type == "organization"`; `role.organization_id` is `NULL` or the
  membership's organization.
- `membership_type=external` ⇒ `role.key == "observer"` is **not** required
  (an organization may define a different external preset later), but an
  external membership may not hold a role that is organization-scoped and
  contains any permission outside the external allowlist
  (`project.view`, `task.view`, `comment.view`). Enforced in the service; see
  §9.3.
- `UniqueConstraint(organization, user)` is unchanged. **Consequence:** a user
  cannot be an external member of one organization and an internal member of the
  same organization under different rows. This resolves the ambiguity in
  requirement §4 of the brief; see §8.4.

**DECISION — keep `Membership` in `apps/organizations`.** Moving it to a new app
would be a destructive rename with no product value.

### 5.6 `ProjectMembership`

Keeps `project`, `user`, and the `(project, user)` unique constraint. Replaces
`role CharField` with a project-scoped `role` FK, and adds `is_active` so
revocation is auditable and reversible without deleting the row.

**REQUIREMENT.** A `ProjectMembership` is only meaningful when the user has an
active **internal** organization membership. External users get project access
through `ProjectMembership` too (requirement 2.2 says Observer is limited to
explicitly authorized Project Memberships), so the check is *membership is
active*, not *membership is internal*; the external/internal difference is
enforced by the audience filter and the external permission allowlist, not by
denying the row.

**DECISION — `is_active` rather than `delete()`.** Deleting destroys the audit
trail and makes "was this access revoked or never granted?" unanswerable, which
is exactly what a client-access review needs.

### 5.7 `TeamMembership`

Keeps `team`, `user`, unique `(team, user)`. Replaces `role CharField` with a
team-scoped `role` FK and adds `is_active`.

**DECISION — `TeamMembership` for an external member is rejected in the
service.** Requirement 2.2: Observer must not gain access through internal Team
Membership. Rejecting the row (rather than ignoring it in the resolver) makes
the rule visible; the resolver *also* ignores team grants for external
memberships as defence in depth, so legacy rows are harmless.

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

The deliberately *unchosen* option: denormalizing "assignee is a team member"
onto `Task` as a boolean. It would go stale on every team change and turn a
membership edit into a task migration. Validation at assignment time plus a
periodic report is correct here.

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

`organization.manage_teams` / `manage_projects` exist because *creating* a
project or team is not an operation on an existing project/team, so there is no
project scope to check. They are organization-scoped by necessity.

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
| `project.view` | ● | ● | ● |
| `task.view` | ● | ● | ● |
| `comment.view` | ● | ● | ● |
| `activity.view` | ● | ● | ● |
| `team.view` | ● | ● | ● |
| `visibility.publish` | ● | ● | |
| `visibility.unpublish` | ● | ● | |

Permissions listed above `organization.*` are project- or team-scoped and are
granted at **organization reach** by this role (the §5.4 reach rule). That is
literally what "administrative access to all Projects of their Organization"
means, and it is visible in the matrix instead of living in a code constant.

`member` deliberately holds **no** project- or team-scoped permission. It keeps
only what organization navigation needs. This is the change that makes
"ordinary members do not automatically gain access to every project" true:
project work is granted per project (§7.2), and a plain member with no
`ProjectMembership` sees no project at all. `team.view` is likewise absent, so a
member sees a team only through a `TeamMembership` (or as an admin).

**Conflict resolved explicitly.** Requirement 2.4 says admins manage all
projects in their organization; requirement 2.6 says publishing needs a
dedicated permission and authors do not get it implicitly. If administrative
access were an implicit "allow everything" bypass, admins would publish without
holding `visibility.publish`. **DECISION:** there is no implicit bypass at all —
the `owner` and `admin` system roles grant every administrative permission *and*
`visibility.publish`/`visibility.unpublish` explicitly, as role rows (the table
above). The capability is therefore real for admins, visible in the role matrix,
and removable from a custom administrative role.

### 7.2 Project scope

| Permission | lead | contributor | observer |
|---|:--:|:--:|:--:|
| `project.view` | ● | ● | ● |
| `project.view_members` | ● | ● | ● |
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
| `visibility.publish` | ● | | |
| `visibility.unpublish` | ● | | |

`observer` is read-only by construction: it holds exactly the four `*.view`
permissions plus `project.view_members`. It cannot create, edit, assign,
transition, comment, or publish, at any membership type.

**DECISION — `project_lead` may publish, `project_contributor` may not.** The
requirement forbids publishing as an *implication* of authorship or editing; it
does not forbid a role from holding the capability. A lead is accountable for
the project's client relationship, so the preset includes it, and an
organization that disagrees can remove `visibility.publish` from a custom lead
role. **OPEN-2** (below) records the alternative.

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

**DECISION — system roles are not editable.** `is_system=True` roles reject
update/deactivate in the service; an organization customizes by cloning into a
custom role. Changing a system role's permission set would silently change the
meaning of every existing membership.

---

## 8. Scope resolution

### 8.1 Effective permission sets

For a request in organization `O`, with user `U` and an active `Membership M`:

```
ORG_PERMS         = permissions(M.role)      if M.membership_type == internal else EMPTY
PROJECT_PERMS(P)  = union of permissions(PM.role) for active ProjectMembership rows (P, U)
TEAM_PERMS(T)     = union of permissions(TM.role) for active TeamMembership rows (T, U)
                    (EMPTY when M.membership_type == external)
```

There is **no separate administrative bypass constant**. The organization role
is the reach: an `admin` or `owner` role contains the administrative project and
team permissions (§7.1), so `ORG_PERMS` already answers "admin of every project"
for that organization. Two consequences follow, and both are intended:

- The admin's reach is a set of **rows** in a role, reviewable in the UI, not a
  hard-coded `if role == admin` branch buried in the resolver.
- An external membership has empty `ORG_PERMS`, so it cannot inherit that reach
  even if somebody assigns it an organization-scoped role by mistake.

Evaluation:

```
has_permission(U, O, code, scope_object=None):
    if not U.is_authenticated or not U.is_active: deny
    if M is None or not M.is_active or not O.is_active: deny
    if code.scope_type == "organization":
        return M.membership_type == internal and code in ORG_PERMS
    if code.scope_type == "project":
        return code in ORG_PERMS or code in PROJECT_PERMS(scope_object)
    if code.scope_type == "team":
        return code in ORG_PERMS or code in TEAM_PERMS(scope_object)
```

Notes that matter:

- Requirement 2.4 is bounded to the own organization by step 2 and by the
  project's `organization_id` check inside `PROJECT_PERMS`; nothing here reaches
  another tenant.
- `ORG_PERMS` is empty for an external membership, and `TEAM_PERMS` refuses
  external memberships. Both are explicit, not a side effect of role choice.
- There is **no inheritance** from an organization role to a project role in the
  sense of project rows: a plain `member` holds no project permission and gets
  none from `Membership`. Project capability comes from `ProjectMembership`; an
  administrator's organization-wide capability comes from permissions written on
  the organization role. Neither is derived from the other.
- `visibility.publish` is in `ORG_PERMS` for `owner`/`admin` only because §7.1
  lists it there. Remove it from a custom administrative role and that
  organization's administrators cannot publish — the requirement 2.6 control
  keeps working for administrators too.

### 8.2 Precedence

Ordered, first match wins:

1. **Identity** — unauthenticated, inactive user → deny.
2. **Tenant** — no active membership in the owning organization, or inactive
   organization → deny (404 at the object layer; never a cross-tenant 403 that
   confirms existence).
3. **External audience** — `membership_type=external` ⇒ the object must be
   client-published, regardless of any permission the role holds.
4. **Explicit permission** — the resolved set for the object's scope.
5. **Organization reach** — permissions written on the organization role, which
   for `owner`/`admin` include the administrative project and team set.
6. **Otherwise deny.**

There is no step where a stronger role in one scope weakens a restriction in
another. In particular, an internal administrative membership in project A does
not make an external-restricted project B readable: step 3 is evaluated per
membership actually used for the object.

### 8.3 Visibility gate (applies on top of permissions)

```
task_visible(U, M, task):
    if M.membership_type == external:
        return (task.visibility == "client"
                and task.published_at is not None
                and project_membership_active(U, task.project))
    if M.role in {owner, admin}:                       # requirement 2.4
        return task.visibility in {internal, project, client}
    if M.membership_type == internal:
        return task.visibility in {"internal", "project"} or task.published_at
    deny
```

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
| Observer in project A, contributor in project B, same organization | Permitted: `ProjectMembership` rows are independent. In A the user sees only published-client tasks (if external) or all internal tasks read-only (if internal); in B they act as contributor. |
| External member of org A and internal member of org B | Permitted. `Membership` is per organization; nothing is global. |
| External and internal in the **same** organization | Not representable: `UniqueConstraint(organization, user)` permits one row. The user is external or internal for that tenant, never both. This is the resolution the brief asked for, and it is a constraint that already exists (`apps/organizations/models.py:118-127`). |
| Organization membership deactivated, project/team rows remain | Deny everything: step 2 precedes every project/team lookup. Rows are retained for audit and reactivation but grant nothing while `is_active=False`. |
| Role deactivated while users hold it | Existing assignments keep their current permission set? **DECISION: no.** A deactivated role resolves to an empty permission set immediately; affected users see a read-only/denied state rather than a silently shrinking role. Deactivation is blocked if it would leave an organization with no owner-equivalent; the service reports affected membership counts before saving. |
| User removed from a team but still assigned its tasks | The task remains visible to project members; the *assignee* violates the team-membership invariant. `remove_team_member` must run a check and refuse, or offer reassignment, when the user has open tasks in that team (§11.3). |

**DECISION — no role ranking anywhere in the new resolver.** The table above is
the reason: "highest role wins" cannot answer any row correctly.

---

## 9. Organization Admin and Observer behaviour

### 9.1 Owner and Admin

- Hold `organization.manage_projects`, so they can create projects.
- Hold every project and team permission listed in §7.1 at organization reach,
  so they manage all projects of their own organization.
- Hold `visibility.publish`/`visibility.unpublish` as rows in that role; if a
  custom administrative role omits them, those administrators cannot publish.
- Are still subject to tenant checks: the resolver loads the organization from
  the request's validated membership, never from a submitted id.
- Never gain anything in another organization: organization reach is consulted
  only after the tenant check, using the membership for the object's
  organization.

### 9.2 Internal Observer

An internal member holding the `observer` project role can read the project and
its internal tasks, comments, and activity, and can do nothing else. The audience
filter does not apply, because the membership is internal.

### 9.3 External Observer

**REQUIREMENT** and **DECISION** mechanics:

- `Membership.membership_type = external`; role `observer` (or a custom external
  role whose permission set ⊆ `{project.view, project.view_members, task.view,
  comment.view, activity.view}`). The allowlist is a service constant,
  `EXTERNAL_PERMISSION_ALLOWLIST`.
- Must have an active `ProjectMembership` for the project. Being an organization
  member, a team member, or an assignee grants nothing.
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
- Cannot publish or unpublish (no `visibility.*` in the allowlist).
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
- **DECISION:** external members are never recipients of internal event types.
  `notify()` refuses a recipient whose organization membership is external
  unless the event type is in `CLIENT_SAFE_EVENTS` (initially: none). Publishing
  does not fan out notifications in the first implementation; a client-visible
  event type is added only when a client-facing notification design exists.
- `open_notification` must re-check object access after the redirect target is
  parsed, because a notification can outlive access. Today it checks only that
  the *organization* still has an active membership
  (`apps/notifications/views.py:100-118`). Required change: resolve the target
  object through the same policy the view uses; on failure, show an
  informational message and stay in the inbox. Do not delete delivered
  notifications when content is unpublished — the recipient may already have
  read them, and deletion destroys the audit trail.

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
| Who can publish? | Holder of `visibility.publish` at the task's project scope, or an organization `owner`/`admin` (whose system role includes it). Not authors, not editors, not commenters as such. |
| Who can unpublish? | Holder of `visibility.unpublish` at project scope, or owner/admin. Also granted to the project lead preset. |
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

```
resolve(U, O):                                    # cached for this request only
    M = active membership (U, O)                  # 1 query with role + org
    if M is None or not O.is_active: return None
    org_perms = set() if M.membership_type == "external" else perms(M.role)
    return Context(U=U, O=O, M=M, org_perms=org_perms,
                   project_cache={}, team_cache={})

project_perms(ctx, P):
    if P.pk in ctx.project_cache: return cached
    if P.organization_id != ctx.O.pk: return EMPTY        # tenant boundary
    if not ctx.M.is_active: return EMPTY
    perms = set()
    for pm in active ProjectMembership(P, ctx.U).select_related("role"):
        perms |= role_perms(pm.role)                      # role.organization check + scope check
    ctx.project_cache[P.pk] = perms
    return perms

team_perms(ctx, T):
    if ctx.M.membership_type == "external": return EMPTY  # requirement 2.2
    if T.organization_id != ctx.O.pk: return EMPTY
    ... active TeamMembership rows ...

can(ctx, code, *, project=None, team=None):
    perm = CATALOG[code]
    if perm.scope == "organization":
        return perm in ctx.org_perms
    if perm.scope == "project":
        return perm in ctx.org_perms or perm in project_perms(ctx, project)
    if perm.scope == "team":
        return perm in ctx.org_perms or perm in team_perms(ctx, team)
```

Complexity: one membership query per request, one role-permission join, and at
most one query per distinct project/team touched. `RolePermission` is tiny
(tens of rows per role); the join is cached in the request context object, which
lives exactly as long as the request. This satisfies "no stale caches" trivially:
there is nothing to invalidate.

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
| `catalog.py` | `PermissionCode` constants, catalog metadata, `EXTERNAL_PERMISSION_ALLOWLIST` | stdlib only |
| `models.py` | `Role`, `Permission`, `RolePermission`, `RoleQuerySet` | `apps.core` only |
| `services.py` | role CRUD, permission-set validation, anti-escalation rule | `apps.access.models`, lazy `apps.organizations` |
| `policies.py` | `visible_to` QuerySets for Task/Comment/Activity; object predicates | models via lazy import |

`apps/access` must not import `apps.organizations` at module import time, or the
`organizations → access` FK becomes a cycle. Function-level imports only, which
is the pattern already used for cross-app validation
(`apps/teams/models.py:79-84`).

### 13.2 Existing modules

| Module | Change |
|---|---|
| `apps.organizations.permissions` | Becomes the resolver and `@permission_required` decorator; `role_required`/`ROLE_RANK` deprecated then removed. |
| `apps.organizations.services` | Membership writes validate role scope/type and organization ownership; `remove_member` deactivates project/team assignments or reports them. |
| `apps.projects.services` (new) | `create_project`, `update_project`, `add_project_member`, `connect_team`, `disconnect_team` — currently project writes live in views (`apps/projects/views.py:48-125`), which violates the "business rules in services" constraint. |
| `apps.tasks.services` | `create_task`/`update_task`/`assign_task` gain team + visibility validation and `publish_task`/`unpublish_task`. |
| `apps.teams.services` (new) | membership add/remove with task-assignment checks. |
| `apps.api.permissions` | `HasPermission(code, scope)` replaces `IsOrganizationAdmin` comparisons. |
| `apps.notifications.events` | `notify()` refuses external recipients for internal events. |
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
   must hold every granted permission) plus `permission.scope_type ==
   role.scope_type`.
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
11. **Notifications and admin are in scope.** The inbox and Django admin are
    the two surfaces most likely to leak after the model changes; both have
    explicit requirements (§10.1, audit AC-13).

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

**S2 — Project lead publishes.** Ben leads "Website". He assigns a task to Cleo,
who is a member of the team connected to Website. He publishes it with
`client_title="Login page redesign"` and a summary; the internal title
"Refactor auth view, remove legacy session shim" never reaches the client. The
`PUBLISHED` activity row records Ben and the time.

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
`project.view`/`task.view` at organization reach. She cannot open a project in
Globex. She can publish because the same role holds `visibility.publish`; if her
organization used a custom administrative role lacking it, she could not.

**S7 — Assignee leaves the team.** Gus is assigned task T in team Platform. The
Platform manager removes him. The removal is refused while T is open and
assigned to him, with a message naming T and offering reassignment; the manager
reassigns to Hana, then removes Gus.

**S8 — Legacy task with no team.** A task created before Phase 4 has
`team=NULL`. It appears in the reconciliation report owned by its project lead,
who assigns the responsible team through a dedicated form; the assignment is
recorded as activity. No automatic assignment happens.

---

## 16. Open decisions

- **OPEN-1 — Do tickets become project-scoped?** Tickets currently have an
  organization and no project (`apps/tickets/models.py:76-120`). The design
  leaves them organization-scoped and inaccessible to external members. Making
  them project-scoped would let clients file tickets, which the requirements do
  not ask for. *Blocks:* nothing in the core plan; it only decides whether
  `ticket.*` enters the catalog.
- **OPEN-2 — Should `project_lead` publish by default?** §7.2 grants it. The
  stricter option is owner/admin only, with a `publisher` custom role. *Blocks:*
  the seed data in Phase 3; needs one product answer.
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

None of these blocks starting the migration plan; OPEN-2 must be answered before
Phase 1 (which seeds the system roles) and OPEN-3 before Phase 7 (the publish
service).
