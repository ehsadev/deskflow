# Access control design

**Status:** design only — nothing in this document is implemented.
**Document revision:** 13 — Phase 23.5.6 correction (requires the
single-organization helper to prove it is inside the membership transaction before
it registers anything, because Django's `transaction.on_commit` executes the
callback immediately, rather than raising, when autocommit is on outside an atomic
block: the contract adds an explicit `connection.in_atomic_block` guard on the same
database alias that writes the membership, raises the internal
`authorization_version_transaction_required` before registering or mutating
anything, and registers on that alias; four focused tests are added to the
migration plan (§9.5; migration plan §5.7). Revision 12 remains in force and is
summarized next.)

**Document revision 12** — Phase 23.5.5 correction (separates mutation of the
in-memory session object from persistence by `SessionMiddleware.process_response`,
and requires every single-organization entry to be validated inside the membership
transaction before commit and scheduled with `transaction.on_commit`, so an entry
can never be persisted for a membership that rolled back; defines a failing
callback and a lost session write as fail-closed with no silent repair; applies
the one contract to `Invitation.accept` and `create_organization`; and adds a
focused rollback regression to the migration plan (§9.5, §9.7)). Revision 11
remains in force and is summarized next.

**Document revision 11** — Phase 23.5.4 contract correction (makes `can()`
reject a missing or non-`Context` context, a `project`/`team` argument outside the
code's scope and an `obj` that is not a child of the supplied scope object, in
every case before `ctx.org_perms` is read, with direct regression scenarios
including an organization administrator supplying an object from another Team
(§12); restates refusal when the persisted inviter loses authority as the
normative implementation contract and leaves only a future organization-owned
invitation policy in OPEN-8 (§9.7, §16); and separates the membership commit from
the session write, which Django performs after the transaction, defining the
lost-write failure behaviour and requiring reauthentication instead of a repair
(§9.5). Revision 10 remains in force and is summarized next.)

**Document revision 10** — Phase 23.5.3 correction (states the `Comment` parent
contract that the schema already enforces — `comment_has_exactly_one_target` admits
exactly one of `task`/`ticket`, and `organization_id` must match that parent's
organization, so neither "no parent" nor "two parents" is a legal comment, and
aligns notification reference validation, legacy-FK consistency, migration
rules and planned tests with it (§5.11, §10.2d; migration plan §9.3, §9.4).
Revision 9 remains in force and is summarized next.)

**Document revision 9** — Phase 23.5.2 correction (resolves the five remaining
consistency findings A–E of the Phase 23.5.1 review: session authorization
versions have two operations with different contracts — a fresh-authentication
rebuild and a single-Organization add that fails closed on an existing key — so no
invitation or organization creation can refresh a stale tenant (§9.5); role
*definition* management and role *granting* are separated, so
`organization.manage_roles` is no longer an implicit second permission on a
membership operation (§7.4); the invitation lifecycle names the persisted inviter
as the grant authority at both creation and acceptance, never the invitee (§9.7);
generic notification references have a per-type consistency contract that covers
`comment` without inventing a direct foreign key (§10.2d); and `can()` is
independently fail-closed on scope and tenant (§12). Revision 8 remains in force
and is summarized next.)

**Document revision 8** — Phase 23.5.1 correction (resolves the Phase 23.5 review
findings F-01–F-14: the project-admission predicate and `task_visible` now carry
an explicit tenant boundary first and never admit through a `TeamMembership`, the
per-organization session `authorization_version` contract is defined, notification
preferences are stated as account-wide consent that no tenant transition
rewrites, the notification contract comparison has independently owned producer
and consumer values, invitation acceptance refuses to convert an existing external
membership, role grantability has one named predicate, and the `Notification`
schema names one authoritative object reference). Revision 7 remains in force: the
Membership policy separates one authoritative transition writer from the approved
creation paths that may produce `internal` only, with an explicit writer manifest
and the repository-wide inventory that proves it, and the guarantee is stated as a
supported-path guarantee rather than technical impossibility. Revision 6 remains
in force: the guard is enforced by a service rather than `Model.clean()`, the
notification contract version is a compatibility prerequisite, and activation
requires the External Membership Readiness Gate in migration plan §9.8.
**Audited revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2` (2026-11-17);
documents last reviewed at `e76a26eeada0132383fa9140b7cc094d3ea55fde`
(Phase 23.4.3), independently reviewed in Phase 23.5 and corrected in
Phase 23.5.1 through Phase 23.5.5. The code evidence is unchanged by those
corrections; they correct what the documents specify and claim.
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
- No changes to notification **transport**: the outbox, retry and backoff
  policy, provider adapters, credentials, delivery schedule and channel set stay
  exactly as they are. The dispatcher is modified only by adding one
  authorization check before a provider send (§10.2f); it is not replaced.
- Notification **security is not a non-goal.** Audience classification,
  authorization at creation, safe payloads, authorization at render/open time,
  authorization immediately before dispatch, pending-delivery suppression and
  legacy-row safety are all in scope (§10.2). §10.2(h) draws the boundary; this
  is a set of decisions on top of the existing delivery architecture, not a
  delivery redesign. Creating an external membership before all of these layers
  exist is prohibited, and the prohibition is enforced at runtime by the
  authoritative service rather than asserted in a checklist (§9.6); enabling the
  rollout additionally requires the External Membership Readiness Gate
  (migration plan §9.8).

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
        uuid organization FK
        uuid task FK (nullable)
        uuid ticket FK (nullable)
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

**One authoritative reference on `Notification`.** `object_type` + `object_id`
decide authorization and rendering; the pre-existing `task` and `ticket` foreign
keys are lifecycle references kept for their cascade behaviour and are never a
second source of truth (§10.2d).

### 5.2 `Role`

| Field | Type | Notes |
|---|---|---|
| `id` | UUID pk | `uuid7` for index locality, matching `apps.core.identifiers`. |
| `organization` | FK → Organization, null | `NULL` = System Role **template**: a definition, never assignable. Non-null = a role owned by that tenant. |
| `key` | slug, ≤64 | Stable identifier used by code and exports. |
| `name`, `description` | text | Editable for custom roles; fixed for system roles. |
| `scope_type` | `organization` \| `project` \| `team` | Immutable after creation. |
| `is_system` | bool | Provenance only: `True` for a template or a seeded instance, `False` for a custom role. Not client-settable, and never an authorization input on its own. |
| `is_active` | bool | Deactivating stops new assignments and revokes the role at read time; see §7.4 and §8.4. |

**DECISION — nullable `organization` rather than a separate system-role table.**
A second table would give every membership two nullable FKs and force every
resolver query into a `UNION`, or a polymorphic FK with no referential
integrity. One table plus database constraints is safer *if* the constraints are
real, so the model carries all four:

```python
UniqueConstraint(
    fields=["organization", "key"],
    condition=Q(organization__isnull=False),
    name="unique_role_key_per_organization",
)
UniqueConstraint(
    fields=["key"],
    condition=Q(organization__isnull=True),
    name="unique_system_role_key",
)
CheckConstraint(
    condition=Q(is_system=True) | Q(organization__isnull=False),
    name="role_template_is_system",
)
CheckConstraint(
    condition=Q(scope_type__in=["organization", "project", "team"]),
    name="role_scope_type_valid",
)
```

`role_template_is_system` makes "a global role is a system role" a database
fact: a row with `organization_id IS NULL` cannot be a custom role. It does
**not** make such a row assignable.

**DECISION — three kinds of `Role` row, and exactly one of them is assignable.**

| Kind | `organization_id` | `is_system` | Assignable | Editable |
|---|---|---|---|---|
| System Role template | `NULL` | `True` | **No** | No (seeded by migration) |
| Seeded role instance | the tenant | `True` | Yes, inside that tenant and that scope | No (§7.4) |
| Custom role | the tenant | `False` | Yes, inside that tenant and that scope | Yes (§7.4) |

**DECISION — a global `Role` is a template, never a grant.** `organization_id
IS NULL` means "the seed definition of a role", not "an unowned permission set
that may be attached anywhere". A template is never referenced by
`Membership.organization_role`, `ProjectMembership.role`,
`TeamMembership.role` or `MembershipTransition.granted_role`; it is copied into
an organization-owned instance, once per organization, and only the instance is
assignable (migration plan §3.3). Consequences, all intended:

- no resolver or permission query ever treats `organization_id IS NULL` as a
  wildcard, because a template never appears in a grant;
- adding a seeded role later cannot silently create an assignable role in an
  existing tenant — provisioning is an explicit, reviewable step;
- a template can be revised by a migration without changing what an existing
  membership already means, because each tenant holds its own copy.

Rejected alternative: keeping the seeded rows global and assignable behind a
closed key allowlist per scope. It is safe only while the allowlist, the
resolver and every predicate agree, and it leaves `organization_id IS NULL` in
the permission-resolution path — the exact shape this correction removes.

**DECISION — one assignability predicate, used at write time and at read time.**
`apps/access/services.py` exposes

```
resolve_assignable_role(role, *, organization, scope_type)  -> Role   # raises
usable_role(role, *, organization, scope_type)              -> bool
```

The write-time form accepts a `Role` or a role id, locks the row and raises
`ValidationError` with a fixed reason code. Its five checks run in this order and
the first failure wins:

1. the value resolves to an existing `Role`; `None`, a blank id or an unknown id
   is rejected (`role_missing`);
2. `role.organization_id is not None` — a global template is rejected
   (`template_not_assignable`) **before** any tenant comparison, so no code path
   can reach the conclusion that a template belongs to "every" organization;
3. `role.organization_id == organization.pk` (`wrong_organization`);
4. `role.scope_type == scope_type`, exact equality (`wrong_scope`);
5. `role.is_active` (`inactive_role`).

`scope_type` is supplied by the caller and never inferred from the role: the
Organization membership passes `"organization"`, `ProjectMembership` passes
`"project"` with `organization=project.organization`, `TeamMembership` passes
`"team"` with `organization=team.organization`. Equality in both directions is
what stops a project role satisfying an organization-scope check and what stops
an organization role being used as a project role.

The read-time form is the same rule as a boolean. It returns `False` for a
template, because `organization_id IS NULL` is not equal to any organization's
primary key; there is no branch that adds `NULL` to an accepted set, and no
`in {None, …}` comparison anywhere. A role that fails grants nothing: the caller
receives an empty permission set, never an exception and never a partial grant.

`Membership.clean()`, `ProjectMembership.clean()`, `TeamMembership.clean()`, the
writing services, `MembershipTransition` and the resolver all call one of these
two functions. The rule is therefore written once and cannot drift between the
write path and the read path.

**DECISION — `scope_type` is part of the role, and assignment validates it.**
`Membership.organization_role.scope_type` must be `organization`;
`ProjectMembership.role` must be `project`; `TeamMembership.role` must be `team`. This single rule is
what prevents "use the org Owner role as a project role" confusion.

**DECISION — a system role is a frozen preset, and identity is not authority.**
The assignment rule, stated once and applied by `resolve_assignable_role`:

- `Membership.organization_role` accepts an active role with
  `scope_type="organization"` whose `organization_id` is the membership's
  organization — a seeded instance or a custom role. A global template is never
  accepted (§5.5, §9.5).
- `ProjectMembership.role` and `TeamMembership.role` accept an active role whose
  `organization_id` is the project's or team's organization and whose
  `scope_type` is exactly `"project"` or `"team"`. A global template, a role of
  another tenant and a role of the wrong scope are all rejected.
- Every role row is re-read on every request, and a role that no longer satisfies
  the predicate yields an empty permission set.

`is_system`, `key`, `name` and `scope_type` are properties of a definition, never
of a grant. `is_system=True` marks a row that migrations own and tenants cannot
edit or deactivate (§7.4); it grants nothing, and a custom role with the same
`RolePermission` rows behaves identically.

Changing a preset is a code change plus a migration that updates the templates
and re-provisions the seeded instances whose permission rows still match their
template exactly. An organization that cloned the preset is untouched, and no
membership is ever re-pointed at a different `Role` row.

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
| `organization_role` | FK → Role, **nullable** | `NULL` iff `membership_type = "external"`. Must be active, organization-scoped, and owned by this organization — a seeded instance or a custom role, never a global template (§5.2). |
| `authorization_version` | int, default 0 | Incremented by a type transition; the session stores one value per organization (`session["authorization_versions"]["<organization uuid>"]`), so a transition invalidates existing sessions for that user in that organization and leaves other tenants' entries untouched. The entry is established only at sign-in or added one Organization at a time when a membership is gained (§9.5). |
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
| `organization_role` is an active, organization-scoped role owned by this organization (`organization_id IS NOT NULL`); a global template is never assignable | cross-table | `clean()` + `resolve_assignable_role` (§5.2, §9.5) + `usable_role()` re-check (§8.1) |
| `organization_role.is_active` | cross-table | `resolve_assignable_role` at write; the resolver denies a deactivated role at read (§8.4) |
| An external membership holds no `TeamMembership` | cross-table | `add_team_member` service + resolver (§8.1) |
| An external membership holds only client-safe project roles | cross-table | `add_project_member` service + resolver (§9.3) |
| `UniqueConstraint(organization, user)` | local fields | unchanged (`apps/organizations/models.py:118-127`) |

**REQUIREMENT.** An external membership has `organization_role = NULL`, so its
`ORG_PERMS` is empty *by construction* rather than by a filter that could be
forgotten. External access exists only through explicit `ProjectMembership`
rows.

**REQUIREMENT.** Internal and external are not interchangeable states on a
form. `convert_membership_type` is the only supported writer of a membership's
*type transition*, and it does the permissions cleanup in the same transaction
(§9.5). Membership *creation* is a separate obligation with its own enumerated
writers — `create_organization`, `add_or_invite_member` and `Invitation.accept` —
and each of them may write `internal` only (§9.6). A direct
`UPDATE ... SET membership_type` is prohibited on both paths; it is not prevented
by Django model validation, and the CHECK constraint only refuses the structural
intermediate states a careless conversion would create.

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

- `role` **must** be owned by the project's organization and must not be a
  global template: assignability is the single predicate in §5.2, and the
  resolver applies the same rule at read time.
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

- `role.scope_type` must be `team`; the role must belong to the team's
  organization, and a global template is rejected (§5.2).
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
        constraints = [
            UniqueConstraint(fields=["project", "team"], name="unique_project_team")
        ]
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
| `published_by` | FK user, `SET_NULL`, `related_name="published_tasks"`. |
| `client_title` | The only title a client ever sees. Required to publish. |
| `client_summary` | Optional client-facing description: `TextField(blank=True)`, non-null, empty-string default. |

`Comment`: `visibility` (`internal` \| `client`, default `internal`),
`published_at`, `published_by` (`SET_NULL`, `related_name="published_comments"`).
A comment publishes without a client title, because it has no client-title field:
`visibility="client"` requires `published_at IS NOT NULL`, and every other
visibility requires `published_at IS NULL` **and** `published_by IS NULL`. That
is exactly what `comment_publication_consistent` states; the constraint never
tests a title column, and adding publication columns neither relaxes nor widens
`comment_has_exactly_one_target` or `comment_body_not_empty`.

The visibility vocabulary is a separate invariant. `choices` are validation
metadata, so `comment_visibility_valid` closes the `internal`/`client` enum in
PostgreSQL, exactly as `task_visibility_valid` does for `Task` and
`notification_audience_valid` does for `Notification.audience` (plan §7.1).
`comment_publication_consistent` is unchanged by that addition: one constraint
owns the vocabulary, the other owns the publication state, and neither
substitutes for the other.

`Activity`: `is_client_visible` (default `False`) and `client_summary`
(`TextField(blank=True)`, non-null, empty-string default — the column is **not**
nullable; "no summary" is `""`, so no reader has to distinguish `NULL` from an
empty string). **No** publishing of raw `Activity.metadata`.

`published_at IS NOT NULL` — not the `visibility` string — is the authoritative
test for "a client may see this". Setting `visibility="client"` alone must never
be enough, because that is a single field edit away from leaking content. The
paired `CHECK`s make the half-published state unrepresentable rather than merely
discouraged: `task_publication_consistent` also requires a non-empty
`client_title` on a published task, and both constraints require
`published_by IS NULL` whenever the row is not client-visible. Phase 5 adds the
columns (`ACCESS_CONTROL_MIGRATION_PLAN.md` §7.1); this section remains the
normative field definition.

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
| `Comment` has exactly one parent (`task` XOR `ticket`) | Yes | existing `CHECK` `comment_has_exactly_one_target` (`apps/activity/models.py:139-145`) |
| `Comment.organization` matches that single parent's organization | No (cross-table) | `add_comment()` at creation + resolver re-check on read (§10.2d) |
| `Comment.visibility` is a closed enum (`internal` / `client`) | Yes | `CHECK comment_visibility_valid` — separate from `comment_publication_consistent`, which tests publication rather than vocabulary; mirrors `task_visibility_valid` and `notification_audience_valid` (§5.10, plan §7.1) |
| Assignee holds an active organization membership **and** an active assignment on the responsible team | No (cross-table, time-dependent) | The write paths that introduce or re-validate an assignment: `create_task`, `assign_task`, a team change through `update_task`/`set_task_team` (which re-decides eligibility for an assignee it retains), `TaskForm`, `TaskSerializer` and the admin form. Never `Task.clean()`, so an existing task keeps its lifecycle after the person leaves (migration plan §6.10). |
| `Task.team` not null | Yes | `NOT NULL` in the final phase |
| Team cannot be deleted while Tasks reference it | Yes | `on_delete=PROTECT` |
| `ProjectTeam(project, team)` unique | Yes | unique constraint |
| `published_at` is set iff content is client-visible, and unpublished content records no publisher | Yes | `CHECK (visibility = 'client') = (published_at IS NOT NULL)` plus `published_by IS NULL` for anything not client-visible — `task_publication_consistent` and `comment_publication_consistent` (§5.10, plan §7.1); **DECISION** to add, since it eliminates the half-published state entirely |
| `client_title` non-empty when published (**Task** only) | Yes | `CHECK` paired with the above; `Comment` has no client-title field, so its invariant never tests one |
| `Notification.audience` is a closed enum; `object_type` is not yet constrained | Yes for `audience` only | `CHECK notification_audience_valid`; `object_type` stays unconstrained until Phase 7 can populate a reference vocabulary, and `""` means "no reference" (plan §7.1) |
| Membership active ⇒ organization active | No (cross-table) | resolver treats inactive org as deny-all (defence in depth; existing `Membership.clean()` stays) |
| `membership_type` ⇔ `organization_role` nullability (§5.5) | Yes | `CHECK membership_role_matches_type` |
| `membership_type = 'external'` only under an approved rollout | **No** — the state is configuration plus a notification-constant comparison, and a `CHECK` can read neither | `require_external_rollout()` inside the authoritative service; `Membership.clean()` is defensive only; the database is never claimed to enforce the flag (§9.6) |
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
| `granted_role` | FK → `Role`, `PROTECT`; the organization role supplied by an external → internal transition, resolved by `resolve_assignable_role(..., scope_type="organization")` (§5.2/§9.5) — an active role owned by the same organization, never a global template. `NULL` for internal → external, where no role is granted. A `CHECK` ties nullability to `new_type`. |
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
| `organization.manage_roles` | Organization | role *definition* editor (new); never required to grant an existing definition — §7.4 |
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

**Two operations, two authorities (F-B).** Managing a Role *definition* and
granting an existing Role to a Membership are different operations. The previous
revision ran them together — requiring `organization.manage_roles` "to assign a
custom role" — which made it a second mandatory permission on every membership
operation and contradicted both OPEN-7 and the interim grant rule below.

| Operation | Required authorization |
|---|---|
| Create a Role definition | `organization.manage_roles` |
| Edit a Role definition | `organization.manage_roles` |
| Deactivate a Role definition | `organization.manage_roles` |
| Assign or change a Role inside an authorized Membership operation | `organization.manage_members` plus `require_grantable` |
| Convert a Membership type | the transition authorization contract (§9.5) plus `require_grantable` where a Role is assigned or restored |
| Accept an Invitation | the invitation authorization contract (§9.7), evaluated on the persisted inviter and never on the invitee |

The distinction is the one that matters operationally: `organization.manage_roles`
answers "may this actor change what a role *means*", and `require_grantable`
answers "may this actor hand out what this role *already* is". Neither implies the
other, and no membership operation requires both.

An actor may create, edit, or deactivate a Role **definition** only if:

1. they hold `organization.manage_roles` at the organization, and
2. the role's `scope_type` is one they can administer, and
3. **every permission in the proposed role is one the actor currently holds at
   that scope** (no privilege amplification), and
4. the role belongs to the actor's organization.

Rule 3 is the anti-escalation control that a permission-set model needs and a
ranked model did not have. Without it, an organization admin could compose a
role granting a capability they cannot exercise themselves, and hand it out.

**DECISION — one grantability predicate, `require_grantable`.** Granting an
existing Organization Role through *any* path — `add_or_invite_member`, invitation
creation and acceptance (evaluated on the persisted inviter, §9.7) or
`convert_membership_type` — calls the same helper in `apps/access/services.py`:

```
require_grantable(actor, role, *, organization)          # raises ValidationError
    role = resolve_assignable_role(role, organization=organization,
                                   scope_type="organization")   # §5.2, five checks
    if not set(role.permissions) <= ORG_PERMS(actor, organization):
        raise ValidationError("grant_not_permitted")       # rule 3, no exceptions
    # organization.transfer_ownership is an ordinary permission in that set and
    # only `owner` holds it (§7.1), so rule 3 already makes it owner-only.
```

It never inspects `role.key`, `role.name`, `role.is_system` or a rank. A custom
role with the same `RolePermission` rows is granting-equivalent to the seeded
role of the same name, and a seeded role with a row removed is not (§5.2). There
is no hard-coded list of "sensitive" permissions: `organization.manage_members`,
`organization.manage_roles`, `organization.access_all_projects`,
`organization.access_all_teams`, `visibility.publish` and
`visibility.unpublish` are all covered by the same subset test, so an actor can
never grant a role that reaches further than they do. A rejected grant writes
nothing — no membership change, no assignment change, no `MembershipTransition`.

**Four questions the contract keeps separate.**

| Question | Answered by | Failure |
|---|---|---|
| May this actor perform this membership operation at all? | `organization.manage_members` in the active organization (§9.5 step 1) | `PermissionDenied`, no write |
| Is the role itself assignable in this tenant? | `resolve_assignable_role` (§5.2): resolves, not a template, same tenant, `scope_type="organization"`, active | `ValidationError` with a fixed reason code, no write |
| May this actor grant *this* role? | `require_grantable`: rule 3 subset over `ORG_PERMS` | `ValidationError("grant_not_permitted")`, no write |
| Does the grant amplify privilege? | rules 2–3 above, evaluated on the role's permission set; `organization.transfer_ownership` is owner-only by the same test | `ValidationError`, no write |

`organization.transfer_ownership` stays owner-only, and the existing
`MembershipRoleForm.clean_role` check (`apps/organizations/forms.py:63-75`) is
kept in the new service rather than replaced by a role-name comparison.

`organization.manage_roles` appears in none of these four questions, and that is
deliberate: it is a definition-editing permission (§7.4 table above), not a grant
permission, so it is never added as an implicit precondition of a membership
operation — neither on `add_or_invite_member`, nor on invitation acceptance, nor
on `convert_membership_type`.

**OPEN-7 — is `organization.manage_roles` independently required to grant a role
in a membership operation?** *What is settled:* the table above requires
`organization.manage_members` for the operation and rule 3 for the grant, and does
**not** require `organization.manage_roles`; `manage_roles` governs the definition,
never the grant, so it is not a second permission on any membership path. *What
remains open:* whether the approved product model wants a custom role that holds
`manage_members` without `manage_roles` to be able to hand out a role at all.
Requiring the extra permission on one path only would make two paths that grant
the same thing disagree, so whatever the answer is, it is one predicate applied to
`add_or_invite_member`, invitation creation and `convert_membership_type`
simultaneously — never a second code path. Both seeded administrative presets hold
`organization.manage_roles` anyway (§7.1), so either answer leaves approved
behaviour unchanged. Recorded as OPEN-7 (§16); it must be answered before Phase 3
ships the transition service.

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
USABLE(role, scope) := usable_role(role, organization=O, scope_type=scope)
                       # own tenant, exact scope, active; never a template (§5.2)

ORG_PERMS        = perms(M.organization_role) if M.membership_type == internal
                   and USABLE(M.organization_role, "organization") else EMPTY
                   # M.organization_role is NULL for external members (§5.5)
PROJECT_PERMS(P) = union of perms(PM.role) over active ProjectMembership(P, U)
                   where USABLE(PM.role, "project")
TEAM_PERMS(T)    = union of perms(TM.role) over active TeamMembership(T, U)
                   where USABLE(TM.role, "team")
                   (EMPTY when M.membership_type == external)
```

`USABLE` is the only place a role is admitted into a permission set. It is the
read-time half of the predicate in §5.2, and it returns an empty set rather than
raising, so a row written before the rule existed grants nothing instead of
breaking the request. A global template fails it by construction: its
`organization_id` is `NULL`, which equals no tenant's key.

**DECISION — access to a scope and permission inside a scope are two gates.** A
role permission says *what may be done*; it never says *where*. Admission comes
from a membership row or from an explicit organization-scope grant:

```
ADMITTED(P) := active ProjectMembership(P, U) exists
               OR "organization.access_all_projects" in ORG_PERMS
ADMITTED(T) := active TeamMembership(T, U) exists
               OR "organization.access_all_teams" in ORG_PERMS
```

`ADMITTED(P)` reads exactly two things: an active `ProjectMembership` row for this
user and this project, or the `organization.access_all_projects` grant evaluated
inside the active tenant. It never reads `ProjectTeam`, `Project.team`,
`TeamMembership` or a team role: a connected team is an organizational fact about
the project, not an admission path for a person (§5.8, §7.3).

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
    # 1. Tenant boundary. No membership, permission, publication or team
    #    evaluation happens for an object outside the active organization.
    if task.organization_id != ctx.O.pk:
        return False
    # 2. External audience: published client projection inside an admitted project.
    if ctx.M.membership_type == "external":
        return (task.visibility == "client"
                and task.published_at is not None
                and ADMITTED(task.project))
    # 3. Organization-wide admission, as a permission row, inside this tenant.
    if "organization.access_all_projects" in ctx.org_perms:  # requirement 2.4,
        return task.visibility in {"internal", "project", "client"}  # as a row
    # 4. Ordinary project admission: an active ProjectMembership only (§8.1).
    if ADMITTED(task.project):
        return task.visibility in {"internal", "project"} or task.published_at is not None
    # 5. No tenant, no admission, no audience path left.
    return False
```

Every branch, and what it may not do:

| Branch | Applies to | Tenant boundary | Team membership may not apply |
|---|---|---|---|
| 1 | Every task, every membership type | Returns `False` **before** any other evaluation; a mismatch never reaches branch 2–4 | — |
| 2 | External member | Only after branch 1; the project is admitted by `ProjectMembership` or by `access_all_projects`, both tenant-scoped | An external member holds no `TeamMembership` (§5.7), and one would grant nothing here |
| 3 | Internal member holding the organization grant | The grant is in `ORG_PERMS`, which is computed for the active organization only | A team role contributes nothing to `ORG_PERMS` |
| 4 | Internal member with a project row | `ADMITTED(P)` is the two-part predicate above; a linked team is not an input | A `TeamMembership` without a `ProjectMembership` leaves `ADMITTED(P)` false |
| Unpublished task, branches 3–4 | Internal reader | Branch 3 admits every visibility; branch 4 admits only when `published_at` is set for `client` visibility | unchanged |

Branch 1 is the only place a foreign object is decided, and it decides in one
direction: `False`, with no 403/404 distinction visible to the caller (the detail
layer raises `Http404`, so existence is not confirmed).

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
external`. Arbitrary direct edits between the two states are forbidden. Producing
the `external` state additionally requires the rollout gate to be enabled (§9.6);
converting back to `internal` is never gated, because that direction reduces
exposure and must stay available during a rollback.

**Contract.** `new_type` is `internal` or `external`; `organization_role` accepts
a `Role` or a role id.

| Rule | `internal → external` | `external → internal` |
|---|---|---|
| `organization_role` argument | must be omitted or `None`; a supplied role is rejected | required; missing or `None` is rejected |
| role validation | — | active; `scope_type="organization"`; owned by the membership's organization (a seeded instance or a custom role, never a global template — §5.2, `resolve_assignable_role`); grantable by the actor through `require_grantable` (§7.4) |
| `Membership.organization_role` | cleared to `NULL` | set to the supplied role |
| project assignments | every active row deactivated, ids recorded | every active row deactivated, never promoted |
| team assignments | every active row deactivated, ids recorded | none created or restored |
| `MembershipTransition` | one row, `granted_role = NULL` | one row, `granted_role` = the supplied role |
| `authorization_version` | incremented | incremented |

**`resolve_assignable_role` is the shared predicate from §5.2, not a second
rule.** The organization-role call is

```
granted_role = resolve_assignable_role(
    organization_role, organization=m.organization, scope_type="organization"
)
```

with the same five checks every other assignment path uses — resolves, not a
template, same tenant, exact scope, active — and the same function that validates
`ProjectMembership.role` and `TeamMembership.role` with their own `scope_type`.
There is no organization-specific variant to keep in sync, which is the property
revision 4 lacked.

In this direction the rejections that matter are a global System Role template, a
role owned by another organization, a project- or team-scoped role, and a
deactivated role. A template is refused because its `organization_id` is `NULL`,
not because its key is unrecognized, so a future global row cannot become
assignable by being added to a list. The read-time counterpart (§8.1) rejects the
same four shapes, so a grant that somehow exists cannot resolve to permissions.

**Same type is a no-op.** Once the actor is authorized,
`new_type == membership.membership_type` returns without writing anything: no
`MembershipTransition`, no `authorization_version` bump, no assignment change and
no change to the user's account-wide notification preferences (§10.2g). It is not an error (the call is idempotent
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
6. **Invalidate the session and suppress pending deliveries.** Increment
   `authorization_version`, and mark every `PENDING` external
   `NotificationDelivery` for that user in that organization `SKIPPED` with the
   reason code `membership_external` (§10.2g). `NotificationPreference` rows are
   **not** written: they are account-wide user consent, so a tenant transition
   must not change the user's notification behaviour in another organization
   (§10.2g). `PushSubscription`, `TelegramLink` and `WhatsAppLink` records are
   **kept**: they are transport identities, not authorization. `Notification`
   rows are kept too and become unreadable through the render-time policy
   (§10.2e). Proactive suppression is an optimisation, not the guarantee: the
   dispatcher's own check (§10.2f) still runs for every delivery, including one
   created after this transaction.
7. **Record.** Write the `MembershipTransition` row: actor, target user,
   organization, previous and new type, both revoked id lists, reason,
   timestamp, and `granted_role = NULL` (no role was granted).
8. **Take effect.** The next request by the target fails the middleware's
   per-organization `authorization_version` comparison (below) and is treated as
   signed out **for that tenant only**; a fresh sign-in lands on the client
   project picker. No stale internal permission survives, even with a session
   that was open before the transition.

**External → internal.** The reverse direction is not a restore:

1. **Authorize.** The same rule as above: the actor holds
   `organization.manage_members`, is an internal member of the same
   organization, and is not the target.
2. **Require an explicit role.** `organization_role` must be supplied; it is
   never inferred from history. `resolve_assignable_role` (above) requires it to
   be active, organization-scoped, and owned by the same organization — a seeded
   instance or a custom role, never a global template — and `require_grantable`
   (§7.4) requires every permission in it to be one the actor already holds at
   organization scope. That single subset test is what keeps
   `organization.manage_members`, `organization.manage_roles`,
   `organization.access_all_projects`, `organization.access_all_teams`,
   `visibility.*` and `organization.transfer_ownership` out of a role the actor
   could not exercise themselves; there is no separate hard-coded pair. A role
   from another organization, an inactive role, a project- or team-scoped role, a
   global template, or a role the actor may not grant is rejected before any write.
3. **Revoke the client assignments.** Every active `ProjectMembership` is
   **deactivated**, not promoted: an external `observer` row is not an internal
   role, and promoting it would carry a client-safe role into an internal
   account. A new internal member starts with no project assignments, like any
   other.
4. **Restore no team assignment.** A `TeamMembership` is added later only
   through `add_team_member`; a historical row is not reactivated.
5. **Touch no notification preference.** Preferences are account-wide consent,
   not a tenant artifact: neither direction of a conversion reads or writes a
   `NotificationPreference` row, so the user's choices in every other
   organization keep applying and nothing is silently re-enabled (§10.2g).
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

**What is not attempted.** Delivered outbound messages are not recalled (§10.2f);
`Activity` rows keep naming the user as a historical actor; no audit row is
rewritten or deleted.

**Session `authorization_version` contract.** The comparison is only meaningful if
both sides are defined, and today neither is: `CurrentOrganizationMiddleware`
(`apps/organizations/middleware.py:26-62`) stores a single
`current_organization_id` and re-selects a membership on every request, and no
version value exists anywhere in the session. Everything below is **new work**,
not a description of the current middleware.

*Representation.* One session key holds a mapping, because a user can hold several
Organizations and each carries an independent version:

```
request.session["authorization_versions"] = {
    "<organization uuid>": <int membership.authorization_version>,
}
```

An organization id is present only for a tenant whose version was established by a
trusted flow. An absent key is a mismatch; it is never treated as `0`, and a
missing key is never created on read.

*Establishment — two operations, two contracts.* A per-organization mapping can be
written in exactly two ways, and they are not the same function. One rebuilds the
whole map at an authentication boundary; the other adds a single new tenant and
leaves everything else untouched. Sharing one "sync from the database" helper
between them is the silent repair this section forbids, so the split is part of
the contract, not an implementation detail.

| Operation | May run only when | What it may write |
|---|---|---|
| `establish_authorization_versions(session, user)` in `apps/organizations/session.py` (new) — **fresh authentication** | a genuinely new authenticated session, or an existing session deliberately replaced after successful reauthentication | rebuilds the whole mapping: one entry per **active** membership read from the database at that moment |
| `add_authorization_version(session, membership)` in the same module — **one newly gained Organization** | an already authenticated user legitimately gains one new Organization membership through an approved flow | adds or initializes only `str(membership.organization_id)`, and preserves every other entry byte for byte |

`convert_membership_type` (§9.5) writes nothing in the session: it increments the
database value, which is what makes the stored entry stale.

*Fresh authentication.* `establish_authorization_versions` is the only operation
that may replace the mapping, and it runs only at an authentication boundary: the
login flow (`django.contrib.auth.login`, `apps/accounts/views.py`), a sign-up that
logs the user in, or an explicit reauthentication challenge. It reads the user's
active memberships and writes one entry each. Django's `login()` rotates the
session key and `cycle_key()` keeps the session data, so the helper writes into
the session **after** `login()` has run — the fixation defence is that key
rotation, and the mapping is written after it, never merged into a session that
was not re-established. It is **never** called because a user accepted an
invitation, created an organization, switched the active organization, opened a
notification, or gained a membership some other way: any of those would refresh a
stale entry for a tenant the session had already lost, which is precisely the
failure the check exists to catch.

*Adding one Organization.* `add_authorization_version(session, membership)` is the
only permitted write for an already authenticated user who gains a new membership
(`Invitation.accept` creating or reactivating a row, `create_organization`'s
initial owner membership, and any future membership-creation flow).
`Invitation.accept` and `create_organization` are both bound by the contract below,
word for word; neither keeps a private variant. It **validates before commit and
schedules the mutation**, and never assigns to `request.session` while the
membership transaction is still open:

1. **Validate, inside the transaction, before commit.** The mapping must be a
   `dict` and the canonical key `str(membership.organization_id)` must be
   **absent**; the value to be written is an `int` read from the membership row
   the same transaction just wrote. A present key raises
   `authorization_version_conflict` **there**, so the exception leaves the atomic
   block, the transaction rolls back, the membership write and `accepted_at` do
   not commit, and the invitation stays actionable. This is the only point where
   the conflict can still abort the membership: once the transaction has
   committed there is nothing left to abort, and a check performed in the
   callback could only refuse an entry for a membership that already exists;
2. **Prove the transaction, then schedule.** The helper resolves the connection
   of the membership write and requires its `in_atomic_block` to be true; when it
   is false it raises `authorization_version_transaction_required` **before**
   anything is registered or mutated, and only then registers
   `transaction.on_commit(_write_authorization_version, using=alias)` on that same
   alias. Django discards the callback when that transaction rolls back and runs
   it only after the outermost commit, so a rolled-back membership cannot produce
   an entry — neither in the database nor, crucially, in the in-memory session
   dict that `process_response` would later persist;
3. **Mutate once, in memory, after commit.** The callback repeats the two cheap
   checks that need no database read — the mapping is still a `dict` and the key
   is still absent, a duplicate schedule being a defect — and then assigns the
   single key with the version captured before commit. It writes nothing before
   that assignment, so a callback that fails part-way leaves the mapping exactly
   as it found it.

***`on_commit` is not a transaction check.*** Django's `transaction.on_commit()`
does **not** raise when it is called outside an atomic block while autocommit is
enabled: with no active transaction to attach to it **executes the callback
immediately**. A helper that relied on `on_commit` alone would therefore write the
entry during the request wherever autocommit is on, and write it inside the
membership transaction under `ATOMIC_REQUESTS` or a view-level `atomic` — in the
first case early, in the second case early *and* surviving a rollback. The guard is
therefore explicit and first:

- `connection.in_atomic_block` is the only reliable test — `False` in autocommit,
  `True` only inside an `atomic` block — and it is evaluated before the absent-key
  read, so a misplaced call registers nothing and mutates nothing;
- the connection inspected is **the one that writes the membership**, and the same
  alias is passed to `on_commit(..., using=alias)`. Validating one alias and
  registering on another would either report a transaction the callback never
  attaches to, or attach it to a connection in autocommit where Django runs it
  immediately; the alias is resolved once, from the membership write, and never
  defaulted implicitly;
- the failure is a **defined internal error**,
  `authorization_version_transaction_required`, and not one of the flow's typed
  refusals (`invitation_consumed`, `authorization_version_conflict`, …). It means
  the caller is wrong, not the request: it is never caught in order to skip the
  entry, never mapped to a 4xx, never retried, and never degraded into a direct
  session assignment;
- the guard proves *a* transaction on that connection, not that it is **the**
  membership's: `on_commit` attaches to the current atomic context and runs after
  the outermost commit on that connection, so the call still has to sit inside the
  membership's `atomic` block. The guard removes the autocommit-fallback failure
  mode; placement remains part of the contract.

The mechanism, stated once so no flow can place the assignment inside the
transaction and call it equivalent:

```
# inside the membership transaction, after the membership row is written
add_authorization_version(session, membership)
#   -> requires connection.in_atomic_block on the membership's alias, else
#      authorization_version_transaction_required: nothing registered, nothing
#      mutated, so an autocommit call cannot write the entry early
#   -> validates the absent key now (raises authorization_version_conflict)
#   -> transaction.on_commit(_write_authorization_version, using=alias)
# after the outermost commit, in memory only
#   -> session["authorization_versions"][str(organization_id)] = version
# SessionMiddleware.process_response then persists that dict, as its own write
```

- it writes exactly one key, `str(membership.organization_id)`, with the
  `authorization_version` it validated against the committed row; no other key is
  created, replaced or removed, and the mapping is never rebuilt or normalized;
- every other key and value is left exactly as it was: it never re-reads another
  membership, never removes an entry, and never sorts or copies the dict;
- if the key already exists it **fails closed** rather than replacing it. A new
  membership in a tenant that already has an entry means the session was
  established while that tenant was usable and the entry can only be stale or the
  session corrupt. Recovery is reauthentication, which rebuilds the map from the
  database, never a repaired entry. The one legitimate exception is documented
  below: an already-active internal membership is an idempotent success and calls
  **no** writer at all;
- it is **ordered after** the membership commit and never atomic with it: the
  membership and `accepted_at` commit inside the request's transaction, the
  callback mutates the in-memory session afterwards, and
  `SessionMiddleware.process_response` persists that dict in a separate write.
  The order is produced by `transaction.on_commit`, not by where the statement
  sits in the view, because only the callback is discarded by a rollback (see the
  persistence boundary below), and the helper refuses to schedule outside that
  transaction rather than substituting an immediate write for the callback. An
  entry therefore never exists for a membership that rolled back, but a membership
  **can** commit without a persisted entry —
  that state is detected, not prevented, and it is never resolved by writing the
  entry outside a fresh authentication;
- it grants nothing by itself. The middleware still requires an active membership,
  and the value it writes equals the version that membership already holds, so
  the entry cannot authorize more than the row does.

Every row below marked **B** uses the validate-then-schedule contract above: the
absent-key check runs inside that flow's transaction, the helper has already
confirmed that the connection writing the membership is in an atomic block, and the
mutation itself is registered with `transaction.on_commit` on that same alias. A
**B** row is never satisfied by assigning to `request.session` before commit,
however late in the view the assignment is placed, and a helper called outside the
membership transaction fails instead of writing.

The flows, and which operation each one may call:

| Flow | Session write |
|---|---|
| Login, sign-up that signs in, reauthentication challenge | `establish_authorization_versions` (A) |
| `Invitation.accept` creating or reactivating an `internal` membership | `add_authorization_version` for that organization only (B); `authorization_version_conflict` if the key exists |
| `Invitation.accept` for an already-active internal membership (idempotent success) | **none** — no membership row changed, so no authorization state changed |
| `create_organization` | `add_authorization_version` for the new organization only (B); the organization is new, so an existing key means a corrupt session: the conflict is raised before commit and aborts the creation transaction, so no organization row is written |
| Organization switching (the switch view, the middleware's first-membership fallback) | **none** — `current_organization_id` only |
| Notification-driven organization selection | **none** — it goes through the switch path |
| Any future membership-creation flow | **B**, unless it is itself an authentication boundary, in which case **A** and the flow must say so explicitly |

Organization *selection* — the middleware's first-membership fallback and the
switch view that writes `SESSION_KEY` (`apps/organizations/views.py:95,208`) —
writes `current_organization_id` only. It must not create, copy or refresh an
entry in `authorization_versions`, and switching is not a re-authentication.

***Persistence boundary — mutating the session object is not persisting it.***
Two different operations are both called "the session write", and conflating them
is what made the earlier ordering claim unfalsifiable:

| Operation | What it does | When it fails |
|---|---|---|
| `request.session[key] = value` | mutates the in-memory session object of **this request**; no SQL runs and nothing is durable | never on its own — it simply is not stored |
| `SessionMiddleware.process_response` | serializes `request.session` and stores the session row, after the view returns | the row is not written, or the response carrying the cookie never arrives |

A database transaction can commit the membership, the invitation's `accepted_at`
and a new organization row. It cannot commit the session, and an in-memory
assignment made inside an atomic block **survives that block's rollback**: the
database discards the membership, the dict keeps the entry, and
`process_response` persists an entry for a row that does not exist. That is the
defect this contract removes, and it is why the ordering is produced by
`transaction.on_commit` rather than by placing the assignment "after" the write
in the view's source: only a callback is discarded by a rollback.

What remains is a gap in the other direction, and it is **ordered, not atomic**:
the entry is written only after the membership committed, so no entry exists for
a membership that rolled back; "a membership always commits together with its
entry" is **not** guaranteed. The defined failure behaviour:

| What happened | Persisted state | Next request | Recovery |
|---|---|---|---|
| The membership transaction rolls back, including a pre-commit `authorization_version_conflict` | nothing written: no membership, `accepted_at` still `NULL`, no organization row; the scheduled callback is discarded, so the mapping is unchanged too | unchanged | retry the flow |
| The membership commits, then the callback is never run (the worker dies between commit and callback) or raises | membership active (or the organization created), `accepted_at` set, **no** entry; the mapping is untouched because the callback writes last | no entry ⇒ mismatch ⇒ fail closed for **that** organization only: `request.membership` and `request.organization` are unset, `organization_required` redirects to the picker, and `can()` denies every code for it. Other entries stay valid and the user stays signed in | fresh authentication, which rebuilds the whole mapping from the database |
| The membership commits, the callback mutates the dict, then `process_response` fails or the response carrying the new cookie is lost | the same missing-entry state: whatever the in-memory dict held, no stored session row carries it | the same fail-closed state for that organization | fresh authentication |
| The entry was written and persisted, then the membership was revoked or converted | entry stale | mismatch ⇒ the same fail-closed state for that tenant | fresh authentication |

**A failing callback is not a rollback.** By the time the callback runs the
membership is committed, so its failure cannot undo it and must not be reported as
if it had. The exception is not suppressed — `transaction.on_commit(...,
robust=True)` is prohibited here, because it would log the failure and let the
request return a success page for a tenant this session cannot use — it reaches
the request as a server error rather than a success, and it is logged with the
organization id and no object content. The durable outcome is the fail-closed row
above: membership committed, invitation consumed, no entry. It is never repaired
by writing the entry afterwards, by retrying the acceptance outside a transaction,
or by rebuilding the mapping; a lost session write is detected the same way and is
not repaired either.

Nothing repairs that missing entry. A retried acceptance fails the state check
(`invitation_consumed`) and writes no entry; a switch writes
`current_organization_id` only, so an organization whose entry is missing may be
listed by the picker (membership rows decide that list) yet still fails closed
when selected. Reauthentication is the only way back, which is the point: the
mapping is trusted only because it was rebuilt from rows read at that moment, so a
lost session write costs one sign-in and never becomes an authorization bypass.
The no-cross-tenant guarantee survives the failure too: every other entry is
untouched, and the missing one belongs to a tenant this session cannot use until
it is re-established.

*Evaluation.* The middleware (and `resolve()`, §12) compares
`session["authorization_versions"].get(str(M.organization_id))` with
`M.authorization_version`, and treats **every** outcome other than an exact
integer match as a mismatch for that organization:

| Situation | Result |
|---|---|
| Entry present and equal | membership context established |
| Entry present and different | mismatch → fail closed for that organization |
| Entry missing (session predates the field, organization added after login, entry removed, wrong key type) | mismatch → fail closed |
| Session value is not a dict, the entry is not an `int`, the entry is a `bool` (`isinstance(True, int)` is true, so it is rejected explicitly), or the key is not the canonical uuid string | mismatch → fail closed |

*Fail-closed behaviour.* A mismatch produces the same outcome as an inactive
membership for that tenant: `request.membership` and `request.organization` are
not set for it, `organization_required` redirects to the organization picker, and
the resolver denies every code. The user is **not** signed out of the
application, because the other organizations' entries remain valid and unrelated.

*Recovery — never a silent repair.* A mismatch may be cleared only by a trusted
flow that re-establishes the session: a fresh login, which rewrites the whole
mapping from the database, or an explicit reauthentication challenge for that
organization. The middleware must **not** copy the current database value into
the session to "fix" a stale or missing entry — that would make every revocation
and every conversion self-healing and reduce the check to decoration. A missing
entry is repaired the same way, by reauthentication, not by an implicit write.
The failure is reported as `authorization_version_stale` and logged with the
organization id and no object content.

*Existing sessions.* A session created before this field exists has no entry, so
it fails closed for every organization and is repaired by the next login. Nothing
pre-populates sessions, and there is no exemption for "sessions issued before the
feature": reauthentication is the safe path, and the cost of getting it wrong — a
converted client keeping an internal session — is exactly the risk this check
removes.

*Switching organizations.* Because the mapping is keyed by organization, a switch
changes `current_organization_id` and nothing else: it cannot refresh an old
entry, cannot create a missing one, and cannot invalidate another tenant's entry.
Switching to an organization whose entry is missing or stale lands on the
reauth path for that organization only.

*Notification-driven switching.* Opening a notification does not select an
organization from the row: `open_notification` keeps the existing membership
check and the object policy (§10.2e), and any organization selection it performs
goes through the same switch path, which writes `current_organization_id` only.
A notification therefore cannot carry a session past the version check, and a
stale entry is not refreshed because a notification named that tenant.

*Atomicity.* `authorization_version` is incremented inside the transition
transaction with a database-side expression (`F("authorization_version") + 1`),
not a Python read-modify-write, so two concurrent conversions cannot write the
same value. The transition row, the assignment deactivations, the type/role
update and the counter commit or roll back together, so a mismatch can never be
observed for a transition that did not commit.

*No cross-tenant leak through the map.* The lookup key is the active organization
id from the re-validated membership, never a body or query parameter, so a user
cannot point the comparison at another tenant's entry. An entry for a tenant the
user no longer belongs to grants nothing, because the membership lookup runs
first and the key is only ever read for the membership that lookup returned.

### 9.6 External membership rollout guard

**REQUIREMENT — an external membership cannot exist before the controls that make
it safe.** Creation and conversion are governed by one gate, and that gate is a
runtime check on the write path, not a checklist entry.

**Two different questions.** "May this call produce `external`?" is answered by
code on the write path and fails closed. "Is this deployment allowed to have
clients at all?" is answered by an evidence-and-approval gate that no setting can
satisfy on its own (migration plan §9.8). A deployment can be ready and still
disabled; it cannot be enabled without being ready. This section defines the first
question; the second is normative in the migration plan, and no other document
restates it in conflicting terms.

**Where the state lives.** One setting, read through one function, in the new
module `apps/organizations/rollout.py`:

```
EXTERNAL_MEMBERSHIP_ROLLOUT = "disabled"     # config/settings/base.py default
external_membership_enabled() -> bool
```

The setting is a **string with exactly one enabling value**, `"enabled"`. A
Boolean was rejected: `EXTERNAL_MEMBERSHIP_ENABLED = True` copied between
environments, or truthy parsing of `"false"`, is where fail-open bugs live.

`external_membership_enabled()` returns `True` only when **both** conditions hold:

1. `settings.EXTERNAL_MEMBERSHIP_ROLLOUT == "enabled"`, compared with `==`
   against that literal. A missing attribute (`getattr(settings, …, "disabled")`),
   `None`, `""`, `True`, `1`, `"true"`, `"yes"`, a list or any other value is
   `False`: logged once at error level, never raised as an exception, never
   cached at import time. The accessor is a function precisely so that a test can
   override the setting and the next call observes it.
2. the deployed notification contract equals the requirement this code makes of
   it. The two values are **owned by different modules**, which is what makes the
   comparison meaningful:

   | Value | Owner | Meaning |
   |---|---|---|
   | `apps.notifications.audience.NOTIFICATION_CONTRACT_VERSION` | the notification producer (Phase 7) | the contract the deployed notification code implements; bumped by any change to `evaluate_notification`, `CLIENT_SAFE_EVENTS`, `payloads.py`, the render policy, the dispatcher check or the reference-resolution rules |
   | `apps.organizations.rollout.EXPECTED_NOTIFICATION_CONTRACT` | the consumer (Organization access and rollout code) | the contract this gate requires, written as a literal in `rollout.py` and changed only by a reviewed code change that ships with the gate |

   The consumer's literal is **not** imported from the producer module. Importing
   it would make the comparison `x == x` and hide exactly the deployment skew the
   check exists to catch; no other module may alias the two names either.

   The check is fail-closed on every abnormal outcome:

   | Outcome | Result |
   |---|---|
   | `apps.notifications.audience` is missing, or importing it raises (`ImportError` or any exception during import) | disabled; one error log per call |
   | `NOTIFICATION_CONTRACT_VERSION` is absent from the module (`AttributeError`) | disabled |
   | the value is not an `int` (string, `None`, tuple) | disabled |
   | the value differs from `EXPECTED_NOTIFICATION_CONTRACT` | disabled |
   | the accessor raises for any other reason | disabled — the caller catches, logs and refuses the write |

   A missing notification module, a missing version, an unexpected value, an
   import failure or a version mismatch all read as "not compatible", so none of
   them can enable external membership. The accessor returns `False` and
   `convert_membership_type` raises `ExternalMembershipDisabled`.

The second condition is a **compatibility prerequisite and nothing more**. It
proves that the notification module in this deployment is the one the design
describes. It does not prove that creation-time, render-time and dispatch-time
authorization are implemented, deployed, enabled, covered on every channel or
tested, and it must never be read as a security readiness certificate: a matching
constant next to a broken dispatch check satisfies this accessor. Readiness is a
separate, evidence-and-approval gate — the **External Membership Readiness Gate**
in migration plan §9.8 — and the flag is the last step of that gate rather than a
substitute for it.

**One transition writer, three approved creation paths.** The field has one
supported *transition* writer and a small, enumerated set of *creation* writers.
They carry different obligations and are not interchangeable:

| Category | Writer | Operation | Permitted type | Required guard |
|---|---|---|---|---|
| Authoritative transition | `convert_membership_type` (§9.5) | changes an existing membership | `internal → external`, `external → internal` | authorization, same-type no-op, `require_external_rollout()`, assignment revocation in both directions with **no** historical assignment restored, `authorization_version` bump and `MembershipTransition`, all in one transaction |
| Approved creation | `create_organization` | initial owner membership | `internal` only | literal value, not a caller argument; the organization-role invariant of §5.5 |
| Approved creation | `add_or_invite_member` (direct add) | membership for an existing verified user | `internal` only | literal value; role validated by `resolve_assignable_role` |
| Approved creation | `Invitation.accept` | membership creation or reactivation at acceptance | `internal` only | literal value, never read from the invitation, the form or the request; an existing external row is refused with `membership_external`, not converted |
| Migration | Phase 3 backfill (`organizations/0003_backfill_membership_role`) | one-time assignment to every existing row | `internal` only | migration-only; not application code |

The **writer manifest** that fixes these entries to confirmed source locations,
and the repository-wide audit that proves nothing else writes the field, are
normative in migration plan §9.7. This table states the policy they must match,
and neither document may describe a narrower allowlist. `Invitation` itself has
no type field, so invitation *creation* is not a membership writer at all.

A creation path may produce `internal` and nothing else. None of them accepts
`membership_type` — or an equivalent "make this a client" flag — as a keyword,
form field or request value from an untrusted caller, and none of them can
produce an `external` row. `Invitation.accept` is the only creation path that can
*encounter* an existing row of the other type, and its answer is refusal, not
conversion: the typed error `membership_external`, with the membership and the
invitation both unchanged (migration plan §5.6). Holding an invitation token
therefore never confers `organization.manage_members` authority and never
produces a type transition. They stay separate services because they differ in
authorization and role rules; if a later change centralizes them into one
constructor, the manifest is updated to describe the implementation that exists
rather than the one this document anticipated. Non-type updates are outside this
policy: `remove_member` (deactivation) and `MembershipRoleForm` (role change) do
not write `membership_type` and must not be admitted to the transition allowlist
merely because they update a `Membership` row.

**Prohibited writers.** Outside those five entries, all of the following are
prohibited: a direct `Membership.objects.create()` or `Membership(...).save()`;
an `update_or_create` or an unexpected `get_or_create` on `Membership`;
`bulk_create()` or `bulk_update()` that creates memberships or writes the type;
`QuerySet.update()` that sets `membership_type`; raw SQL that inserts a
membership or changes its type outside an approved migration; and any Admin, API,
HTML form, import, management command, background job or one-off script that
bypasses the paths above. A bulk import of clients is not exempt from the guard:
it needs its own dedicated service satisfying the four conditions below.

The guard sits inside the authoritative service: organization creation, direct
add, invitation acceptance, Admin, a management command, an import, a background
job or a one-off script either calls that function, cannot express a type at all,
or is a prohibited direct write. No alternate transition writer implements its
own weaker check.

```
require_external_rollout(*, new_type)
    if new_type != "external": return
    if not external_membership_enabled():
        raise ExternalMembershipDisabled("External memberships are not enabled.")
```

`convert_membership_type` calls it inside its validation block, after the actor
is authorized and after the same-type no-op return, and before the first write —
so a refused call deactivates no assignment, clears no role and writes no
`MembershipTransition`. The check depends on configuration rather than row state,
which is why it can precede every other mutation check without weakening it.

`new_type` is the *target* state. Internal → internal remains a no-op, and
**external → internal is always allowed**: bringing a client back inside, or
draining clients during a rollback, must never be blocked by the gate that
prevents new ones.

**Five layers, one of which is authoritative.** The guard is only as good as the
statement that nothing else transitions the field and that every creation path is
enumerated, and `Model.clean()` is not what makes that statement true:

| Layer | What it does | What it cannot do |
|---|---|---|
| 1. Authoritative service | `convert_membership_type` is the only supported transition writer; it runs `require_external_rollout()` before the first write and owns every transition invariant. Approved creation paths write `internal` as a literal | Nothing about creation is covered by it, so those paths are enumerated separately and checked by layers 3 and 5 |
| 2. Model validation | `Membership.clean()` repeats the rule, so a `full_clean()` caller gets a `ValidationError` before any SQL | It is **not** called by `save()`, `objects.create()`, `bulk_create()`, `bulk_update()`, `QuerySet.update()` or raw SQL; it is defensive only |
| 3. Write policy | Creating a membership or changing `membership_type` through bulk, `update()`, raw SQL or any non-manifest path is prohibited; a genuine bulk workflow needs its own service that applies the guard and every invariant per record in one transaction | It is a rule, not a runtime trap: it is enforced by review, the writer manifest (migration plan §9.7) and tests, not by an exception |
| 4. Database | `CHECK` constraints hold the structural invariants — valid types, the `membership_type` ⇔ `organization_role` pairing, one row per user per organization (§5.11) | A `CHECK` cannot read a Django setting or a contract constant, so the database does **not** enforce the rollout state |
| 5. Migration and rollout | The writer manifest, the repository-wide inventory and the readiness gate (migration plan §9.7, §9.8) make "no unapproved writer exists" a verified statement before activation | It gates activation, not individual writes; the service remains the runtime boundary, and a static inventory cannot prove the absence of a dynamic write |

**Coverage — every path that can produce `external`.** Each surface is covered by
the service call, by an approved creation path that writes the literal `internal`,
by a read-only field, or by validation that a `full_clean()` caller runs. None of
them assumes `clean()` is invoked automatically:

| Path | How it is covered |
|---|---|
| `convert_membership_type` (service, view, API action or command) | `require_external_rollout` in the validation block, before the first write |
| Organization creation (`create_organization`) | Writes `membership_type="internal"`; the value is not a caller-supplied keyword |
| Invitation creation (`add_or_invite_member`, `InvitationForm`) | `Invitation` has no `membership_type` field and no field that can express it; acceptance always creates an internal membership |
| Invitation acceptance (`Invitation.accept`) | Creates or reactivates with `membership_type="internal"` explicitly; the value is never read from the invitation, the form or the request; if the existing row is external it raises `membership_external` and consumes nothing |
| Direct membership creation (`add_or_invite_member`) | Writes `membership_type="internal"`; it is not a caller-supplied keyword |
| API membership writes (`MembershipViewSet`) | `membership_type` and `organization_role` are read-only on the viewset |
| HTML views and forms (`MembershipRoleForm`) | The form has no `membership_type` field |
| Django Admin (`MembershipAdmin`) | `membership_type` and `organization_role` are in `readonly_fields`, so the change form cannot submit a type; a staff user writing the field directly is a prohibited direct write (layer 3), not something `clean()` would catch |
| Management commands, imports, scripts, background jobs | No such writer exists today; any new one must call `convert_membership_type`, and the pre-activation inventory and readiness gate (migration plan §9.8) must list it before the gate can be enabled |

**Model validation is defensive, not the boundary.** Django does not call
`full_clean()` from `save()`; `objects.create()` is `save()` with kwargs;
`bulk_create()`/`bulk_update()` emit SQL without per-instance validation;
`QuerySet.update()` emits an `UPDATE` and never instantiates the model;
`loaddata` and raw SQL do not involve the model layer at all. `clean()` therefore
protects exactly the callers that ask for it:

```
if self.membership_type == "external" and not external_membership_enabled():
    raise ValidationError({"membership_type": "External memberships are not enabled."})
```

It stays because an admin form, a `ModelForm` and any explicit `full_clean()`
should fail early with a readable error, and because a direct write that is later
validated is rejected there. No document in this set describes it as the
guarantee, and no test may assume it runs implicitly. It is a validation rule
rather than a database constraint because the gate is configuration and a `CHECK`
cannot read settings; that is also why the service call is mandatory rather than a
convenience.

**Bulk and direct writes.** `bulk_create()`, `bulk_update()`, `QuerySet.update()`
and raw SQL must not create a membership or change `membership_type`. If a bulk
workflow is genuinely required — importing hundreds of clients, say — it is a
dedicated service that (a) calls `require_external_rollout()` for the batch and
re-checks the target type per record, (b) applies the same authorization, role and
assignment invariants as the single-record path, (c) locks and re-reads every
affected membership inside one transaction, and (d) writes one
`MembershipTransition` per affected row. A bulk path that cannot honour those four
conditions is not permitted and the affected records are converted one at a time.

No signal, `pre_save` hook or `clean()` override is claimed as interception.
Detection is explicit and inventory-based. The writer manifest records, for each
approved writer, its category, its operation, whether it creates or transitions a
membership, its permitted type, the guard it must apply and its confirmed source
location; the normative manifest is migration plan §9.7. Around that allowlist
the repository-wide audit must show six things:

1. every assignment or write to `membership_type` belongs to the transition
   service, an approved creation path or the backfill;
2. every Membership construction belongs to an approved creation path or a
   migration;
3. no alternate path can produce `external`;
4. no unapproved `bulk_create()`, `bulk_update()`, `QuerySet.update()` or raw SQL
   write exists;
5. every API, HTML, invitation, Admin, management-command, import, background-job
   and script entry point routes through an approved writer; and
6. the inventory is re-run for every release that changes membership creation or
   transition behaviour.

A new manifest entry needs a stated reason in review. A CI check that fails when a
writer appears outside the manifest is a **future implementation requirement** —
no such check exists today, and no document here claims one does.

This is a static control and is described as one: a text search or an allowlist
cannot prove the absence of a dynamically constructed write, in-process
interception of `update()` or raw SQL is not reliable, and code review for
dynamic or indirect writes is part of the control rather than a formality. A
PostgreSQL trigger reading a per-transaction setting is the only mechanism that
could enforce the gate inside the database; it is not designed here, not
implemented, and nothing in these documents relies on it.

**What the guarantee is, and what it is not.** While the rollout is disabled,
external membership creation is prohibited through every supported application
path; the transition service is the only supported way to change an existing
membership's type; and the approved creation paths may create internal
memberships only. That is an application-level guarantee backed by the writer
manifest, tests, code review and release approval. It is **not** a claim that an
arbitrary ORM, `loaddata` or database write is technically impossible: Django
model validation does not prevent one and the database cannot read the setting.
The sentence "`external` is unreachable" describes supported code paths only and
is not used in this document set as an absolute.

**What the gate does not do.** Disabling it prevents *new* external memberships.
It does not make an existing one safe, it does not deactivate it, and it does not
change what that member can read. Those are separate operations (the rollback
bullets below, and migration plan §9.7), and no document may claim the flag alone
revokes anything. Enabling it does not make a deployment ready either: it records
a decision already taken under §9.8, and no document may claim the flag alone
certifies readiness, because the accessor cannot observe a test run, a review or a
missing channel adapter.

**Rollback — two situations that are not interchangeable.**

- **Phase 7 controls still deployed.** Set `EXTERNAL_MEMBERSHIP_ROLLOUT =
  "disabled"`. New creation and conversion stop; existing external members keep
  the Phase 7 confinement (creation refusal, render fallback, dispatch check),
  because that code is still running. Nothing is revoked.
- **Phase 7 code is being removed.** Disabling the gate is the *first* step, not
  the last: the client routes are withdrawn and every external membership is
  deactivated (a reversible `deactivate_external_memberships` command, never a
  delete) **before** the authorization code is reverted. Reverting the dispatch
  check while an external membership can still receive a notification restores
  exactly the behaviour audit AC-23 records.

**Activation is the last step of a gate, not a setting change.** The flag is set
to `"enabled"` only after the **External Membership Readiness Gate** (migration
plan §9.8) is satisfied for that environment and explicitly approved by the
authorized release owner. The gate requires recorded evidence for each control —
creation-time authorization, render-time re-check, dispatch-time re-check
immediately before the provider send, pending-delivery suppression, internal-only
event exclusion, independent publication enforcement, Web Push/Telegram/WhatsApp
parity, retry behaviour, membership and `ProjectMembership` revocation, passing
security tests, a complete inventory of notification entry points, and a verified
match between deployed code and the approved contract. This accessor cannot
observe any of that; it verifies the contract version and the flag. Missing or
malformed evidence reads as not ready and leaves the gate closed, and readiness is
re-established separately for every deployment and after every rollback.

### 9.7 Invitation authorization lifecycle (creation ⇄ acceptance)

**The gap this closes (F-C).** The existing method is
`Invitation.accept(self, user) -> Membership` (`apps/organizations/models.py:245`):
`user` is the **invitee**. Requiring `require_grantable` "on acceptance" would
therefore evaluate the invitee's permissions, and a person with no authority in
the organization would acquire the authority to approve their own role by holding
a token. The invitee's authentication proves identity; the grant authority belongs
to someone else, and this section says who, checked when.

**The persisted inviter is the grant authority.** `Invitation` already carries
`organization`, `email`, `role`, `token`, `invited_by` (nullable `SET_NULL`),
`expires_at`, `accepted_at` and `revoked_at`
(`apps/organizations/models.py:167-191`). No new column is needed for the
contract, and `Invitation` deliberately has **no** `membership_type` field, so an
invitation can never express a type.

*At creation* (the invitation branch of `add_or_invite_member`, and
`InvitationForm` once the Phase 3 step removes `owner` from its choices), in one
transaction:

1. the actor is authenticated and active, and is recorded as the invitation's
   `invited_by`;
2. the actor holds `organization.manage_members` in the target organization
   through an active internal membership (the ordinary `has_permission` check,
   §12);
3. the proposed role passes
   `resolve_assignable_role(..., scope_type="organization")` — active,
   organization-scoped, owned by the target organization, never a global
   template (§5.2);
4. `require_grantable(actor, role, organization=target)` passes, so the actor
   cannot invite anyone into a role that reaches beyond their own permission set
   (§7.4);
5. the organization, the intended role and the inviter are written on the row, and
   `accepted_at`/`revoked_at` stay `NULL`.

A refusal at any step writes nothing. The invitee supplies nothing but the token
and their own authenticated identity: the role is read from the row created in
step 5, never from a form, a request value, a default or an invitee-supplied
field.

*At acceptance* (`Invitation.accept`), in one transaction with the invitation row
locked (`select_for_update`):

1. **Identity and address.** The authenticated user's email equals the
   invitation's, and the account's email is verified — the existing checks, kept;
2. **State.** The invitation is actionable: not accepted, not revoked, not
   expired; its organization is read from the row (never from the session or a
   request parameter) and is still `is_active`;
3. **Inviter resolution.** `invited_by` is read from the persisted row. `NULL`,
   an inactive inviter or a deleted one fails closed;
4. **Inviter authority, re-read now.** The inviter's membership in that
   organization is active and `internal`, and they currently hold
   `organization.manage_members` there. A membership revoked, deactivated or
   converted to `external` since creation denies acceptance;
5. **Role revalidation.** The invitation's role is re-resolved through
   `resolve_assignable_role(..., scope_type="organization")` and re-checked with
   `require_grantable(inviter, role, organization=...)` against the inviter's
   **current** permission set. A role deactivated, moved, re-scoped, or given a
   permission beyond the inviter's set since creation denies acceptance;
6. **Existing-row rule.** If a row already exists for (organization, user) it is
   `internal` and the acceptance semantics of migration plan §5.6 apply
   (reactivate an inactive row with the invitation's role; an already-active row
   is idempotent success). An `external` row of either state raises
   `membership_external` and consumes nothing (§9.6);
7. **Write, then schedule.** Only after 1–6: in the transaction, create or
   reactivate the membership with `membership_type="internal"` as a literal, with
   the revalidated role, and set `accepted_at`; then, still inside that
   transaction, call `add_authorization_version` for this organization only, which
   first requires `connection.in_atomic_block` on this transaction's connection —
   outside it, `authorization_version_transaction_required` is raised with nothing
   registered and nothing mutated — then validates the absent key **now** —
   `authorization_version_conflict` aborts the transaction at this point, so
   neither the membership nor `accepted_at` commits — and registers the in-memory
   assignment with `transaction.on_commit(..., using=alias)` (§9.5, operation B). The session value is never assigned before commit, and the
   durable write is `SessionMiddleware.process_response`, after it (§9.5,
   persistence boundary). A callback that fails after the commit leaves the
   membership and the consumed invitation in place, stores no entry, and surfaces
   an error instead of a success page; the next request fails closed for this
   organization only, and reauthentication is the only recovery.

A failure in steps 1–6 raises a typed error and writes nothing: no membership is
created, no existing membership is modified, `accepted_at` stays `NULL` so the
invitation is still actionable or revocable, and no log line carries object
content. There is **no** fallback to the invitee's permissions, no downgrade to a
lesser role, no substitution of a default role, and no retry that skips a failed
step. Holding a token confers nothing beyond the right to be the invitee.

**Typed refusals (planned, none implemented):** `invitation_expired`,
`invitation_revoked`, `invitation_consumed`, `invitation_email_mismatch`,
`invitation_email_unverified`, `inviter_missing`, `inviter_inactive`,
`inviter_not_member`, `inviter_not_permitted`, `role_not_assignable`,
`role_not_grantable`, `membership_external`. Each is a fixed code with no object
content, and each leaves the invitation and every membership unchanged.

**Recorded, not invented.** The contract needs no schema change: `invited_by`,
`organization`, `role` and `expires_at` already carry what steps 3–5 read, and the
role is resolved rather than trusted. What follows is the normative contract, and
then the one product question the approved decisions do not answer:

**The normative contract is refusal, and it is not ambiguous.** When the persisted
inviter has lost the authority to grant before acceptance, `Invitation.accept`
**refuses**: `inviter_not_permitted` when the inviter no longer holds
`organization.manage_members` through an active internal membership, and
`role_not_grantable` when the invitation's role now contains a permission the
inviter does not hold. Nothing is created or modified, `accepted_at` stays `NULL`,
and the invitation remains actionable by a currently authorized actor or
revocable through `revoked_at`. This follows directly from the rule that the
persisted inviter is the grant authority: an authority that has lapsed cannot
lend itself out. It is required behaviour, not an interim default, and every
planned test asserts it (§5.6, §5.7 of the migration plan).

The invitee is **never** the grant authority under any policy. Their
authentication proves identity only; no code path re-authorizes an invitation
against the invitee's permissions, and no refusal falls back to them. A deleted
inviter is the same case, because `invited_by` is `SET_NULL` and a `NULL` inviter
fails closed (`inviter_missing`).

**OPEN-8 records a future product question, not a gap in this contract.** The
alternative — treating the invitation as an organization-owned offer and
re-authorizing it at acceptance against whoever *currently* administers the
organization — changes who the granting actor is and how that is recorded. No
approved requirement answers it, so it is neither implemented nor available as an
implementation choice: adopting it would need an explicit product decision and a
design revision restating this section and AC-22. Until then refusal is the only
permitted behaviour, and it is what the tests assert. *Blocks:* nothing. Refusal
is required from the first implementation of `Invitation.accept` and no phase
waits on this question; a future decision would be recorded before Phase 7
enables external memberships, never during it.

Acceptance remains an approved creation path under AC-25: it writes `internal`
only, it is never a transition writer, and it grants the invitee no
`organization.manage_members` authority (§9.6).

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

**FACT — what the repository does today.** Verified at `d87b4f2`:

- `notify()` (`apps/notifications/services.py`) takes `recipient`,
  `organization`, `event_type`, `title`, `body`, `url`, `task`, `ticket` and
  `actor`. It checks only that the recipient is active and is not the actor. It
  never reads a membership, a membership type, a project assignment or a
  publication state — `membership_type` does not exist yet.
- `target_channels()` (`apps/notifications/preferences.py`) always returns
  `Channel.IN_APP` and appends an external channel when the channel is available,
  a verified destination exists, and no `NotificationPreference` row disables it.
  A preference is the only recipient-side filter, and channel availability is
  operator configuration, not authorization.
- `notify()` then unconditionally creates the `Notification` row, one `SENT`
  in-app delivery row, and one `PENDING` delivery row per external channel.
  Nothing can refuse the notification itself.
- Event helpers (`apps/notifications/events.py`) interpolate `task.title`,
  `project.name`, priority labels and up to 200 characters of comment text into
  `title`/`body`.
- Providers send `notification.title`, `notification.body` and `notification.url`
  verbatim (`providers/webpush.py:106-117`, `providers/telegram.py:52-60`,
  `providers/whatsapp/provider.py:78-82`).
- `notification_list` filters `recipient=request.user` only, and the template
  renders `{{ notification.title }}` and `{{ notification.body }}` directly.
  `NotificationViewSet` is `IsRecipient`-scoped and serializes the same fields
  (`apps/api/views.py:330-347`).
- `dispatch_due()` (`apps/notifications/dispatcher.py`) selects due `PENDING`
  rows, locks each row, checks that the provider is configured, and sends. It
  re-reads no membership, scope or publication state, and a retry goes through
  the same path.
- `open_notification` validates the URL with `safe_redirect_target` and that the
  notification's organization still has an active membership. It does not resolve
  the referenced object through the object policy
  (`apps/notifications/views.py:84-125`).

**No document may describe any of these guards as existing.** The three
authorization layers in §10.2 are requirements for Phase 7, not a description of
the current code.

**REQUIREMENT — a recipient relationship is not authorization.** Delivery is a
historical fact; reading is a current decision. Ownership of a `Notification` row
grants access to that row, never to the content it describes, never to the
destination it names, and never to a future external send.

**REQUIREMENT — three authorization layers, all mandatory.**

| Layer | Question | Section |
|---|---|---|
| Creation | May this recipient receive this event at all, and is the payload safe for them? | §10.2b–d |
| Render / open | May this recipient see this content and follow this link *now*? | §10.2e |
| Dispatch | Is this pending external delivery still authorized immediately before the provider send? | §10.2f |

**DECISION — external members are never recipients of internal event types.**
`CLIENT_SAFE_EVENTS` starts empty. Publishing does not fan out notifications in
the first implementation; a client-visible event type is added only together with
an explicit audience classification and a client-safe payload (§10.2a–d).

Notifications are **never deleted** when content is unpublished or when a
membership changes type: deletion destroys the audit trail and cannot undo what
was already delivered. They become unreadable instead (§10.2e).

### 10.2 Notification audience, payloads, and delivery authorization

Five controls on one existing delivery path. (a) is the audience model, (b)–(d)
are creation time, (e) is render time, (f) is dispatch time, (g) is the membership
transition, (h) is the scope boundary.

**(a) The audience model.**

Every event type is classified once, in code, in
`apps/notifications/audience.py`:

| Audience | Meaning | Recipients |
|---|---|---|
| `internal` | The event describes internal work: assignment, internal comment, status or priority change, ticket activity | Internal members with current access to the referenced object |
| `client` | The event describes content published to the client | Members with an active project assignment **and** current access to the published projection |
| `none` | Not eligible for notification | Nobody; the event is recorded but not notified |

`CLIENT_SAFE_EVENTS` is the set of `client` events and is initially empty. The
classification is a property of the event type and the referenced object, never of
the caller's arguments: a `notify()` call cannot promote an event by passing a
flag, a URL, an event name or an organization id.

**A visible parent object does not make its parts client-safe.** A published Task
does not publish its comments, its activity rows, its assignee, its priority or
its due date (§10). Each is separately classified, and an `internal` event stays
`internal` even when it points at a published Task.

**(b) Creation-time authorization — the one place that decides.**

`notify()` stops being a generic writer. The smallest fitting shape for this
modular monolith is one policy function plus the existing service:

```
evaluate_notification(*, recipient, organization, event_type, object_ref, actor)
    -> Decision(allow: bool, reason: str, audience: str)
```

`Decision.reason` is a short code (`membership_missing`, `membership_external`,
`object_not_visible`, `not_published`, `event_internal_only`, `ambiguous`), safe
to log and to store, and never containing object text.

Inputs, all resolved server-side from the database inside the caller's
transaction:

1. the recipient's **active** `Membership` in `organization` — no row, or an
   inactive row, denies;
2. `membership.membership_type` and, for a client event, the recipient's active
   `ProjectMembership`;
3. the event type's audience from (a);
4. the referenced object, loaded **tenant-scoped** through
   `apps/access/policies.py` (`Task` / `Ticket` / `Comment` / `Activity`), never
   by trusting an object the caller passed;
5. for a `client` event, publication state (`published_at`, `visibility`) and
   whether the field in question is part of the client projection;
6. the actor, for display-name resolution only.

Rules:

- an `internal` event is allowed only for an `internal` recipient that currently
  passes the object's own visibility policy;
- a `client` event is allowed only when the recipient holds an active assignment
  that admits the object, the object is published, and the field being
  communicated belongs to the client projection;
- a `none` event is refused for every recipient;
- anything that cannot be established — missing membership, missing object,
  object in another organization, unknown event type, unknown organization —
  **denies**. The default is deny.

`notify()` then:

1. calls `evaluate_notification(...)`;
2. on `allow=False` returns `None` and writes nothing: no `Notification`, no
   delivery row, no provider call. The reason code is logged at debug level with
   the recipient id and never with object text;
3. on `allow=True` builds the payload through `payloads.py` (§10.2d), writes the
   `Notification` and its `NotificationDelivery` rows through `target_channels()`
   unchanged, and commits in the caller's transaction.

At creation time a `client` event is not sent to an external recipient over a
channel the recipient has not opted into, and `target_channels()` remains the
consent and destination gate. An `internal` event is refused for an external
recipient before channel resolution runs, so an available channel can never
rescue a denied event.

The existing early returns (actor is the recipient, inactive user) remain
*additional* to the policy, not a substitute for it.

**Transaction boundary.** The policy reads and the writes happen in the caller's
`@transaction.atomic` block, exactly as today: a business change and its
notification commit or roll back together. Authorization is a read and adds no
lock beyond the object read the caller already performs; the transition path
(§10.2g) takes its own row lock.

**Why one function and not a policy hierarchy.** The caller set is small
(`events.py`, the transition service, `channels.py` for test messages), the inputs
are six, and a class per event type buys nothing here. What matters is that
`events.py` cannot bypass the decision: `payloads.py` takes a `Decision`, and
`notify()` is the only writer of `Notification`.

**(c) The creation-time invariant.**

> No `Notification` row exists for a recipient who was not authorized for its
> event at creation time, and no `NotificationDelivery` row exists for a
> recipient/channel pair that was not eligible at creation time.

It is enforced by `notify()` being the only writer. Migrations and admin are not
content writers (audit AC-13 covers admin).

**(d) Payloads.**

| Field | Stored value |
|---|---|
| `event_type` | unchanged, from the `EventType` catalog |
| `audience` | `internal` or `client`, copied from the `Decision` |
| `object_type`, `object_id` | `task` / `ticket` / `comment`, uuid — a reference, not a capability |
| `title` | generic, from `payloads.py`: "New activity on a task" |
| `body` | generic: "Open DeskFlow to see the current details." |
| `url` | left empty at rest; the route is derived from the resolved object at render time |
| `payload_safe` | `True` for rows written by this path |

No task title, project name, priority, comment excerpt, assignee name, actor email
or `Activity.metadata` is stored in a new notification, in any channel.
`payloads.py` is the only place an outbound body may be composed and it has no
access to the object's text fields; a provider can therefore only send what the
policy allowed.

**A reference is not automatically safe.** `object_id` is resolved through a
tenant-scoped query at every read; the id alone proves nothing, and a reference to
an object the recipient cannot read produces the fallback in (e), not a link.

**One authoritative reference (F-07, F-09).** `object_type` + `object_id` are the
authoritative reference for authorization, rendering, link derivation and the
dispatch re-check. `Notification.task` and `Notification.ticket` already exist as
nullable `CASCADE` foreign keys (`apps/notifications/models.py`); they are retained
as **lifecycle** references only — they preserve the existing cascade behaviour
when a task or ticket is deleted — and are never consulted to decide access or to
choose a different object. Three types are supported and no others; `object_type`
of `""`, `NULL` or anything else is "no reference" and renders the fallback.

| `object_type` | Resolves to | Tenant check (all must hold) | Expected legacy FK state |
|---|---|---|---|
| `task` | the `Task` itself | `task.organization_id == notification.organization_id` | `Notification.task_id == object_id`, `ticket_id IS NULL` |
| `ticket` | the `Ticket` itself | `ticket.organization_id == notification.organization_id` | `Notification.ticket_id == object_id`, `task_id IS NULL` |
| `comment` | the `Comment` itself — **never** its parent Task or Ticket | `comment.organization_id == notification.organization_id`, and the comment's single parent — exactly one of `task`/`ticket`, per `comment_has_exactly_one_target` — belongs to the same organization | that one parent is mirrored: `comment.task_id` set (so `ticket_id IS NULL`) ⇒ `Notification.task_id == comment.task_id`, `ticket_id IS NULL`; `comment.ticket_id` set (so `task_id IS NULL`) ⇒ `Notification.ticket_id == comment.ticket_id`, `task_id IS NULL`. Neither `both NULL` nor `both set` is a reachable comment state |

`Comment` already carries `organization`, a nullable `task` and a nullable
`ticket` (`apps/activity/models.py:99-129`), so the parent relationship lives on
the row and needs no new column and no direct comment FK on `Notification`. The two
columns are nullable but the parent is not optional: the existing `CHECK`
constraint `comment_has_exactly_one_target` (`apps/activity/models.py:139-145`)
admits exactly one of them, so "no parent" and "two parents" are not representable
states and this contract has no case for either. The cross-table half cannot be a
`CHECK`: `comment.organization_id` must equal the one parent's organization, which
`add_comment()` enforces at creation (`apps/activity/services.py:46-88`) and every
read path re-checks. A row that violates that rule — or one that reaches the table
past the constraint, through raw SQL or a disabled constraint — is inconsistent and
fails closed exactly like a missing object, and is never resolved through either
FK.

- `notify()` writes both representations from the same source in the same
  statement, so a new row cannot point at two different objects. For a comment
  reference that means `object_type="comment"`, `object_id = comment.pk`, and the
  legacy FK mirroring the one parent that is set (`comment.task_id` or
  `comment.ticket_id`);
- a comment's parent is read from the `Comment` row and nowhere else. There is no
  branch for a parentless or double-parent comment: `comment_has_exactly_one_target`
  rejects both at insert, and a row that reaches the table past the constraint is a
  corrupted reference that renders the fallback in (e);
- every read path resolves `object_type` + `object_id` to **that** object. A
  comment reference never resolves to the parent, and the legacy FK is not a
  fallback when the generic reference is missing or unusable;
- the legacy FKs exist only for their documented lifecycle purpose — the existing
  `CASCADE` behaviour when a task or ticket is deleted — and **never** authorize
  access, never widen it, and never select a substitute object. A parent FK that
  matches `comment.task_id` is a consistency fact, not an alternative grant: the
  decision is made on the `Comment` row through §8.3, and the task is consulted
  only as a consistency check;
- a row whose generic reference disagrees with the expected legacy state above,
  whose `object_type` is unsupported, or whose object is missing, cross-tenant or
  no longer visible, fails closed and renders the fallback in (e) — it is never
  resolved through the FK instead;
- the migration backfills `object_type`/`object_id` **from** the existing FK,
  deterministically and without rewriting text (migration plan §9.3). It cannot
  produce `comment`, because no existing row carries a comment reference; that
  type appears only from Phase 7 code onwards;
- the legacy fields are removed only in a later contract step: they stay until the
  cascade behaviour is either no longer needed or expressed by the generic
  reference, and that decision belongs to Phase 8 (migration plan §10.1).

**(e) Render-time authorization.**

Three distinct permissions, three distinct outcomes:

| Question | Answer |
|---|---|
| May the user read their own `Notification` row? | Yes — `recipient=request.user`. Ownership is all it grants. |
| May the user see title, body, actor and object details? | Only through a current authorization decision on the referenced object. |
| May the user follow the link? | Only after the destination's own view or policy admits them. A same-origin URL is not permission. |

The rule, applied by the inbox, the API list/retrieve, `open_notification`, and
every renderer that builds from a stored row:

1. resolve the row scoped to `request.user`;
2. for `audience == "client"`, resolve the object's published client projection;
   for `audience == "internal"`, resolve the object through the internal policy;
3. if the recipient no longer passes that policy — membership revoked, membership
   converted, project assignment revoked, role revoked, task unpublished, task
   moved — render the fallback:
   **"You have an earlier notification that is no longer available"**, with no
   title, body, project name, actor, object type or count, and do not follow the
   link;
4. if the policy passes, render the stored generic text and let the destination
   view perform its own authorization on navigation.

`open_notification` becomes: mark read → resolve the referenced object through the
policy → on success redirect to the object's canonical route, re-derived rather
than read from the stored string → on failure, the existing informational message
and the inbox. This keeps the two verified controls already in place
(`safe_redirect_target` and the organization membership check) and adds the
missing object decision (audit AC-12).

**Legacy rows.** Rows written before this design contain internal text in
`title`/`body`. The migration sets `audience` from the recipient's membership type
at migration time and `payload_safe=False` for every pre-existing row, and
rewrites no text. Rendering applies one rule:

- if the recipient currently passes the policy for the referenced object, the
  stored text may be shown — they can already read that text at the source;
- otherwise the row renders as the fallback above.

`payload_safe` is a stored column rather than a template condition because the
answer depends on the row, and a template condition is one `{% if %}` away from
showing the text anyway.

**Default is fail-closed for anything unclassified.** A row with
`payload_safe=False`, a null `object_id`, an unknown `object_type`, or an
`audience` the renderer does not recognize renders the fallback. Rows written
before `membership_type` existed are not assumed safe because no external member
existed then; §10.2g explains why that assumption is wrong.

**(f) Dispatch-time authorization.**

The dispatcher is the last point before a provider accepts a message, so it
re-checks. For every delivery it is about to send:

1. load the authoritative `Notification` and `notification.recipient`;
2. re-run `evaluate_notification(...)` with the notification's stored
   `organization`, `event_type`, `audience` and object reference;
3. re-check destination validity and consent: `user_has_channel()` (verified push
   subscription, verified Telegram chat, verified and currently opted-in WhatsApp
   number) and `preference_enabled()` for that event type and channel;
4. if any step denies, or cannot be established, mark the delivery `SKIPPED`,
   store a **reason code** (`authorization_revoked`, `membership_external`,
   `object_not_visible`, `not_published`, `destination_invalid`,
   `preference_disabled`, `reference_invalid`) in `last_error`, and send nothing.
   The code is a fixed string and never contains a title, body, URL, object id or
   provider response;
5. only then call `provider.send(delivery)`.

`SKIPPED` is terminal for an authorization denial: retrying a denied decision
cannot become allowed without a later authorization event, and a retry after one
re-checks from the top anyway. Transport failures keep the existing retry/backoff
behaviour unchanged. `Channel.CHANNEL_TEST` stays on its explicit test path: a
user-requested test message is not an audience event and carries no object
reference, so it is authorized as itself rather than through
`evaluate_notification`.

**Retries cannot bypass the check.** `schedule_retry()` leaves the row `PENDING`
with a later `next_attempt_at`; `dispatch_due()` selects it again and step 2 runs
again. `_attempt()` is the only caller of `provider.send`, and the check lives at
its top, so no retry, batch, manual re-run or `dispatch_delivery()` call can reach
a provider without it.

**Concurrency and the provider acceptance boundary.** A membership conversion
(§10.2g) and a dispatcher run can interleave:

- the dispatcher holds `SELECT … FOR UPDATE` on the delivery row while it checks
  and sends;
- the transition writes membership state in its own transaction and does not wait
  on that row;
- the check is therefore *as late as possible*, not atomic with the send. The
  guarantee, stated honestly: **a delivery whose authorization was revoked before
  the check runs is suppressed; a delivery that has already crossed the provider
  acceptance boundary cannot be recalled.** A database transaction cannot undo a
  remote send, and this design does not claim otherwise;
- the window is bounded by one provider call. The mitigation is preventive:
  payloads carry no object text (§10.2d), so a message that wins the race carries
  nothing sensitive.

Idempotency: the `(notification, channel)` unique constraint is unchanged; a
suppressed delivery stays one row and is not recreated, so repeated dispatcher
runs converge on the same terminal state.

**(g) Membership transitions.**

`NotificationPreference` is the only consent record the application has, and it is
**account-wide**: the fields are `user`, `channel`, `event_type` and `is_enabled`,
unique on `(user, channel, event_type)` (`apps/notifications/models.py`), with no
organization column and no membership link. A row with `is_enabled=False`
disables that channel for that event type for that person everywhere; absence of
a row means enabled. It is not a permission record.

**DECISION — a tenant transition never writes a preference.** The row has no
tenant, so writing it during a conversion in Organization A would silently change
the same person's notification behaviour in Organization B — a cross-tenant side
effect from an operation that must be bounded by one membership. Therefore:

- **Internal → external, in the transition transaction:** mark every `PENDING`
  external `NotificationDelivery` for that user and organization `SKIPPED` with
  reason `membership_external`; leave every `NotificationPreference` row, every
  `PushSubscription`, `TelegramLink`, `WhatsAppLink` and every `Notification` row
  exactly as it is.
- **External → internal:** nothing is re-enabled, no subscription or opt-in is
  recreated, and no preference row is written, mutated or restored. Old
  suppressed deliveries stay suppressed; the notifications behind them are
  re-evaluated at render time like any other row.
- **Cross-tenant consequence, stated as a test:** an external membership in
  Organization A does not suppress otherwise authorized internal notifications
  for the same person in Organization B. Quiet is an account-wide choice the user
  makes themselves.
- **Why proactive suppression of deliveries still exists:** it makes the common
  case immediate and observable. It is **not** the guarantee — the check in (f) is
  mandatory and runs even for a row created or retried after the transition. A row
  created after the transition is refused at creation time by (b), and delivery
  suppression is now the only proactive control on this path.
- **Already-delivered messages are unaffected.** Suppressing a pending row only
  stops what has not yet left the application.
- **A preference is not an authorization.** `preference_enabled()` answers "did
  this person opt out of this channel for this event type", never "may this person
  see this object". The mandatory boundary remains the membership and object policy
  in (b), (e) and (f); treating a preference as the control is exactly the
  assumption this phase removes.
- **No schema change here.** Organization-scoped preferences are explicitly out of
  scope for this design; if they are wanted later they are a separate design with
  their own migration, not a side effect of the membership work.

**(h) In scope and out of scope.**

| In scope (Phase 7) | Out of scope (unchanged) |
|---|---|
| `audience`, `object_type`, `object_id`, `payload_safe` fields and their migration | The outbox model, `dispatch_due` batching, retry/backoff, `NOTIFICATION_MAX_ATTEMPTS` |
| `audience.py` classification, `evaluate_notification`, `payloads.py` | Provider adapters, credentials, webhook protocols, delivery receipts |
| Creation-time refusal in `notify()` | Channel set and availability rules; no new channel |
| Render-time authorization in inbox, API and `open_notification` | A queue, broker, Celery, Redis or any new delivery infrastructure |
| The one check at the top of `_attempt()` | Provider message editing or deletion used as a recall mechanism |
| `SKIPPED` suppression with a reason code, and pending-delivery suppression in the transition | Notification deletion or rewriting as a revocation mechanism |
| Legacy `payload_safe=False` handling and the fallback | Email, SMS, or any channel the product does not already have |

**DECISION.** The access-control work changes *what* may be delivered, *when* it
may be rendered, and *whether a pending send is still authorized*; it does not
change *how* a message travels. §1.2 rules out a transport redesign, and this
section adds one check inside the existing dispatcher — the distinction is
between infrastructure and the decision that infrastructure is asked to carry
out.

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
   or a per-organization session `authorization_version` mismatch (§9.5) ⇒ deny.
   An external membership is not rejected here; it is confined by steps 3 and 6.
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
   `TEAM_PERMS(scope)`, with every role admitted only through `usable_role()`
   (own tenant, exact scope, active, never a global template — §5.2), and — for
   external members — the `EXTERNAL_PERMISSION_ALLOWLIST`. Failure ⇒ deny.
7. **Object visibility.** For a Task, Comment, Activity or client projection
   apply §8.3 and §10. A permission never overrides the audience filter, and the
   audience filter never grants a permission.
8. **Deny by default.** An unknown code, unknown scope, missing context object or
   any exception inside a policy returns `False`. There is no permissive
   fallback and no exception swallowing.

```
resolve(U, O, session):                           # per request only
    M = active membership (U, O)                  # 1 query with organization_role
    if M is None or not O.is_active: return None
    # Per-organization session entry (§9.5). A missing, malformed or different
    # value is a mismatch for this tenant. It is never repaired here, never
    # defaulted to 0, and never read for an organization without a membership.
    versions = session.get("authorization_versions")
    if not isinstance(versions, dict): return None
    stored = versions.get(str(O.pk))
    if not isinstance(stored, int) or isinstance(stored, bool): return None
    if stored != M.authorization_version: return None
    org_perms = set()
    if M.membership_type == "internal" and usable_role(M.organization_role, O, "organization"):
        org_perms = perms(M.organization_role)
    return Context(U=U, O=O, M=M, org_perms=org_perms,
                   project_cache={}, team_cache={})

admitted(ctx, scope):
    if scope is a Project:
        if scope.organization_id != ctx.O.pk: return False   # tenant boundary
        return active ProjectMembership(scope, ctx.U).exists() \
               or "organization.access_all_projects" in ctx.org_perms
    if scope is a Team:
        if scope.organization_id != ctx.O.pk: return False
        if ctx.M.membership_type == "external": return False   # design §5.7
        return active TeamMembership(scope, ctx.U).exists() \
               or "organization.access_all_teams" in ctx.org_perms
    return False

project_perms(ctx, P):
    if P is None: return EMPTY
    if P.pk in ctx.project_cache: return ctx.project_cache[P.pk]
    if P.organization_id != ctx.O.pk: return EMPTY        # tenant boundary
    if not ctx.M.is_active or not admitted(ctx, P): return EMPTY
    perms = set()
    for pm in active ProjectMembership(P, ctx.U).select_related("role"):
        perms |= role_perms(pm.role)                      # usable_role: own tenant, "project", active
    ctx.project_cache[P.pk] = perms
    return perms

team_perms(ctx, T):
    if T is None: return EMPTY
    if not ctx.M.is_active: return EMPTY
    if ctx.M.membership_type == "external": return EMPTY  # requirement 2.2
    if T.organization_id != ctx.O.pk: return EMPTY
    if not admitted(ctx, T): return EMPTY
    ... active TeamMembership rows ...

can(ctx, code, *, project=None, team=None, obj=None):
    # 1. A valid context and a catalog entry, or deny. Anything that is not a
    #    Context — None, a dict, a request, an object without M/O/org_perms — is
    #    rejected before an attribute is read, so a caller's bug cannot become
    #    an exception or an accidental allow.
    if not isinstance(ctx, Context): return False
    if not ctx.M.is_active: return False
    perm = CATALOG.get(code)
    if perm is None: return False
    # 2. A supplied object must belong to the active organization.
    if obj is not None and getattr(obj, "organization_id", None) != ctx.O.pk:
        return False
    # 3. Exactly one scope object, of the code's own scope: proved to be in this
    #    tenant and proved to own the supplied object, all BEFORE any permission
    #    set is consulted, so ctx.org_perms can never satisfy a scoped code
    #    across a tenant boundary or against a different scope object (F-E).
    if perm.scope == "project":
        if project is None or project.organization_id != ctx.O.pk: return False
        if team is not None: return False                 # wrong scope argument
        if obj is not None and getattr(obj, "project_id", None) != project.pk:
            return False
        if not admitted(ctx, project): return False       # §8.1 gate, evaluated
                                                          # before any permission
        return perm in ctx.org_perms or perm in project_perms(ctx, project)
    if perm.scope == "team":
        if team is None or team.organization_id != ctx.O.pk: return False
        if project is not None: return False              # wrong scope argument
        if obj is not None and getattr(obj, "team_id", None) != team.pk:
            return False
        if not admitted(ctx, team): return False           # §8.1 gate, before any
                                                          # permission; refuses an
                                                          # external membership
        return perm in ctx.org_perms or perm in team_perms(ctx, team)
    if perm.scope == "organization":
        if project is not None or team is not None: return False   # wrong scope object
        return perm in ctx.org_perms
    return False                                          # unknown scope: deny
```

**DECISION — `can()` is independently fail-closed (F-E), not merely safe behind
`has_permission`.** The previous pseudocode read
`perm in ctx.org_perms or perm in project_perms(ctx, project)`. Python evaluates
the left disjunct first, so an actor holding a project-scoped code at organization
scope was admitted before `project_perms()` ever compared
`project.organization_id` — correct only while every caller also performed the
tenant check. Ordering is a fragile guarantee, so `can()` now performs its own
scope and tenant checks first:

| Input | Result |
|---|---|
| `ctx` is `None` or not a `Context`, or `ctx.M` is inactive | `False`, before any attribute of an invalid context is used |
| unknown `code`, or a catalog entry with an unknown scope | `False` |
| project-scoped code with `project is None` | `False` |
| project-scoped code with a `team` argument supplied | `False` — the scope arguments are exclusive |
| project-scoped code whose project is in another organization | `False`, before `ctx.org_perms` is read |
| team-scoped code with `team is None` | `False` |
| team-scoped code with a `project` argument supplied | `False` — the scope arguments are exclusive |
| team-scoped code whose team is in another organization | `False`, before `ctx.org_perms` is read |
| `obj` supplied whose `organization_id` differs from `ctx.O.pk` | `False` |
| `obj` supplied whose `project_id` differs from `project.pk` | `False`, before `ctx.org_perms` is read |
| `obj` supplied whose `team_id` differs from `team.pk` | `False`, before `ctx.org_perms` is read |
| `project` and/or `team` supplied for an organization-scoped code | `False` |

`ctx.org_perms` may still satisfy a project- or team-scoped code — an organization
administrator holds those capabilities without a `ProjectMembership` — but only
**after** the scope object is admitted by `ADMITTED` (§8.1) and the supplied
object has been proved to be in `ctx.O`. Admission is its own gate: a role that
holds `project.view` at organization reach but not
`organization.access_all_projects` opens nothing until a membership row does. The
grant widens *what* the actor may do inside the tenant, never *which* tenant, and
never substitutes for admission.

The `obj` comparison is what makes the previous paragraph true in practice. An
organization administrator in Organization A who holds
`organization.access_all_teams`, and who calls a team-scoped check with their own
`team` plus an `obj` from a Team they are not checking, is denied by the
`obj.team_id != team.pk` test **before** `ctx.org_perms` is consulted. Without
that test the organization grant would satisfy the code and the object would be
accepted on the strength of an unrelated team's scope — inside one tenant, which
is exactly the escalation a tenant check cannot catch. The same applies to
`obj.project_id` versus the supplied `project`.

**The same boundary in every helper.** `admitted()` rejects a foreign project or
team before any membership query; `project_perms()` and `team_perms()` return
`EMPTY` for a `None` or foreign scope object and for an inactive membership, and
`team_perms()` keeps the external-member exclusion first; `task_visible()` and
`visible_to()` apply `organization=organization` as the first filter (§8.3); and
`has_permission()` stays the eight-step entry point that performs the tenant check
before calling any of them (steps 4–6 above). `can()` must not be the only place a
tenant check happens, and it must not depend on one happening somewhere else.

**Direct regression scenarios for `can()`** (Phase 6 tests, migration plan §8.5).
Each calls `can()` itself rather than a view or service, so a passing view test
cannot hide a defect in the predicate:

1. An organization administrator of A holding `organization.access_all_teams`
   calls a team-scoped code with their own `team` and an `obj` whose `team_id` is
   another Team's — including another Team **in the same organization** — and is
   denied, with the denial happening before `ctx.org_perms` is read. Repeated for
   `project`/`obj.project_id`.
2. The same administrator with a `team` from Organization B, and with an `obj`
   from Organization B, is denied; with their own `team` and no `obj` the
   organization grant still admits, so the test distinguishes the scope-object
   proof from the organization capability.
3. A project-scoped call that also supplies `team`, and a team-scoped call that
   also supplies `project`, are denied; an organization-scoped call that supplies
   either is denied; `ctx=None`, a plain `object()` and a dict are denied without
   raising.

Complexity: one membership query per request, one role-permission join, at most
one admission query and one role query per distinct project/team touched.
`RolePermission` is tiny (tens of rows per role); the join is cached in the
request context object, which lives exactly as long as the request. This
satisfies "no stale caches" trivially: there is nothing to invalidate.

**DECISION — QuerySet filters, not Python post-filtering.** List endpoints must
never load rows and discard them. `visible_to` is the queryset form of
`task_visible` above and implements the same predicate: the same tenant boundary
first, the same two admission paths, and no team-derived admission anywhere in the
join graph.

```
AdmittedProjects(U, O, org_perms):
    # Exactly ADMITTED(P) from §8.1, as a subquery. No ProjectTeam,
    # Project.team or TeamMembership join appears in this expression.
    active ProjectMembership(project, U)
    OR ("organization.access_all_projects" in org_perms)     # tenant-scoped grant

TaskQuerySet.visible_to(user, *, organization, org_perms,
                        membership_type):
    qs = self.filter(organization=organization)              # 1. tenant boundary
    admitted = Q(project_id__in=AdmittedProjects(user, organization, org_perms))
    if membership_type == "external":
        return qs.filter(admitted,
                         visibility="client",
                         published_at__isnull=False)          # 2. published only
    if "organization.access_all_projects" in org_perms:
        return qs.filter(admitted)                            # 3. every visibility
    return qs.filter(admitted).filter(                        # 4. ordinary admission
        Q(visibility__in=["internal", "project"])
        | Q(published_at__isnull=False)
    )
```

`organization` is the active tenant from the middleware, never a request
parameter, and it is applied **first**: an object in another organization is
excluded before any admission join can run, so no predicate reaches across
tenants. `AdmittedProjects` is the only place a project is admitted, and it
contains no `ProjectTeam`, `Project.team` or `TeamMembership` reference — a team
connection describes how work is organized, never who may read it (§5.8, §7.3).
The `access_all_projects` arm tests `org_perms`, which is computed for the active
organization only; it is not a second tenant filter and cannot widen one.
`membership_type` is passed in the same way for the same reason (§13.1 forbids an
a module-import-time dependency on `apps.organizations`).

The filter is built from the same primitives as `can()`, in
`apps/access/policies.py`, and every list view/ViewSet/dashboard aggregate calls
it. Detail views use an object-level check that raises `Http404`, so existence
is not confirmed to a non-member.

**Regression scenarios this predicate must satisfy (Phase 6 tests, migration plan
§8.5).** Each is asserted on the queryset *and* on the detail path, because they
are separate code:

1. An administrator of Organization A cannot read a Task whose
   `organization_id` is Organization B, even while holding
   `organization.access_all_projects` in A and even by UUID.
2. A user with an active `TeamMembership` and no `ProjectMembership` gains no
   access to that team's projects or tasks, in the list or in the detail.
3. A `ProjectMembership` holder reads the project and its tasks without holding
   any `TeamMembership`, including when the project has no connected team at all.
4. `organization.access_all_projects` admits only inside the active organization:
   the same user is denied in a second tenant where they lack the grant, and
   switching back restores the original access without any session repair.

---

## 13. Service boundaries and module responsibilities

### 13.1 New module `apps/access`

| File | Responsibility | May import |
|---|---|---|
| `catalog.py` | `PermissionCode` constants, catalog metadata, `EXTERNAL_PERMISSION_ALLOWLIST`, `INTERNAL_ONLY_PERMISSIONS` | stdlib only |
| `models.py` | `Role`, `Permission`, `RolePermission`, `RoleQuerySet` | `apps.core` only |
| `services.py` | role CRUD, `resolve_assignable_role`, `usable_role`, permission-set validation, anti-escalation rule | `apps.access.models`, lazy `apps.organizations` |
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
| `apps.organizations.services` | Membership writes validate role scope/type and organization ownership through `resolve_assignable_role`; `remove_member` deactivates project/team assignments; `convert_membership_type` is the only supported **transition** writer of `membership_type`, while the approved creation paths in this module and in `Invitation.accept` write `internal` as a literal (§9.6). It requires an explicitly supplied organization role for external → internal, forbids one for internal → external, writes the `MembershipTransition` row, and calls the rollout guard (§9.5, §9.6). |
| `apps.organizations.rollout` (new) | `external_membership_enabled()` and `require_external_rollout()` — the single external-membership gate, called by the authoritative service before the first write; fail-closed on a missing, malformed or contract-mismatched configuration. It is not a readiness check and does not replace the readiness gate (§9.6, migration plan §9.8). |
| `apps.projects.services` (new) | `create_project`, `update_project`, `add_project_member`, `connect_team`, `disconnect_team` — currently project writes live in views (`apps/projects/views.py:48-125`), which violates the "business rules in services" constraint. |
| `apps.tasks.services` | `create_task`/`update_task`/`assign_task` gain team + visibility validation and `publish_task`/`unpublish_task`. |
| `apps.teams.services` (new) | membership add/remove with task-assignment checks. |
| `apps.api.permissions` | `HasPermission(code, scope)` replaces `IsOrganizationAdmin` comparisons. |
| `apps.notifications.audience` (new) | `EventType` → audience classification (`internal` / `client` / `none`), `CLIENT_SAFE_EVENTS` (initially empty), `evaluate_notification(...)` (§10.2b) and `NOTIFICATION_CONTRACT_VERSION`, the producer-side compatibility marker the external-membership gate compares against the consumer's own `EXPECTED_NOTIFICATION_CONTRACT` in `apps/organizations/rollout.py`; it is never evidence that the Phase 7 controls exist or are enabled (§9.6, migration plan §9.8). The only decision point for creation and dispatch authorization. |
| `apps.notifications.events` | Stops interpolating object text: every helper passes a reference and lets `payloads.py` compose generic text. |
| `apps.notifications.payloads` (new) | One function per event returning a reference-only payload (§10.2d); the single place where an outbound body may be composed. It receives no object text field. |
| `apps.notifications.services` | `notify()` consults `evaluate_notification` before writing anything and remains the only writer of `Notification` / `NotificationDelivery`. |
| `apps.notifications.dispatcher` | One authorization, destination and preference check at the top of `_attempt()`, before `provider.send`; a denial is a terminal `SKIPPED` with a reason code (§10.2f). Retry and backoff semantics unchanged. |
| `apps.notifications.views` | Inbox, API list/retrieve and `open_notification` render through the current-access policy and the fallback (§10.2e). |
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
3. **Custom-role confinement.** Two partial unique constraints plus the single
   assignability predicate (§5.2). A global template, a role from another
   tenant, a wrong-scope role and a deactivated role are rejected at write time
   and grant nothing at read time; there is no comparison that admits `NULL`.
4. **No privilege escalation through role authoring.** Rule 3 in §7.4 (grantor
   must hold every granted permission), the reach rule (§5.4), and the
   admission gate (§8.1): a role cannot grant itself admission, because
   `ADMITTED` is a membership row or an `access_all_*` grant that the author must
   already hold.
5. **No stale permissions.** No permission cache outside the request. Removing a
   membership, deactivating a role, or unpublishing content is effective on the
   next request. This is a hard requirement: the persisted state is the session's
   selected organization id plus one `authorization_version` entry per
   organization (§9.5), and both are re-validated on every request, with a
   missing entry treated as a mismatch rather than as zero.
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
11. **Notification security is separated from notification transport.**
    Audience, content, render-time and dispatch-time authorization are in scope;
    the outbox, providers, credentials and channel set are not (§10.2h). The
    dispatcher gains one check and keeps its retry semantics. The inbox and
    Django admin are the two surfaces most likely to leak after the model
    changes; both have explicit requirements (§10.1, audit AC-13).
12. **Notification content is never authorization, and ownership is not
    access.** A new notification stores a reference and generic text; a legacy
    row is rendered through the current access decision; a pending delivery must
    be re-authorized immediately before the provider send (§10.2b–f). Reading a
    notification row grants nothing about the object it names, and a same-origin
    URL grants nothing about its destination.
13. **Type transitions are authorized, atomic and audited.** `membership_type`
    has one transition writer; the approved creation paths write `internal` as a
    literal (§9.6). Converting to external revokes project and team assignments
    and clears the organization role; converting to internal requires an
    explicitly supplied, validated organization role and restores no historical
    assignment. Neither direction reads or writes a `NotificationPreference` row,
    which is account-wide consent (§10.2g). Both bump `authorization_version`,
    record a `MembershipTransition`, and invalidate only that organization's
    session entry (§9.5).
14. **Observer rollout is gated by runtime code, not by a release note.**
    `EXTERNAL_MEMBERSHIP_ROLLOUT` defaults to `"disabled"`; a missing, malformed
    or non-canonical value reads as disabled; the accessor additionally requires
    the deployed notification contract version to equal the consumer-owned
    `EXPECTED_NOTIFICATION_CONTRACT` in `apps/organizations/rollout.py`, which is
    a compatibility check and not a readiness certificate; `require_external_rollout()` runs inside the
    authoritative membership service before the first write, and direct, bulk and
    raw writes of `membership_type` are prohibited (§9.6, migration plan §9.7).
    Activation additionally requires the External Membership Readiness Gate
    (migration plan §9.8), so no external membership is created or converted
    before creation-time, render-time and dispatch-time authorization are
    deployed, tested, inventoried and approved. Disabling the gate prevents new
    clients; it does not revoke an existing one, and no document claims it does.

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
| A global System Role template is assigned to a membership | `resolve_assignable_role` rejects `organization_id IS NULL` before any tenant comparison, and `usable_role()` treats a template as an empty permission set; no grant ever references one (§5.2) |
| A client account is created before Phase 7 is verified | The gate defaults to disabled, fails closed on a malformed value or a notification-contract mismatch, and is called inside the authoritative service before the first write; direct and bulk writes of the field are prohibited, and activation requires the readiness gate (§9.6, migration plan §9.8) |
| A rollback removes the dispatch check while clients remain | `"disabled"` → withdraw client routes → deactivate external memberships → revert code; the dispatch check is never removed while an external membership can still receive a notification (§9.6, migration plan §9.7) |
| Internal membership converted to external with an old session open | `authorization_version` in the session plus per-request re-resolution (§9.5) |
| External recipient receives an internal event because a caller passed a title | `evaluate_notification` classifies the event and reads membership state; a caller cannot set the audience (§10.2b) |
| Pending delivery sent after the recipient became external | Proactive suppression in the transition **and** the mandatory check at the top of `_attempt()` (§10.2f–g) |
| Notification row read as a way to read an unpublished task | Render-time policy resolves the object and falls back; ownership grants only the row (§10.2e) |
| A same-origin notification URL bypasses the destination's access check | The target is re-derived from the resolved object after the policy passes; the stored URL is not followed blindly (§10.2e) |
| Notification payload replayed after access is revoked | Render-time re-check; payloads contain no object content (§10.2d–e) |
| Internal text already delivered to a device or messaging provider | Cannot be recalled — preventive payload rules only (§10.2d, §10.2f), stated as a limitation |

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
ids and a reason, leaves her account-wide notification preferences untouched, and
suppresses her pending external deliveries for Acme only (her push endpoint and
messaging links are kept, §10.2g). Dana's next request fails the
per-organization session version check and is signed out for Acme only (§9.5);
her membership in Globex and its session entry are unaffected. After signing in
she gets the client project picker for the projects the owner explicitly
re-granted, and sees only published tasks. Her inbox renders earlier internal notifications through the access
re-check, so they show no title or body. Nothing was silently preserved: her
`project_contributor` role is gone, not carried over.

**S10 — Notification outlives publication.** Ben publishes task T, and a
client-safe event later produces a Web Push containing only the generic body.
The client opens the app later; T was unpublished in the meantime. The inbox row
renders through §10.2(e), the detail link resolves through the same policy as
`tasks:detail` and lands on the inbox message, and nothing about T's content —
not the client title either — is shown. The already-delivered push message on
the device said nothing that needed recalling.

**S11 — Pending push after a downgrade.** A task is assigned to Ivo, an internal
member with an active Web Push subscription; the delivery row is created
`PENDING`. Before the dispatcher runs, the owner converts Ivo to external. The
transition marks the pending delivery `SKIPPED` (`membership_external`) and
leaves his account-wide preferences alone, so his notifications in a second
organization keep working. If a dispatcher had already claimed the row,
the check at the top of `_attempt()` denies it anyway. His inbox still lists the
old notification, and opening it renders the fallback because he no longer has
project access. Nothing sensitive left the application, and nothing was silently
restored when he is later converted back.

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
- **OPEN-7 — Is `organization.manage_roles` independently required to grant an
  Organization Role during a membership operation?** §7.4 requires
  `organization.manage_members` for the operation and the rule-3 permission
  subset for the grant, and deliberately does **not** add `manage_roles`:
  `manage_roles` governs a Role *definition*, never a grant. What is open is
  whether a custom role holding `manage_members` without `manage_roles` should be
  able to hand out a role at all. Both seeded administrative presets hold
  `organization.manage_roles` (§7.1), so either answer leaves approved behaviour
  unchanged. *Blocks:* the Phase 3 transition service's authorization check — the
  answer must be one predicate used by every role-granting path
  (`add_or_invite_member`, invitation creation, `convert_membership_type`), not a
  second code path.
- **OPEN-8 — Should invitations become organization-owned offers in the future?**
  This is not a gap in the current contract. §9.7 **requires** refusal when the
  persisted inviter's authority has lapsed at acceptance
  (`inviter_not_permitted`, `role_not_grantable`, nothing written, invitation
  preserved), and the invitee's authentication is identity only, never grant
  authority. What remains undecided is only whether DeskFlow should later
  re-authorize an invitation against whoever currently administers the
  organization, which changes the granting actor and its audit record; the
  approved requirements do not answer that, so it is neither implemented nor
  permitted as a variation. A deleted inviter (`invited_by` is `SET_NULL`) fails
  closed under the same rule. *Blocks:* nothing — refusal is required from the
  first implementation of `Invitation.accept` and no phase waits on this
  question; adopting the alternative needs an explicit product decision and a
  design revision restating §9.7 and AC-22, recorded before Phase 7 enables
  external memberships rather than during it.

**Revision 4 resolved the organization-role ownership ambiguity; revision 5
replaced it.** Revision 4 allowed a supplied organization role to be either
tenant-owned or one of the seeded global roles (`owner`, `admin`, `member`) and
left `organization_id IS NULL` inside the resolution path. Revision 5 makes a
global `Role` a **template** that is never assignable, provisions one
organization-owned instance per tenant, and writes the rule once in
`resolve_assignable_role` / `usable_role` (§5.2); §5.5, §5.6, §5.12, §8.1, §9.5
and the migration plan state the same predicate. The notification layers add no
OPEN item either: `CLIENT_SAFE_EVENTS` starts empty, publishing does not fan out
notifications, and the rollout gate is runtime-enforced (§9.6) rather than a
release convention. Neither correction introduces a new OPEN item.

**Revision 6 narrowed what the rollout guard is allowed to claim.** The guard is
enforced by the authoritative membership service and by a prohibition on direct,
bulk and raw writes of `membership_type`; `Membership.clean()` is defensive
validation that Django does not invoke from `save()`, `objects.create()`,
`bulk_create()` or `QuerySet.update()`. `NOTIFICATION_CONTRACT_VERSION` is a
compatibility prerequisite only, and enabling `EXTERNAL_MEMBERSHIP_ROLLOUT`
requires the External Membership Readiness Gate and a recorded approval
(migration plan §9.8). Revision 6 also adds no OPEN item: the gate's evidence
categories are named, and where an exact suite or CI identifier does not yet
exist the document says so instead of inventing one.

**Revision 7 separated the transition writer from the creation paths.** Revision 6
said `membership_type` had "exactly one writer", which contradicted the approved
creation paths that legitimately construct internal memberships
(`create_organization`, `add_or_invite_member`, `Invitation.accept`) and
overstated what an application-level control can promise. Revision 7 keeps one
authoritative transition writer, enumerates the creation paths with `internal` as
their only permitted type, adds the writer manifest that the repository-wide
inventory checks (migration plan §9.7), and states the guarantee as a
supported-path guarantee rather than a technical impossibility. It adds no OPEN
item and changes no Phase 23.4 or 23.4.1 decision.

**Revision 8 resolved the Phase 23.5 review findings without changing an approved
product rule.** The project-admission predicate and `task_visible` now start with
the tenant check and never admit through a team (§8.1, §8.3, §12); session
invalidation is a per-organization mapping with an explicit establishment and
reauthentication contract, and no silent repair (§9.5); notification preferences
are account-wide consent that no tenant transition rewrites (§10.2g); the
notification contract comparison has a producer value and an independently owned
consumer literal, with every failure mode closing the gate (§9.6, migration plan
§9.7); `Invitation.accept` refuses an existing external membership instead of
converting it (§9.6, migration plan §5.6); role grantability is one predicate,
`require_grantable` (§7.4); and `Notification` has one authoritative reference
(§5.1, §10.2d). It adds exactly one OPEN item, OPEN-7 above, which is a product
question about a custom role combination rather than a gap in the design.

**Revision 9 resolved the five Phase 23.5.2 findings and adds one OPEN item,
OPEN-8.** Session establishment is split into a fresh-authentication rebuild and a
single-Organization add, so an invitation acceptance, an organization creation, a
switch or a notification can never refresh another tenant's stale entry, and an
existing key fails closed instead of being overwritten (§9.5);
`organization.manage_roles` is confined to Role *definitions* while grants use
`organization.manage_members` plus `require_grantable` (§7.4), which removes the
contradiction with OPEN-7 without deciding it; the invitation lifecycle names the
persisted inviter as the grant authority at creation and revalidates that authority
and the role at acceptance, never using the invitee's permissions (§9.7); generic
notification references get a deterministic per-type contract in which a `comment`
reference resolves to the comment, is tenant-checked through its own organization
and parent, and is never resolved to the parent Task, with the legacy FKs kept for
cascade behaviour only (§10.2d); and `can()` proves scope and tenant before
reading any permission set, so `ctx.org_perms` cannot bypass a scope object's
tenant boundary (§12). No approved product rule and no Phase 23.4 decision changes.

**Revision 10 removed one contradiction about `Comment` and adds no OPEN item.** A
comment has exactly one parent — `task` XOR `ticket`, enforced today by
`comment_has_exactly_one_target` — and its `organization_id` must match that
parent's organization, which `add_comment()` already enforces at creation (§5.11,
§10.2d). The notification reference table, its tenant check, the legacy-FK
mirroring rule, the migration backfill and the Phase 7 tests now all state that one
fact. The earlier text treated a comment's parent as possibly absent, carried a
`both NULL` case and called "names both parents" a possible inconsistent row; none
of those states is representable, so they are removed rather than decided. No
approved product rule and no Phase 23.4 decision changes.

**Revision 13 adds one guard and changes no product rule.** Django's
`transaction.on_commit` does not raise outside an atomic block while autocommit is
enabled — it runs the callback immediately — so the single-organization helper now
requires `connection.in_atomic_block` on the alias that writes the membership
before it registers anything, raises the internal
`authorization_version_transaction_required` otherwise, and passes that same alias
to `on_commit`, so the guard and the registration cannot inspect different
connections (§9.5). The migration plan gains four focused tests — outside the
atomic block, inside the correct transaction, a wrong alias, and a rollback — while
the rollback, nested-transaction, `Invitation.accept` and `create_organization`
contracts are unchanged. No approved product rule and no Phase 23.4 decision
changes.

**Revision 12 fixes one mechanism and changes no product rule.** Mutation of the
in-memory session object and persistence by `SessionMiddleware.process_response`
are now separate statements, because only the second is a database write and an
in-memory assignment survives the rollback of an enclosing transaction (§9.5).
The single-organization entry is therefore validated inside the membership
transaction before commit — so `authorization_version_conflict` still aborts the
membership and `accepted_at` — and scheduled with `transaction.on_commit`, which
a rollback discards. `Invitation.accept` and `create_organization` carry the same
contract, a failing callback and a lost session write are defined as fail-closed
with no repair, and the migration plan gains a rollback regression that asserts
the session mapping is unchanged after a rolled-back acceptance (§9.5, §9.7). No
approved product rule and no Phase 23.4 decision changes.

**Revision 11 makes three contract corrections and adds no OPEN item.** `can()`
now rejects a non-`Context` context, a `project`/`team` argument outside the
code's own scope, and an `obj` whose `project_id`/`team_id` is not the supplied
scope object's, all before `ctx.org_perms` is read, so an organization
administrator cannot act on an object belonging to another Team (§12); refusal
when the persisted inviter loses authority is stated as the normative
implementation contract, leaving OPEN-8 as the future organization-owned
invitation policy alone (§9.7, §16); and the session write is stated as ordered
after the membership commit rather than atomic with it, with the lost-write
behaviour defined as fail-closed pending reauthentication (§9.5). No approved
product rule and no Phase 23.4 decision changes.

None of these blocks starting the migration plan; OPEN-7 must be answered before
Phase 3 ships the transition service, and OPEN-3 before Phase 7 enables
publishing. OPEN-8 is not a prerequisite for any phase: refusal is the required
contract from the first implementation of `Invitation.accept`, and only a future
organization-owned invitation policy remains undecided, which would be a design
revision recorded before Phase 7 rather than during it. OPEN-2 no longer needs an
answer: the default project lead cannot publish, and organizations extend that by
cloning the role (§7.2).
