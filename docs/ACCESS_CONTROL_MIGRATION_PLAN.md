# Access control migration plan

**Target design:** `docs/ACCESS_CONTROL_DESIGN.md`
**Evidence:** `docs/ACCESS_CONTROL_AUDIT.md` (finding IDs `AC-nn` are used here)
**Baseline revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2`;
plan last reviewed at `e76a26eeada0132383fa9140b7cc094d3ea55fde` (Phase 23.4.3),
independently reviewed in Phase 23.5 and corrected in Phase 23.5.1 through
Phase 23.5.6.
**Document revision:** 14 — Phase 5 closure and Phase 6/7 boundary correction.
Phase 5 is `COMPLETED` (implementation `48274e0`, documentation `818c774`,
independent code review with no blocking issues, user approval 2026-11-23; see
`docs/PROJECT_STATUS.md`). The revision also settles the Phase 6 / Phase 7
client-surface boundary: Phase 6 owns internal surfaces and Shadow Mode only,
while the client entry point, client routes, client templates,
`ClientTaskSerializer`, publishing controls and notification audience
authorization are Phase 7. Finally, it adds the normative Shadow Mode observation
and enforcement-evidence requirements in §8.8. Revision 13 remains in force and
is summarized next.

**Document revision 13** — Phase 23.5.6 correction (requires the
single-organization helper to prove it is inside the membership transaction before
it registers anything: Django's `transaction.on_commit` executes the callback
immediately, instead of raising, when autocommit is on outside an atomic block, so
the contract adds an explicit `connection.in_atomic_block` guard on the alias that
writes the membership, raises `authorization_version_transaction_required` before
registering or mutating anything, registers on that same alias, and adds four
focused tests in §5.7). Revision 12 remains in force and is summarized next.)

**Document revision 12** — Phase 23.5.5 correction (states the session mutation,
the persisted session row and the membership commit as three separate writes; moves
the single-organization entry's absent-key check inside the membership transaction
so `authorization_version_conflict` still aborts the membership and `accepted_at`;
schedules the in-memory assignment with `transaction.on_commit`, which a rollback
discards; defines a failing callback or lost session write as fail-closed with no
repair; applies the one contract to `Invitation.accept` and `create_organization`;
and adds the rollback regression to §5.7). Revision 11 remains in force and is
summarized next.

**Document revision 11** — Phase 23.5.4 contract correction (adds the direct
`can()` regressions for wrong-scope arguments and for an object that is not a
child of the supplied scope object, including an organization administrator
supplying an object from another Team, and reconciles them with design §12;
states refusal when the persisted inviter loses authority as the required
implementation contract rather than an open question, leaving OPEN-8 as a future
organization-owned invitation policy; and states that the membership commit and
the session write are ordered rather than atomic, with the lost-write case
failing closed until reauthentication). Revision 10 remains in force and is
summarized next.)

**Document revision 10** — Phase 23.5.3 correction (states the `Comment` parent
contract that the existing schema already enforces — exactly one of `task`/`ticket`
via `comment_has_exactly_one_target`, with `organization_id` matching that parent —
and aligns the notification reference contract, the legacy-FK rule, the backfill
notes and the Phase 7 tests with it instead of admitting a "neither parent" or
"both parents" comment).
**Document revision 9** — Phase 23.5.2 correction (adds the invitation authorization
lifecycle of design §9.7 to §5.6 and §9.7, splits session establishment into a
fresh-authentication rebuild and a single-Organization add with fail-closed
handling of an existing key, states the per-type notification reference contract
including `comment` for the backfill, and adds direct `can()` regressions to §8.5).
**Document revision 8** — Phase 23.5.1 correction (resolves the Phase 23.5 review
findings for this plan: the `legacy_role` removals move into the migration history
of each app that owns the field, the `ProjectTeam` backfill is complete and uses
only historical models, the writer manifest states that no historical assignment
is restored, `Invitation.accept` refuses an existing external membership instead
of converting it, the `Notification` schema adds `audience` as a real field rather
than renaming a field that does not exist, notification references have one
authoritative resolution path, and no tenant transition rewrites a notification
preference). Revision 7 remains in force: §5.6 and §9.7 distinguish the one
authoritative transition writer from the three creation paths and the migration
backfill, each creation path may produce `internal` only, and §9.7 carries the
normative writer manifest and the repository-wide inventory. Revision 6 also
stands: System Role templates are not assignable, the rollout gate is enforced by
the service rather than `Model.clean()`, and activation requires the External
Membership Readiness Gate in §9.8, for which the notification contract version is
only a compatibility prerequisite.
**Status:** plan. Phases 1–5 are implemented and closed (see
`docs/PROJECT_STATUS.md`); nothing described from Phase 6 onward has been
written.

This plan is **additive first, destructive last**. Every destructive operation
is confined to Phase 8, is separated from the release that switches behaviour,
and has a stated recovery path. No phase prescribes automatic Team assignment or
automatic publication of existing content.

---

## 1. Shape of the migration

### 1.1 Principles

1. **Expand → backfill → switch → contract.** New columns and tables appear
   while old ones keep working; code switches only after the backfill is
   verified; old columns are dropped in a later release.
2. **No implicit data.** A legacy task with no derivable team stays unassigned
   until a human resolves it. A legacy task, comment, or activity stays internal
   until a human publishes it.
3. **No permission cache.** There is nothing to invalidate, because the resolver
   rebuilds its context per request (design §14.5).
4. **Every phase is independently releasable and independently revertible**
   (Phase 8 excepted, by construction).
5. **Tests ship with the phase that introduces the behaviour**, not at the end.
6. **Backup and rehearsal precede every schema phase** per
   `docs/RUNBOOKS/DATABASE_BACKUP.md` and `docs/RUNBOOKS/DATABASE_RESTORE.md`;
   migrations are reviewed on a restored copy before they touch the primary
   database (`docs/DATABASE_DESIGN.md:126-135`).

### 1.2 Phase map and dependencies

```
Phase 0  prerequisites (baseline, backup, rehearsal, flags)
   │
Phase 1  apps/access + Permission catalog + system Roles        (additive)
   │
Phase 2  ProjectTeam + backfill from Project.team               (additive)
   │
Phase 3  Membership/Project/Team role FKs, membership_type,
         is_active on assignments                               (expand)
   │
Phase 4  Task.team + backfill + reconciliation workflow         (expand)
   │
Phase 5  visibility/publication schema, backfill all-internal   (additive)
   │
Phase 6  ENFORCEMENT, internal surfaces only: resolver, querysets,
   │         internal views/API/templates (behaviour switch; shadow mode
   │         first). No client routes, serializers or templates.
Phase 7  client surfaces (entry point, routes, templates,
         ClientTaskSerializer) + publishing services/UI + notification
         authorization (creation, render, dispatch) + external rollout gate
   │
Phase 8  contract: drop legacy columns, remove ROLE_RANK, admin review
```

Hard dependencies: 2 → 4 (team link before task team), 3 → 6 (roles before
enforcement), 4 → 7 (team before publish workflow only if publishing requires
team-scoped validation — see OPEN-3), 5 → 7, 6 → 7 (a client must not be able to
reach an endpoint that has no resolver yet).

**Phase 7 is also the notification gate.** Phase 3 defines the transition, the
type/role writes and the assignment revocation; it does not suppress pending
external deliveries, and it never touches the user's account-wide notification
preferences, because the delivery policy does not exist yet at that point. Phase 7 adds the
shared policy, the render-time check, the dispatch-time check and the pending
delivery suppression call inside `convert_membership_type`. No external
membership may be created or converted in an environment where Phase 7 is not
deployed and verified, and that prohibition is enforced by a runtime gate that
Phase 3 already ships closed — not by review (§9.7). Enabling that gate is itself
gated by recorded evidence and an explicit approval (§9.8), because a runtime flag
can prove compatibility but not that the controls behind it work.

**Phase 1 also provisions role instances, not just templates.**
`access/0004_seed_system_roles` writes the System Role **templates**
(`organization_id IS NULL`), which are definitions and are never assignable;
`access/0005_provision_organization_roles` creates one organization-owned
instance of each for every existing organization, and `create_organization`
provisions the same set for every new one (design §5.2). Phase 3 maps each legacy
value to **that organization's instance**, so no membership, project assignment,
team assignment or transition row ever references a template.

Phase 1 is itself split into ordered migrations, because `access` and
`organizations` end up referencing each other (§1.3). The phase boundary stays
the same; only the migration history inside it is staged.

### 1.3 Migration dependency order (breaking the FK cycle)

**The problem.** The final model contains two FKs pointing into each other's
apps:

- `access.Role.organization` → `organizations.Organization`
- `organizations.Membership.organization_role` → `access.Role`

Django resolves the *runtime* references lazily (`"organizations.Organization"`
plus function-level imports), so the final models are correct. The **migration
history** is not: a single `access/0001_initial` declaring
`Role.organization` requires `organizations/0001_initial`, while an
`organizations/0002` declaring `Membership.organization_role` requires
`access/0001`. Authoring both as one change produces a dependency cycle that
`makemigrations --check` and `migrate` reject.

**DECISION — stage the history, keep the schema.** Six stages, each its own
reversible migration, with no cycle:

| Stage | Migration(s) | Does | Depends on |
|---|---|---|---|
| **A** | `access/0001_initial` | `Role` **without** `organization`; `Permission`; `RolePermission`; only the constraints that do not name `organization` (`rolepermission_unique`, `role_scope_type_valid`) | `accounts` |
| **B** | *(existing)* `organizations/0001_initial` | Unchanged. `Organization`, `Membership.role` CharField + `membership_role_valid`, invitation. **No new FK.** | `accounts` |
| **C** | `access/0002_role_organization` | `AddField(Role.organization, FK → organizations.Organization, null=True)`; adds `unique_role_key_per_organization`, `unique_system_role_key`, `role_template_is_system` | `organizations/0001` |
| **D** | `organizations/0002_membership_organization_role_expand` | Adds nullable `organization_role` FK → `access.Role`, `membership_type`, `authorization_version`, `MembershipTransition`; renames `role` → `legacy_role` (nullable), drops `membership_role_valid` | `access/0002` |
| **E** | `access/0003_seed_permissions`, `access/0004_seed_system_roles`, `access/0005_provision_organization_roles`, `organizations/0003_backfill_membership_role` | Catalog and system role templates exist; one organization-owned instance of each role is provisioned per existing tenant; membership rows are mapped to those instances; `membership_type="internal"` for every existing row | `access/0004`, `organizations/0002` |
| **F** | `organizations/0004_organization_role_enforce` | `AlterField(organization_role)` to the final nullability plus `CHECK membership_role_matches_type`; application reads/writes switch | `organizations/0003`, `access/0004` |

```mermaid
graph LR
    accounts[accounts.0001]
    org1[organizations.0001]
    acc1[access.0001 Role/Permission/RolePermission, no org FK]
    acc2[access.0002 Role.organization FK + constraints]
    org2[organizations.0002 organization_role FK, membership_type, transition]
    acc3[access.0003 seed permissions]
    acc4[access.0004 seed system roles]
    acc5[access.0005 provision organization role instances]
    org3[organizations.0003 backfill membership roles]
    org4[organizations.0004 enforce nullability + CHECK]
    teams1[teams.0001]
    proj1[projects.0001]
    proj2[projects.0002 ProjectTeam]
    proj3[projects.0003 backfill ProjectTeam]
    proj4[projects.0004 ProjectMembership.role FK]
    teams2[teams.0002 TeamMembership.role FK]
    task2[tasks.0002 Task.team]

    accounts --> org1
    accounts --> acc1
    org1 --> acc2
    acc2 --> org2
    acc2 --> acc3
    acc3 --> acc4
    acc4 --> acc5
    org1 --> acc5
    org2 --> org3
    acc5 --> org3
    org3 --> org4
    org1 --> teams1
    teams1 --> proj1
    proj1 --> proj2
    proj2 --> proj3
    acc5 --> proj4
    proj1 --> proj4
    acc5 --> teams2
    teams1 --> teams2
    teams1 --> task2
    proj3 --> task2
```

**Properties to verify before writing any of it.**

1. The graph is acyclic: `organizations.0001 → access.0001 → access.0002 →
   organizations.0002 → …`, and every arrow points at a migration that already
   exists at that point in the release.
2. `access.0001` declares no FK into `organizations`. That is the only reason it
   can be first, and it is the whole trick.
3. `Role.organization` is **nullable in stage C and stays nullable** — that is
   the final model (system roles have `organization IS NULL`). The partial
   unique constraints are added with the column because they reference it.
4. Stage D adds only nullable columns, so no existing row becomes invalid. The
   nullability rule and the CHECK wait for stage F, after the backfill in E.
5. `RolePermission.clean()` (the reach rule) needs only in-row data, so it can
   ship in stage A and does not participate in the cycle.
6. No application code is aware of the staging; the final models are ordinary
   FKs and the deployments of stage A–F ship with `ACCESS_CONTROL_MODE=legacy`.
7. Reversal is stage-local: `migrate organizations 0001` drops
   `organization_role`/`membership_type`/`MembershipTransition`; `migrate access
   0001` drops the role tables. No reversal requires dropping the other app's
   tables.
8. `access/0005_provision_organization_roles` runs **after** the templates exist
   and after `organizations/0001`, and **before** `organizations/0003` and every
   Phase 3 role FK: it is the step that makes each tenant's instance available, so
   a backfill or assignment that ran earlier would have nothing assignable to
   point at (design §5.2).

**Alternative evaluated and rejected — put `Role` inside `apps/organizations`.**
It removes the cycle structurally, because `Membership.organization_role` would
be an intra-app FK. It was rejected because it merges the policy substrate into
the app that also owns membership services, middleware and tenant views. The
design deliberately keeps `apps/access` free of Organization business logic so
`policies.py` can be imported by `tasks`, `activity`, `api` and `dashboard`
without pulling tenant views into the import graph. The cycle is an artifact of
**creation order**, not of the final schema, so staging removes it without
paying that coupling cost.

**Alternative rejected — a bare UUID column on `Role` instead of a real FK.** It
would break the one guarantee the model needs: that a role's organization is a
real row, protected from deletion by `PROTECT`.

### 1.4 Migration files (proposed names)

| App | Migration | Contents |
|---|---|---|
| `access` | `0001_initial` | `Role` (no `organization`), `Permission`, `RolePermission` |
| `access` | `0002_role_organization` | `Role.organization` FK (null), partial unique constraints, system/custom CHECK |
| `access` | `0003_seed_permissions` | `RunPython` loading `catalog.py` |
| `access` | `0004_seed_system_roles` | `RunPython` creating system roles + role permissions |
| `access` | `0005_provision_organization_roles` | `RunPython` creating one organization-owned instance of each system role per existing organization |
| `projects` | `0002_projectteam` | `ProjectTeam` + unique constraint |
| `projects` | `0003_backfill_projectteam` | `RunPython`, forward + reverse |
| `projects` | `0004_membership_role_fk` | expand → backfill → enforce for `ProjectMembership.role`, plus `is_active` |
| `organizations` | `0002_membership_organization_role_expand` | drop `membership_role_valid`, rename `role`→`legacy_role` (nullable), add nullable `organization_role` FK, add `membership_type`, `authorization_version`, `MembershipTransition` (incl. `granted_role`) |
| `organizations` | `0003_backfill_membership_role` | `RunPython` mapping to system roles + `membership_type` default |
| `organizations` | `0004_organization_role_enforce` | final nullability + `membership_role_matches_type` CHECK |
| `teams` | `0002_membership_role_fk` | same expand/backfill/enforce for `TeamMembership`, plus `is_active` |
| `tasks` | `0002_team` | `team` FK null, `PROTECT`, index |
| `tasks` | `0003_backfill_task_team` | `RunPython` from a single `ProjectTeam` |
| `tasks` | `0004_visibility` | `visibility`, `published_at`, `published_by`, `client_title`, `client_summary`, CHECK constraints |
| `tasks` | `0005_visibility_backfill` | `RunPython` assertion guard — writes nothing (§7.2) |
| `tasks` | `0006_team_not_null` | `AlterField(team, null=False)` — **only after reconciliation is empty** |
| `tasks` | `0007_drop_backfill_log` *(Phase 8)* | drop `TaskTeamBackfillLog` |
| `activity` | `0002_add_team_assigned_verb` | `team_assigned` added to `activity_verb_valid` (Phase 4) |
| `activity` | `0003_visibility` | `Comment.visibility/published_at/published_by`, `Activity.is_client_visible/client_summary` |
| `activity` | `0004_visibility_backfill` | `RunPython` assertion guard — writes nothing (§7.2) |
| `notifications` | `0003_audience_and_reference` | `audience`, `object_type`, `object_id`, `payload_safe` |
| `notifications` | `0004_legacy_payload_flags` | `RunPython` setting `audience` from the recipient's membership type, `payload_safe=False` for every existing row |

No notification migration is added for suppression. A suppressed delivery is an
existing row with `status="skipped"` and a fixed reason code in `last_error`;
`DeliveryStatus` already has `SKIPPED` and `last_error` is a bounded text field,
so Phase 7 changes code only. `Notification.url` is already `blank=True`, and new
rows leave it empty because the route is derived from the resolved object at
render time (design §10.2e).

The Phase 8 removals are **one migration per field, in the app that owns the
field**. A migration in `access` cannot drop a column that another app's model
declares, so `access` has no Phase 8 migration at all:

| App | Migration | Removes | Owning model |
|---|---|---|---|
| `organizations` | `0006_drop_membership_legacy_role` | `Membership.legacy_role` | `apps/organizations/models.py` |
| `projects` | `0006_drop_membership_legacy_role` | `ProjectMembership.legacy_role` | `apps/projects/models.py` |
| `projects` | `0007_drop_project_team` | `Project.team` | `apps/projects/models.py` |
| `teams` | `0004_drop_membership_legacy_role` | `TeamMembership.legacy_role` | `apps/teams/models.py` |

Each is separate so it can be applied, reviewed and reversed on its own, and each
depends on its app's highest Phase 3–5 migration (`organizations/0005`,
`projects/0005`, `teams/0003` — the compatibility `CHECK` of §5.4). The numbers assume the migration history at the
baseline revision, where every one of these apps has exactly `0001_initial` plus
the migrations this plan adds; if another change lands first, the numbers shift
and the dependencies follow the real graph — `makemigrations --check` is the
acceptance test, not the proposed filename.

The pre-existing graph is `accounts → organizations → teams → projects → tasks →
activity`; `notifications` depends on `accounts`, `organizations`, `tasks`.

---

## 2. Phase 0 — Prerequisites

**Changes:** none to application code. Add only settings that default to the
current behaviour:

```python
ACCESS_CONTROL_MODE = env.str(
    "ACCESS_CONTROL_MODE", default="legacy"
)  # legacy|shadow|enforce
ACCESS_ROLE_DUAL_WRITE = env.bool("ACCESS_ROLE_DUAL_WRITE", default=False)
```

Both flags exist from this phase so later phases can be rolled back by
configuration without a code revert.

**Procedure**

1. Record baseline: `manage.py check`, `check --deploy`, full test suite on
   PostgreSQL 17, `makemigrations --check --dry-run`. Record the numbers in
   `docs/PROJECT_STATUS.md` at release time (not in this phase).
2. Take a verified backup (`scripts/backup_db.sh`) and restore it into a
   disposable database; run the suite there. This rehearsal DB is the target for
   every later migration review.
3. Capture current row counts per table — they are the backfill's expected
   totals: `Organization`, `Membership`, `Team`, `TeamMembership`, `Project`,
   `ProjectMembership`, `Task`, `Comment`, `Activity`.

**Rollback:** delete the two settings.

**Acceptance criteria**

- Baseline suite passes on the rehearsal database.
- Backup listed and restorable (`pg_restore --list` succeeds).
- `ACCESS_CONTROL_MODE=legacy` reproduces today's behaviour exactly (it is the
  default and no code reads it yet).

---

## 3. Phase 1 — `apps/access`, permission catalog, system roles

**Addresses:** the model substrate for AC-07/AC-08. Adds no enforcement, so it
cannot change runtime behaviour.

### 3.1 Schema (`access/0001_initial` + `access/0002_role_organization`)

Two migrations, for the reason in §1.3 (stage A and stage C).

`access/0001_initial` — no `organization` column at all:

- `Role`: `id`, `key`, `name`, `description`, `scope_type`, `is_system`,
  `is_active`, `created_at`, `updated_at`.
- `Permission`: `code` (pk), `description`, `category`, `scope_type`.
- `RolePermission`: `id`, `role` FK, `permission` FK, unique `(role, permission)`.
- Constraints: `role_scope_type_valid`, `rolepermission_unique`.

`access/0002_role_organization` — adds the FK and the constraints that need it:

- `AddField(Role.organization, FK → organizations.Organization, null=True)`;
  `null=True` is the final state, because a system role has no organization.
- `unique_role_key_per_organization` (partial, `organization IS NOT NULL`)
- `unique_system_role_key` (partial, `organization IS NULL`)
- `role_template_is_system` — `is_system=True` **or** an organization is set. A
  global row must be a system role; it does not make one assignable.

Stage A deliberately carries no `is_system`/`organization` CHECK: the pair
cannot be validated before the column exists, and a constraint added in the same
migration that adds its column is harder to reverse cleanly.

`RolePermission.clean()` enforces the reach rule; it is not a DB constraint
(cross-table). Add a `RoleQuerySet.usable_in(organization)` helper used by the
resolver.

### 3.2 Catalog seed (`access/0003_seed_permissions`)

`apps/access/catalog.py` holds a tuple of `(code, description, category,
scope_type)`. The migration iterates it and `update_or_create`s by `code`, so a
re-run is idempotent and a later permission addition is a new migration, never a
tenant action. Reverse: delete only the codes the migration introduced.

Contents: the catalog in design §6.1–6.3. `report.export` is seeded but wired to
nothing (audit AC-19).

### 3.3 System roles (`access/0004_seed_system_roles`)

Runs after the backfill target exists, so it is the migration the Phase 3 data
step depends on (`organizations/0003`). Create the **templates** with
`organization=NULL, is_system=True`:

| key | scope | Permission set |
|---|---|---|
| `owner` | organization | design §7.1 owner column, **including** `organization.access_all_projects`, `organization.access_all_teams`, `visibility.publish`, `visibility.unpublish` |
| `admin` | organization | design §7.1 admin column, same administrative additions |
| `member` | organization | `organization.view`, `organization.view_members` **only** |
| `project_lead` | project | design §7.2 lead column — **no** `visibility.publish`, **no** `visibility.unpublish` |
| `project_contributor` | project | design §7.2 contributor column — no `visibility.*` |
| `observer` | project | design §7.2 observer column — four `*.view` permissions, **no** `project.view_members` |
| `team_manager` | team | design §7.3 manager column |
| `team_member` | team | design §7.3 member column |

Idempotent by `key` with `organization__isnull=True`. Reverse: delete these keys
and their `RolePermission` rows.

**Templates are definitions, not grants.** `access/0005_provision_organization_
roles` then creates, for every existing organization, one **instance** per
template with `organization=<org>`, `is_system=True` and the same `key`,
`scope_type` and permission rows. `create_organization` calls
`provision_organization_roles(organization)` inside its existing transaction, so
every later organization receives the same set; an organization without its
instances would be unable to grant any role, which is why this is part of
creation rather than a management command. Idempotent on `(organization, key)`.
Reverse deletes only the rows the migration created and refuses when one is
referenced by a membership — the FK is `PROTECT`.

The resulting per-organization set is exactly the eight `key`/`scope` pairs in
the table above, and no `Membership`, `ProjectMembership`, `TeamMembership` or
`MembershipTransition` row may reference a template. §5.1 therefore names keys,
not ids: the backfill resolves
`Role.objects.get(organization=<the row's organization>, key=<target key>)`.

A later change to a preset is a code change plus a migration that updates the
template and re-provisions the instances whose permission rows still match their
template exactly. An organization that cloned the preset is untouched, and no
membership is ever re-pointed at a different `Role` row.

Two seed properties matter more than the rest and are asserted by tests:

- **`member` receives no project or team permission** and no `access_all_*`
  grant. That is the seed half of the Phase 6 behaviour change: an ordinary
  member's access comes from `ProjectMembership`/`TeamMembership` rows created
  by humans, never from the Organization role.
- **`project_lead` receives no `visibility.publish`/`visibility.unpublish`.**
  This is the closed OPEN-2 decision (design §7.2), not a pending question, so
  the seed can be written and reviewed now. Organizations that want publishing
  leads clone the role and add the permission; the seed never changes for that.
  `owner`/`admin` keep both so every organization has a publishing path.

### 3.4 Tests

- Reach rule: a project role cannot hold `organization.manage`; a team role
  cannot hold `project.view`; an organization role may hold `task.view`.
- Custom role of organization A cannot be attached to a membership of B
  (service-level test in Phase 3; here test the queryset helper).
- Every existing organization has exactly one instance of each template key, with
  the same permission codes as its template and `organization_id` set.
- A template (`organization_id IS NULL`) is rejected by
  `resolve_assignable_role` for all three scope types, with
  `template_not_assignable`; `usable_role` returns `False` for it.
- `create_organization` provisions the full instance set in its transaction; a
  failure leaves neither the organization nor the roles behind.
- Idempotency: running the seed and provisioning migrations twice leaves the same
  row counts.
- Reverse migration deletes the instances and templates it created and refuses
  when a role is referenced by a membership.

### 3.5 Acceptance criteria

- `makemigrations --check` clean.
- No existing view, queryset, serializer, or template reads `Role`,
  `Permission`, or `RolePermission` yet (grep-verifiable).
- A query asserts that no membership-like row references a template
  (`organization_id IS NULL`); at this phase the count is zero because no FK
  exists yet, and the same query is re-run as an assertion in Phase 3.
- Every organization has the full instance set, verified by count, not by
  assumption.
- Suite unchanged: same pass count as baseline.

### 3.6 Rollback

`migrate access zero`. No other table references `access` at this point, so the
instances can be deleted with the templates. Once Phase 3 has run this is no
longer possible: the membership FKs are `PROTECT`, so Phase 3's rollback (§5.9)
comes first.

---

## 4. Phase 2 — `ProjectTeam`, backfilled from `Project.team`

**Addresses:** AC-04. Prerequisite for Task teams.

### 4.1 Schema

`ProjectTeam`: `id`, `project` FK CASCADE, `team` FK CASCADE, `created_at`,
`updated_at`; `UniqueConstraint(project, team)`; index on `(team, project)`.

No `created_by` (design §5.8). `Project.team` is **not** modified in this phase.

### 4.2 Backfill (`projects/0003_backfill_projectteam`)

```python
import logging

logger = logging.getLogger("deskflow.migrations.projects")
CHUNK = 500


def forwards(apps, schema_editor):
    Team = apps.get_model("teams", "Team")
    Project = apps.get_model("projects", "Project")
    ProjectTeam = apps.get_model("projects", "ProjectTeam")

    # Historical models only: no runtime application model is imported into a
    # migration, and no model instance is held across the loop.
    team_org = {}
    for team_id, organization_id in Team.objects.values_list(
        "id", "organization_id"
    ).iterator(chunk_size=CHUNK):
        team_org[team_id] = organization_id

    rows = (
        Project.objects.filter(team__isnull=False)
        .values_list("id", "team_id", "organization_id")
        .order_by("id")
        .iterator(chunk_size=CHUNK)
    )
    skipped = 0
    created = 0
    for project_id, team_id, organization_id in rows:
        # Cross-organization rows are impossible through the form and clean(),
        # but a historical admin write could exist. Skip and report; never repair.
        if team_org.get(team_id) != organization_id:
            skipped += 1
            logger.warning(
                "projectteam_backfill_cross_organization "
                "project_id=%s team_id=%s project_organization_id=%s",
                project_id,
                team_id,
                organization_id,
            )
            continue
        _, was_created = ProjectTeam.objects.get_or_create(
            project_id=project_id, team_id=team_id
        )
        created += int(was_created)
    logger.info("projectteam_backfill_done created=%s skipped=%s", created, skipped)
```

Rules:

- One row per project that has a team. Projects with `team IS NULL` are **not**
  given a team (they are reconciliation candidates in Phase 4).
- A project whose team belongs to another organization is **skipped and
  reported**, not repaired: the safe resolution is a human decision. The report
  is the migration module's Python logger (`deskflow.migrations.projects`), one
  `WARNING` per skipped row carrying exactly the project id, the team id and the
  project's organization id — no email, name, title or any other tenant data —
  plus one `INFO` line with the created and skipped counts. It is not written to
  stdout directly, creates no log model, and adds no table. The migration does
  not fail on these rows, so it cannot block a release on pre-existing bad data;
  the operator copies the warnings into the release notes and Phase 4
  reconciliation owns the follow-up.
- `get_or_create` makes a re-run harmless.
- Reverse: `ProjectTeam.objects.filter(project_id__in=...).delete()` for rows
  whose project still has the same `team_id`, which restores the pre-phase state
  without touching manually created links.

### 4.3 Code changes (read-only alongside)

`Project` gains `team_links` (the reverse accessor). Nothing reads it yet except
the backfill report. `Project.team` keeps working, so no template or serializer
changes here.

### 4.4 Tests

- Each project with a team has exactly one `ProjectTeam`.
- Project with no team has none.
- Cross-organization project/team row is skipped and counted in the report.
- Backfill is idempotent; reverse leaves zero rows when no other links exist.
- `Project.team` values are unchanged by the migration.

### 4.5 Acceptance criteria

- `ProjectTeam.objects.count() == Project.objects.filter(team__isnull=False).count()`
  minus reported problems.
- Report lists zero problems, or each problem is written down with its project
  id and owner for Phase 4 reconciliation.
- Suite passes.

### 4.6 Rollback

`migrate projects 0001` removes the table. `Project.team` was never touched, so
no data is lost.

---

## 5. Phase 3 — Roles as foreign keys, membership type, assignment revocation

**Addresses:** AC-05, AC-07, AC-08, AC-15, AC-16.

This is the first phase that alters populated columns. Each of the three
membership models follows the same three-step pattern, and each step is its own
migration so a failure can be inspected between them.

### 5.1 Legacy role mapping

| Source | Legacy column | Legacy value | Target | System role key | Scope |
|---|---|---|---|---|---|
| `organizations.Membership.role` | `legacy_role` | `owner` | `organization_role` | `owner` | organization |
| | | `admin` | `organization_role` | `admin` | organization |
| | | `member` | `organization_role` | `member` | organization |
| `projects.ProjectMembership.role` | `legacy_role` | `lead` | `role` | `project_lead` | project |
| | | `member` | `role` | `project_contributor` | project |
| `teams.TeamMembership.role` | `legacy_role` | `manager` | `role` | `team_manager` | team |
| | | `member` | `role` | `team_member` | team |

`membership_type` is set to `internal` for **every** existing row in the same
backfill. No external member exists at this revision, so no row may be created
with `organization_role = NULL`, and the CHECK in stage F would reject one.
External memberships are created afterwards, deliberately, through §5.6.

Each target is the **organization-owned instance** of that key:
`Role.objects.get(organization=<the row's organization>, key=<target key>)`,
never a global template (design §5.2). The backfill asserts that every resolved
role has `organization_id` equal to the membership's organization and the
expected `scope_type`, and it asserts that zero role references point at a
`organization_id IS NULL` row — the same query as the Phase 1 acceptance check,
now non-trivial.

Unmapped values are a hard failure of the data migration: it raises with the
table, row id, and value. A silent default would grant an unknown permission
set to an unknown person. The migration is idempotent for rows already mapped.

`Invitation.role` keeps its `CharField` in this phase and is mapped **at
acceptance** (`Invitation.accept` resolves the key to a Role inside its existing
transaction). That avoids a fourth role conversion and keeps the pending
invitation readable during the transition. Remove `owner` from its choices in
this phase (AC-16); the migration also revokes any unresolved invitation whose
role is `owner` after recording the affected ids in the release notes.

### 5.2 `organizations.Membership`

`organizations/0002_membership_organization_role_expand` (stage D of §1.3):

```python
migrations.RemoveConstraint("membership", "membership_role_valid")
migrations.RenameField("membership", "role", "legacy_role")
migrations.AlterField("membership", "legacy_role",
                      models.CharField(max_length=16, null=True, blank=True))
# nullable on purpose: no existing row has one yet, and external members never will
migrations.AddField("membership", "organization_role",
                    models.ForeignKey("access.Role", null=True, blank=True,
                                      on_delete=models.PROTECT,
                                      related_name="organization_memberships"))
migrations.AddField("membership", "membership_type",
                    models.CharField(max_length=16, default="internal",
                                     choices=[("internal", "Internal"),
                                              ("external", "External")]))
migrations.AddField("membership", "authorization_version",
                    models.PositiveIntegerField(default=0))
migrations.AddConstraint(... membership_type_valid ...)
migrations.CreateModel("MembershipTransition", ...)
```

`MembershipTransition` carries `granted_role` (FK → `access.Role`,
`on_delete=PROTECT`) plus a row-local CHECK that it is `NULL` exactly when
`new_type="external"` — the same shape as
`membership_role_matches_type`, and satisfiable because an audited role cannot
be deleted while the row references it (roles are deactivated instead).

`organizations/0003_backfill_membership_role` maps `legacy_role` through the
table above, per row and chunked, and sets `membership_type="internal"`. It
asserts zero unresolved rows and zero rows with a `NULL` `organization_role`.

`organizations/0004_organization_role_enforce` (stage F):

```python
migrations.AddConstraint(
    "membership",
    models.CheckConstraint(
        condition=(
            Q(membership_type="external", organization_role__isnull=True)
            | Q(membership_type="internal", organization_role__isnull=False)
        ),
        name="membership_role_matches_type",
    ),
)
```

**Why `organization_role` is not `null=False`.** A single column cannot be both
required and absent. The rule is "required for internal, forbidden for
external", which is a row-local condition across two columns and therefore a
`CHECK`, not a `NOT NULL`. Making the column non-nullable was rejected: it would
force external members to hold some role, which is exactly the overloading this
correction removes.

The cross-table half — `organization_role.scope_type == "organization"`, the role
belonging to the same organization, `organization_role.organization_id IS NOT
NULL` (never a template) and `is_active` — cannot be a CHECK and is enforced by
`clean()`, `resolve_assignable_role(..., scope_type="organization")` and the
resolver's `usable_role()` (design §5.2, §5.5).

### 5.3 `ProjectMembership` and `TeamMembership`

Same three-step shape.

- `projects/0004_membership_role_fk` adds `is_active` (default `True`),
  `role` FK to `access.Role` (`PROTECT`), renames the old column to
  `legacy_role` (nullable), backfills, then enforces `null=False`.
- `teams/0002_membership_role_fk` does the same for `TeamMembership`.

These two keep a non-nullable `role`, unlike `organization_role`: a project or
team assignment exists only to carry a role, so a row without one is meaningless.
`Membership` is different because an external membership legitimately has no
Organization role at all.

`TeamMembership.clean()` and the service gain: the user must have an **active
internal** organization membership in the team's organization (rejects external,
per requirement 2.2). Existing external rows cannot exist yet, because
`membership_type` is new and every backfilled row is internal.

`add_project_member` gains the allowlist check: for an external member the role
must be within `EXTERNAL_PERMISSION_ALLOWLIST`, so `project_lead`/
`project_contributor` are refused (design §5.6).

All three assignment models also call `resolve_assignable_role` with their own
`scope_type` and the owning organization, so a global template, another tenant's
role, a wrong-scope role and a deactivated role are refused on every path, not
only on the conversion path.

### 5.4 Compatibility contract for the legacy columns

`legacy_role` on all three membership models is a **projection of the assigned
role for a pre-Phase-3 reader**, never the role's identity. It is needed for two
reasons only: an older process still serving writes during a rolling restart, and
the reverse migration.

**It is never `role.key`.** `Role.key` is a slug of up to 64 characters, is
chosen by the tenant, and need not be a legacy value. Copying it into the
16-character compatibility column either truncates a key, fails the write, or —
the dangerous case — lets an old reader treat an arbitrary custom key as a
privileged legacy role. `key` and `is_system` also differ from the legacy values
for project and team roles (`project_lead` ≠ `lead`, `team_manager` ≠ `manager`),
so a custom project role keyed `lead` or a custom team role keyed `manager` would
have been read as authority by code that trusted the column.

One function, `apps.access.legacy.legacy_role_value(role, *, scope_type)`, owns
the rule and every writer uses its result verbatim:

| Assigned role | `legacy_role` | Legacy reader |
|---|---|---|
| Seeded `owner` / `admin` / `member` (organization) | `owner` / `admin` / `member` | Same answer as before Phase 3 |
| Seeded `project_lead` / `project_contributor` | `lead` / `member` | Same answer as before Phase 3 |
| Seeded `team_manager` / `team_member` | `manager` / `member` | Same answer as before Phase 3 |
| Seeded `observer` | `NULL` | Denies; read-only is not a legacy `member` |
| Any custom role, short or long key | `NULL` | Denies |
| A global template, or a role of another scope | `NULL` | Denies (and is not assignable anyway) |
| External membership (no organization role) | `NULL` | Denies |

`NULL` is the fail-closed answer: `ROLE_RANK.get(value, 0)` ranks it `0`, so every
`role_at_least` check denies, and an equality check (`value == "lead"`) is false.
`is_system` and `key` can only *remove* a legacy representation here, never add
one, so role identity grants nothing — permissions continue to come from
`RolePermission`, and the permission-based services (`require_permission`,
`require_grantable`, the assignment services) are unaffected by the projection.

A custom role therefore *works* under the new paths and is *denied* by the old
rank readers until Phase 6 replaces them. That asymmetry is the intended
behaviour: the compatibility column cannot express a custom permission set, so an
old reader must not guess one. `Membership.can_manage_members`, `is_owner`, and
the `role_at_least` call sites are the affected readers.

Writers:

- the services always write the projection, whatever the flag is set to;
- `ACCESS_ROLE_DUAL_WRITE=True` additionally makes `save()` on the three models
  recompute it, for a code path that does not go through a service (a rolling
  restart's older process, or staff tooling). It clears a stale privileged value
  when a member is demoted to an unrepresentable role. Default `False`;
- `legacy_role` is read-only in the admin, so nothing but the services and that
  hook can author it;
- a `CHECK` on each table (`membership_`, `project_membership_`,
  `team_membership_legacy_role_representable`) makes "a documented legacy value
  or `NULL`" a database fact, so no future writer can reintroduce the defect.

`Invitation.role` stays a 16-character string in this phase and is mapped at
acceptance. It therefore cannot carry a custom role: `add_or_invite_member`
refuses that case with `role_not_invitable` instead of failing on the column,
while the direct-add path stores the custom role with `legacy_role = NULL`.

`RunPython` reverse of the backfill restores `legacy_role` from the assigned role
for every role with a documented legacy value, so Phase 3 remains reversible
after Phase 6 **as long as no custom role (or external membership) is assigned**.
That precondition is enforced, not assumed: see §5.9.

### 5.5 Revocation propagation (AC-15)

`remove_member` (`apps/organizations/services.py:150-166`) becomes:

```python
@transaction.atomic
def remove_member(*, membership, acting_membership):
    ... existing owner/self checks ...
    affected = {
        "projects": list(membership.user.project_memberships.filter(is_active=True)
                         .values_list("project_id", flat=True)),
        "teams": list(membership.user.team_memberships.filter(is_active=True)
                      .values_list("team_id", flat=True)),
    }
    membership.is_active = False
    membership.save(update_fields=["is_active", "updated_at"])
    ProjectMembership.objects.filter(user=..., project__organization=...).update(is_active=False)
    TeamMembership.objects.filter(user=..., team__organization=...).update(is_active=False)
    record_activity(verb=ACTIVATION_CHANGED, ...)
    return affected
```

The view reports what was switched off. Reactivation via a new invitation does
**not** restore project or team assignments (they stay inactive); the operator
re-adds deliberately. This satisfies the roadmap item
(`PRODUCT_ROADMAP.md:319`) and removes the silent privilege restoration in
`Invitation.accept` (`apps/organizations/models.py:257-262`).

`TeamMembership.clean()` is validation-only, so the service must also guard
`add_team_member` and `add_project_member` against an inactive organization
membership — otherwise a stale project/team row can be created for someone who
cannot use it.

### 5.6 Membership-type transitions (design §9.5)

`membership_type` has one supported **transition** writer, and that function is
the **authoritative membership service**. No other module, command, import,
script, job or serializer may change the type of an existing membership;
`bulk_create()`, `bulk_update()`, `QuerySet.update()` and raw SQL on this field
are prohibited (design §9.6). Creation is a different obligation: the three
approved creation paths write `internal` only, as a literal rather than a caller
argument, and Phase 3's backfill is the only other writer. The normative writer
manifest and the inventory that proves it are in §9.7. The `.update(is_active=False)`
calls in the body below touch assignment flags, never `membership_type`. The
rollout guard is called on the transition path, which is what makes it a
boundary rather than a convention.

`Invitation.accept` uses `get_or_create` today, so it doubles as a reactivation
path (`apps/organizations/models.py:271`). The contract after Phase 3 is exact:

| Existing row for (organization, user) | Behaviour |
|---|---|
| none | create an `internal` membership through the approved creation path, with the invitation's role re-resolved by `resolve_assignable_role(..., scope_type="organization")` and re-checked by `require_grantable` **against the persisted inviter**, then schedule this organization's session entry on commit as described below (design §7.4, §9.5, §9.7) |
| internal, inactive | reactivate it and apply the invitation's role, exactly as today; the type stays `internal`; this organization's session entry is scheduled on commit, or `authorization_version_conflict` is raised **before** commit when an entry already exists, which rolls the reactivation back (design §9.5) |
| internal, active | idempotent success: the row is not modified, no session entry is written (no authorization state changed), and the invitation is consumed |
| **external** (active or inactive) | **refuse** with the typed error `membership_external`; the membership, its `organization_role` and its `authorization_version` are unchanged, and the invitation is **not** consumed (`accepted_at` stays `NULL`, so it remains actionable or can be revoked) |

**The membership commit, the session mutation and the session row are three
separate writes, in that order.** They must not be collapsed into one another:
`request.session["authorization_versions"][...] = version` mutates an in-memory
object and issues no SQL; `SessionMiddleware.process_response` persists that dict
after the view returns; and an assignment made inside an `atomic` block survives
that block's rollback, so a view that writes the entry early persists an entry for
a membership the database discarded. The contract for the `none` and `internal,
inactive` rows — and, identically, for `create_organization` — is therefore:

1. inside the transaction, after the membership row is written, validate that this
   organization's key is absent from a mapping that is a `dict`. A present key
   raises `authorization_version_conflict` **there**, which rolls the transaction
   back: no membership, no `accepted_at`, no organization row;
2. call `add_authorization_version`, which first requires
   `connection.in_atomic_block` on the **same alias that wrote the membership** —
   `transaction.on_commit` does not raise outside an atomic block under autocommit,
   it runs the callback immediately — and raises the internal
   `authorization_version_transaction_required` before registering or mutating
   anything when that guard fails. Only then does it register
   `transaction.on_commit(..., using=alias)`, which Django discards on rollback and
   runs only after the outermost commit;
3. let the callback assign the single key in memory, and let
   `process_response` persist it as its own write.

No step may be reordered, and the assignment is never made before the commit.
Step 2's guard is what makes that order enforceable rather than merely documented:
without it the call would run the callback immediately in autocommit, or attach it
to a connection that never commits. If the membership commits and the callback is
not run, raises, or the session write or the response carrying the new cookie is
lost, the next request fails closed for that organization only
(`organization_required` redirects, the resolver denies),
other tenants stay usable, the invitation stays consumed, a retried acceptance is
refused as `invitation_consumed`, and only a fresh authentication rebuilds the
mapping. A callback's exception is not suppressed (`transaction.on_commit(...,
robust=True)` is prohibited) and is not reported as a rollback, because the
membership is already committed. Nothing in this plan may add, refresh or repair
an entry to recover from that state (design §9.5).

**Who authorizes the grant.** The invitee's authentication proves identity only.
At creation the actor is the inviter, checked for `organization.manage_members`
and `require_grantable` against the proposed role. At acceptance the inviter is
read from the persisted `invited_by` and **both** checks are repeated against
their *current* active internal membership and permission set, together with
invitation state, expiration, single use and organization consistency. A `NULL`,
inactive, deleted, no-longer-member or no-longer-permitted inviter raises a typed
error (`inviter_missing`, `inviter_inactive`, `inviter_not_member`,
`inviter_not_permitted`), and an unassignable or ungrantable role raises
`role_not_assignable` / `role_not_grantable`; either way no membership is created
or modified and `accepted_at` stays `NULL`. The invitee's own permissions are
never consulted, no fallback to them exists, and no lesser, alternative or
default role is substituted. The full lifecycle is design §9.7. Refusal when
the persisted inviter has lost the authority to grant is the **required**
contract, not an interim rule and not an ambiguity: it follows from the inviter
being the grant authority, every case below asserts it, and no implementation may
substitute the invitee or re-authorize the invitation against a current
administrator. OPEN-8 records only the future product question of an
organization-owned invitation policy (design §9.7, §16); it changes nothing in
this phase, blocks no phase and authorizes no variation of the behaviour below.

Refusal rather than conversion is deliberate. Acceptance is reachable with an
invitation token by a user who holds no organization authority, so converting
there would let a token holder trigger a type transition without
`organization.manage_members`, without `require_grantable`, without the rollout
guard running after authorization, and without a `MembershipTransition` row.
`Invitation.accept` is therefore never a transition writer, and holding a token
never confers the authority of `organization.manage_members`. The operator either
converts the membership through `convert_membership_type` and re-invites, or the
invitation is revoked through the existing `revoked_at` path.

```
convert_membership_type(*, membership, new_type, actor, reason, organization_role=None)
```

in `apps/organizations/services.py`. A typed command object with the same five
inputs is equivalent. The role argument is **required** for `external →
internal` and **forbidden** for `internal → external`; that asymmetry is part of
the contract, not a caller convention. It is not a form field, not a serializer
field, and not an admin field (`MembershipAdmin` renders it read-only).

```python
@transaction.atomic
def convert_membership_type(
    *, membership, new_type, actor, reason, organization_role=None
):
    if new_type not in {"internal", "external"}:
        raise ValidationError("Unknown membership type.")
    m = (
        Membership.objects.select_for_update()
        .select_related("organization", "user")
        .get(pk=membership.pk)
    )
    previous = m.membership_type
    require_permission(
        actor, "organization.manage_members", organization=m.organization
    )
    if previous == new_type:
        return None  # no-op: no transition row, no version bump
    if actor.pk == m.user_id:
        raise ValidationError("A membership cannot convert itself.")
    if not (reason or "").strip():
        raise ValidationError("A transition requires a reason.")
    require_external_rollout(new_type=new_type)  # §9.7; no-op for internal

    granted_role = None
    if new_type == "external":
        if organization_role is not None:
            raise ValidationError("An internal → external conversion takes no role.")
    else:
        granted_role = resolve_assignable_role(
            organization_role,
            organization=m.organization,
            scope_type="organization",
        )
        # resolve_assignable_role rejects None, a global template, a role from
        # another organization, a project/team-scoped role and an inactive role.
        # design §7.4: every permission in the role must already be in the
        # actor's ORG_PERMS (rule-3 subset); no role name or rank is consulted.
        require_grantable(actor, granted_role, organization=m.organization)

    # Everything above validates; every write is below. A rejected call rolls back
    # without deactivating an assignment or clearing a role.
    revoked = {"project_memberships": [], "team_memberships": []}
    revoked["project_memberships"] = list(
        ProjectMembership.objects.filter(
            user=m.user, is_active=True, project__organization=m.organization
        ).values_list("pk", flat=True)
    )
    ProjectMembership.objects.filter(pk__in=revoked["project_memberships"]).update(
        is_active=False
    )
    revoked["team_memberships"] = list(
        TeamMembership.objects.filter(
            user=m.user, is_active=True, team__organization=m.organization
        ).values_list("pk", flat=True)
    )
    TeamMembership.objects.filter(pk__in=revoked["team_memberships"]).update(
        is_active=False
    )

    m.membership_type = new_type
    m.organization_role = granted_role  # NULL when converting to external
    # Database-side increment: two concurrent conversions cannot write the same
    # value, and the counter commits with the transition row (design §9.5).
    m.authorization_version = F("authorization_version") + 1
    m.save(
        update_fields=[
            "membership_type",
            "organization_role",
            "authorization_version",
            "updated_at",
        ]
    )
    m.refresh_from_db(fields=["authorization_version"])
    # No NotificationPreference write: preferences are account-wide consent and
    # no tenant transition mutates them (design §10.2g). Phase 7 adds
    # suppress_pending_deliveries(m.user, m.organization) to this transaction
    # when the delivery policy exists (§9.3).
    MembershipTransition.objects.create(
        membership=m,
        organization=m.organization,
        user=m.user,
        actor=actor,
        previous_type=previous,
        new_type=new_type,
        granted_role=granted_role,
        revoked_assignments=revoked,
        reason=reason,
    )
    return revoked
```

Rules encoded above, each with a test:

- every assignment is **deactivated, never kept**, in both directions; a
  converted client keeps no internal project role and an internalized client
  keeps no promoted `observer` row;
- `organization_role` and `membership_type` are written in one `save()`, so the
  CHECK can never see an inconsistent pair;
- converting to external **rejects** a supplied role and clears the column;
  converting to internal **requires** an active, organization-scoped role owned
  by the same organization (a seeded instance or a custom role) and validates the
  actor's authority to grant it; anything else — a global template, another
  tenant's role, a project- or team-scoped role, a deactivated role — fails closed
  in `resolve_assignable_role`;
- producing `external` is refused while the rollout gate is closed (§9.7), after
  authorization and the same-type no-op, and before the first write; `external →
  internal` is never gated, so a client can always be brought back or drained
  during a rollback;
- no role is ever restored from `MembershipTransition` history, and no
  `TeamMembership` or `ProjectMembership` is reactivated, so conversion back to
  internal is not a restore;
- a same-type call is a documented no-op: it returns without writes, without a
  `MembershipTransition` row and without an `authorization_version` bump, and
  only after the actor has been authorized, so an unauthorized caller cannot use
  it as a probe;
- all validation happens before the first mutation, so a rejected call leaves
  the membership, its role and every assignment untouched;
- no project membership is created by the conversion — the operator re-grants
  `observer` rows deliberately;
- the transition row is written in the same transaction, with `granted_role`
  populated only for external → internal, so an audit row cannot be missing for
  a successful change;
- no `NotificationPreference` row is written in either direction: preferences are
  account-wide consent, so a tenant transition must not change the person's
  notification behaviour in another organization (design §10.2g). Phase 7 adds
  pending-delivery suppression to this transaction, and only that (§9.3);
- `authorization_version` invalidates the session entry for **this organization
  only**; the middleware compares the per-organization session value with the row
  on every request, a missing entry is a mismatch, and neither a switch nor a
  notification may refresh it (design §9.5).

Existing owner invitations (`Invitation.role="owner"`) are revoked by the Phase 3
data step described in §5.1, so no conversion can be triggered from an
invitation acceptance.

### 5.7 Tests

- Every legacy value maps to the expected system role key; counts match per
  table.
- An unmapped value fails the migration (test the mapping function directly, not
  by corrupting the rehearsal database).
- FK `on_delete=PROTECT` prevents deleting a role that is assigned.
- Deactivating a membership deactivates its project and team assignments;
  reactivating it does not restore them.
- `TeamMembership` for an external member is rejected.
- `Invitation.accept` with `role="owner"` is rejected; existing owner
  invitations are revoked by the migration's data step.
- `Invitation.accept` for a user whose membership is already `external` raises
  `membership_external`, leaves the membership, its `organization_role` and its
  `authorization_version` untouched, and leaves `accepted_at` `NULL` so the
  invitation is still actionable or revocable — it is not a transition writer and
  it grants no `organization.manage_members` authority.
- `require_grantable` rejects a role containing any permission the actor lacks
  (`grant_not_permitted`), whatever the role's `key`, `name` or `is_system`, and
  accepts a custom clone whose permission rows the actor holds. A rejected
  conversion leaves the membership, its role, every assignment and the
  `MembershipTransition` count unchanged.
- Session invalidation is per organization: a conversion increments only that
  membership's `authorization_version`, the stored entry for that organization
  then mismatches, another organization's entry still matches, and a missing or
  non-integer entry is treated as a mismatch rather than repaired.
- Custom role from another organization is rejected on assignment
  (`clean()` + service).
- Internal → external conversion deactivates every project and team assignment,
  clears `organization_role`, bumps `authorization_version`, and writes exactly
  one `MembershipTransition` with the revoked ids, the reason and
  `granted_role=NULL`.
- Internal → external conversion that is passed an organization role is rejected
  before any write.
- The `membership_role_matches_type` CHECK rejects `internal` with a `NULL` role
  and `external` with a non-`NULL` role.
- External → internal conversion without an explicit role is rejected, and the
  membership row, its type and all assignments are unchanged afterwards.
- External → internal rejects a role from another organization, an inactive
  role, a project- or team-scoped role, and a role containing
  `organization.manage_members` when the actor does not hold it; nothing is
  written in each case.
- External → internal **accepts** the organization's seeded instance of `owner`,
  `admin` or `member`, and an active custom role owned by the same organization,
  and stores it in both `Membership.organization_role` and
  `MembershipTransition.granted_role`.
- External → internal **rejects** a global System Role template, a role owned by
  another organization, a project- or team-scoped role and a deactivated role;
  nothing is written in each case.
- A global template is rejected on **all three** assignment paths —
  `Membership.organization_role`, `ProjectMembership.role`,
  `TeamMembership.role` — with `template_not_assignable` and no row change.
- A project-scoped role cannot satisfy an organization-scope permission, and a
  team-scoped role cannot satisfy a project-scope permission: `has_permission`
  returns `False` for each pair even when the role holds the permission code.
- An inactive role still referenced by an existing assignment resolves to an
  empty permission set; the assignment row is not silently repaired.
- With the rollout gate closed, internal → external raises and writes nothing,
  while internal → internal is still a no-op with no transition row.
- External → internal deactivates existing `observer` project memberships, never
  promotes them, restores no `TeamMembership`, and stores the supplied role in
  both `Membership.organization_role` and `MembershipTransition.granted_role`.
- A same-type call by an authorized actor writes nothing: no transition row, no
  `authorization_version` change, no assignment change. The same call by an
  actor without `organization.manage_members` is rejected, not silently ignored.
- Neither conversion direction writes a `NotificationPreference` row, and both
  leave every `PushSubscription`, `TelegramLink` and `WhatsAppLink` row in place;
  assert the preference rows are identical before and after, and that an external
  membership in one organization does not suppress an authorized notification for
  the same user in another.
- An external member's `project_lead` assignment is rejected by the allowlist.

Invitation authorization lifecycle (design §9.7) — planned, none implemented.
Refusal is the required contract: every case below asserts a typed refusal that
writes nothing, and no test may accept an organization-owned re-authorization
path (OPEN-8 records only that future policy question).

- Inviter loses `organization.manage_members` between creation and acceptance:
  acceptance raises `inviter_not_permitted`, creates or modifies no membership,
  and leaves `accepted_at` `NULL`.
- Inviter loses the authority to grant the proposed role (a permission is added to
  the role that the inviter does not hold): `role_not_grantable`, nothing written.
- Inviter's membership is deactivated or converted to `external`:
  `inviter_not_member`, nothing written.
- Inviter account becomes inactive, or `invited_by` becomes `NULL` on deletion:
  `inviter_inactive` / `inviter_missing`, nothing written.
- Proposed role is deactivated before acceptance: `role_not_assignable`.
- An invitee holding **no** management permission still accepts a valid
  invitation, because the inviter's authority — not the invitee's — is checked.
- An invitee who happens to be an organization administrator cannot use their own
  permissions to replace the inviter's grant authority: the role is read from the
  invitation row, the inviter is still revalidated, and no substitution or
  downgrade occurs.
- Failed acceptance leaves the invitation row and every existing membership
  unchanged — assert before/after equality on `accepted_at`, `revoked_at`,
  `membership_type`, `organization_role` and `authorization_version`.
- An existing external membership still returns `membership_external` (the row
  above), and the invitation is not consumed.

Session authorization-version operations (design §9.5) — planned:

- A stale Organization A entry stays stale after accepting an invitation to
  Organization B: the add operation writes B and changes nothing in A.
- Invitation acceptance adds B without changing any other key or value (assert
  equality on every pre-existing entry, not only on A).
- `create_organization` adds the new organization and refreshes no existing entry.
- Switching organizations repairs nothing: a missing or mismatched entry stays
  missing or mismatched, and `current_organization_id` is the only session write.
- A missing entry fails closed for that tenant and leaves other tenants usable.
- A malformed mapping (`None`, a list, a tuple, a string, a non-uuid key) fails
  closed.
- `True`/`False` is not accepted as an integer version, even though
  `isinstance(True, int)` is true.
- Only a genuine fresh authentication may replace the mapping: an attempt by
  invitation acceptance, organization creation, switching or notification-driven
  switching to rebuild it is a defect, and the existing-key case raises
  `authorization_version_conflict` instead of overwriting the entry.
- The membership transaction and the session write are not atomic. With the
  membership committed and the entry absent from the session (a failed session
  save or a lost response), the next request fails closed for that organization
  only, other tenants stay usable, the invitation stays consumed, a retried
  acceptance is refused as `invitation_consumed`, and no flow writes the missing
  entry: reauthentication is the only recovery, and the membership is not rolled
  back.
- **Rollback regression (required).** Force a failure after the membership row is
  written but before commit — the natural trigger is a session that already holds
  an entry for that organization, which must raise
  `authorization_version_conflict` — and assert all of: the membership row does
  not exist (or the inactive row is unchanged), `accepted_at` is still `NULL`, the
  invitation is still actionable, and the session mapping is byte-for-byte
  identical after the response has been processed, with no entry in the session
  store. A test that omits the last assertion passes on an implementation that
  assigns to `request.session` inside the transaction and trusts the rollback to
  protect it, which is the defect this scenario exists to catch.
- The same rollback regression for `create_organization`: a pre-commit failure (the
  conflict, or an error injected after the session call) leaves no organization
  row, no owner membership and no entry; the positive control in the same module
  creates the organization and asserts exactly one new entry with every
  pre-existing entry unchanged.
- Callback ordering: with a spy registered alongside, assert the entry appears only
  after the outermost commit — zero callbacks fired and an unchanged mapping when
  the transaction rolls back, exactly one when it commits, and none for a nested
  block that is rolled back inside an outer commit.
- Callback and persistence failure: force the scheduled callback to raise, and
  separately drop the session write, asserting in both cases that the membership
  is committed, no entry is persisted, the request reports failure rather than
  success, the next request fails closed for that organization only, other tenants
  remain usable, and nothing writes the missing entry.

Helper transaction boundary (design §9.5) — four focused tests, each independent of
the integration scenarios above, and none of which the guard may be relaxed to
pass.

- **Outside the transaction.** With `ATOMIC_REQUESTS` disabled (autocommit on) and
  no enclosing `atomic`, `add_authorization_version(session, membership)` raises
  `authorization_version_transaction_required` and the session mapping is
  unchanged: no key added, no entry written, nothing left registered on the
  connection. This is the case an implementation that relies on `on_commit` to
  detect the mistake cannot pass, because Django runs the callback there instead of
  raising.
- **Inside the correct transaction.** Called inside the `atomic` block that writes
  the membership, the helper schedules exactly one callback — the connection's
  registered-hook list grows by one — and the entry is still absent from the
  in-memory mapping until the outermost commit, then present exactly once. A second
  call for the same membership is a defect, not a second entry.
- **Wrong database alias.** With the membership written on one alias and the helper
  resolving another, the guard must not pass and nothing may be registered: the
  call raises `authorization_version_transaction_required` (that connection is not
  in an atomic block), no hook is added to it, and committing it fires nothing.
  Assert that the alias used for the guard is the alias passed to
  `transaction.on_commit(..., using=alias)`, so an implementation cannot validate
  one connection and register on another.
- **Rollback still discards the callback.** Registered inside a transaction that
  then rolls back, the callback count is zero afterwards and the mapping is
  unchanged; the full-request rollback regression above asserts the same end state
  through the view, and the guard must not turn either into an immediate write.

### 5.8 Acceptance criteria

- Zero rows with `organization_role IS NULL` **while `membership_type =
  "internal"`**, zero rows with an organization role of the wrong scope, and
  zero rows with `legacy_role NOT IN` the mapped set.
- Row counts per role key equal the pre-migration counts per string value.
- `ACCESS_CONTROL_MODE=legacy` still passes the full suite, because nothing reads
  the FK yet.
- No template, serializer, or view changed in this phase except the removal of
  `owner` from `InvitationForm`/`Invitation.role`.

### 5.9 Rollback

`migrate organizations 0001` / `projects 0001` / `teams 0001` is available
**only** while `legacy_role` exists. Do not run Phase 8 before this window is
closed and no longer needed. If `legacy_role` were dropped, recovery is a
restore, not a reverse migration.

**Precondition, enforced by the reverse migration.** The pre-Phase-3 schema can
only express the documented legacy values, so the reverse succeeds only while
every membership carries a role with a legacy counterpart. Each backfill's
reverse checks every row *before writing anything* and raises `BackfillError`
with the affected table, row ids, role keys and the remedy when it finds:

- a custom role on an organization membership, project assignment or team
  assignment (including a 64-character key), or
- an external membership, which holds no organization role and that the
  NOT NULL pre-Phase-3 column cannot represent.

Nothing is truncated, nothing is mapped to `owner`/`admin`/`member` on a guess,
and no row, role or permission is changed; the refusal leaves the schema at the
Phase 3 shape, one migration short of the destructive rename. The operator
reassigns those rows to seeded roles (or converts the external memberships back),
then re-runs the reverse. This is an honest limit: a state that the old schema
cannot represent is refused, not simulated.

### 5.10 Implementation record (Phase 3)

Status: `COMPLETE` for §5.1–§5.9. Phases 4–8 are untouched: no `Task.team`, no
visibility or publication columns, no resolver switch, no legacy column dropped,
`EXTERNAL_MEMBERSHIP_ROLLOUT` still reads `"disabled"`, and no Phase 7
notification suppression was written. The middleware does not compare
`authorization_version` yet; only the write-side session contract exists.

**Migrations.**

| Migration | Shape |
|---|---|
| `organizations/0002_membership_organization_role_expand` | adds `membership_type`, `organization_role` (FK, `PROTECT`), `authorization_version`; makes `role`/`legacy_role` nullable; adds `membership_role_matches_type` |
| `organizations/0003_backfill_membership_role` | maps `owner`/`admin`/`member` to the tenant's own instance, sets `membership_type="internal"`, asserts zero templates and zero unresolved rows |
| `organizations/0004_organization_role_enforce` | keeps the invariant enforced while the columns stay nullable |
| `projects/0004_membership_role_fk` | `role` FK plus `is_active`; reverse restores `lead`/`member` |
| `teams/0002_membership_role_fk` | `role` FK plus `is_active`; reverse restores `manager`/`member` |
| `organizations/0005_legacy_role_representable` | `CHECK`: `legacy_role` is a documented legacy value or `NULL` (§5.4) |
| `projects/0005_legacy_role_representable` | same, `lead`/`member` |
| `teams/0003_legacy_role_representable` | same, `manager`/`member` |

Every mapping table is closed: an unrecognised legacy value raises
`BackfillError` naming the table, row and value, and nothing is defaulted. Each
reverse checks its whole table first and refuses with the affected ids and the
remedy before writing (§5.9).

**Compatibility correction (custom roles).** The first implementation copied
`role.key` into `legacy_role`, which is a 16-character column: a custom role with
a key longer than 16 characters raised `DataError` on every assignment path, and a
custom project role keyed `lead` or a custom team role keyed `manager` would have
been read as authority by the legacy rank readers. §5.4 is now the implemented
contract and closes both: one projection
(`apps.access.legacy.legacy_role_value`) writes a documented legacy value for a
seeded preset of the right scope and `NULL` for everything else, the three
`CHECK`s above make that a database fact, `legacy_role` is read-only in the admin,
and the reverse migrations refuse, before any write, a state the pre-Phase-3
schema cannot represent. `add_or_invite_member` refuses a custom role on the
invitation path with `role_not_invitable` (its column is still a 16-character
legacy string) while the direct-add path stores the role normally. The member
role selector in `organizations/organization_detail.html` now renders the tenant's
organization-scope roles — the same set `MembershipRoleForm` accepts — instead of
the three legacy strings, so a custom-role member is neither mislabelled nor
silently demoted by re-saving the form.

**Rehearsal on a disposable clone (the primary database was never migrated).**
`pg_dump -Fc` of the primary (121,054 bytes, verified with `pg_restore --list`)
restored into `deskflow_phase3_rehearsal`. Forward: 26 → 39 applied migrations;
`owner` → the `owner` instance, project `lead` → `project_lead`, team `manager`
→ `team_manager`; 8 organization instances and 8 templates; every membership
`internal` with `authorization_version = 0` and no transitions. Reverse (`teams
0001`, `projects 0003`, `organizations 0001`, `access 0004`): the legacy strings
are back (`owner`, `lead`, `manager`), 0 instances, 8 templates, 33 applied.
Forward again: identical to the first forward pass, 39 applied. The primary
database still reports its 26 applied migrations and unchanged row counts.

**Decisions worth knowing.**

- Existing rank and owner authorization still reads `legacy_role`, so the list
  views keep the query counts `tests.test_query_counts` asserts. Phase 6 replaces
  those checks.
- `require_grantable` (design §7.4) is organization scope only, so it guards the
  membership, invitation and transition paths. Project and team assignment use
  `resolve_assignable_role` plus the membership-type and external-allowlist
  checks instead of borrowing it.
- `Membership.organization_role` stays nullable at the schema level; the
  `membership_role_matches_type` CHECK carries the invariant, because an external
  membership must be able to hold no role.
- Project and team assignments are revoked with `is_active=False`, never deleted.
  Removing a team membership itself is still a hard delete, which
  `tests.test_team_permissions` asserts.
- `convert_membership_type` is the only writer of an existing membership's type,
  and the only writer of a non-`internal` value. It records revoked ids as
  strings so the JSON audit row reads the same after a dump and restore.
- `apps/organizations/session.py` implements the write side of design §9.5:
  outside a transaction it raises `AuthorizationVersionTransactionRequired`; a
  conflicting existing entry raises `AuthorizationVersionConflict` and rolls the
  membership write back; the entry is assigned in `on_commit` on the alias that
  carries the membership write. Nothing reads the session value yet.
- `EXTERNAL_MEMBERSHIP_ROLLOUT` accepts only `"enabled"`. A boolean, a
  non-canonical string, or a missing, non-integer or mismatched
  `apps.notifications.audience.NOTIFICATION_CONTRACT_VERSION` all read as
  disabled, and only the internal → external direction is gated.

**Tests.** `tests/test_legacy_role_compat.py` (32 tests) covers the projection
rule itself (every seeded preset, the template, a wrong scope, an impostor key),
short and 64-character custom keys on organization, project and team membership
through both the service and the model `save()` path, dual write on and off, the
``NULL``-denying legacy readers, the invitation refusal, the assignability checks,
the three `CHECK` constraints, and forward → refused reverse → unchanged data for
every scope and for an external membership. `tests/test_access_phase3.py`
(75 tests) covers the mapping tables and a real forward/reverse/forward pass,
assignability on all three scopes,
revocation propagation and non-restoration, every transition rejection with its
rollback, invitation authority (the persisted inviter is the authority, no
substitution, no consumption on refusal), the session contract, and the gate.
`tests/testbase.py` adds `SerializedRollbackTestCase`, which flushes before the
serialized restore: a `serialized_rollback` class that starts on a populated
database otherwise re-inserts `django_content_type` rows and fails with a
duplicate key, which is what broke combined runs of `tests.test_access` and
`tests.test_organizations`.

---

## 6. Phase 4 — `Task.team`, backfill, reconciliation

**Addresses:** AC-03. Depends on Phase 2.

### 6.1 Schema (`tasks/0002_team`)

```python
team = models.ForeignKey(
    "teams.Team", null=True, blank=True, on_delete=models.PROTECT, related_name="tasks"
)
```

Nullable **only** to admit legacy rows. `PROTECT` is the DB-level expression of
"a team cannot be removed while tasks reference it" (design §5.9). Index
`(team, status)` for the new assignment/visibility queries.

### 6.2 Backfill (`tasks/0003_backfill_task_team`)

Deterministic, not arbitrary:

```python
for task in Task.objects.filter(team__isnull=True).select_related("project"):
    links = list(
        ProjectTeam.objects.filter(project_id=task.project_id).values_list(
            "team_id", flat=True
        )
    )
    if len(links) == 1:
        task.team_id = links[0]  # only defensible choice
    # 0 links  -> stays NULL, reported as "no connected team"
    # >1 links -> stays NULL, reported as "ambiguous; human decision required"
```

Rules:

- Exactly one connected team → assign it. This is the project's own declared
  team relationship, not a guess.
- Zero or multiple connected teams → **left NULL**. The brief forbids assigning
  to "the first available team", and a project with several teams genuinely has
  no single correct answer.
- After the loop, verify `task.team.organization_id == task.organization_id`
  for every assigned row; a mismatch is unassigned and reported (this cannot
  happen for rows produced by the loop, but catches pre-existing bad data if the
  column was ever populated another way).
- Reverse: set `team_id = NULL` for rows the forward pass assigned. To keep the
  reverse honest, the forward pass records the ids it touched in a
  `TaskTeamBackfillLog` table created in the same migration and dropped in
  Phase 8. Without that log a reverse would erase human-assigned teams.

### 6.3 Reconciliation workflow (no silent assignment)

1. Management command `report_task_teams` (read-only, no writes):

   ```
   manage.py report_task_teams [--organization SLUG] [--format table|csv]
   ```

   Emits, per task: id, project, organization, current team, reason
   (`no_connected_team` | `ambiguous_team` | `cross_org_team` |
   `assignee_not_in_team`). This is the authoritative worklist; it is also
   exposed as a staff-only operational page later (Phase 8), not as a tenant
   page.

2. A project lead (or organization admin) resolves each task through
   `set_task_team(task, team, actor)`:
   - permission: Phase 4 inherits the current organization-membership gate
     (`organization_required`); the catalog's `task.assign` is enforced by the
     Phase 6 call-site conversion, not by this phase (§6.10). The team must be
     connected to the project (`ProjectTeam` row exists);
   - transaction: lock the task, validate same organization, validate the
     existing assignee is an active member of the new team **or** clear the
     assignee with an explicit flag (never silently);
   - writes an `Activity(verb=TEAM_ASSIGNED)` row naming old and new team;
   - **no bulk "assign all to one team" action** is offered.

3. Only when `Task.objects.filter(team__isnull=True).count() == 0` for every
   organization may `tasks/0006_team_not_null` be created and released.

### 6.4 Assignee validation strategy

After a task has a team, an assignee who is not an active member of that team
violates requirement 2.3. The plan never clears an assignee automatically:

- `report_task_teams` lists `assignee_not_in_team` tasks.
- `assign_task` **enforces** the rule from Phase 4 on every write path (see the
  implementation record in §6.9); absence of a team fails closed rather than
  skipping the check. The read-time half — denying a task whose assignee is no
  longer a member — still arrives with the resolver in Phase 6.
- Resolution is one of two deliberate actions, both audited: reassign the task
  through `assign_task`, or add the person to the team through the team service
  (which is a real membership decision with its own permission check).
- Creating a task (HTML or API) requires a team from this phase onward, and
  `create_task` validates assignee ∈ team before writing. New data cannot enter
  the invalid state.

### 6.5 API and form compatibility

- `TaskSerializer` gains read-only `team` (nested brief) and write-only
  `team_id`. Create rejects a missing team with
  `{"team_id": ["A responsible team is required."]}`.
- `TaskForm` gains `team`, queryset limited to teams connected to the selected
  project. Because the project field is dynamic in the browser, the form also
  validates the pair in `clean()` (server-side, authoritative) and the view
  re-validates inside `create_task`.
- This is a **breaking change for API clients that create tasks**: documented in
  `docs/API.md` and the release notes in the same release. Reading existing
  tasks is unaffected (`team` may be `null` until reconciliation completes).
- No auto-derivation for API create either: if a client omits `team`, the
  request fails with a message naming the project's connected teams. Deriving
  silently would reintroduce the ambiguity this phase exists to remove.

### 6.6 Tests

- Backfill: single connected team → assigned; zero → NULL; two → NULL; both
  reported with the right reason.
- Cross-organization team is never assigned.
- `set_task_team` rejects a team not connected to the project, and a team from
  another organization.
- `set_task_team` with an incompatible assignee requires the explicit clear flag.
- `create_task` rejects missing team and rejects an assignee outside the team.
- Creating a task in a project with two teams works when the team is explicit.
- `ProtectedError` on `Team.delete()` while tasks reference it.
- Reverse migration restores exactly the rows it changed (log table).

### 6.7 Acceptance criteria

- `report_task_teams` is empty or every remaining row is explicitly accepted as
  legacy-open with a named owner and target date (recorded in the release
  notes). `tasks/0006_team_not_null` ships only when the report is empty.
- No new task can be created without a team, through any of the three entry
  points (HTML form, DRF create, admin — admin gets a form with the same rule).
- Assignee outside the team is impossible for new data.
- Suite passes.

### 6.8 Rollback

`migrate tasks 0001` (drops the column and the log). No other phase depends on
`Task.team` until Phase 6 enforcement, and Phase 7 publishing does not require it
unless OPEN-3 resolves that way.

### 6.9 Implementation record (Phase 4)

**Schema.** `tasks/0002_team` adds the nullable `PROTECT` FK and
`task_team_status_idx`; `tasks/0003_backfill_task_team` creates
`TaskTeamBackfillLog`, runs the deterministic backfill and reverses only the rows
it can prove it assigned; `activity/0002_add_team_assigned_verb` widens
`activity_verb_valid` for `TEAM_ASSIGNED`. Phase 5's activity migrations are
therefore `0003_visibility` and `0004_visibility_backfill`.

**ProjectTeam write path.** Phase 2 created the join but nothing outside the
backfill wrote it, so a project created after Phase 2 had no team a task could
point at. `Project.save()` now mirrors its legacy `team` column into a link (a
cross-tenant pair is skipped, never mirrored), `connect_team_to_project()` is the
idempotent explicit association with the same-organization check, and
`disconnect_team_from_project()` refuses while a task of the project still
references the team and clears the legacy column when it named that team. No new
UI: the project form remains the only surface and keeps its
`require_role(Role.ADMIN)` gate.

**Task integrity.** `Task.clean()` is the single *structural* rule: project and
organization agree, the team belongs to that organization and is connected
through `ProjectTeam`, and a *new* task names a team. Every write path reaches it
through `full_clean()` — `create_task`, `assign_task`, `set_task_team`,
`update_task`, `TaskForm`, the DRF serializer and the admin form.
`create_task(team=...)` is required and never derived. Assignee eligibility is
**not** in `clean()` — it is time-dependent and enforced by the operations that
introduce an assignment (§6.10).

`set_task_team(task, team, actor, clear_assignee=False)` is the only path that
changes an existing task's team: it locks the task row (`of=("self",)`, because
PostgreSQL refuses `FOR UPDATE` on the nullable team join), refuses a team the
project has not declared, records `Activity(TEAM_ASSIGNED)` with the old and new
ids, and refuses to drop an ineligible assignee unless the caller passes the
explicit flag — which the activity metadata records. `update_task` validates a
project/team change as one final state, so a move that strands the team writes
nothing.

**Assignee enforcement on write.** §6.4 deferred the `assign_task` rule to Phase
6; the phase brief requires it earlier, so `assign_task` now refuses an assignee
outside the responsible team and refuses to assign a task that has no team.
`create_task`, `set_task_team` (through `clear_assignee`), `update_task`,
`TaskForm`, `TaskSerializer` and the admin form apply the same rule to a *new*
assignment (§6.10). Nothing on the read path changed: visibility and resolver
enforcement remain Phase 6, and an already-invalid legacy row is reported, never
rewritten.

**Reconciliation.** `manage.py report_task_teams [--organization SLUG]
[--format table|csv]` is read-only and prints identifiers plus one reason:
`no_connected_team`, `unassigned_reconcilable` (one connected team; the backfill
would have assigned it, but a human still decides), `ambiguous_team`,
`cross_org_team`, `team_not_connected`, `assignee_not_in_team`. Summary counts go
to stderr so `--format csv` stays machine-readable. The command never assigns a
team.

**Not applicable.** `Team` has no active/archived flag in this schema, so an
"inactive team" is not a state; deletion is blocked by `PROTECT` while tasks
reference the team, which is tested. There is no bulk task import path; a
queryset `update()` bypasses `full_clean()` by design and is surfaced by the
report (tested).

**Tests.** `tests/test_task_team.py` (91 tests) covers the join's domain rules
and the admin gate, task creation with a missing, foreign or disconnected team,
direct model paths, `set_task_team` and the explicit clear flag, project moves,
assignee eligibility (outside the team, an inactive assignment, a removed member,
a teamless row), `PROTECT`, forms and views, the API (required `team_id`, scoped
team lookup, nested team, PATCH), tenant isolation (404s and no team leakage), the
report's reasons/read-only/idempotent behaviour, and the backfill's forward,
reverse, preserve-on-human-change and forward-again passes.

### 6.10 Review fix round (Phase 4)

The independent review of `e412f7a` returned **CHANGES REQUIRED** with two
blocking defects. Both are fixed; this section remains the normative record of
the corrected behaviour. **Phase 4 is approved at `4e2876f`**: the review-fix
commits up to and including that revision are the approved baseline, and no
Phase 4 re-review is outstanding.

**1. Assignee eligibility is not a row invariant.** §6.9 put the
"assignee ∈ responsible team" rule in `Task.clean()`, which `full_clean()` runs
on every write. That made a time-dependent eligibility check look like a
permanent property of the row, and a person leaving the team (or the
organization) froze every open task they held: status transitions were rejected
with `assignee_not_in_team`. Design §5.11 scopes the rule to the assignment
operation, and that is now the implementation:

- `Task.clean()` keeps only structural rules — project/organization agreement,
  team/organization agreement, team connected to the project through
  `ProjectTeam`, a team required for a new row.
- `create_task`, `assign_task`, `set_task_team`, `update_task`, `TaskForm`,
  `TaskSerializer` and `TaskAdminForm` validate eligibility only when the
  operation **introduces** an assignee or **changes the responsible team**.
  Re-submitting the current assignee is not a new assignment.
- Eligibility has two conditions — an active `Membership` in the task's
  organization **and** an active `TeamMembership` on the responsible team — and
  every path checks both. A team change **re-decides** eligibility for an
  assignee it retains, so being on the new team is not sufficient: the services
  re-validate the retained assignee under the same `Membership` →
  `TeamMembership` locks `remove_member()` takes, so a revocation cannot commit
  between that decision and the write. A team change that retains an assignee
  without an active organization membership is refused even when the team
  assignment is still active.
- A team change with an ineligible existing assignee is refused unless the
  caller replaces or explicitly clears them (`clear_assignee=True` on the
  service, an empty assignee on the form/API), exactly as before.
- No path silently clears an assignee.

The task the person left behind keeps operating: status changes, edits and
comments are unaffected, the read representation is unchanged, and
`report_task_teams` still lists it as `assignee_not_in_team` so an operator can
act on it. Phase 6's resolver remains the read-time denial.

**2. Task writes and team disconnection serialize on the project row.** A
concurrent `create_task` could validate a `ProjectTeam` link while
`disconnect_team_from_project()` deleted it, committing a task whose team is not
connected to its project. PostgreSQL cannot express the pair invariant as a
foreign key, so the two paths now take the same row lock:

- Lock order: **project → task** for a write that creates a task or validates a
  changed pair, and **task → project** for an existing-task write (the task row
  is the row being updated). The two orders cannot form a cycle because nothing
  in the repository locks a project and then an *existing* task row: the
  disconnect reads the project's tasks without locking them, and its correctness
  comes from the project lock it already holds.
- `create_task` locks the project it validates and saves, and re-reads the
  project's status through that lock.
- `set_task_team` and `update_task` (when the project or the team is in the
  request) lock the task, then the project the final pair names, before
  `full_clean()` validates the connection.
- `disconnect_team_from_project()` already took the project lock; it reads the
  project's tasks after acquiring it, so it either sees the in-flight task and
  refuses, or runs first and the task write finds no link.
- `project_update` wraps the project save and its `ProjectTeam` mirror in one
  transaction holding the same lock, so the two commit or roll back together.
- A **new** assignment additionally locks `Membership` and then
  `TeamMembership` — the order `remove_member()` takes — so a revocation cannot
  commit between the eligibility check and the assignment. If the revocation
  commits first the assignment is refused; if the assignment commits first the
  revocation leaves a historical assignment, which is the state this phase
  accepts (reported, and denied at read time in Phase 6). No window remains that
  produces a *new* assignment to a revoked member.

**Team disconnection surface.** `disconnect_team_from_project()` had no caller.
`POST /projects/<project>/teams/<team>/disconnect/` (`projects:disconnect_team`)
is now the only surface: organization-admin (`require_role(Role.ADMIN)`, the same
gate as the project form that connects a team), POST-only with CSRF, the team
resolved inside the active organization, the link resolved through the project (a
foreign or unconnected team is a 404, never an oracle), and the service's refusal
reported when tasks still reference the team. The project detail page lists the
connected teams with a Disconnect action for administrators. It is not a generic
CRUD surface.

**Compatibility mirror.** `Project.save()` now mirrors the legacy `team` column
only when the save persisted it: `update_fields` without `team` leaves the link
table untouched, so a stale in-memory value cannot resurrect a link that was
disconnected. Ordinary saves, `update_fields` including `team`, and creation
behave as before; clearing the column still leaves links alone, because only the
association services remove them.

**Activity metadata.** `Activity(TEAM_ASSIGNED)` now describes the operation's
final assignee with `assignee_cleared`, `assignee_replaced`, `assignee_retained`,
`previous_assignee_id` and `assignee_id`. The old `assignee_cleared` flag was
computed before the assignment step, so a combined team-and-assignee edit
recorded a clear that never happened. Existing keys are preserved; the new ones
are additive.

**Reconciliation corrections.** `report_task_teams` now:

- treats an active organization membership as part of eligibility, so a team
  assignment whose membership was revoked is reported instead of passing;
- classifies a team-less task whose only connected teams belong to another
  organization as `cross_org_team`, not `unassigned_reconcilable` — no
  remediation through `set_task_team()` can succeed there — while a same-org
  candidate still makes the task reconcilable regardless of foreign neighbours;
- loads team assignments only for the teams the reported tasks reference and
  organization memberships only for the organizations in scope, instead of every
  active membership in the database.

The command remains read-only; identifiers, CSV output and the stdout/stderr
split are unchanged.

**Authorization deferral.** Phase 4 continues to authorize task writes with
`organization_required` (any active member), which is the behaviour every
existing surface already had. Design §6.2 and §8.3 place `task.assign`
enforcement in Phase 6's call-site conversion, and Phase 6 is not implemented;
a partial permission check now would narrow access without the resolver, the
policies or the deployment switch. The §6.3 line that described
`set_task_team`'s permission as `task.assign` is corrected, and
`PROJECT_STATUS.md` records the deferral. Tenant isolation is unaffected: the
task, the team and the project are all resolved inside the active organization.

**Migration deployment profile.** No migration changed in this round.
`tasks/0002_team` adds a nullable column and a non-concurrent index, and
`tasks/0003_backfill_task_team` updates pre-Phase-4 rows one at a time inside the
migration transaction; on PostgreSQL that holds an `ACCESS EXCLUSIVE` lock on
`tasks_task` for the duration. There is no production deployment and no
production-scale table at this revision, so rewriting them would trade a real
risk for a historical-contract change with no evidence of benefit. Deploy these
migrations in a maintenance window with task writes paused, after the standard
verified backup (`DEPLOYMENT.md` records the window). A future deployment with a
large `tasks_task` needs a concurrent index and a batched backfill in a new
migration, not an edit to this one.

**Verification.** Every check ran on PostgreSQL 17 against the tree this section
describes. `manage.py test tests.test_task_team` — 120 tests OK (202 s); the 14
related modules (`test_tasks`, `test_api`, `test_dashboard`,
`test_query_counts`, `test_smoke_pages`, `test_admin_ops`,
`test_security_regressions`, `test_identifiers`, `test_organizations`,
`test_team_permissions`, `test_access`, `test_access_phase3`,
`test_legacy_role_compat`, `test_organization_invariants`) — 395 tests OK
(711 s); the full suite — 901 tests OK (1,226 s). A follow-up commit adds one
`update_task` boundary test; it is verified with `tests.test_tasks` and
`test_task_team.TaskUpdateIntegrityTests` (40 tests OK) rather than by repeating
the twenty-minute full run. `manage.py check`
and `check --deploy` with the CI-style production environment are clean,
`makemigrations --check --dry-run` reports no changes, `ruff format --check .`
reports 257 files formatted, the blocking lint subset passes, the advisory count
is unchanged at 135, and `git diff --check` is clean.

The concurrency test is a real reproduction, not a sequential imitation: it
drives `create_task` on a second database connection, pauses inside its open
transaction after the insert (where the project lock is held), and shows that
`disconnect_team_from_project()` waits on that lock and then refuses with
`team_has_tasks`; the link and the task both survive. The membership-revocation
windows are closed by the same row locks but are **not** reproduced by a
two-connection test; their coverage is structural (the lock order matches
`remove_member()`, which is asserted through the service behaviour) and is
stated here rather than claimed as empirically proven.

**Remaining Phase 4 operational requirements.** Work the reconciliation report
to zero (or record each remaining row as accepted legacy-open with an owner and
target date), then ship `tasks/0006_team_not_null` in its own phase step. Team
membership is managed only through the team surfaces; the report remains the
worklist for historical rows, which is unchanged by this round.

---

## 7. Phase 5 — Visibility schema and safe backfill

**Addresses:** the schema half of AC-06.

### 7.1 Schema

`tasks/0004_visibility`:

```python
visibility = CharField(
    max_length=16, choices=[internal, project, client], default="internal"
)
published_at = DateTimeField(null=True, blank=True)
published_by = ForeignKey(
    User, null=True, blank=True, on_delete=SET_NULL, related_name="published_tasks"
)
client_title = CharField(max_length=200, blank=True)
client_summary = TextField(blank=True)
```

Constraints:

```python
CheckConstraint(
    condition=(
        Q(visibility="client") & Q(published_at__isnull=False) & ~Q(client_title="")
    )
    | (
        ~Q(visibility="client")
        & Q(published_at__isnull=True)
        & Q(published_by__isnull=True)
    ),
    name="task_publication_consistent",
)
CheckConstraint(
    condition=Q(visibility__in=["internal", "project", "client"]),
    name="task_visibility_valid",
)
Index(fields=["visibility", "published_at"], name="task_visibility_idx")
```

`activity/0003_visibility`:

```python
visibility = CharField(max_length=16, choices=[internal, client], default="internal")
published_at = DateTimeField(null=True, blank=True)
published_by = ForeignKey(
    User, null=True, blank=True, on_delete=SET_NULL, related_name="published_comments"
)
CheckConstraint(
    condition=(Q(visibility="client") & Q(published_at__isnull=False))
    | (
        ~Q(visibility="client")
        & Q(published_at__isnull=True)
        & Q(published_by__isnull=True)
    ),
    name="comment_publication_consistent",
)
CheckConstraint(
    condition=Q(visibility__in=["internal", "client"]),
    name="comment_visibility_valid",
)
# Activity: non-null column, empty string as the default.
is_client_visible = BooleanField(default=False)
client_summary = TextField(blank=True)
```

**DECISION — a comment publishes without a client title.** `Comment` has no
`client_title` field and this phase does not add one, so its CHECK is the task
pair minus the title clause: `visibility="client"` requires `published_at IS NOT
NULL`, and every other visibility requires `published_at IS NULL` **and**
`published_by IS NULL`. Copying the task CHECK verbatim would have made publishing
a comment impossible, since the column it tests does not exist; inventing a
client-title column for comments would be a product change this phase does not
own. A client reads a published comment through its existing `body`.

**DECISION — the comment visibility vocabulary gets its own database CHECK.**
`choices` are validation metadata, not a constraint: a form or serializer rejects
a bad value, but a shell write or a future code path does not.
`comment_visibility_valid` closes the enum in PostgreSQL, exactly as
`task_visibility_valid` closes the Task enum and `notification_audience_valid`
closes the notification audience. It is deliberately separate from
`comment_publication_consistent`: one constraint owns the vocabulary, the other
owns the publication state, so an invalid value is reported by the constraint
that names it rather than by a publication predicate whose branch happens to
fall through. `comment_publication_consistent` is unchanged by this addition, and
no `client_title` field is added to `Comment`.

The existing `comment_has_exactly_one_target`
(`task` XOR `ticket`) and `comment_body_not_empty` constraints are untouched by this
migration: the parent contract of design §10.2d is neither relaxed nor widened by
adding publication columns, and the backfill neither detaches a comment from its
parent nor gives it a second one.

`notifications/0003_audience_and_reference` — the schema half of design §10.2:

```python
# AddField, not RenameField. `membership_type_at_delivery` does not exist in the
# tree at the baseline revision, so there is nothing to rename and no legacy
# field is invented here.
audience = CharField(max_length=16, choices=["internal", "client"], default="internal")
object_type = CharField(max_length=32, blank=True)  # "task" | "ticket" | "comment" | ""
object_id = UUIDField(null=True, blank=True)
payload_safe = BooleanField(default=True)  # new rows are safe by construction

CheckConstraint(
    condition=Q(audience__in=["internal", "client"]),
    name="notification_audience_valid",
)
```

**DECISION — `audience` gets a database CHECK; `object_type` does not.**
`choices` are validation metadata, not a constraint: a form or serializer rejects
a bad value, but an admin save, a shell write or a future code path does not. The
audience flag is what Phase 7's authorization reads, so its vocabulary is closed
in the schema, exactly as `task_visibility_valid` closes the Task enum. `object_type`
is deliberately left unconstrained until Phase 7: Phase 5 writes no reference at
all, every pre-existing row carries `""`, and a CHECK over a vocabulary that only
the Phase 7 backfill can populate would either reject the existing rows or force a
fabricated value into them. `object_type=""` is therefore valid and means "no
reference". Phase 5 adds no audience decision logic: `notify()` keeps writing the
default until Phase 7 supplies the `Decision`.

`audience` is added with `default="internal"` so the `NOT NULL` column can be
added to a populated table without a rewrite prompt; the default is a placeholder
for the schema step, **not** a claim about existing rows, and §9.3 overwrites it
for every pre-existing row in the same release. `payload_safe=True` is likewise
the default for new rows only, and the Phase 7 data migration sets it to `False`
for every row that already exists, because those rows contain internal text in
`title`/`body`. No existing column is dropped or renamed in this phase.

`Notification.task` and `Notification.ticket` already exist (nullable, `CASCADE`)
and are **not** touched by this migration: they become lifecycle references only,
while `object_type` + `object_id` are the authoritative reference for
authorization, rendering and link derivation (design §10.2d). The backfill in
§9.3 derives the generic reference from whichever FK is set.

`notifications/0004_legacy_payload_flags` runs in Phase 7 (§9.3), not here: it
needs the resolver to decide `audience`, and the resolver does not exist until
Phase 6.

### 7.2 Backfill (`tasks/0005`, `activity/0004`) — assertion only

**DECISION — the data migrations write nothing.** The schema defaults already
establish the required initial state for every existing row, because the columns
are added with those defaults:

| Model | State produced by `0004` / `0003` |
|---|---|
| `Task` | `visibility="internal"`, `published_at=NULL`, `published_by=NULL`, `client_title=""`, `client_summary=""` |
| `Comment` | `visibility="internal"`, `published_at=NULL`, `published_by=NULL` |
| `Activity` | `is_client_visible=False`, `client_summary=""` |

That state is also what **no automatic publication of existing content**
(requirement 8.15) requires: adding a column with a default publishes nothing,
and a bulk `UPDATE` that merely re-states the default is a second write path
whose failure mode — silently resetting a deliberately published row — is worse
than the assertion it replaces.

Each `RunPython` is therefore a guard. It asserts, and raises before the
migration is recorded as applied:

- `tasks/0005_visibility_backfill` — zero tasks with `published_at` or
  `published_by` set, zero tasks whose `visibility` is not `internal`, and zero
  non-empty `client_title`s;
- `activity/0004_visibility_backfill` — zero comments with `published_at` or
  `published_by` set or a `visibility` other than `internal`, and zero activities
  with `is_client_visible=True`.

The failure names the model, the offending count and the migration, and aborts
the `migrate` run with a non-zero exit; it is not a warning. An unexpected row at
this point means either the schema default was bypassed or content was published
between the two migrations, and both need an operator decision — a normaliser that
quietly reverted the row would erase the evidence of the defect it exists to
catch.

**No chunked normalization operation is added.** If a deployment ever reports a
non-zero count, the migration stops and this section is revisited with the data
evidence in hand; the default is not to guess.

**Reverse.** `migrations.RunPython.noop`: the forward wrote no rows, so there is
nothing to restore, and a reverse that "set the columns back" would claim an undo
that never happened. The columns disappear with the schema reverse (§7.5), which
is the honest description of what a rollback costs.

### 7.3 Tests

- Backfill leaves zero published tasks, comments, or client-visible activity.
- The backfill guard fails loudly: with a published task present before `0005`
  runs — and, separately, a published comment or a client-visible activity before
  `0004` — `migrate` raises and the migration is not recorded as applied; with
  only default rows both migrate cleanly (historical-model `MigrationExecutor`,
  the pattern in `tests/test_task_team.py`).
- CHECK rejects `visibility="client"` with `published_at=NULL`.
- CHECK rejects `published_at` set with `visibility="internal"`.
- CHECK rejects `visibility="client"` with an empty `client_title`.
- The comment CHECK requires `published_at` for `visibility="client"` and
  `published_by IS NULL` for every other visibility, and it never tests a title
  column.
- The comment visibility CHECK rejects an invalid value at the database level: a
  raw insert or `update()` of `visibility` outside `internal`/`client` raises
  `IntegrityError`, proving `comment_visibility_valid` is enforced by PostgreSQL
  rather than by a form or `full_clean()`. This enum test stays separate from the
  publication-consistency cases above, so a failure identifies which of the two
  constraints broke.
- The notification audience CHECK rejects a value outside `internal`/`client`,
  while `object_type=""` stays insertable.
- Defaults apply to model creation with no explicit values.

### 7.4 Acceptance criteria

- `Task.objects.exclude(visibility="internal").count() == 0`.
- `Task.objects.filter(published_at__isnull=False).count() == 0`.
- Suite passes; no serializer exposes the new fields yet.

### 7.5 Rollback

`migrate activity 0001 && migrate tasks 0001` would drop the columns, but
`tasks 0001` would also drop `Task.team`. Roll back to the previous **phase
migration** instead (`tasks 0003`, `activity 0002`) and drop only the visibility
fields if a code-level revert is needed. Documented because a naive
`migrate <app> zero` here would be destructive. Because the data migrations write
nothing (§7.2), a rollback loses no state beyond the dropped columns themselves:
there is no normalization step to reverse.

---

## 8. Phase 6 — Enforcement

**Addresses:** AC-01, AC-02, AC-09, AC-10, AC-14. This is the behaviour phase.

### 8.1 `ACCESS_CONTROL_MODE`

| Mode | Behaviour |
|---|---|
| `legacy` | Current code paths. New resolver exists but is not consulted. |
| `shadow` | Resolver runs; every denial is logged with user id, organization id, permission code and object id; the **legacy** decision is still used. No user-visible change. |
| `enforce` | Resolver decisions are authoritative. |

Shadow mode is how the narrowing is measured before it is applied. Run it for at
least one full working cycle per organization, review denials, and distinguish
(a) expected denials from the new project rule, (b) missing project memberships
that should be granted, (c) resolver defects. §8.8 makes that observation
operationally precise: it defines the required environment, coverage, duration,
denial classification, evidence record and enforcement gate.

**No permission caching is introduced at any mode**, so switching modes needs no
invalidation.

### 8.2 Resolver and policies

- `apps/organizations/permissions.py` gains
  `permissions_for(request)` → request-scoped context (one membership query,
  lazy project/team caches) and `has_permission(context, code, *, project=None,
  team=None)`.
- `@permission_required(code, scope="project", object_kwarg="pk")` replaces
  `role_required` at the call sites listed in audit §1.1. `organization_required`
  gains the external-membership branch (design §9.4).
- `apps/access/policies.py` provides `Task.objects.visible_to(context, project=None)`,
  `Comment.objects.visible_to(context, task=...)`,
  `Activity.objects.visible_to(context, task=...)`, and `Project.objects.visible_to(context)`.
  These are QuerySets, not Python filters, and are applied **before** any
  `q`/status/priority filter, pagination, aggregation, or export.
- Export the same predicate for template context: `permission_map(context, project)`
  is put in the context by the existing
  `apps/organizations/context_processors.py:organization_context`, replacing
  ad-hoc booleans such as `can_manage` (`apps/projects/views.py:87`).
- The resolver implements the two gates of design §8.1: `ADMITTED(scope)`
  (a membership row, or `organization.access_all_projects` /
  `access_all_teams`) **before** the action-permission lookup. A permission
  without admission denies; admission without a permission denies.

### 8.2a Access provisioning — no implicit membership creation

Phase 6 narrows access for every ordinary member (`member` holds no project or
team permission, and admission needs a row). That narrowing is a data problem as
much as a code problem, and **the migration does not solve it automatically**:

- **No `RunPython` creates `ProjectMembership` or `TeamMembership` rows.** The
  team backfill in Phase 4 is the only data step that assigns a team, and it
  works from the project's own declared team, not from a guess. Nothing derives
  a project membership from an organization membership, because doing so would
  re-create exactly the implicit inheritance the design removes.
- Provisioning is an operational step before enforcement: shadow mode (§8.1 of
  this plan) reports which real users would lose which project, and an
  administrator grants the intended `ProjectMembership` rows through the
  existing UI/API, one project at a time.
- The release notes must name the change: "organization membership no longer
  grants project access; project access is granted per project".
- A read-only management command `report_missing_project_access --organization
  SLUG` lists internal members whose historical activity (assigned tasks,
  comments) falls in projects they are not a member of, so the operator has a
  worklist instead of a surprise. It writes nothing.

### 8.3 Call-site conversion (complete list)

| File | Change |
|---|---|
| `apps/tasks/views.py:21,53,88,115,138,155,180` | project-scoped `task.view/create/update/change_status/assign/comment.create`; list uses `visible_to` |
| `apps/tasks/views.py:81-86` | `_get_task` uses the policy queryset, so a non-member gets 404 |
| `apps/projects/views.py:18,48,75,93,113` | `project.view/create/update/manage_members`; no inline `can_manage` |
| `apps/teams/views.py:42,52,78,95,119,134` | `team.view/update/manage_members`; `can_manage_team` is removed and reimplemented as `has_permission(..., "team.manage_members", team=team)` |
| `apps/tickets/views.py:22,58,104,126,152,169,192` | unchanged access (organization membership) plus explicit refusal for external memberships |
| `apps/organizations/views.py:58,109,147,170` | `organization.view`, `organization.manage_members`, `organization.transfer_ownership` |
| `apps/dashboard/views.py:53-163` | every aggregate uses `visible_to`; counts describe what the viewer may see |
| `apps/api/permissions.py` | `IsOrganizationMember` stays for organization endpoints; `HasPermission(code, scope)` added |
| `apps/api/views.py:101-261,263-328` | per-action permission classes; `TaskViewSet.get_queryset` uses the policy; `MembershipViewSet` requires `organization.view_members`; `comments` uses the comment policy |
| `apps/api/serializers.py:29-35,76-135,137-186` | `role` stays a string key (compatibility) plus `role_detail`; task `team`; no visibility fields writable |

`Task.clean()` and `Ticket.clean()` keep their existing *structural* rules;
Phase 6 does **not** add the team rule to `Task.clean()`. That rule is
time-dependent and stays on the assignment write paths (§6.10); the admin form
covers the ORM/admin surface and the resolver denies at read time.

### 8.4 Templates (internal only)

- `base.html:16-38` renders nav from `permission_map` for **internal**
  functionality: hide Projects/Tasks/Teams/Organization links the user cannot
  use. Phase 6 adds **no client entry point**; the navigation link to the client
  surface is Phase 7 work (§9.2), because the routes and templates it points at
  do not exist until then.
- `project_detail.html:16,65`, `team_detail.html:26,40,56`,
  `organization_detail.html:38,54,68`, `project_list.html:10`,
  `team_list.html:10` use `permission_map`, not `can_manage`/
  `current_membership.can_manage_members`.
- `task_detail.html` reads its activity section from `visible_to`; ordinary task
  visibility and activity filtering are Phase 6. The publish/unpublish controls
  and the client-copy editor on that page are Phase 7 (§9.1, §9.2).
- **No client-facing template is created in Phase 6.**
  `projects/client_project.html`, `tasks/client_task_detail.html` and
  `client/base.html` (design §10) render only the allowlisted fields and never
  include `task.description`, `task.priority`, `task.assignee`,
  `Activity.summary`, or `Comment.body` from an internal row; all three are
  Phase 7 (§9.2, §12).
- **Phase 6 must not expose client-facing routes, serializers or templates.** At
  the end of Phase 6 there is no `/client/...` URL, no `ClientTaskSerializer` and
  no template that renders published content. A client has no entry point
  because nothing behind one has been built; the external-membership denial
  tests in §8.5 hold on every internal surface regardless.
- `current_membership.can_manage_members` is kept as a deprecated property for
  one release (it has template call sites), then removed in Phase 8.

### 8.5 Tests (closes the AC-21 list)

Per the audit's missing-coverage list, items 1–4 and 8, plus:

- A member of the organization with no `ProjectMembership` gets 404 for
  `tasks:detail`, `projects:detail`, `teams:detail`, and their API equivalents.
- The same user's task list excludes those tasks; the dashboard aggregate
  excludes them; search (`?q=`) excludes them.
- An external membership gets 404 on every internal view and API route.
- Permission-map rendering: a member sees no "New task" control, an admin does.
- Denial logs in shadow mode contain no secret and no object content (code and
  ids only).
- Query-count guards (`tests/test_query_counts.py`) still pass: the resolver must
  add a bounded, constant number of queries, and `visible_to` must not introduce
  per-row queries. Update the exact counts **only** if the new count is constant
  at every data shape, with the reason recorded.

Tenant and admission regressions (design §8.3, §12). Each is asserted on the list
queryset **and** on the detail path, because they are separate code:

- An administrator of Organization A cannot read a Task whose `organization_id`
  is Organization B — not in the list, not by UUID, not while holding
  `organization.access_all_projects` in A.
- A user with an active `TeamMembership` and no `ProjectMembership` gains no
  access to that team's project or its tasks, even though `ProjectTeam` connects
  them.
- A `ProjectMembership` holder reads the project and its tasks with no
  `TeamMembership` at all, including for a project that has no connected team.
- `organization.access_all_projects` admits only inside the active organization:
  the same user is denied in a second tenant where they lack the grant, and
  switching back restores the original access with no session repair.
- A stale, missing or non-integer session `authorization_version` entry denies
  that organization and nothing else; it is never repaired by copying the current
  database value into the session.
- `can()` is tested **directly**, not only through a view or a service: a
  project-scoped code with `project=None` denies; with a project from another
  organization it denies even when `ctx.org_perms` holds that code; a team-scoped
  code behaves identically; a supplied `obj` from another organization denies;
  an object that is not a child of the supplied scope object denies; an unknown
  code or an inactive context denies; and a `project`/`team` argument passed to an
  organization-scoped code denies. `admitted()`, `project_perms()` and
  `team_perms()` are asserted to return `False`/`EMPTY` for a foreign scope object
  before any membership row is read.
- The child-of-scope test is asserted for both scopes and specifically for an
  organization administrator: a caller holding
  `organization.access_all_teams` who passes their own `team` and an `obj` whose
  `team_id` is another Team's — in the same organization as well as in another —
  is denied, and the same call with their own `team` and no `obj` is allowed, so
  the test fails if the `obj.team_id` check is ever dropped from the
  `ctx.org_perms` disjunction. The project form (`obj.project_id` against the
  supplied `project`) is asserted the same way.
- Scope arguments are exclusive: a project-scoped code with a `team` argument and
  a team-scoped code with a `project` argument are denied, and a missing or
  non-`Context` `ctx` (`None`, a dict, a plain object) is denied without raising,
  because the predicate is reached from views, DRF permission classes and template
  context builders that cannot be trusted to pass a well-formed context.

### 8.6 Acceptance criteria

- Shadow-mode review complete for every organization in scope, meeting §8.8: the
  observation ran for at least one full working cycle, every denial is
  classified, unexpected denials are either fixed or resolved by granting the
  intended `ProjectMembership`, and the evidence record is complete and approved
  by the authorized release owner.
- Enforcement does not start while any §8.8 gate condition still holds.
- With `enforce`, the full suite (baseline + new tests) passes on PostgreSQL 17.
- No view compares role strings; grep for `Role.ADMIN`, `role ==`, `role in (` in
  `apps/*/views.py` and `apps/api/*` returns only the resolver and the
  compatibility shim.
- HTML and API agree on every converted endpoint (tested pairwise).
- External member: zero internal objects reachable by list, detail, aggregate,
  search or API.

### 8.7 Rollback

Set `ACCESS_CONTROL_MODE=legacy`. No schema change, no data change; the resolver
stops being consulted. This is the primary rollback for the riskiest phase and is
why the mode flag is read per request rather than at import time. `legacy` stays
the immediate rollback for the whole phase, including after enforcement has run.

### 8.8 Shadow Mode observation and enforcement evidence (normative)

§8.1 and §8.6 require Shadow Mode to run for at least one full working cycle per
organization. This subsection defines what a valid observation is. A cycle that
does not meet it is not evidence, and enforcement may not start on it.

This is an **operational release record**, not a feature: it introduces no
database model, monitoring service, queue, infrastructure dependency or new
runtime setting. Shadow Mode is controlled by the existing
`ACCESS_CONTROL_MODE` setting. The existing `EXTERNAL_MEMBERSHIP_ROLLOUT` gate
must independently remain `"disabled"` throughout the observation, as required
by §9.7.

**Environment.** Shadow Mode runs in an environment representative of the
intended deployment, using the production-equivalent authorization code and
configuration (`ACCESS_CONTROL_MODE=shadow`), representative privacy-safe data,
and realistic organization, project and team membership structures. External
membership rollout is **not** enabled merely to perform Shadow Mode: the gate of
§9.7 stays `"disabled"` throughout, and external-membership scenarios are
exercised with isolated test or staging fixtures while that gate remains closed.

**Coverage.** The observation covers every organization intended for enforcement
and the relevant active user/role combinations, including at least:

- owner;
- admin;
- ordinary organization member;
- project lead;
- project contributor;
- observer;
- external membership scenarios, using isolated fixtures where necessary.

It exercises the real application workflows: HTML views, API endpoints, detail
access, lists, search, dashboards and aggregates. A test suite alone is not a
substitute for an observed request cycle — it proves code behaviour, not that the
deployed resolver, middleware and data produce the expected decisions in that
environment under real request paths and memberships.

**Duration.** At least one complete normal working cycle per organization, with
the start and end timestamp recorded for each organization. An environment with
no real deployed organizations or no representative activity has not completed
the observation: say so, and do not claim the production Shadow Mode requirement
has been satisfied.

**Denial classification.** Every observed denial is classified as exactly one of:

| # | Class | Handling |
|---|---|---|
| 1 | Expected denial under the new access model | Record it; no change |
| 2 | Missing intended `ProjectMembership` or other explicitly required membership | Grant it deliberately through the existing UI/API, by an administrator |
| 3 | Resolver or integration defect | Fix it, then observe the corrected code again |
| 4 | Invalid, stale or revoked membership/session state | Resolve the underlying state; never repair a session entry by copying a value |
| 5 | Unclassified | Blocks enforcement |

Unexpected denials are either fixed or resolved through an explicit, authorized
membership grant. No migration, script, command or fixture creates
`ProjectMembership` or `TeamMembership` rows automatically to make a denial
disappear; §8.2a's prohibition is part of this gate.

**Evidence record.** Each organization under observation produces one reviewable
record containing:

- environment and deployed commit;
- observation start and end;
- organization identifier;
- covered user/role categories;
- the routes and workflows exercised;
- denial counts by category;
- representative safe denial codes and object identifiers;
- the unresolved denial count;
- corrective changes or approved membership grants;
- the reviewer and the approval date.

The record never contains object content, secrets, task titles, comment bodies or
other sensitive payloads. Denial codes and object identifiers are the only object
detail it carries.

**Enforcement gate.** Switching to `enforce` is blocked while any of the
following is true:

- any organization in scope has not completed its observation cycle;
- any observed denial remains unclassified;
- any unexpected denial remains unresolved;
- an intended membership grant is still outstanding;
- the observed code differs from the code proposed for enforcement, with no fresh
  observation of that code;
- the evidence record is incomplete.

The authorized release owner explicitly approves the evidence before the mode is
changed. Passing tests, a successful local run or a manually enabled setting is
never approval. `legacy` remains the immediate rollback (§8.7): the mode is read
per request, so reverting needs no schema change and no data change.

---

## 9. Phase 7 — Publishing, client serializers, notification guards

**Addresses:** the workflow half of AC-06, plus AC-11, AC-12, AC-17.

### 9.1 Services

`apps/tasks/services.py`:

- `publish_task(task, actor, client_title, client_summary="")` — design §11.1.
  Requires `visibility.publish` on the project; enforces non-empty
  `client_title`; sets `visibility/published_at/published_by/client_title/
  client_summary`; writes `Activity(verb=PUBLISHED, is_client_visible=True,
  client_summary="Published to the client", metadata={task_id})`.
- `unpublish_task(task, actor, reason="")` — requires `visibility.unpublish`;
  clears publication, keeps the client copy as a draft, writes
  `Activity(verb=UNPUBLISHED)`, never deletes notifications.
- `publish_comment(comment, actor)` / `unpublish_comment(...)` — require
  `visibility.publish`/`unpublish` on the comment's task project; parent task
  must be published.
- New `ActivityVerb` values `PUBLISHED`, `UNPUBLISHED`, `TEAM_ASSIGNED`
  (`apps/activity/models.py:22-33`) with a data migration for the choices only
  (no backfill; existing rows keep their verbs).

**OPEN-3** decides whether publishing is allowed in a completed/archived project.
Recommendation: allow (it is a visibility change, not content creation) and
record the project status in the activity summary.

### 9.2 Endpoints

- HTML: `tasks/<uuid>/publish/` and `.../unpublish/` POST-only with CSRF;
  permission checked in the service; `messages` on refusal, not a 500.
- API: `POST .../tasks/{id}/publish/` and `.../unpublish/` actions.
  `visibility`/`published_at`/`client_title` are **not** writable through
  `PATCH`; a request that includes them is rejected with a field error naming the
  publish action. This is the defence against "change the string and you are
  published".

**Client-facing surfaces are Phase 7 work in their entirety.** Phase 6 converts
internal surfaces only and adds no client route, serializer or template (§8.4);
this phase adds all of them, together with the navigation entry point that leads
to them:

- Client entry point: the `base.html` navigation link to the client surface,
  rendered for an external membership with a published project assignment only.
  Phase 6 keeps `base.html` permission-aware for internal links and ships no
  client link.
- Client routes: `client/projects/`, `client/projects/<uuid>/`,
  `client/tasks/<uuid>/` served by the same app, guarded by external membership +
  project assignment, using `ClientTaskSerializer`.
- Client templates: `client/base.html`, `projects/client_project.html`,
  `tasks/client_task_detail.html` (design §10), rendering only the allowlisted
  fields.
- `ClientTaskSerializer` (design §10) exposes `id`, `client_title`,
  `client_summary`, `status`, `project.name` and `published_at`. It is the only
  client representation; no internal serializer gains a client mode.
- Publishing controls in `task_detail.html`: the publish/unpublish actions and
  the client-copy editor. Phase 6 adds none of them.

### 9.3 Notifications

Phase 7 ships all three authorization layers. None of them exists today, and none
is optional: the rollout gate in §9.7 and the readiness gate in §9.8 are written
in terms of this list.

**CURRENT FACT to preserve in the plan.** Today `notify()` creates a
`Notification` and its delivery rows without reading any membership, scope or
publication state; `target_channels()` filters on availability, destination and
preference only; the inbox and the API render stored `title`/`body`; and
`dispatch_due()`/`_attempt()` re-check nothing but provider configuration. Nothing
below describes existing behaviour.

**Creation-time (design §10.2b–d).**

- New `apps/notifications/audience.py`: the `EventType` → audience
  classification (`internal` / `client` / `none`), `CLIENT_SAFE_EVENTS`
  (initially empty) and
  `evaluate_notification(*, recipient, organization, event_type, object_ref, actor)`
  returning `Decision(allow, reason, audience)`. Membership, scope, publication
  and object visibility are read from the database; a missing or ambiguous input
  denies.
- `notify()` calls the policy first and returns `None` on denial, writing no
  `Notification` and no `NotificationDelivery`. It stays the only writer of both
  models.
- New `apps/notifications/payloads.py`: one function per event returning a
  reference plus generic text. `events.py` stops interpolating `task.title`,
  `project.name`, priority and comment excerpts into `title`/`body`, and passes a
  reference instead.

**Render-time (design §10.2e).**

- `apps/notifications/views.py` inbox and `open_notification`, and
  `NotificationViewSet` list/retrieve, resolve the referenced object through
  `apps/access/policies.py` under current authorization. Failure renders the
  fallback with no title, body, project name, actor or object type, and does not
  follow the link.
- `open_notification` re-derives the target route from the resolved object and
  keeps the existing `safe_redirect_target` and active-membership checks. A
  same-origin URL is not accepted as authorization for its destination.
- `notifications/0004_legacy_payload_flags` sets `audience` from the recipient's
  `membership_type`, `payload_safe=False` for every pre-existing row, and derives
  `object_type`/`object_id` **from** the existing `task` or `ticket` FK, and
  rewrites **no** text. A guessed sanitizer would either destroy the audit trail
  or leave the leak; the render-time rule handles both without inventing content.
  A row with `payload_safe=False`, a null reference, an unknown `object_type` or
  an unknown `audience` renders the fallback.
- The backfill reports, and does not guess: a `Notification` row with both `task`
  and `ticket` set, or with neither set and no derivable reference, is logged with
  its id and
  left `object_type=""`, so it renders the fallback. It never picks one of two
  conflicting legacy references, and it never guesses an object identity from a
  URL, a title or an `Activity` row.
- `comment` references are **not** produced by the backfill: no existing row
  carries one, so the type appears only from Phase 7 code onwards. From then on
  the reference contract of design §10.2d applies — a comment reference resolves to
  the `Comment` itself; its tenant is checked through the comment's own
  `organization` **and** the single parent the row already has; and its legacy FK
  must mirror exactly that parent, leaving the other legacy FK `NULL`. The parent is
  not optional and not doubled: `comment_has_exactly_one_target` already enforces
  `task` XOR `ticket`, so the backfill, the reference validator and its tests need
  no "neither parent" or "both parents" branch for a comment — neither row can be
  inserted, and one that reaches the table past the constraint is corrupted and
  renders the fallback. A legacy FK that disagrees with the comment's parent is
  likewise corrupted and renders the fallback; the parent task or ticket is never
  resolved as a substitute object and never acts as an alternative authorization
  reference.
- `Notification.task`/`ticket` are not read as an authorization fallback. A row
  whose generic reference disagrees with the legacy FK is a corrupted row and
  renders the fallback, not the FK's object (design §10.2d).

**Dispatch-time (design §10.2f).**

- One check at the top of `_attempt()`, before `provider.send()`: re-run
  `evaluate_notification`, then `user_has_channel()` and `preference_enabled()`.
  Any denial, or any input that cannot be established, marks the row `SKIPPED`
  with a fixed reason code (`authorization_revoked`, `membership_external`,
  `object_not_visible`, `not_published`, `destination_invalid`,
  `preference_disabled`, `reference_invalid`) and sends nothing. The reason code
  never contains a title, body, URL, object id or provider response.
- `_attempt()` remains the only caller of `provider.send()` and
  `dispatch_delivery()` remains a thin wrapper over it, so a retry, a manual run
  and a single-row dispatch all pass through the same check.
- Transport failures keep the existing retry/backoff behaviour. An authorization
  denial is terminal (`SKIPPED`, no retry).
- `Channel.CHANNEL_TEST` keeps its explicit test path in `channels.py`: a
  user-requested test message has no object reference and no audience, and is
  authorized as itself.

**Transition interaction (design §10.2g).**

- `convert_membership_type` (§5.6) gains, for internal → external only, a call to
  `suppress_pending_deliveries(user, organization, reason="membership_external")`
  in the same transaction as the type change. It marks `PENDING` external rows
  `SKIPPED`; it does not delete a `Notification`, a `PushSubscription`, a
  `TelegramLink` or a `WhatsAppLink`.
- It writes **no** `NotificationPreference` row in either direction. The model is
  account-wide (`user`, `channel`, `event_type`, `is_enabled`; unique on that
  triple, no organization column), so a tenant transition that toggled it would
  change the same person's notifications in an unrelated organization. Consent
  stays exactly as the user set it (design §10.2g).
- External → internal re-enables nothing, recreates no subscription and touches no
  preference. Old suppressed rows stay suppressed.
- Proactive suppression is an optimisation on top of the mandatory dispatch
  check, never a replacement for it. A delivery created after the conversion is
  refused at creation time; one already `PENDING` is refused at dispatch time
  even if the transition's update missed it.

**Provider boundary and rollback.**

- A message already accepted by a provider cannot be recalled. Payload content is
  therefore the preventive control (no object text in any channel), and the
  limitation is stated in the release notes rather than worked around.
- The outbox model, batching, retry policy, provider adapters, credentials and
  channel set are unchanged. No queue, broker, Celery or Redis is introduced.
- No notification row is deleted or rewritten by unpublish, a role change or a
  membership-type change.
- Rolling back Phase 7 must not restore unguarded dispatch while external
  memberships can still exist. The order is fixed and is not interchangeable:
  disable the gate, withdraw the client routes, deactivate the existing external
  memberships, then revert the code (§9.7). Re-enabling a path that sends without
  the check is not an acceptable rollback.

### 9.4 Tests

- Publish denied to `project_contributor` **and to the seeded
  `project_lead`**, allowed to `owner`/`admin`, allowed to a custom clone of
  `project_lead` that adds `visibility.publish`, and denied entirely to an
  external member.
- `visibility.unpublish` is tested independently of `visibility.publish`: a role
  holding only one of them can perform only that action.
- A new notification's stored row and its Web Push payload contain no task
  title, project name, priority, comment text or actor email (assert the exact
  field set).
- A legacy notification (`payload_safe=False`) for an object the recipient can no
  longer read renders without its stored title/body, and its link lands in the
  inbox.
- A `comment` notification resolves to the comment, never to its task: a recipient
  who can read the task but not the comment gets the fallback. A comment whose
  single parent FK disagrees with `Notification.task`/`ticket`, whose
  `organization_id` differs from that parent's organization, or which reaches the
  table without exactly one parent resolves the fallback rather than the parent
  object. The constraint itself is asserted directly: an insert with both `task`
  and `ticket` and an insert with neither is rejected by
  `comment_has_exactly_one_target`, so no test or backfill branch may assume a
  parentless or double-parent comment.
- A notification pointing at an unpublished task renders through the fallback and
  never shows the `client_title` from the payload.
- `PATCH` with `visibility`/`published_at`/`client_title` is rejected.
- Published task is absent from every client surface after unpublish (list,
  detail, dashboard, search, comments, API).
- `client_title` is shown instead of `title`; `description`, `priority`,
  `assignee`, `Activity.metadata` and internal comments never appear in the
  client response (assert the exact JSON key set, not a substring).
- Every publish/unpublish writes exactly one activity row with actor and time.
- Unpublish after publish leaves the client copy intact for re-publish.
- External recipient of an internal event is refused; inbox link to an
  unpublished task lands on the inbox.
- Comment publication is independent of task publication (a published task does
  not publish its comments).
- Admin cannot edit publication fields (AC-17).

Notification authorization tests (design §10.2; all of them are new, none may be
satisfied by the preference write):

*Creation time*

- An internal event creates no `Notification` and no `NotificationDelivery` for
  an external recipient.
- A published Task does not make its internal comments or `Activity` rows
  notifiable: those events are still refused for an external recipient.
- A client-safe event is allowed only when both the recipient's assignment and
  the referenced content are currently eligible; either half missing denies.
- A missing, inactive or ambiguous `Membership` fails closed; a recipient in
  another organization fails closed.
- A caller-supplied title, URL, event name or organization id cannot change the
  decision; the policy reads the classification and the database.
- A client-safe payload contains only the permitted fields — assert the exact
  field set of the stored row and of the Web Push payload.

*Render time*

- An Observer cannot see a historical internal notification after conversion:
  the row exists, the title/body/actor are absent, the fallback is rendered.
- A revoked `ProjectMembership` hides stale project details; an unpublished
  object hides its related notification content; a revoked role hides it too.
- An unsafe or unclassified legacy payload (`payload_safe=False`, null or
  unknown reference) renders the fallback rather than the stored text.
- Notification ownership does not grant access to the referenced object, and a
  same-origin redirect does not bypass the destination's authorization.

*Dispatch time*

- A pending external delivery is suppressed after internal → external, after
  `ProjectMembership` revocation and after unpublish.
- A retry re-evaluates authorization: a row that was pending before a revocation
  is suppressed when it becomes due.
- A delivery with a missing or invalid reference fails closed.
- No Web Push, Telegram or WhatsApp provider is called for an unauthorized
  delivery (assert the provider call count is zero).
- A valid client-safe delivery still reaches the provider, so the check is not a
  blanket refusal.
- Suppression is idempotent, writes a fixed reason code, and leaks no title,
  body, URL, object id or provider response into `last_error` or the log.

*Transition and concurrency*

- Internal → external suppresses the user's pending external deliveries in the
  same transaction as the type change; a failure rolls both back.
- A dispatcher run after the transition cannot send a suppressed row, and one
  that already claimed the row is refused by the dispatch check.
- The provider-acceptance race is documented and tested within its realistic
  guarantee: revocation before the check suppresses, revocation after provider
  acceptance does not claim recall.
- External → internal restores no project assignment, no team assignment and no
  notification preference, and does not recreate a subscription. Assert that
  `NotificationPreference` rows are identical before and after **both** conversion
  directions, and that an external membership in one organization does not
  suppress an otherwise authorized notification for the same user in another.
- A notification whose `object_type`/`object_id` disagrees with its `task` or
  `ticket` FK renders the fallback, and the open path never redirects to the FK's
  object.

### 9.5 Acceptance criteria

- A client account created through the new flow can see exactly the published
  fixture task and nothing else, proven by response body assertions on HTML and
  API.
- No endpoint accepts a publication state as ordinary input.
- `grep` for `metadata` in any client serializer/template returns nothing.
- **External rollout gate.** No external membership is created or converted while
  `EXTERNAL_MEMBERSHIP_ROLLOUT` is not `"enabled"` or the notification contract
  version does not match (§9.7). The check is code inside the authoritative
  service, and every other writer is an approved `internal`-only creation path or
  the migration backfill, so an unverified environment cannot produce an external
  membership through any supported path; direct, bulk and raw writes of the field
  are outside the manifest and prohibited, but are not claimed to be technically
  impossible.
- **Readiness gate.** Enabling the rollout requires the External Membership
  Readiness Gate (§9.8) to be satisfied and approved for that environment. A
  matching contract version, a passing subset of tests or a changed setting is not
  sufficient on its own.
- A pending delivery cannot be sent to a recipient who is external at dispatch
  time, by any code path (`dispatch_due`, `dispatch_delivery`, retry), proven by
  provider-call assertions.
- Legacy rows render through the fallback when the object is no longer readable,
  and the migration has flagged every pre-existing row `payload_safe=False`.

### 9.6 Rollback

Revert the phase's deployment; the schema is additive and every existing row is
internal, so no data repair is needed. Publications created during the phase
become invisible when the endpoints disappear, but remain stored; document this
and prefer reverting `ACCESS_CONTROL_MODE` to `legacy` over removing routes if a
partial rollback is required.

Notification rollback is narrower than the rest of the phase. Withdrawing the
client surface (or reverting to `legacy` for external users) is required before
reverting the authorization code, because reverting the dispatch check while
external memberships still exist restores the exact behaviour AC-23 records.
Suppressed deliveries stay `SKIPPED`; they are not reset to `PENDING` by a
rollback, and the flags written by `0004_legacy_payload_flags` stay `False`.
Re-enabling delivery without the check is not an acceptable rollback.

### 9.7 External membership rollout gate

Phase 7 does not only add controls; it adds the boundary that stops an early
client existing before them. The contract is design §9.6; this section is the
deployment half: state, enforcement, order, authority and the tests that prove no
path bypasses it. It governs individual writes and rollback. Whether the
environment may be enabled at all is the readiness gate in §9.8.

**State.** `EXTERNAL_MEMBERSHIP_ROLLOUT`, default `"disabled"`, declared in
`config/settings/base.py` and overridden per environment. The only enabling value
is the literal `"enabled"`; a missing attribute, `None`, `""`, `True`, `1`,
`"true"`, `"yes"` or a list is disabled, logged once at error level and never
raised. The accessor is
`apps/organizations/rollout.py::external_membership_enabled()`, and it also
requires `apps.notifications.audience.NOTIFICATION_CONTRACT_VERSION` (the producer
value, owned by the notification code) to equal
`apps.organizations.rollout.EXPECTED_NOTIFICATION_CONTRACT` (the consumer value,
a literal written in `rollout.py` and not imported from the producer), so an
environment running pre-Phase-7 notification code stays disabled even when the
setting says otherwise. A missing module, a failed import, a missing or
non-integer value and a mismatch all read as disabled. That comparison is a
**compatibility precondition only**: it is not a readiness
certificate and never authorizes activation by itself (§9.8). The accessor is a
function, not an import-time constant, so a settings override takes effect on the
next call and a test can exercise both states without a restart.

**Enforcement.** `require_external_rollout(*, new_type)` is called inside
`convert_membership_type`'s validation block (§5.6), after authorization and the
same-type no-op and before the first write. That function is the authoritative
transition writer. Creation is separate: organization creation and direct add
write `"internal"` as a literal rather than a caller argument, invitation
creation has no field that can express a type, and acceptance writes `"internal"`
and must not flip an existing external row (§5.6). `MembershipViewSet` renders
`membership_type` and `organization_role` read-only, `MembershipRoleForm` has no
such field, and `MembershipAdmin` lists both in `readonly_fields`.

**Writer manifest (normative).** Every writer of `membership_type` — and every
path that constructs a `Membership` — appears in this table. A writer that is not
here is a violation, not an undocumented exception. Locations are those confirmed
in the tree at the baseline revision; the planned transition service is marked as
planned rather than assigned a line number.

| # | Category | Approved operation | Creates / transitions | Permitted type | Guard or service requirement | Source location | Migration-only |
|---|---|---|---|---|---|---|---|
| 1 | Authoritative transition | `convert_membership_type` | transitions an existing membership | `internal → external`, `external → internal` | authorization, same-type no-op, `require_external_rollout()` before the first write, assignment revocation in both directions with **no** historical assignment restored, `authorization_version` bump, one `MembershipTransition` row, one transaction | `apps/organizations/services.py` (planned; design §9.5) | no |
| 2 | Approved creation | `create_organization` initial owner membership | creates | `internal` only | literal value, not a caller argument; organization role is active, organization-scoped and tenant-owned (§5.2) | `apps/organizations/services.py:34` | no |
| 3 | Approved creation | `add_or_invite_member` direct add | creates | `internal` only | literal value; role resolved by `resolve_assignable_role`; no external keyword, form field or request value | `apps/organizations/services.py:89` | no |
| 4 | Approved creation | `Invitation.accept` | creates or reactivates | `internal` only | literal value, never read from the invitation, the form or the request; the role is re-resolved and re-checked with `require_grantable` **against the persisted inviter's current authority**, never the invitee's (design §9.7); an existing external row is refused with `membership_external`, not flipped and not converted here — writer 1 is the only way | `apps/organizations/models.py:271` | no |
| 5 | Migration | `organizations/0003_backfill_membership_role` | assigns the column to every existing row | `internal` only | one-time backfill; not application code and not callable from a request, command or script | planned file, §5.2 | yes |

Invitation *creation* (`add_or_invite_member`'s invitation branch) writes an
`Invitation`, which has no field that can express a type, so it is not a
Membership writer and does not appear above. `remove_member` (deactivation) and
`MembershipRoleForm` (role change) are approved non-type writers: they update a
`Membership` but never `membership_type`, and they must not be added to this
manifest merely because they save the row.

Prohibited outside those five entries: a direct `Membership.objects.create()` or
`Membership(...).save()`; an `update_or_create`, or a `get_or_create` that is not
writer 4; `bulk_create()` or `bulk_update()` that creates memberships or writes
the type; a `QuerySet.update()` that sets `membership_type`; raw SQL that inserts
a membership or changes its type outside writer 5; and any Admin, API, HTML form,
import, management command, background job or one-off script that bypasses the
approved writers. A bulk client import is not an exception: it requires its own
dedicated service that applies the guard and every invariant per record in one
transaction (design §9.6).

**Repository-wide inventory.** The audit must establish all six of the following,
not merely "the service file is the only match":

1. every assignment or write to `membership_type` belongs to writer 1, an approved
   creation path, or writer 5;
2. every Membership construction call belongs to an approved creation path or
   writer 5;
3. no alternate path can produce `external`;
4. no unapproved `bulk_create()`, `bulk_update()`, `QuerySet.update()` or raw SQL
   write exists;
5. every API, HTML, invitation, Admin, management-command, import, background-job
   and script entry point routes through an approved writer; and
6. the inventory is re-run for every release that changes membership creation or
   transition behaviour, and its revision is recorded in the §9.8 readiness
   record.

This is a static control. A text search or an allowlist cannot prove the absence
of a dynamically constructed write, so code review of dynamic or indirect writes
is part of the control. A CI check that fails when a writer appears outside this
manifest is a **future implementation requirement**; none exists today, and this
plan does not claim one does. A PostgreSQL trigger reading a per-transaction
setting is the only mechanism that could enforce the gate inside the database; it
is not designed here, not implemented, and nothing relies on it.

`Membership.clean()` repeats the rule, and it is **defensive validation only**.
Django does not call `full_clean()` from `save()`; `objects.create()` is `save()`
with kwargs; `bulk_create()`/`bulk_update()` issue SQL without per-instance
validation; `QuerySet.update()` never instantiates the model; `loaddata` and raw
SQL bypass the model layer entirely. `clean()` therefore covers exactly the
callers that ask for it — admin forms, `ModelForm`s, explicit `full_clean()` — and
no test, checklist or acceptance criterion in this plan may assume it runs
implicitly. Creating a membership or changing `membership_type` through bulk, a
plain `update()` or raw SQL is **prohibited**; a genuinely bulk workflow needs its
own service that applies the guard and every transition invariant per record
inside one transaction (design §9.6).

Nothing here is described as enforcement by the database either. `CHECK`
constraints hold the structural invariants — valid types, the type/role pairing,
one membership per user per organization — but a `CHECK` cannot read a Django
setting or a contract constant, so the database does not enforce the rollout
state and no document claims it does.

**Sequence.** Five steps, each a distinct deployment or operation, in this order:

| Step | When | State |
|---|---|---|
| 1. Default disabled | Phase 3 ships `membership_type` and `convert_membership_type` | `"disabled"`; no supported path can produce `external`: creation writes `internal`, transition refuses it |
| 2. Phase 7 deploys | creation refusal, generic payloads, render fallback, dispatch check, pending-delivery suppression, client routes | still `"disabled"` |
| 3. Verification | the §9.4 groups below pass in that environment, and the client routes answer correctly for a seeded external fixture on a rehearsal database | still `"disabled"` |
| 4. Activation | the readiness record of §9.8 exists and is approved, then the operator sets `"enabled"` and restarts; the contract version matches | `"enabled"`; the first external membership is possible |
| 5. Rollback | `"disabled"`, then withdraw routes, then deactivate existing externals, then revert code | `"disabled"` until re-verified |

Steps 1–3 may ship in one release; the *state* stays disabled across all of them,
which is the property that matters. A release that ships Phase 7 with
`"enabled"` already set has skipped steps 1–3 and is not an acceptable deployment.

**Pre-deployment checks.** Necessary for step 4 and not sufficient on their own —
the evidence record of §9.8 is what authorizes activation:

- the creation-time, render-time and dispatch-time test groups below pass, on the
  commit being released;
- a pending delivery created before a conversion is suppressed, with a provider
  call count of zero, and a retry after it becomes due is suppressed again;
- the client routes return only published content for a fixture external member
  and 404 for an internal-only object;
- every notification entry point and every caller of `provider.send()` appears in
  the inventory, each with the policy call that covers it;
- the repository-wide inventory of §9.7 finds every writer in the manifest: the
  transition service, the three approved `internal`-only creation paths and the
  backfill, with no assignment to `membership_type` and no
  `bulk_create`/`bulk_update`/`update()`/raw SQL outside it;
- `EXTERNAL_MEMBERSHIP_ROLLOUT` is absent from the staging and production
  settings modules, so the default-disabled path is exercised by the deployed
  configuration rather than by a unit test alone.

**Authority.** Enabling is a release-manager action on the environment's settings,
recorded in the release notes with the date, the environment, the commit and the
§9.8 readiness record it rests on. No application role, tenant or admin screen can
enable it, and no API exposes it. Disabling requires no approval, because it can
only reduce exposure.

**Rollback with existing external memberships.** Disabling the gate stops new
creation and conversion only; it revokes nothing. If the Phase 7 code stays
deployed, existing externals keep their confinement. If the code is being
reverted, the order is mandatory: (1) set `"disabled"`, (2) withdraw the client
routes, (3) run `deactivate_external_memberships` (`--organization=<slug>` or
every organization), which sets `is_active=False` and increments
`authorization_version` for external memberships only, (4) revert the deployment.
Step 3 is reversible by re-inviting the person as an internal member; it is not a
delete, and it writes an `Activity` row per membership. Reverting the dispatch
check while an active external membership exists is not an acceptable rollback.

**Planned tests.** None of these exists today, and none may be satisfied by the
preference write:

| # | Test | Expected |
|---|---|---|
| 1 | Setting absent from the environment | `external_membership_enabled()` is `False`; conversion to external raises |
| 2 | Setting is `True`, `1`, `"true"`, `"yes"`, `""`, `None` or a list | disabled, one error log, no exception |
| 3 | Setting `"enabled"` with a `NOTIFICATION_CONTRACT_VERSION` mismatch | disabled; conversion raises |
| 4 | `convert_membership_type(new_type="external")` with the gate closed | `ExternalMembershipDisabled`; type, role, assignments and `MembershipTransition` count unchanged |
| 5 | `Invitation.accept` and invitation creation | always `membership_type="internal"`; no invitation field can express external; an existing external row raises `membership_external` with the membership, its role and `authorization_version` unchanged and `accepted_at` still `NULL` |
| 6 | Admin change form with `external` while closed | the field is read-only, so no type can be submitted; an explicit `Membership.full_clean()` raises `ValidationError` and saves nothing |
| 7 | API write carrying `membership_type` | rejected or ignored as read-only; no type change |
| 8 | Management command attempting a conversion | same service path, same refusal; no alternate transition writer exists |
| 9 | Internal → internal | no-op; no gate error, no transition row |
| 10 | External → internal with the gate closed | **allowed**; role required and validated, assignments deactivated |
| 11 | Existing external memberships while the gate is closed | access unchanged; disabling revokes nothing by itself |
| 12 | Gate read per call | a settings override changes the next answer without a restart |
| 13 | `deactivate_external_memberships` | only external rows deactivated; internal rows and their assignments untouched; `authorization_version` incremented per row |
| 14 | Writer inventory against a fixture that adds an unapproved writer outside the manifest | the check exits non-zero and names the file; a fixture containing only approved writers passes |
| 15 | Writer inventory against a fixture using `bulk_create`, `bulk_update`, `QuerySet.update` or raw SQL on `Membership` | reported as a violation; this is the negative test for the direct/bulk policy, and it does not rely on `clean()` |
| 16 | Repository-wide scan of the real tree | every writer is in the §9.7 manifest — the three creation sites and the backfill, with no unapproved writer and no forbidden bulk, update or raw SQL |
| 17 | `create_organization` | initial owner membership is `membership_type="internal"`; no keyword, form field or request value can change it |
| 18 | `add_or_invite_member` direct add | membership is `membership_type="internal"`; the role is validated; no caller-controlled type is accepted |
| 19 | Any creation path offered a caller-controlled external type | rejected or not expressible; no `external` membership is produced |
| 20 | A path other than `convert_membership_type` attempting to change an existing type | not supported; the inventory flags it, and no approved writer performs it |
| 21 | Approved paths after the allowlist correction | owner creation, direct add, invitation acceptance and conversion all still function, and each appears in the manifest with its source location |
| 22 | `Invitation.accept` where an external membership already exists | typed `membership_external`; no type change, no role change, no `authorization_version` change, invitation still actionable; the case is reported, and the operator must use the transition service |
| 23 | Invitation creation by an actor without `organization.manage_members`, or with a role they cannot grant | typed refusal; no `Invitation` row is written |
| 24 | Invitation acceptance after the inviter lost `manage_members`, lost the ability to grant the role, was deactivated, converted to external or deleted | typed refusal; no membership created or modified, `accepted_at` still `NULL`, invitation still actionable |
| 25 | Invitation acceptance by an invitee who is themselves an organization administrator | the role comes from the invitation row and the inviter is still revalidated; the invitee's permissions are never consulted and no substitution or downgrade occurs |

Rows 14–16 and 19–25 test the control that will exist — a static manifest with a
review rule and a writer inventory — rather than a trap that does not: no test
asserts that `save()` or `objects.create()` raises for an unapproved `external`,
because Django does not call `clean()` and such an assertion would be false. Rows
17–18 prove the creation paths are not collateral damage of the allowlist
correction. The limitation is stated, not tested away.

### 9.8 External Membership Readiness Gate (normative)

This is the single definition of the gate. The design document (§9.6) and the
audit (AC-25) reference it; neither restates it, and no other section may describe
a weaker version. It is a **release gate**, not a runtime check: the runtime check
is `require_external_rollout()` (§9.7), and this section is what has to be true
before anyone is allowed to set the flag that satisfies it.

**What this gate is not.** It is not
`NOTIFICATION_CONTRACT_VERSION == EXPECTED_NOTIFICATION_CONTRACT` — that comparison
is a compatibility prerequisite, and a matching constant next to an unverified
dispatcher is exactly the failure this gate exists to catch. It is not a passing
subset of tests, not a checklist tick, and not a settings change. No single one of
those is sufficient, and the presence of all three without the evidence below is
still not sufficient.

**Prerequisites.** The deployment under consideration must run the notification
contract version the design describes, and every writer of `membership_type` must
appear in the §9.7 manifest as the transition service, an approved
`internal`-only creation path, or the backfill. A mismatch, an unexpected version
or an unknown writer stops the gate here: the answer is "not ready", and the flag
stays `"disabled"`.

**Evidence required — all twelve, for the environment being enabled.**

| # | Control that must be proven | Evidence |
|---|---|---|
| 1 | Notification creation authorization is implemented and tested | `evaluate_notification` called by `notify()` before any row is written; tests assert denial writes no `Notification` and no `NotificationDelivery` |
| 2 | Rendering rechecks current recipient, membership, scope and object visibility | inbox, `open_notification` and the API render through the policy; tests cover revoked assignment, unpublish and role loss |
| 3 | Dispatch rechecks authorization immediately before the provider send | the check sits at the top of `_attempt()`, before `provider.send()`; tests assert a denied delivery is `SKIPPED` and the provider call count is zero |
| 4 | Pending deliveries are suppressed or invalidated when eligibility is revoked | transition-time suppression plus the dispatch check; tests cover a row created before a conversion and a retry after it becomes due |
| 5 | Internal-only events cannot reach an External Member | creation refuses them for an external recipient, render hides their content, dispatch suppresses them; a test per layer |
| 6 | Client-visible Task, Comment and Activity publication is independently enforced | publication flags and client projections are tested separately from notification code, so a notification bug cannot widen visibility |
| 7 | Web Push, Telegram and WhatsApp are covered by the same authorization policy | one policy called from one place for every channel; a test per channel asserts the same denial, and a positive test asserts a client-safe event still sends |
| 8 | Retry attempts repeat authorization | a row pending across a revocation is suppressed when it becomes due; no path re-sends from a cached decision |
| 9 | Membership type transitions and `ProjectMembership` revocations are covered | both directions of `convert_membership_type`, `remove_member`, deactivation and re-activation are in the dispatch and render tests |
| 10 | Relevant security and regression tests pass | the Phase 7 groups in §9.4 (creation, render, dispatch, transition), the gate table in §9.7, and the existing modules the phase must not break — `test_notifications`, `test_security_regressions`, `test_organizations`, `test_api` |
| 11 | Every supported notification entry point and delivery path is inventoried | the inventory lists each producer of `Notification`/`NotificationDelivery`, each caller of `provider.send()`, each channel adapter and each management command, with the policy call that covers it |
| 12 | Deployed configuration and deployed code match the approved contract | the deployed commit, the contract version in that commit and the settings module of that environment are recorded and compared; a rehearsal or staging run of the client surface is attached |

**Evidence format and approval.** Each activation produces one readiness record for
one environment, containing: environment; deployed commit; `NOTIFICATION_CONTRACT_VERSION`
in that commit; the inventory revision; the test evidence of row 10 plus the CI
run identity and the commit it ran against; the channel assertions of row 7; the
deployment verification of row 12; the approver; the date; and the decision. The
record is a release artefact, not a database model — this phase adds no registry,
no attestation service, no CI workflow and no new setting. Where an exact suite
name or CI identifier does not exist yet, the record names the **category** and
the commit, and the gap is stated rather than filled with an invented identifier.
Approval is an explicit action by the authorized release owner, recorded **before**
the setting is changed. Rolling the flag forward without a record is not an
approved activation, whatever the tests said.

**Fail-closed rules.** Any missing, incomplete, contradictory, stale or malformed
evidence means not ready, and not ready means `"disabled"`. A missing, incompatible
or unexpected notification contract version means not ready. An inventory that
cannot be completed — an unknown producer, a channel without a policy call, a
writer outside the manifest — means not ready. Nothing in this gate can be
satisfied by a default, an omission or an operator's statement.

**Re-evaluation.** Readiness is per deployment, not per project. It is established
again whenever the deployed commit changes in a way that touches the notification
modules (`audience`, `payloads`, `events`, `services`, `dispatcher`, channel
adapters), the membership service, the rollout accessor, or the settings that
carry the flag or the contract version. It is also established again after a
rollback before the flag can be re-enabled, because a rollback change is a
deployment change: the previous record is marked superseded, not reused.

**Relationship to rollback.** This gate controls entering the enabled state.
Leaving it is covered by §9.7 and needs no evidence, because disabling can only
reduce exposure. But disabling does not make existing external memberships safe: if
the Phase 7 controls are being removed rather than left in place, the safe order
still applies — disable, withdraw the client surface, deactivate the external
memberships, then revert. Removing a control while an enabled record is still in
force is a contradiction that must be resolved by disabling first, not by
annotating the record.

---

## 10. Phase 8 — Contract and cleanup

Only after Phases 6 and 7 have run in production for a full release cycle with no
rollback.

### 10.1 Removals

| Removal | Migration | Precondition |
|---|---|---|
| `Membership.legacy_role` | `organizations/0006_drop_membership_legacy_role` | `ACCESS_ROLE_DUAL_WRITE=False` for one full cycle; no code reads `legacy_role` |
| `ProjectMembership.legacy_role` | `projects/0006_drop_membership_legacy_role` | same cycle; `projects/0005` applied |
| `TeamMembership.legacy_role` | `teams/0004_drop_membership_legacy_role` | same cycle; `teams/0003` applied |
| Old CHECK constraints `membership_role_valid`, `team_membership_role_valid` | same | already dropped for membership in Phase 3; teams in Phase 3 |
| `ROLE_RANK`, `role_at_least`, `roles_at_least`, `role_required` | code only | no call sites remain |
| `Project.team` | `projects/0007_drop_project_team` | `ProjectTeam` backfill verified; no code reads `Project.team`; template updated |
| `Membership.can_manage_members` | code + template | no template uses it |
| `TaskTeamBackfillLog` | `tasks/0007_drop_backfill_log` | reconciliation complete; `tasks/0006` applied |
| `Invitation.role` string | optional later migration | Phase 3 mapping stable for one cycle |

Each removal is a separate migration, in the app that owns the field, so a partial
failure leaves a reviewable state. **No `DROP` is combined with a behaviour
change.** A migration in `access` cannot drop a column declared by
`organizations`, `projects` or `teams`, so `access` carries no Phase 8 migration;
the four removals depend on their own app's latest migration (`organizations/0005`,
`projects/0005`, `teams/0003`), keep the expand-contract order within that app, and
must leave `makemigrations --check` reporting no pending change after each step.

### 10.2 Admin review (AC-13)

- Keep Django admin as staff-only platform tooling and document that boundary in
  `docs/SECURITY.md`.
- Add admin forms that call `full_clean()` for `Task` (team consistency, assignee
  in team) and for `ProjectTeam`.
- Make publication fields read-only in `TaskAdmin`.
- Make `CommentAdmin` body/author/target read-only (AC-17).
- Add the staff-only reconciliation page for `report_task_teams` output.

### 10.3 Documentation

`docs/SECURITY.md` authorization section, `docs/DATABASE_DESIGN.md` entity map and
table notes, `docs/API.md` (team requirement, publish actions, role fields,
breaking-change note), `docs/PROJECT_STATUS.md`, `docs/ARCHITECTURE.md`. No
attribution or historical rewriting.

### 10.4 Rollback

After this phase there is no reverse migration for the dropped columns. Recovery
is a database restore from the Phase 0 backup plus a code revert. Each of the four
removals is independent, so a failure in one leaves the others applicable and
diagnosable; no migration spans two apps, and the release notes record which of
the four were applied. This is
acceptable **only because** the columns are dead for a full cycle first; it is
recorded explicitly so the release is not mistaken for a reversible one.

---

## 11. API compatibility matrix

| Surface | Before | After Phase 4 | After Phase 6/7 | Compatibility |
|---|---|---|---|---|
| `Membership.role` in JSON | `"admin"` | `organization_role` (nested brief) + `role` as a deprecated string alias | `organization_role`; `role` removed in Phase 8 | Additive, then a documented deprecation |
| External membership in JSON | absent | `membership_type` (read-only) | same | Additive |
| `Project.team` in JSON | uuid or null | unchanged | still returned (deprecated) until Phase 8 | Backwards compatible until Phase 8 |
| `Project.teams` | absent | absent | added (list) | Additive |
| `Task.team` | absent | added, may be null for legacy | same | Additive |
| Task create without `team` | worked | **400** | 400 | **Breaking**, documented |
| `Task.visibility` etc. in JSON | absent | absent | read-only in detail; rejected on write (Phase 7) | Additive read, restricted write |
| Publish/unpublish | absent | absent | new POST actions (Phase 7) | Additive |
| `role` write on membership endpoints | n/a (read-only viewset) | n/a | n/a | No change |
| Client endpoints | absent | absent | new `/client/...` routes (Phase 7) and `ClientTaskSerializer` | Additive |
| List responses | full organization | full organization | viewer-scoped | **Behaviour change**; counts change for non-admin members |

Client-facing token auth is not added in any phase; the API remains
session-authenticated (`config/settings/base.py:250-266`).

---

## 12. Template compatibility

| Template | Change | Phase |
|---|---|---|
| `base.html` | nav from `permission_map` for internal links; no client entry point | 6 |
| `base.html` | client entry point, shown to an external membership with a published project assignment | 7 |
| `project_detail.html` | `project.team_links` display; permission map | 2, 6 |
| `project_list.html` | team column from `team_links`; permission map | 2, 6 |
| `project_form.html` | multi-team selection | 4/7 |
| `task_form.html` | `team` field | 4 |
| `task_detail.html` | activity from `visible_to` | 6 |
| `task_detail.html` | publish controls and the client copy | 7 |
| `tasks/task_list.html` | unchanged markup; queryset narrows | 6 |
| `organization_detail.html` | permission map; "role" shows `role.name` | 3, 6 |
| `team_detail.html`, `team_list.html` | permission map | 6 |
| `notifications/notification_list.html` | renders through the current-access policy: fallback text instead of `title`/`body` when the referenced object is no longer readable | 7 |
| New client templates | `projects/client_project.html`, `tasks/client_task_detail.html`, `client/base.html` | 7 |

Phase 6 owns internal navigation and internal template controls only. Every
client-facing artefact related to this table — the navigation entry point, the
client templates, the publishing controls, and the client routes and
`ClientTaskSerializer` of §9.2 — is Phase 7, because a client surface must not
exist before the complete client authorization path does.

`{% if can_manage %}` in a template is never the control; every corresponding
endpoint keeps its server-side check.

---

## 13. Test plan by phase

| Phase | New tests | Existing tests that must still pass |
|---|---|---|
| 0 | none | full suite (baseline) |
| 1 | catalog seed idempotency, reach rule, cross-org role rejection, template rejection on all three scopes, per-organization instance provisioning, reverse migration | full suite |
| 2 | backfill cardinality, cross-org skip/report, idempotency, reverse | suite + `test_teams_projects` |
| 3 | role mapping per value, FK PROTECT, revocation propagation, external team membership rejection, owner-invitation revocation, both transition directions with `MembershipTransition` and `authorization_version`, template/cross-tenant/wrong-scope/inactive rejection on each assignment path, gate-closed refusal with a `MembershipTransition` count assertion | suite + `test_organizations` (role tests updated from rank to permissions in Phase 6, not here), `test_security_regressions.MembershipRevocationTests` |
| 4 | backfill 0/1/2 teams, cross-org rejection, `set_task_team`, team-required create, `PROTECT`, reverse via log | suite + `test_tasks`, `test_api.ApiTaskTests` |
| 5 | publication CHECKs, backfill all-internal, defaults | suite |
| 6 | audit AC-21 items 1–4, 8, 9–11, 14–15, 19–20; HTML/API parity; permission-without-admission and admission-without-permission denials; query counts; external denial sweep; `report_missing_project_access`; a repository check that Phase 6 adds no `/client/...` route, `ClientTaskSerializer` or client template; the §8.8 evidence gate | full suite, `test_query_counts`, `test_dashboard`, `test_team_permissions`, `test_api` |
| 7 | publish/unpublish permissions and audit rows (including denial for the seeded `project_lead`), client serializer key set, comment publication, creation-time refusal for external recipients, payload field-set assertions for the stored row and each provider payload, render-time fallback (`payload_safe`, revoked assignment, unpublish, unknown reference), dispatch-time suppression and provider-call assertions per channel, retry re-check, transition-time pending-delivery suppression, admin read-only, the external rollout gate table in §9.7 (default disabled, malformed value, contract mismatch, every write path refused, external → internal allowed, deactivation command), and the writer-inventory checks of §9.7 rows 14–16 | full suite + `test_notifications` |
| 8 | each removal lives in the app that owns the field and leaves no dangling reference; `makemigrations --check` reports no pending change; admin forms validate; docs commands verified | full suite + `test_admin_ops` |

Test-execution rules for the implementation phases: run the focused module
first, then the full PostgreSQL suite once per phase; use `--noinput`; verify
exit status explicitly and do not pipe a test command whose status would be
lost. No test may weaken an existing assertion to accommodate the new model —
where behaviour intentionally changes (a member losing organization-wide project
visibility), the test is **renamed and rewritten** to assert the new rule, and
the change is called out in the release notes.

---

## 14. Acceptance criteria for the whole migration

1. Every approved product decision is represented by code: custom roles per
   organization, external memberships, `Observer` read-only and published-only,
   one responsible team per task, admin access bounded by tenant, dedicated
   publish/unpublish permissions.
2. No endpoint, view, template, dashboard, search path, API action, admin page or
   notification path can return a project, task, comment or activity row to a user
   whose resolved permissions or visibility do not allow it.
3. An external member cannot reach any internal object or field, proven by an
   explicit denial test for each surface in audit §3.
4. `Task.team IS NULL` count is zero, or the remaining rows are listed with a
   named owner in the release notes and `tasks/0006` is not released.
5. `Task.objects.filter(published_at__isnull=False).count() == 0` immediately
   after Phase 5; every publication afterwards has an activity row.
6. No custom role can reference a permission outside the catalog, outside its
   scope reach, or from another organization.
7. No role author can grant a permission they do not hold.
8. Role and membership changes are effective on the next request; no permission
   cache exists anywhere in the codebase.
9. HTML and API authorization are driven by the same resolver, verified by
   pairwise tests for every converted endpoint.
10. `makemigrations --check --dry-run` is clean; `check` and `check --deploy`
    pass under CI-equivalent production settings.
11. Full suite passes on PostgreSQL 17; the count is recorded in
    `docs/PROJECT_STATUS.md`.
12. `ruff format --check .` and the blocking Ruff subset pass.
13. Backup/restore rehearsal repeated after the final schema change.
14. `docs/SECURITY.md`, `docs/DATABASE_DESIGN.md`, `docs/API.md` and
    `docs/PROJECT_STATUS.md` describe the shipped model, not the plan.
15. No legacy role string remains in application code, and the only remaining
    occurrence is a historical migration.
16. No authorization decision anywhere reads a role key or a role rank; a custom
    role with the same `RolePermission` rows as a system role behaves identically
    (tested).
17. Organization-wide administrative reach is the pair
    `organization.access_all_projects`/`access_all_teams` plus the action
    permissions, removable by editing a role, and bounded by the tenant check.
18. A membership converted internal → external has no remaining internal
    permission, no team assignment, no internal project role, no eligible pending
    external delivery, and one `MembershipTransition` row naming the actor, the
    reason, `granted_role=NULL` and every revoked assignment. The reverse
    conversion requires an explicit, validated role — an active,
    organization-scoped role owned by the same organization, whether a seeded
    instance or a custom role — and restores no assignment or subscription.
    Neither direction writes a `NotificationPreference` row: the table is
    account-wide and identical before and after (design §10.2g).
19. Outbound notification payloads (in-app, Web Push, Telegram, WhatsApp) carry
    no task title, project name, priority, comment excerpt or `Activity.metadata`,
    and a notification whose target is no longer readable renders through the
    fallback. The recall limitation is stated in the release notes.
20. No notification reaches an external recipient through any of the three
    layers: creation refuses it, render hides its content, and dispatch
    suppresses a pending delivery whose authorization has been revoked. Provider
    call counts prove the third point; a rendering assertion proves the second.
21. No external membership is created or converted while
    `EXTERNAL_MEMBERSHIP_ROLLOUT` is not `"enabled"` or the deployed notification
    contract version does not match (§9.7). The check is code inside the
    authoritative transition path, and every other writer is an approved
    `internal`-only creation path or the backfill, so the supported-path
    guarantee does not depend on a release checklist — though it is a
    supported-path guarantee, not a claim that an arbitrary database write is
    impossible.
22. No `Role` row with `organization_id IS NULL` is referenced by
    `Membership.organization_role`, `ProjectMembership.role`,
    `TeamMembership.role` or `MembershipTransition.granted_role`, and no resolver
    filter admits `NULL` as a role owner. Verified by a query assertion across
    the four models plus a service test on each assignment path.
23. Every organization holds exactly one instance of each seeded role key, with
    the template's permission codes, provisioned at creation and by
    `access/0005_provision_organization_roles`; an assignable role always belongs
    to the assigning tenant with the exact `scope_type`.

24. The flag was enabled only after the External Membership Readiness Gate (§9.8)
    was satisfied for that environment and approved, with the readiness record
    naming the deployed commit, the contract version, the inventory revision, the
    test evidence and the approver. A matching contract version alone, a passing
    subset of tests alone or a changed setting alone does not satisfy this item.

---

## 15. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Members lose access to projects they could previously see (Phase 6 narrowing) | Shadow mode + per-organization grants of `ProjectMembership` before enforcement; communicate as an intentional product change |
| A migration fails halfway through a role conversion | Three separate migrations per model; `legacy_role` retained; reverse restores strings |
| Legacy tasks cannot be mapped to one team | Explicit reconciliation workflow, no auto-assignment, `NOT NULL` deferred |
| Publishing leaks internal text | Independent `client_title`/`client_summary`; CHECK constraints; allowlist client serializer; key-set assertions in tests |
| Custom roles become a privilege-escalation vector | Reach rule, catalog-only permissions, anti-amplification rule, cross-organization re-check |
| Notification inbox retains internal detail after downgrade | Four independent controls: creation-time refusal (`evaluate_notification`), reference-and-generic-text payloads, render-time resolution of the referenced object with a fail-closed fallback for legacy rows, and dispatch-time re-authorization of every pending external delivery. Preference disablement is consent bookkeeping and is never counted as one of them. Already-delivered Web Push/Telegram/WhatsApp messages cannot be recalled — stated as a limitation, which is why payload content is the preventive control |
| A pending delivery is sent after the recipient was downgraded | The check at the top of `_attempt()` re-runs the policy, destination and preference checks before `provider.send()`; the transition also suppresses that user's pending rows, but the dispatch check is the guarantee and covers retries |
| A dispatcher run races a membership conversion | The check is as late as possible, not atomic with the send; the window is one provider call, payloads carry no object text, and the limitation is documented rather than claimed away |
| A system role with `organization_id=NULL` is treated as assignable anywhere | `role_template_is_system` marks it a template; `resolve_assignable_role` rejects `organization_id IS NULL` before any tenant comparison (`template_not_assignable`), and `usable_role()` yields an empty permission set, so no resolver contains `in {None, …}` or an `isnull=True` role filter |
| A membership references a template because a backfill resolved the wrong row | The Phase 3 backfill resolves `(organization=<row's organization>, key=…)`, asserts the resolved role's `organization_id` and `scope_type`, and asserts zero template references before and after the write |
| An external membership is created before the notification controls are deployed | `EXTERNAL_MEMBERSHIP_ROLLOUT` defaults to `"disabled"`; a missing, malformed or non-canonical value and a notification-contract mismatch all read as disabled; `require_external_rollout()` runs inside the authoritative service before the first write, and direct, bulk and raw writes of the field are prohibited and inventoried rather than assumed to be caught by `clean()` (§9.7) |
| A deployment is declared ready because the contract constant matches | `NOTIFICATION_CONTRACT_VERSION` is a compatibility prerequisite only; activation requires the §9.8 readiness record with per-control evidence and an explicit approval, and any missing, stale or contradictory evidence leaves the gate disabled |
| A direct ORM write or a bulk operation bypasses the guard | One transition writer plus three enumerated `internal`-only creation paths and the backfill (the §9.7 manifest); a prohibition on `bulk_create`/`bulk_update`/`update()`/raw SQL for this field; a repository-wide inventory with a review rule and a pre-activation check of every writer. A CI check is a future requirement, not an existing control, and this is a static control — it cannot prove the absence of a dynamic write. `clean()` is documented as defensive only and never counted as coverage |
| A rollback removes the dispatch check while clients remain | Fixed order: disable the gate, withdraw the client routes, `deactivate_external_memberships`, then revert the code. Disabling the gate alone is documented as insufficient and is never described as revoking an existing client (§9.7) |
| Membership type flipped without cleanup leaves internal roles behind | `convert_membership_type` is the only transition writer, and the approved creation paths write `internal` only: it revokes project and team assignments, clears `organization_role` on the way out, requires an explicitly supplied and validated role on the way back, bumps `authorization_version`, and writes `MembershipTransition` in one transaction; the `membership_role_matches_type` CHECK blocks inconsistent rows |
| Admin bypasses new invariants | `full_clean()` in admin forms; publication fields read-only; documented staff-only boundary |
| Query-count regressions from the resolver | Request-scoped context, `select_related` on role/permission joins, exact query-count guards retained and updated only for a constant increase |
