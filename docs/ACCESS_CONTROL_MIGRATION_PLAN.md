# Access control migration plan

**Target design:** `docs/ACCESS_CONTROL_DESIGN.md`
**Evidence:** `docs/ACCESS_CONTROL_AUDIT.md` (finding IDs `AC-nn` are used here)
**Baseline revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2`
**Status:** plan only. No migration, model, service, template, or test below has
been written.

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
Phase 6  ENFORCEMENT: resolver, querysets, views, API, templates
   │         (behaviour switch; shadow mode first)
Phase 7  publishing services/UI + notification audience guards
   │
Phase 8  contract: drop legacy columns, remove ROLE_RANK, admin review
```

Hard dependencies: 2 → 4 (team link before task team), 3 → 6 (roles before
enforcement), 4 → 7 (team before publish workflow only if publishing requires
team-scoped validation — see OPEN-3), 5 → 7, 6 → 7 (a client must not be able to
reach an endpoint that has no resolver yet).

### 1.3 Migration files (proposed names)

| App | Migration | Contents |
|---|---|---|
| `access` | `0001_initial` | `Role`, `Permission`, `RolePermission` |
| `access` | `0002_seed_permissions` | `RunPython` loading `catalog.py` |
| `access` | `0003_seed_system_roles` | `RunPython` creating system roles + role permissions |
| `projects` | `0002_projectteam` | `ProjectTeam` + unique constraint |
| `projects` | `0003_backfill_projectteam` | `RunPython`, forward + reverse |
| `organizations` | `0002_role_fk_expand` | drop role CHECK, rename `role`→`legacy_role` (nullable), add `role` FK null, add `membership_type` |
| `organizations` | `0003_backfill_membership_role` | `RunPython` mapping + type default |
| `organizations` | `0004_role_fk_enforce` | `AlterField(role, null=False)` |
| `projects` | `0004_membership_role_fk` | same expand/backfill/enforce for `ProjectMembership`, plus `is_active` |
| `teams` | `0002_membership_role_fk` | same for `TeamMembership`, plus `is_active` |
| `tasks` | `0002_team` | `team` FK null, `PROTECT`, index |
| `tasks` | `0003_backfill_task_team` | `RunPython` from single `ProjectTeam` |
| `tasks` | `0004_visibility` | `visibility`, `published_at`, `published_by`, `client_title`, `client_summary`, CHECK constraints |
| `activity` | `0002_visibility` | `Comment.visibility/published_at/published_by`, `Activity.is_client_visible/client_summary` |
| `tasks` | `0005_visibility_backfill` | `RunPython` setting `internal` / `NULL` |
| `activity` | `0003_visibility_backfill` | `RunPython` setting `internal` / `False` |
| `tasks` | `0006_team_not_null` | `AlterField(team, null=False)` — **only after reconciliation is empty** |
| `access` | `0004_drop_legacy_roles` *(Phase 8)* | remove `legacy_role` columns and old CHECKs |
| `projects` | `0005_drop_project_team` *(Phase 8)* | remove `Project.team` |

`access` must not depend on `organizations`; `organizations`, `projects`, and
`teams` depend on `access`. `tasks` depends on `projects` (which depends on
`teams` and `organizations`). The existing graph is
`accounts → organizations → teams → projects → tasks → activity`, so
`access` slots in as a leaf that `organizations` depends on.

---

## 2. Phase 0 — Prerequisites

**Changes:** none to application code. Add only settings that default to the
current behaviour:

```python
ACCESS_CONTROL_MODE = env.str("ACCESS_CONTROL_MODE", default="legacy")  # legacy|shadow|enforce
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

### 3.1 Schema (`access/0001_initial`)

- `Role`: `id`, `organization` (FK, null), `key`, `name`, `description`,
  `scope_type`, `is_system`, `is_active`, `created_at`, `updated_at`.
- `Permission`: `code` (pk), `description`, `category`, `scope_type`.
- `RolePermission`: `id`, `role` FK, `permission` FK, unique `(role, permission)`.

Constraints exactly as design §5.2 and §5.4:

- `unique_role_key_per_organization` (partial, `organization IS NOT NULL`)
- `unique_system_role_key` (partial, `organization IS NULL`)
- `role_system_matches_organization`
- `role_scope_type_valid`
- `rolepermission_unique`

`RolePermission.clean()` enforces the reach rule; it is not a DB constraint
(cross-table). Add a `RoleQuerySet.usable_in(organization)` helper used by the
resolver.

### 3.2 Catalog seed (`access/0002_seed_permissions`)

`apps/access/catalog.py` holds a tuple of `(code, description, category,
scope_type)`. The migration iterates it and `update_or_create`s by `code`, so a
re-run is idempotent and a later permission addition is a new migration, never a
tenant action. Reverse: delete only the codes the migration introduced.

Contents: the catalog in design §6.1–6.3. `report.export` is seeded but wired to
nothing (audit AC-19).

### 3.3 System roles (`access/0003_seed_system_roles`)

Create with `organization=NULL, is_system=True`:

| key | scope | Permission set |
|---|---|---|
| `owner` | organization | design §7.1 owner column |
| `admin` | organization | design §7.1 admin column |
| `member` | organization | `organization.view`, `organization.view_members` **only** |
| `project_lead` | project | design §7.2 lead column |
| `project_contributor` | project | design §7.2 contributor column |
| `observer` | project | design §7.2 observer column |
| `team_manager` | team | design §7.3 manager column |
| `team_member` | team | design §7.3 member column |

Idempotent by `key` with `organization__isnull=True`. Reverse: delete these keys
and their `RolePermission` rows. **OPEN-2 must be answered before this migration
is finalized**, because it decides whether `project_lead` includes
`visibility.publish`/`visibility.unpublish`.

`member` intentionally receives no project/team permission. That is the seed
half of the Phase 6 behaviour change.

### 3.4 Tests

- Reach rule: a project role cannot hold `organization.manage`; a team role
  cannot hold `project.view`; an organization role may hold `task.view`.
- Custom role of organization A cannot be attached to a membership of B
  (service-level test in Phase 3; here test the queryset helper).
- Idempotency: running the seed migrations twice leaves the same row counts.
- Reverse migration leaves the tables empty and does not touch tenant rows.

### 3.5 Acceptance criteria

- `makemigrations --check` clean.
- No existing view, queryset, serializer, or template reads `Role`,
  `Permission`, or `RolePermission` yet (grep-verifiable).
- Suite unchanged: same pass count as baseline.

### 3.6 Rollback

`migrate access zero`. No other table references `access` at this point.

---

## 4. Phase 2 — `ProjectTeam`, backfilled from `Project.team`

**Addresses:** AC-04. Prerequisite for Task teams.

### 4.1 Schema

`ProjectTeam`: `id`, `project` FK CASCADE, `team` FK CASCADE, `created_at`,
`updated_at`; `UniqueConstraint(project, team)`; index on `(team, project)`.

No `created_by` (design §5.8). `Project.team` is **not** modified in this phase.

### 4.2 Backfill (`projects/0003_backfill_projectteam`)

```python
def forwards(apps, schema_editor):
    Project = apps.get_model("projects", "Project")
    ProjectTeam = apps.get_model("projects", "ProjectTeam")
    rows = (
        Project.objects.filter(team__isnull=False)
        .values_list("id", "team_id", "organization_id")
    )
    for project_id, team_id, organization_id in rows.iterator(chunk_size=500):
        # Cross-organization rows are impossible via the form and clean(), but
        # a historical admin write could exist. Do not silently keep them.
        team_org = Team.objects.values_list("organization_id", flat=True).get(pk=team_id)
        if team_org != organization_id:
            record_problem(project_id, team_id)
            continue
        ProjectTeam.objects.get_or_create(project_id=project_id, team_id=team_id)
```

Rules:

- One row per project that has a team. Projects with `team IS NULL` are **not**
  given a team (they are reconciliation candidates in Phase 4).
- A project whose team belongs to another organization is **skipped and
  reported**, not repaired: the safe resolution is a human decision. The report
  is written to stdout and to a `ProjectTeamBackfillProblem` log line; the
  migration does not fail, so it cannot block a release on pre-existing bad data.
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

| Source | Column | Legacy value | System role key | Scope |
|---|---|---|---|---|
| `organizations.Membership.role` | `role` | `owner` | `owner` | organization |
| | | `admin` | `admin` | organization |
| | | `member` | `member` | organization |
| `projects.ProjectMembership.role` | `role` | `lead` | `project_lead` | project |
| | | `member` | `project_contributor` | project |
| `teams.TeamMembership.role` | `role` | `manager` | `team_manager` | team |
| | | `member` | `team_member` | team |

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

`organizations/0002_role_fk_expand`:

```python
migrations.RemoveConstraint("membership", "membership_role_valid")
migrations.RenameField("membership", "role", "legacy_role")
migrations.AlterField("membership", "legacy_role",
                      models.CharField(max_length=16, null=True, blank=True))
migrations.AddField("membership", "role",
                    models.ForeignKey("access.Role", null=True,
                                      on_delete=models.PROTECT))
migrations.AddField("membership", "membership_type",
                    models.CharField(max_length=16, default="internal",
                                     choices=[("internal", "Internal"),
                                              ("external", "External")]))
migrations.AddConstraint(... membership_type_valid ...)
```

`organizations/0003_backfill_membership_role`: map `legacy_role` using the table
above, per row, chunked; assert zero unresolved.

`organizations/0004_role_fk_enforce`: `AlterField(role, null=False)` after a
guard that raises if any row is unmapped.

### 5.3 `ProjectMembership` and `TeamMembership`

Same three-step shape.

- `projects/0004_membership_role_fk` adds `is_active` (default `True`),
  `role` FK to `access.Role` (`PROTECT`), renames the old column to
  `legacy_role` (nullable), backfills, then enforces `null=False`.
- `teams/0002_membership_role_fk` does the same for `TeamMembership`.

`TeamMembership.clean()` gains: the user must have an **internal** active
organization membership (rejects external, per requirement 2.2). Existing
external rows cannot exist yet because `membership_type` is new and defaults to
internal.

### 5.4 Dual-write during the transition window

Only needed if deployments cannot take a short write pause. When
`ACCESS_ROLE_DUAL_WRITE=True`, `Membership.save()` and the two assignment models
write `legacy_role = role.key` alongside the FK. This keeps any older process
that is still running during a rolling restart correct. Default `False`.

`RunPython` reverse of the backfill restores `legacy_role` from `role.key`, so
Phase 3 is reversible even after Phase 6.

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

### 5.6 Tests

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
- Custom role from another organization is rejected on assignment
  (`clean()` + service).

### 5.7 Acceptance criteria

- Zero rows with `role IS NULL` or `legacy_role NOT IN` the mapped set.
- Row counts per role key equal the pre-migration counts per string value.
- `ACCESS_CONTROL_MODE=legacy` still passes the full suite, because nothing reads
  the FK yet.
- No template, serializer, or view changed in this phase except the removal of
  `owner` from `InvitationForm`/`Invitation.role`.

### 5.8 Rollback

`migrate organizations 0001` / `projects 0001` / `teams 0001` is available
**only** while `legacy_role` exists. Do not run Phase 8 before this window is
closed and no longer needed. If `legacy_role` were dropped, recovery is a
restore, not a reverse migration.

---

## 6. Phase 4 — `Task.team`, backfill, reconciliation

**Addresses:** AC-03. Depends on Phase 2.

### 6.1 Schema (`tasks/0002_team`)

```python
team = models.ForeignKey("teams.Team", null=True, blank=True,
                         on_delete=models.PROTECT, related_name="tasks")
```

Nullable **only** to admit legacy rows. `PROTECT` is the DB-level expression of
"a team cannot be removed while tasks reference it" (design §5.9). Index
`(team, status)` for the new assignment/visibility queries.

### 6.2 Backfill (`tasks/0003_backfill_task_team`)

Deterministic, not arbitrary:

```python
for task in Task.objects.filter(team__isnull=True).select_related("project"):
    links = list(ProjectTeam.objects.filter(project_id=task.project_id)
                 .values_list("team_id", flat=True))
    if len(links) == 1:
        task.team_id = links[0]          # only defensible choice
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
   - permission: `task.assign` on the task's project, plus the team must be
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
- `assign_task` gains the rule in Phase 6 (below); before enforcement, the
  report is the only signal.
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

---

## 7. Phase 5 — Visibility schema and safe backfill

**Addresses:** the schema half of AC-06.

### 7.1 Schema

`tasks/0004_visibility`:

```python
visibility = CharField(max_length=16, choices=[internal, project, client],
                       default="internal")
published_at = DateTimeField(null=True, blank=True)
published_by = ForeignKey(User, null=True, blank=True, on_delete=SET_NULL,
                          related_name="published_tasks")
client_title = CharField(max_length=200, blank=True)
client_summary = TextField(blank=True)
```

Constraints:

```python
CheckConstraint(
    condition=(Q(visibility="client") & Q(published_at__isnull=False)
               & ~Q(client_title=""))
    | (~Q(visibility="client") & Q(published_at__isnull=True)
       & Q(published_by__isnull=True)),
    name="task_publication_consistent",
)
CheckConstraint(condition=Q(visibility__in=["internal", "project", "client"]),
                name="task_visibility_valid")
Index(fields=["visibility", "published_at"], name="task_visibility_idx")
```

`activity/0002_visibility`: `Comment.visibility` (`internal`|`client`, default
`internal`), `published_at`, `published_by`;
`Activity.is_client_visible` (default `False`), `client_summary` (blank text).
`Comment` gets the same paired CHECK
(`comment_publication_consistent`).

### 7.2 Backfill (`tasks/0005`, `activity/0003`)

A single `UPDATE`-equivalent `RunPython`, chunked:

- every existing task → `visibility="internal"`, `published_at=NULL`,
  `published_by=NULL`, `client_title=""`, `client_summary=""`;
- every existing comment → `visibility="internal"`, `published_at=NULL`;
- every existing activity → `is_client_visible=False`, `client_summary=""`.

**No automatic publication of existing content** (requirement 8.15). The default
value already produces this state, so the data migration is a no-op guard that
asserts it (`Task.objects.filter(published_at__isnull=False).count() == 0`) and
fails loudly if the schema default was ever bypassed.

Reverse: set the added columns back to the default; nothing else.

### 7.3 Tests

- Backfill leaves zero published tasks, comments, or client-visible activity.
- CHECK rejects `visibility="client"` with `published_at=NULL`.
- CHECK rejects `published_at` set with `visibility="internal"`.
- CHECK rejects `visibility="client"` with an empty `client_title`.
- Defaults apply to model creation with no explicit values.

### 7.4 Acceptance criteria

- `Task.objects.exclude(visibility="internal").count() == 0`.
- `Task.objects.filter(published_at__isnull=False).count() == 0`.
- Suite passes; no serializer exposes the new fields yet.

### 7.5 Rollback

`migrate activity 0001 && migrate tasks 0001` would drop the columns, but
`tasks 0001` would also drop `Task.team`. Roll back to the previous **phase
migration** instead (`tasks 0003`, `activity 0001`) and drop only the visibility
fields if a code-level revert is needed. Documented because a naive
`migrate <app> zero` here would be destructive.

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
that should be granted, (c) resolver defects.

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

`Task.clean()` and `Ticket.clean()` keep their existing assignee rule; Phase 6
adds the team rule in `assign_task` **and** `Task.clean` so an ORM/admin write
cannot bypass it.

### 8.4 Templates

- `base.html:16-38` renders nav from `permission_map` (hide Projects/Tasks/Teams/
  Organization links the user cannot use; add a client entry point).
- `project_detail.html:16,65`, `team_detail.html:26,40,56`,
  `organization_detail.html:38,54,68`, `project_list.html:10`,
  `team_list.html:10` use `permission_map`, not `can_manage`/
  `current_membership.can_manage_members`.
- New client-facing templates: `projects/client_project.html`,
  `tasks/client_task_detail.html`. They render only the allowlisted fields
  (design §10) and never include `task.description`, `task.priority`,
  `task.assignee`, `Activity.summary`, or `Comment.body` from an internal row.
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

### 8.6 Acceptance criteria

- Shadow-mode review complete: every denial is classified; unexpected denials are
  either fixed or fixed by granting the intended `ProjectMembership`.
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
why the mode flag is read per request rather than at import time.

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
- Client routes: `client/projects/`, `client/projects/<uuid>/`,
  `client/tasks/<uuid>/` served by the same app, guarded by external membership +
  project assignment, using `ClientTaskSerializer`.

### 9.3 Notifications

- `apps/notifications/services.py:notify()` rejects a recipient whose
  organization membership is external unless
  `event_type in CLIENT_SAFE_EVENTS` (initially empty).
- `apps/notifications/views.py:84-125` `open_notification` resolves the parsed
  target through the same policy as the destination view; failure returns the
  inbox with the existing informational message.
- No notification rows are deleted or rewritten by unpublish.

### 9.4 Tests

- Publish denied to `project_contributor`, allowed to `project_lead` and
  `organization admin`; denied entirely to an external member.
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

### 9.5 Acceptance criteria

- A client account created through the new flow can see exactly the published
  fixture task and nothing else, proven by response body assertions on HTML and
  API.
- No endpoint accepts a publication state as ordinary input.
- `grep` for `metadata` in any client serializer/template returns nothing.

### 9.6 Rollback

Revert the phase's deployment; the schema is additive and every existing row is
internal, so no data repair is needed. Publications created during the phase
become invisible when the endpoints disappear, but remain stored; document this
and prefer reverting `ACCESS_CONTROL_MODE` to `legacy` over removing routes if a
partial rollback is required.

---

## 10. Phase 8 — Contract and cleanup

Only after Phases 6 and 7 have run in production for a full release cycle with no
rollback.

### 10.1 Removals

| Removal | Migration | Precondition |
|---|---|---|
| `Membership.legacy_role`, `ProjectMembership.legacy_role`, `TeamMembership.legacy_role` | `access/0004_drop_legacy_roles` (in the owning apps) | `ACCESS_ROLE_DUAL_WRITE=False` for one full cycle; no code reads `legacy_role` |
| Old CHECK constraints `membership_role_valid`, `team_membership_role_valid` | same | already dropped for membership in Phase 3; teams in Phase 3 |
| `ROLE_RANK`, `role_at_least`, `roles_at_least`, `role_required` | code only | no call sites remain |
| `Project.team` | `projects/0005_drop_project_team` | `ProjectTeam` backfill verified; no code reads `Project.team`; template updated |
| `Membership.can_manage_members` | code + template | no template uses it |
| `TaskTeamBackfillLog` | `tasks/0007_drop_backfill_log` | reconciliation complete; `tasks/0006` applied |
| `Invitation.role` string | optional later migration | Phase 3 mapping stable for one cycle |

Each removal is a separate migration so a partial failure leaves a reviewable
state. **No `DROP` is combined with a behaviour change.**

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
is a database restore from the Phase 0 backup plus a code revert. This is
acceptable **only because** the columns are dead for a full cycle first; it is
recorded explicitly so the release is not mistaken for a reversible one.

---

## 11. API compatibility matrix

| Surface | Before | After Phase 4 | After Phase 6/7 | Compatibility |
|---|---|---|---|---|
| `Membership.role` in JSON | `"admin"` | unchanged (string key) | `"admin"` + `role_detail` | Backwards compatible |
| `Project.team` in JSON | uuid or null | unchanged | still returned (deprecated) until Phase 8 | Backwards compatible until Phase 8 |
| `Project.teams` | absent | absent | added (list) | Additive |
| `Task.team` | absent | added, may be null for legacy | same | Additive |
| Task create without `team` | worked | **400** | 400 | **Breaking**, documented |
| `Task.visibility` etc. in JSON | absent | absent | read-only in detail; rejected on write | Additive read, restricted write |
| Publish/unpublish | absent | absent | new POST actions | Additive |
| `role` write on membership endpoints | n/a (read-only viewset) | n/a | n/a | No change |
| Client endpoints | absent | absent | new `/client/...` and serializer | Additive |
| List responses | full organization | full organization | viewer-scoped | **Behaviour change**; counts change for non-admin members |

Client-facing token auth is not added in any phase; the API remains
session-authenticated (`config/settings/base.py:250-266`).

---

## 12. Template compatibility

| Template | Change | Phase |
|---|---|---|
| `base.html` | nav from `permission_map`; client entry point | 6 |
| `project_detail.html` | `project.team_links` display; permission map | 2, 6 |
| `project_list.html` | team column from `team_links`; permission map | 2, 6 |
| `project_form.html` | multi-team selection | 4/7 |
| `task_form.html` | `team` field | 4 |
| `task_detail.html` | publish controls; activity from `visible_to` | 6, 7 |
| `tasks/task_list.html` | unchanged markup; queryset narrows | 6 |
| `organization_detail.html` | permission map; "role" shows `role.name` | 3, 6 |
| `team_detail.html`, `team_list.html` | permission map | 6 |
| `notifications/notification_list.html` | no change; bodies become audience-safe | 7 |
| New client templates | `projects/client_project.html`, `tasks/client_task_detail.html`, `client/base.html` | 7 |

`{% if can_manage %}` in a template is never the control; every corresponding
endpoint keeps its server-side check.

---

## 13. Test plan by phase

| Phase | New tests | Existing tests that must still pass |
|---|---|---|
| 0 | none | full suite (baseline) |
| 1 | catalog seed idempotency, reach rule, cross-org role rejection, reverse migration | full suite |
| 2 | backfill cardinality, cross-org skip/report, idempotency, reverse | suite + `test_teams_projects` |
| 3 | role mapping per value, FK PROTECT, revocation propagation, external team membership rejection, owner-invitation revocation | suite + `test_organizations` (role tests updated from rank to permissions in Phase 6, not here), `test_security_regressions.MembershipRevocationTests` |
| 4 | backfill 0/1/2 teams, cross-org rejection, `set_task_team`, team-required create, `PROTECT`, reverse via log | suite + `test_tasks`, `test_api.ApiTaskTests` |
| 5 | publication CHECKs, backfill all-internal, defaults | suite |
| 6 | audit AC-21 items 1–4, 8, 9–11, 14–15; HTML/API parity; query counts; external denial sweep | full suite, `test_query_counts`, `test_dashboard`, `test_team_permissions`, `test_api` |
| 7 | publish/unpublish permissions and audit rows, client serializer key set, comment publication, notification refusal, `open_notification` re-check, admin read-only | full suite + `test_notifications` |
| 8 | removals leave no dangling references; admin forms validate; docs commands verified | full suite + `test_admin_ops` |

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

---

## 15. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Members lose access to projects they could previously see (Phase 6 narrowing) | Shadow mode + per-organization grants of `ProjectMembership` before enforcement; communicate as an intentional product change |
| A migration fails halfway through a role conversion | Three separate migrations per model; `legacy_role` retained; reverse restores strings |
| Legacy tasks cannot be mapped to one team | Explicit reconciliation workflow, no auto-assignment, `NOT NULL` deferred |
| Publishing leaks internal text | Independent `client_title`/`client_summary`; CHECK constraints; allowlist client serializer; key-set assertions in tests |
| Custom roles become a privilege-escalation vector | Reach rule, catalog-only permissions, anti-amplification rule, cross-organization re-check |
| Notification inbox retains internal detail after downgrade | External recipients refused from the start; no retroactive rewriting of delivered rows; documented as a retention decision |
| Admin bypasses new invariants | `full_clean()` in admin forms; publication fields read-only; documented staff-only boundary |
| Query-count regressions from the resolver | Request-scoped context, `select_related` on role/permission joins, exact query-count guards retained and updated only for a constant increase |
