# Access control audit

**Document revision:** 13 — Phase 23.5.6 correction. AC-22 requires the
single-organization helper to prove it is inside the membership transaction before
it registers anything, because `transaction.on_commit` runs the callback
immediately rather than raising when autocommit is on outside an atomic block: the
contract adds an explicit `connection.in_atomic_block` guard on the alias that
writes the membership, raises `authorization_version_transaction_required` before
registering or mutating anything, and registers on that same alias. Revision 12
remains in force: AC-22 separates mutation of the in-memory session object from
persistence by `SessionMiddleware.process_response`, states that the
single-organization entry is validated inside the membership transaction before
commit and scheduled with
`transaction.on_commit`, and defines a failing callback or lost session write as
fail-closed with no repair. Revision 11 remains in force: AC-22 states that refusal
when the persisted inviter loses authority is the required contract rather than an
open question (OPEN-8 records only a future organization-owned invitation policy),
and that the membership commit and the session write are ordered rather than
atomic, with a lost session write failing closed for that organization until
reauthentication. Revision 10 remains in force: AC-12 records the `Comment`
parent contract that the schema already enforces: exactly one of `task` and `ticket`
is set (`comment_has_exactly_one_target`), and `organization_id` must match that
single parent's organization, so neither "no parent" nor "two parents" is a
representable state and no rule may describe one. The notification reference,
legacy-FK consistency and migration rules follow that one-parent fact (design
§10.2d, migration plan §9.3). Revision 9 remains in force: AC-22 records that the
grant authority for an invitation is the **persisted inviter**, revalidated at
creation and again at acceptance, and never the invitee; that
`organization.manage_roles` governs a Role *definition* while granting an existing
definition uses `organization.manage_members` plus `require_grantable`; and that
session authorization versions are replaced only at a genuine authentication
boundary or extended by exactly one new Organization, with a missing, malformed or
boolean value treated as a mismatch (design §7.4, §9.5, §9.7). Revision 8 remains
in force: AC-22 and AC-23 no longer claim that a membership transition disables
notification preferences: the
`NotificationPreference` model is account-wide (`user`, `channel`, `event_type`,
`is_enabled`; no organization FK), so a tenant transition that rewrote it would
change the same person's notifications in an unrelated organization, and the
dispatch-time check is the control instead. AC-22 also names the single
grantability predicate and the refusal of an existing external membership by
`Invitation.accept`. Revision 7 remains in force: AC-25 separates the one
authoritative transition writer from the approved creation paths
(`create_organization`, `add_or_invite_member`, `Invitation.accept`), which may
produce `internal` only, and defers the manifest and repository-wide inventory to
migration plan §9.7; the guarantee is a supported-path guarantee, not technical
impossibility. Revision 6 corrections also remain: AC-24 records that a nullable
`Role.organization` cannot by itself distinguish a template from a grant, so
`organization_id IS NULL` must never be admitted by a resolver; AC-25 rests
enforcement on an authoritative service, a prohibition on direct and bulk writes,
defensive-only model validation and a readiness gate rather than a constant
comparison; AC-22 states the single assignability predicate. The code evidence is
unchanged — these revisions correct what the remediation may claim, not what the
code does.
**Audited revision:** `master` @ `d87b4f2f8d14d7257cd0c3a59cba917e874c10c2`
**Audit date:** 2026-11-17
**Review history:** documents reviewed at
`e76a26eeada0132383fa9140b7cc094d3ea55fde` (Phase 23.4.3) and independently
reviewed in Phase 23.5; corrected in Phase 23.5.1, Phase 23.5.2 and Phase 23.5.3
without re-reading the source, so every code citation below still refers to
`d87b4f2`.
**Method:** static inspection of the working tree at the revision above.
**Tests executed during this audit:** none. No migrations were run, no server
was started, and no browser surface was exercised. Every behavioural statement
below is derived from source; where that is not enough to be certain, the
finding says so explicitly.

Severity is used as follows:

| Level | Meaning |
|---|---|
| **Critical** | Blocks an approved product requirement; the required capability cannot be added without replacing the mechanism. |
| **High** | Confirmed authorization gap or missing control on a real data path. |
| **Medium** | Confirmed weakness, exposure that only matters once external users exist, or duplicated/inconsistent authorization logic. |
| **Low** | Architectural limitation, hardening gap, or maintenance risk. |
| **Informational** | Verified absence of a surface, or a positive control worth preserving. |

No finding below is described as exploitable unless the code path was read end
to end. Findings that are *architectural* (the capability does not exist) are
labelled as such rather than as live vulnerabilities.

---

## 1. How authorization works today

### 1.1 The three layers that do exist

**FACT — tenant context.** `apps/organizations/middleware.py:16-62`
(`CurrentOrganizationMiddleware`) loads every active membership for the request
user in one query, stores only the organization **id** in the session under
`SESSION_KEY = "current_organization_id"`, and re-resolves it against that
membership list on every request. A session value that no longer matches an
active membership is ignored, and the first membership is selected instead. This
is a correct design and should be preserved verbatim.

**FACT — object scoping.** Object lookups include the organization:

- `apps/tasks/views.py:81-86` (`_get_task`) — `Task.objects.for_organization(request.organization).with_relations()`.
- `apps/projects/views.py:68-72` (`_get_project`) — `organization=request.organization`.
- `apps/teams/views.py:72-75` (`_get_team`) — `organization=request.organization`.
- `apps/tickets/views.py:97-101` (`_get_ticket`) — organization-scoped.
- `apps/api/views.py:55-70` (`OrganizationScopedViewSet.get_organization`) — resolves the organization from the `org_slug` path segment, never from a body field.

**FACT — role checks.** `apps/organizations/permissions.py:42-53`
(`require_role`) and `:81-99` (`role_required`) compare a ranked minimum via
`apps/organizations/roles.py:18-32` (`ROLE_RANK`, `role_at_least`). Their call
sites are:

| Call site | Minimum | Purpose |
|---|---|---|
| `apps/organizations/views.py:109-114` | `admin` | invite member |
| `apps/organizations/views.py:147-152` | `admin` | change member role |
| `apps/organizations/views.py:170-175` | `admin` | remove member |
| `apps/projects/views.py:49` | `admin` | create project |
| `apps/projects/views.py:94` | `admin` | update project |
| `apps/projects/views.py:114` | `admin` | add project member |
| `apps/teams/views.py:53` | `admin` | create team |
| `apps/api/permissions.py:33-39` | `admin` | API writes (teams, projects) |
| `apps/teams/views.py:18-28` | admin **or** team manager | team membership management |

### 1.2 The three role vocabularies

| Vocabulary | Location | Values | Used for authorization? |
|---|---|---|---|
| `Role` | `apps/organizations/roles.py:9-13` | `owner`, `admin`, `member` | Yes, ranked |
| `ProjectRole` | `apps/projects/models.py:30-33` | `lead`, `member` | **No** — see AC-07 |
| `TeamRole` | `apps/teams/models.py:11-13` | `manager`, `member` | **Only** in `can_manage_team` |

`ProjectMembership.role` and `TeamMembership.role` are written by forms and
displayed in templates but are read by no permission decision except
`apps/teams/views.py:18-28`:

```python
def can_manage_team(request, team):
    if role_at_least(request.membership.role, Role.ADMIN):
        return True
    return TeamMembership.objects.filter(
        team=team, user=request.user, role=TeamRole.MANAGER
    ).exists()
```

`ProjectMembership` is created in three places — project create
(`apps/projects/views.py:58-60`), API project create
(`apps/api/views.py:141-150`), and `project_add_member`
(`apps/projects/views.py:113-125`) — and read in exactly one place for
authorization purposes: nowhere. Its only reads are display
(`apps/projects/views.py:76-90`) and a form exclusion
(`apps/projects/forms.py:53-61`).

### 1.3 Everything else is organization membership

Every tenant data view and API endpoint is gated by
`organization_required` (`apps/organizations/permissions.py:56-78`) or
`IsOrganizationMember` (`apps/api/permissions.py:14-27`). Both answer one
question: *is there an active membership in the active organization?* No view
asks a second question about the specific project or team.

**FACT — list querysets.** `apps/tasks/views.py:21-22` filters
`Task.objects.for_organization(request.organization)`; `apps/api/views.py:157-172`
does the same; `apps/projects/views.py:19-28` filters projects by organization;
`apps/tickets/views.py:22-30` by organization; `apps/dashboard/views.py:55-118`
aggregates every task and ticket in the organization.

**Consequence.** Any user with one `Membership` row can read every project,
task, comment, activity entry, ticket and member list in that organization, and
can create/edit/assign/transition tasks and comment on them.

---

## 2. Findings

### AC-01 — No project-scoped authorization anywhere

**Severity:** Critical (architectural; blocks requirements 2.2, 2.4, 2.5)

**Files / symbols**
- `apps/tasks/views.py:21-22` `task_list`
- `apps/tasks/views.py:81-86` `_get_task`
- `apps/projects/views.py:75-91` `project_detail`
- `apps/api/views.py:125-132` `ProjectViewSet.get_queryset`
- `apps/api/views.py:157-172` `TaskViewSet.get_queryset`
- `apps/projects/models.py:104-125` `ProjectMembership`

**Current behaviour.** The only filter on project and task reads is
`organization=<active organization>`. `ProjectMembership` exists, is maintained,
and is never consulted. A member of the organization who has no relationship
with a project still reads it, its tasks, its comments and its activity, and can
edit and comment on those tasks.

**Evidence.**

```python
# apps/tasks/views.py:21-22
def task_list(request):
    tasks = Task.objects.for_organization(request.organization).with_relations()
```

```python
# apps/api/views.py:157-161
def get_queryset(self):
    qs = (Task.objects.filter(organization=self.get_organization())
          .select_related("project", "assignee") ...)
```

No call site reads `ProjectMembership` inside a permission decision; the grep
for `ProjectMembership` yields models, migrations, admin, two creation sites, one
display site and one form exclusion.

**Risk.** Requirement 2.2 (client access limited to explicitly assigned
projects) and 2.5 (being a project member is not sufficient; being an
organization member is not sufficient) are unimplementable on this mechanism:
there is no per-project gate to narrow. If a client membership were added today,
that client would read the entire organization.

**Not currently a live vulnerability:** every `Membership` at this revision is
an internal colleague. The gap is that the architecture has no seam where the
requirement could be enforced.

**Required future change.** Project-scoped permission resolution
(`PROJECT_PERMS`), project membership required for `project.view`/`task.view`
unless the organization role grants them at organization reach, and
`TaskQuerySet.visible_to(actor, organization)` used by every list, detail,
dashboard, API and search path. See design §8.

**Dependencies.** AC-07 (project roles must carry the permission set),
AC-02 (`visible_to` must become real).

---

### AC-02 — `TaskQuerySet.visible_to()` is dead code

**Severity:** High

**Files / symbols:** `apps/tasks/models.py:47-52`

```python
def visible_to(self, user) -> "TaskQuerySet":
    return self.filter(
        organization__memberships__user=user,
        organization__memberships__is_active=True,
    ).distinct()
```

**Current behaviour.** Defined, never called. A repository-wide search finds
only the definition. Its body re-expresses organization membership, so even if it
were called it would not narrow access versus `for_organization`.

**Risk.** Two problems in one. A future contributor reasonably reads this name
as "the visibility API", calls it, and believes access is scoped. And its
existence makes the visibility gap harder to see during review. This is a
correctness and maintenance hazard, not an exposure on its own.

**Required future change.** Replace it with the real policy queryset in
`apps/access/policies.py`, taking the actor context rather than a bare user, and
delete the misleading method. Add a test that a project non-member's list
excludes the project, so the method cannot silently regress to organization
membership.

**Dependencies.** AC-01.

---

### AC-03 — Task assignment is organization-wide; no responsible team exists

**Severity:** High (architectural; blocks requirement 2.3)

**Files / symbols**
- `apps/tasks/models.py:55-101` (no `team` field)
- `apps/tasks/models.py:139-155` `Task.clean` — assignee must be an active **organization** member
- `apps/tasks/services.py:131-166` `assign_task` — same rule, duplicated
- `apps/tasks/views.py:155-177` `task_assign` — queryset of all active org members
- `apps/tasks/forms.py:44-47` — assignee queryset of all active org members
- `apps/api/serializers.py:122-135` `TaskSerializer.validate_assignee_id`
- `apps/api/views.py:246-261` `TaskViewSet.assign`

**Current behaviour.** Four independent implementations of one rule: "the
assignee must hold an active membership in the organization". Any of them can
assign any colleague to any task in any project.

**Evidence.**

```python
# apps/tasks/services.py:135-143
if assignee is not None and not (
    Membership.objects.active()
    .filter(organization=locked.organization, user_id=assignee.pk)
    .exists()
):
    raise ValidationError("The assignee must be an active member of the organization.")
```

```python
# apps/tasks/forms.py:44-47
self.fields["assignee"].queryset = User.objects.filter(
    memberships__organization=organization, memberships__is_active=True
).order_by("email")
```

**Risk.** Requirement 2.3 cannot be expressed at all: there is no `Task.team`,
so "assignee must be an active member of the responsible team" has no referent.
The duplicate rule in four places also means a fix applied to one (as happened
in the previous phase for the HTML/API pairing) does not reach the others.

**Required future change.** `Task.team` FK (`PROTECT`), `ProjectTeam` join,
`assign_task` as the single authority, form/serializer querysets narrowed to the
task's responsible team, and the model `clean()` kept as defence in depth. See
design §5.8–5.9 and §13.2.

**Dependencies.** AC-04 (project–team connection), migration plan Phase 4.

---

### AC-04 — `Project.team` is a single nullable FK and is not an authorization input

**Severity:** High

**Files / symbols:** `apps/projects/models.py:47-53`

```python
team = models.ForeignKey(
    "teams.Team",
    null=True,
    blank=True,
    on_delete=models.SET_NULL,
    related_name="projects",
)
```

Used at: `apps/projects/forms.py:32`, `apps/projects/views.py:22,70`
(`select_related("team")`), `apps/projects/admin.py:15`,
`apps/projects/models.py:94` (same-organization `clean`),
`apps/api/serializers.py:62-74` (`validate_team`), templates
`projects/project_list.html:33`, `projects/project_detail.html:10`.

**Current behaviour.** A project has at most one team. The relationship is not
consulted by any permission decision, and `on_delete=SET_NULL` means deleting a
team silently unlinks every project with no audit row and no warning. There is
no `ProjectTeam` model.

**Risk.** Requirement 2.3 ("a Project can contain multiple Teams", "the
responsible Team must be connected to the Project") is not representable. The
`SET_NULL` behaviour also destroys the only link between a project and its work
group without leaving evidence — which will matter once team responsibility
gates assignment.

**Required future change.** `ProjectTeam(project, team)` with a unique
constraint and an application-level same-organization check; backfill one row per
project that currently has a team; retain the `Project.team` column unused until
a later release. See design §5.8.

**Dependencies.** Migration plan Phase 2.

---

### AC-05 — External (client) membership cannot be represented

**Severity:** High (architectural; blocks requirement 2.2)

**Files / symbols**
- `apps/organizations/models.py:87-143` `Membership` — no `membership_type`
- `apps/organizations/models.py:76-85` `MembershipQuerySet.active`
- `apps/invitations` path: `apps/organizations/services.py:47-120` `add_or_invite_member`

**Current behaviour.** `Membership` has `role`, `is_active` and nothing else.
`MembershipQuerySet.active()` is the sole admission test used by middleware,
decorators, API permissions and every resolver. Invitations carry
`Role` choices (`apps/organizations/models.py:179`), so an invited party always
becomes a full organization member.

**Risk.** Adding a client as a member today grants the client the entire
organization's projects, tasks, comments, activity, tickets and member
directory (AC-01). There is no field, no queryset and no serializer where the
distinction could be introduced without a schema change.

**Required future change.** `membership_type` (`internal`/`external`) with a
**nullable** `organization_role` FK that is `NULL` for external members,
`EXTERNAL_PERMISSION_ALLOWLIST`, empty `ORG_PERMS` for external members,
refusal of `TeamMembership` for external members, a client-safe middleware
branch in `organization_required`, and a client project picker. There is also no
path that converts an internal membership to external without leaving internal
permissions behind — see AC-22. See design §5.5, §5.6, §9.3–9.5.

**Dependencies.** AC-01, AC-06.

---

### AC-06 — No visibility or publication model for Task, Comment or Activity

**Severity:** High (architectural; blocks requirements 2.5 and 2.6)

**Files / symbols**
- `apps/tasks/models.py:55-155` — no visibility fields
- `apps/activity/models.py:35-97` `Activity`, `:99-146` `Comment` — no visibility fields
- `apps/activity/services.py:24-43` `record_activity`, `:46-88` `add_comment`
- `apps/tasks/views.py:88-113` `task_detail` — renders all comments and all activity to any member
- `apps/api/views.py:208-224` `TaskViewSet.comments` — returns every comment on the task

**Current behaviour.** Comments and activity are visible to every member of the
organization. There is no `visibility`, `published_at`, `published_by`,
`client_title`, `client_summary`, or any equivalent. `visibility.publish` has no
field to act on.

**Evidence.**

```python
# apps/tasks/views.py:90-92
comments = task.comments.select_related("author").order_by("created_at")
activities = task.activities.select_related("actor").order_by("-created_at")[:30]
```

```python
# apps/api/views.py:221-224
queryset = task.comments.select_related("author").order_by("created_at")
return Response(CommentSerializer(queryset, many=True).data)
```

**Risk.** Requirement 2.5 (Observer sees only explicitly published tasks) and
2.6 (publishing is a distinct, auditable permissioned operation) cannot be
implemented by narrowing an existing filter — the state does not exist. Any
future "just hide it in the template" attempt would leave the API, the inbox and
the dashboard leaking.

**Required future change.** Visibility fields with a paired CHECK constraint
(`visibility='client'` iff `published_at IS NOT NULL`), a mandatory
`client_title`, comment-level visibility, activity `is_client_visible` plus
`client_summary`, `publish_task`/`unpublish_task` services, and a separate
client serializer. See design §5.10, §10, §11.

**Dependencies.** AC-05, migration plan Phases 5–7.

---

### AC-07 — Project and team roles carry no permissions

**Severity:** High

**Files / symbols**
- `apps/projects/models.py:104-125` `ProjectMembership.role`
- `apps/teams/models.py:48-85` `TeamMembership.role`
- `apps/projects/forms.py:64-72` `ProjectMemberForm.role` (hard-coded choices)
- `apps/projects/views.py:59` hard-coded `role="lead"`
- `apps/api/views.py:141-150` hard-coded `role=ProjectRole.LEAD`
- `apps/teams/views.py:18-28` `can_manage_team` — the only read

**Current behaviour.** A project "lead" and a project "member" have identical
authorization: both are merely organization members. A team "manager" can manage
that team's roster; a team "member" cannot — the single place where a
non-organization role has any effect. Assigning someone `lead` on a project
changes a badge in `projects/project_detail.html:47-52` and nothing else.

**Evidence.** `ProjectMembership` appears in no permission check. The only
`TeamMembership.role` read is `apps/teams/views.py:24-28`.

**Risk.** Requirement 2.4 and 3.1's separation of Role/Permission/Scope cannot
be built on decorative strings, and the misleading labels create a false sense of
delegated authority: an operator who sets a project lead expects that person to
manage the project, and today they cannot (while every other member can edit its
tasks). This is both a usability and an auditability defect.

**Required future change.** Replace all three `role` columns with FKs to
scope-appropriate Roles — `Membership.organization_role` (nullable, organization
scope), `ProjectMembership.role` (project scope), `TeamMembership.role` (team
scope) — and do not reuse one generic field across scopes. Seed `owner`,
`admin`, `member`, `project_lead`, `project_contributor`, `observer`,
`team_manager`, `team_member`; move the hard-coded `"lead"` literals into
constants/services.

**Dependencies.** AC-08, migration plan Phase 3.

---

### AC-08 — Numeric role ranking cannot express the required capabilities

**Severity:** Medium

**Files / symbols:** `apps/organizations/roles.py:18-32`, `:25-28`
(`role_at_least`), `:31-33` (`roles_at_least`, unused); consumers listed in §1.1.

**Current behaviour.** Authorization is `ROLE_RANK[role] >= ROLE_RANK[minimum]`.
Membership in a higher rank implies every lower-rank capability.

**Evidence.**

```python
ROLE_RANK = {Role.MEMBER: 10, Role.ADMIN: 20, Role.OWNER: 30}


def role_at_least(role, minimum):
    return ROLE_RANK.get(role, 0) >= ROLE_RANK[minimum]
```

**Risk.** Requirements 2.6 and 6 conflict with a total order: publishing must be
grantable without granting member management, and members must not automatically
see every project. A rank either grants both or neither. Two further
consequences: `role_at_least` silently returns `False` for an unknown role string
(safe, but indistinguishable from a deliberate denial), and `roles_at_least` is
dead code.

**Required future change.** Permission sets per role; no rank in the resolver.
Keep `ROLE_RANK` only as a migration shim and delete it at cutover. See design
§4, §5.4.

**Dependencies.** AC-07.

---

### AC-09 — Authorization predicates are duplicated and diverge between HTML and API

**Severity:** Medium

**Files / symbols**
- `apps/projects/views.py:87` — inline `request.membership.role in (Role.OWNER, Role.ADMIN)` for the template's `can_manage`
- `apps/projects/views.py:49,94,114` — three `require_role(..., Role.ADMIN)` calls for the same concept
- `apps/api/views.py:111-119,134-139` — per-viewset `get_permissions` duplicating the same rule
- `apps/api/permissions.py:33-39` — `IsOrganizationAdmin`
- `apps/teams/views.py:18-37` — `can_manage_team` plus `require_team_manager`
- `apps/projects/forms.py:64-68` and `apps/projects/views.py:59` — hard-coded project role literals

**Current behaviour.** The same policy ("admins manage projects") is written in
at least five places in three styles: decorator, inline comparison, and DRF
permission class. `can_manage` (template context) is computed with a set literal
rather than the helper used by the endpoints.

**Risk.** Not a live bypass today — the expressions happen to agree. It is the
maintenance failure mode this redesign exists to remove: a new rule added to
`require_role` will not reach the template context, the serializer, or the
viewset. The previous phase already had to fix one instance of divergent
HTML/API assignment rules (`apps/tasks/services.py:131-166` history), which is
direct evidence that this duplication causes real defects.

**Required future change.** One `@permission_required(code, scope=...)` and one
`has_permission()`; template context built from a permission map; DRF
`HasPermission` reading the same resolver. See design §13.

**Dependencies.** AC-07, AC-08.

---

### AC-10 — API exposes organization-wide data to any member

**Severity:** Medium

**Files / symbols**
- `apps/api/views.py:89-99` `MembershipViewSet` — every member's email and role
- `apps/api/serializers.py:29-35` `MembershipSerializer`
- `apps/api/views.py:157-172` `TaskViewSet.get_queryset`
- `apps/api/views.py:208-224` `comments` action
- `apps/api/serializers.py:179-186` `CommentSerializer` — author email + body
- `apps/api/serializers.py:76-135` `TaskSerializer`

**Current behaviour.** Any active member can `GET` the full membership list with
emails and roles, every task in the organization, and every comment on any task.
The API has no project scoping and no visibility concept.

**Evidence.** `MembershipViewSet.get_queryset` filters only by organization;
`CommentSerializer` includes `author` (with `email`) and `body`; the `comments`
action returns the task's full comment queryset.

**Risk.** The API is the most likely place for the future client to be pointed
at, because it is documented and stable (`docs/API.md`). Once external members
exist, this endpoint set becomes a complete data dump unless it is scoped before
the client feature ships. The member directory is a narrower concern: showing
colleagues' addresses to internal members is the current, accepted behaviour of
`organizations:detail` and is needed to pick an assignee, but the same endpoint
must never be reachable by an external membership, where it would disclose the
client's account contacts and internal staff addresses.

**Required future change.** `organization.view_members` for the member list
(granted to internal `member`/`admin`/`owner`, never to external memberships),
`project.view_members` for project rosters, visibility-filtered task and comment
querysets, and a separate client serializer. See design §10.

**Dependencies.** AC-01, AC-05, AC-06.

---

### AC-11 — Notification payloads embed internal detail with no audience guard

**Severity:** Medium — Medium only because no external membership can exist yet;
this becomes High the moment one is created, which is why the design gates
Observer rollout on the three layers below (design §14 item 14).

**Files / symbols**
- `apps/notifications/events.py:26-57` `task_assigned`, `task_status_changed`
- `apps/notifications/events.py:108-148` `comment_added`
- `apps/notifications/services.py` `notify`
- `apps/notifications/views.py:54-68` `notification_list`
- `apps/api/views.py:330-336` `NotificationViewSet.get_queryset`

**Current behaviour.** Titles and bodies contain internal task titles, project
names, priorities, and up to 200 characters of comment text:

```python
# apps/notifications/events.py:34-35
title = (f"You were assigned “{task.title}”",)
body = (f"Project: {task.project.name} · Priority: {task.get_priority_display()}",)
```

```python
# apps/notifications/events.py:124-125
title = (f"New comment on “{task.title}”",)
body = (comment.body[:200],)
```

`notify()` performs no check on the recipient's membership type or current
access to the object. Three further facts decide how large the gap is:

- `target_channels()` always includes `Channel.IN_APP` and adds an external
  channel only when it is available, a verified destination exists and no
  `NotificationPreference` row disables it. Preference and destination are the
  only filters; neither is an authorization decision, and a preference can be
  switched back on by the recipient.
- `notify()` creates the `Notification` row regardless of which channels are
  available, and the in-app delivery row is written as `SENT` immediately. No
  path exists that refuses the notification itself.
- The inbox renders the stored strings directly: `notification_list` filters by
  `recipient` only and `notification_list.html` prints
  `{{ notification.title }}` / `{{ notification.body }}`. The API viewset is
  `IsRecipient`-scoped and serializes the same fields.
- The dispatcher never re-reads authorization. `dispatch_due()` selects due
  `PENDING` rows and `_attempt()` checks only `provider.is_configured()` before
  `provider.send()`, which sends the stored title, body and URL verbatim.

**Risk.** Notifications are durable. If an external member ever becomes a
recipient of an internal event, or if a membership is downgraded to external,
the inbox keeps an internal title, project name and comment excerpt indefinitely
— a leak that survives every fix applied to the task views. The inbox and API
list are recipient-scoped only, so no later check removes the content.

**Required future change — three layers, all mandatory.**

1. **Creation.** `notify()` calls one `evaluate_notification(...)` policy that
   classifies the event (`internal` / `client` / `none`), reads the recipient's
   active `Membership` and current object visibility, and refuses before writing
   anything. `CLIENT_SAFE_EVENTS` starts empty; a client event is added only
   with a client-safe payload. The policy's inputs are server-resolved; a caller
   cannot pass an audience.
2. **Render/open.** New rows store a reference and generic text; legacy rows
   carry `payload_safe=False`; the inbox, the API and `open_notification`
   resolve the referenced object under current authorization and render the
   fallback when it fails.
3. **Dispatch.** `_attempt()` re-runs the policy plus destination and preference
   checks immediately before `provider.send()`, and suppresses an unauthorized
   delivery with a reason code. A retry goes through the same check.

The outbox, retry/backoff policy, provider adapters, credentials and channel set
stay as they are: one check is added inside the existing dispatcher, and the
rest are content and authorization controls on the same delivery path (design
§10.2h). See design §10.1, §10.2.

**Why an audience guard alone is not enough.** The durable objects are the
**stored rows and the already-delivered messages**, and neither is fixed by a
send-time check:

- a recipient can be converted from internal to external after delivery
  (AC-22), so a correct-at-send-time notification becomes an internal leak in an
  inbox that no longer has access to the task;
- the inbox and the API list are recipient-scoped only; no later filter removes
  the title, project name, priority or comment excerpt once written;
- Web Push, Telegram and WhatsApp copies are outside the application entirely;
- a pending `NotificationDelivery` can be sent long after the access that
  justified it disappeared. The dispatcher re-reads the stored notification but
  re-checks no authorization, destination or preference (AC-23). A preference
  written during a conversion does not invalidate that row.

So the control has to be preventive at authoring time (payload contains no
object text) plus re-evaluated at render time (current access decides whether
stored text may be shown), and the recall limitation must be stated rather than
assumed away.

**Dependencies.** AC-05, AC-12.

---

### AC-12 — `open_notification` validates the URL and the tenant, but not the object

**Severity:** Medium

**Files / symbols:** `apps/notifications/views.py:84-125`
(`open_notification`), `apps/core/http.py` (`safe_redirect_target`)

**Current behaviour (verified control).** The view marks the notification read,
validates the stored URL with `safe_redirect_target(..., fallback="")`, finds the
notification's organization among `request.memberships`, switches the session
only after that membership check, and otherwise shows an informational message
and returns to the inbox. This correctly prevents open redirects and
cross-organization navigation — it is the right shape and should be kept.

**Gap.** The redirect target is not resolved through the object policy. After
this redesign, a user can hold a valid organization membership and still have
lost access to the task (project membership revoked, task unpublished, task moved
to another project). The stored URL will then 404 rather than explain.

**Risk.** Low security risk; a real UX and consistency risk. A 404 here also
leaks existence semantics inconsistently with the inbox's "no longer available"
message.

**Required future change.** Resolve the target object through the same policy
used by the destination view; on failure return the inbox with the message that
already exists. Do **not** delete notifications on unpublish (design §11.3).

Three permissions must stay distinct, and the current code conflates the first
two. Reading the `Notification` row is granted by ownership; reading the title,
body, actor and object details requires a current decision on the referenced
object; following the link requires the destination's own authorization. The
stored `url` is a hint, not a capability — after this change it is re-derived
from the resolved object rather than followed, and a same-origin path is never
accepted as evidence of permission (design §10.2e).

Resolution is by `object_type` + `object_id`, and the legacy `Notification.task` /
`ticket` fields are lifecycle references only. A `comment` reference resolves to
the `Comment` through its own organization and its single parent — never to the
parent Task or Ticket, even when the parent is what the recipient can read. That
parent is exactly one: `comment_has_exactly_one_target` admits `task` XOR `ticket`
(`apps/activity/models.py:139-145`) and `add_comment()` refuses a parent from
another organization (`apps/activity/services.py:46-88`), so a comment with no
parent or two parents cannot be stored and the reference contract has no such
case. A row whose parent disagrees with the legacy FK, or whose `organization_id`
differs from that parent's, is corrupted and renders the fallback (design §10.2d).

**Dependencies.** AC-01, AC-06.

---

### AC-13 — Django admin has no tenant scoping

**Severity:** Medium

**Files / symbols**
- `apps/projects/admin.py` `ProjectAdmin`, `ProjectMembershipAdmin`
- `apps/tasks/admin.py` `TaskAdmin`
- `apps/teams/admin.py` `TeamAdmin`, `TeamMembershipAdmin`
- `apps/tickets/admin.py` `TicketAdmin`
- `apps/organizations/admin.py` `OrganizationAdmin`, `MembershipAdmin`, `InvitationAdmin`
- `apps/activity/admin.py` `ActivityAdmin` (read-only — positive control)
- `apps/dashboard/admin_views.py:81-440` operational pages

**Current behaviour.** Every registered tenant model is editable by any
`is_staff` user, across every organization. `list_filter` includes
`organization`, which is a convenience, not a restriction. The operational pages
under `/admin/ops/` aggregate across tenants by design and are `staff_member_required`
and `@require_GET`; their channel-health page deliberately renders no secrets
(module docstring, `:118-140`).

**Risk.** This is a platform-administration surface, not a tenant surface, and
staff are trusted. Two residual risks: (a) the distinction is not documented as
a boundary, so a future "let organization admins use the admin" decision would
silently grant cross-tenant access; (b) admin writes bypass every service-level
invariant introduced by this redesign (team responsibility, assignee membership,
publication permissions), because `ModelAdmin.save_model` never calls
`full_clean()`.

**Required future change.** Either keep admin as staff-only platform tooling and
document that explicitly, or add `get_queryset` scoping plus `has_*_permission`
for any tenant-facing use. At minimum, add `form` validation for `Task.team`
consistency and do not expose publication fields as editable admin fields.

**Dependencies.** Design §14.1; migration plan Phase 8 (admin review).

---

### AC-14 — Template and navigation gating is presentation-only

**Severity:** Low

**Files / symbols**
- `templates/base.html:16-38` — every nav link rendered for every authenticated member
- `templates/projects/project_list.html:10`, `templates/teams/team_list.html:10` — `current_membership.can_manage_members`
- `templates/organizations/organization_detail.html:38,54,68` — `can_manage`
- `templates/projects/project_detail.html:16,65`, `templates/teams/team_detail.html:26,40,56` — `can_manage`

**Current behaviour.** Controls are hidden with a boolean computed in the view
or from `Membership.can_manage_members` (`apps/organizations/models.py:131-135`).
Server-side checks exist for every corresponding endpoint, so hiding is not the
only control.

**Risk.** Navigation exposes surfaces a user cannot use (a member sees "Teams"
and "Organization" management links), and the template booleans are a second
place where policy is expressed. `current_membership.can_manage_members` is an
organization-wide predicate used to hide team controls on a page whose real rule
is `can_manage_team` — the two can disagree for a team manager.

**Required future change.** Render navigation and controls from a permission
map produced by the resolver; remove `can_manage_members` from templates in
favour of the same predicate the endpoints use. Keep the server-side checks —
templates are never the control.

**Dependencies.** AC-09.

---

### AC-15 — Membership deactivation leaves project and team rows active-looking

**Severity:** Low

**Files / symbols**
- `apps/organizations/services.py:150-166` `remove_member`
- `apps/organizations/models.py:250-262` `Invitation.accept` (reactivates and resets role)
- `apps/projects/models.py:104-125`, `apps/teams/models.py:48-85` — no `is_active`
- `apps/teams/models.py:75-85` `TeamMembership.clean` — validation only, not re-run on revocation

**Current behaviour.** `remove_member` flips `Membership.is_active` and nothing
else. `ProjectMembership` and `TeamMembership` rows remain, with no active flag
of their own. They are currently harmless because every check starts at
`Membership`. Reactivating the membership (via a new invitation,
`apps/organizations/models.py:257-262`) restores the old project and team rows
silently and simultaneously resets the organization role to the invitation's
role.

**Risk.** "Membership removal leaves no active-looking team/project membership"
is an explicit roadmap item (Phase 23 of `PRODUCT_ROADMAP.md:316-321`). Today the
UI would still show the person in project and team rosters. Once project/team
rows carry real permissions, a reactivation path that does not re-review them
becomes a privilege-restoration bug.

**Required future change.** Add `is_active` to both membership models; on
organization membership deactivation, deactivate dependants in the same
transaction so the rows stop looking active, and ignore any that remain. On
reactivation, require explicit re-assignment rather than silently restoring.
Report affected rows before saving. The same propagation is required for a
membership **type** change (internal → external), which is a separate gap —
AC-22.

**Dependencies.** AC-07.

---

### AC-16 — Ownership rules live partly in forms; `Invitation.role` accepts `owner`

**Severity:** Low

**Files / symbols**
- `apps/organizations/forms.py:44-75` `MembershipRoleForm` (owner-only grant, last-owner guard)
- `apps/organizations/services.py:57-62` `add_or_invite_member` (rejects `Role.OWNER`)
- `apps/organizations/models.py:179-186` `Invitation.role` choices include `owner`
- `apps/organizations/admin.py:34-42` `InvitationAdmin` (excludes `invited_by` only)
- `apps/organizations/services.py:150-166` `remove_member` (last-owner guard — service, good)

**Current behaviour.** Rejecting ownership transfer through an invitation is
correct in the service, but the model and admin still permit an `owner`
invitation row to be created directly. The last-owner invariant is enforced in
two places (`forms.py:68-75` and `services.py:153-162`), so a future writer that
skips the form bypasses half of it.

**Risk.** An operator creating an owner invitation through the admin, or a
script creating one through the ORM, produces an invitation whose acceptance
grants ownership without the `organization.transfer_ownership` concept — and
`Invitation.accept` will happily apply it (`apps/organizations/models.py:245-262`).
Not reachable from the public UI; reachable from admin, which is staff-only.

**Required future change.** Remove `owner` from `Invitation.role` choices or
validate it in `Invitation.clean()`; move the last-owner invariant into
`remove_member`/role-change services only and have forms call the service. Add
`organization.transfer_ownership` as the sole ownership-granting path.

**Dependencies.** AC-08.

---

### AC-17 — Comment content is editable and deletable in admin

**Severity:** Low

**Files / symbols:** `apps/activity/admin.py:47-52` `CommentAdmin`

**Current behaviour.** `ActivityAdmin` correctly disables add, change and delete
(`apps/activity/admin.py:26-45`). `CommentAdmin` registers with no such
restrictions, so a staff user can rewrite or delete a comment while the activity
row that references it (`metadata={"comment_id": ...}`,
`apps/activity/services.py:78-84`) remains.

**Risk.** Once comments can be published to clients, an editable comment body is
an editable client-facing record with an unchanged audit trail. The mismatch
between immutable activity and mutable comments undermines the ledger's value.

**Required future change.** Make `CommentAdmin` read-only for body/author/target,
or route edits through a service that records an activity row. Publication state
must never be admin-editable.

**Dependencies.** AC-06.

---

### AC-18 — No attachment or file surface exists

**Severity:** Informational

**Files / symbols:** repository-wide search for `FileField`, `ImageField`,
`attachment` returned no matches in `apps/`, `templates/` or `docs/API.md`.
`config/urls.py:46-48` serves `MEDIA_URL` only when `DEBUG` is true.

**Current behaviour.** There is nothing to download and nothing to authorize.

**Risk.** None today. The design brief lists attachments in the visibility
matrix; the honest answer is that the row is empty. If attachments are added
later, they inherit the owning task's publication state and must be served
through a view that re-checks it — never from a static/media URL.

**Required future change.** None in this phase. Record the rule in the design
(§10) so the first attachment implementation cannot bypass it.

---

### AC-19 — No tenant search, report or export surface

**Severity:** Informational

**Files / symbols**
- `apps/tasks/views.py:27-30` — the only tenant search: `title`/`description` `icontains` within the organization queryset
- `apps/dashboard/views.py:53-163` — tenant dashboard aggregates
- `apps/dashboard/admin_views.py:266-370` — staff-only reports, cross-tenant by design
- No `csv`, export view, or export route anywhere in `apps/`

**Current behaviour.** Search exists only as a task-list filter. Reports exist
only under `/admin/ops/reports/` for staff. There is no CSV/PDF/export endpoint.

**Risk.** `report.export` in the catalog would have no consumer today. The
task-list search inherits whatever queryset it is given, so it will inherit the
new visibility filter automatically provided the filter is applied before
`q`-filtering — that ordering is a test requirement, not an implementation
detail.

**Required future change.** None now. Add `report.export` to the catalog as
reserved and keep it out of the default `member`/`contributor` presets.

---

### AC-20 — Migration compatibility constraints

**Severity:** Low (delivery risk)

**Files / symbols**
- `apps/organizations/migrations/0001_initial.py` — `membership.role` CharField + `membership_role_valid` CHECK
- `apps/projects/migrations/0001_initial.py:104-160` — `ProjectMembership.role`, `unique_project_membership`
- `apps/teams/migrations/0001_initial.py` — `TeamMembership.role`, `team_membership_role_valid`
- `apps/tasks/migrations/0001_initial.py:106-146` — indexes and CHECK constraints
- `apps/projects/models.py:47-53` — `Project.team` nullable FK

**Current behaviour.** Roles are `CharField(max_length=16)` with `choices` and
CHECK constraints. Converting them to FKs is a type change on three tables, and
`apps/organizations/models.py:118-127`'s unique constraint is on
`(organization, user)`, which is unaffected.

**Risk.** A direct `AlterField` from `CharField` to `ForeignKey` on populated
tables is destructive and unreversible in practice. The CHECK constraints
(`membership_role_valid`, `team_membership_role_valid`) must be dropped before
the column changes and cannot be recreated against an FK. Also `Task.team`
cannot be `NOT NULL` until legacy tasks are reconciled, and `Project.team` being
`SET_NULL` means the backfill must run before any team deletion.

**Required future change.** Additive columns, `RunPython` backfill, application
cutover, then a separate release that removes the legacy columns. The new
`Role.organization` FK and `Membership.organization_role` FK point into each
other's apps, so the migration **history** must be authored in a fixed order
rather than as one change per model: `ACCESS_CONTROL_MIGRATION_PLAN.md` §1.3
states the dependency graph and §5 the per-model steps. Detailed in the same
document.

**Dependencies.** All model findings.

---

### AC-21 — Test coverage of access control: what exists and what is missing

**Severity:** Informational

**Verified test files and test counts (counted, not executed):**

| File | `def test_` count | Access-control relevance |
|---|---|---|
| `tests/test_security_regressions.py` | 26 | `ProjectTeamIsolationTests` (`:227`), `MembershipRevocationTests` (`:309`), `CommentServiceIsolationTests` (`:502`), `UnverifiedMembershipTests` (`:26`) |
| `tests/test_organizations.py` | 25 | `RoleTests` (`:23`) pins the rank; `OrganizationAccessTests` (`:49`); `InvitationTests` (`:112`); `MiddlewareTests` (`:351`) |
| `tests/test_api.py` | 30 | `ApiAuthTests` (`:23`), `ApiTeamPermissionTests` (`:210`), `ApiTaskEditTests` (`:272`), `ApiTaskAssignmentTests` (`:404`) |
| `tests/test_tasks.py` | 34 | `TaskIsolationTests` (`:226`) — organization isolation only |
| `tests/test_team_permissions.py` | 13 | `can_manage_team` boundary, team-manager endpoints |
| `tests/test_teams_projects.py` | 16 | team/project isolation, `Project.team` same-organization |
| `tests/test_notifications.py` | 28 | `NotificationAccessTests` (`:372`) |
| `tests/test_dashboard.py` | 13 | tenant isolation of aggregates |

**Existing invariants that the redesign must not break** (all are organization
boundary tests): foreign id → 404; member cannot invite/create team/create
project/change role → 403; foreign organization session switch → 404; last owner
cannot be removed; invitation requires matching verified email; comment target
must belong to the passed organization.

**Missing coverage — every one of these will need a new test in the migration
plan:**

1. A user with no `ProjectMembership` cannot read a project's tasks (does not
   exist; today the opposite behaviour is implicitly correct for everyone).
2. An external member sees only `visibility=client` **and** published tasks.
3. `visibility='client'` with `published_at IS NULL` is invisible to clients.
4. A `project.view` check for a project in another organization returns 404, for
   a project in the same organization without membership returns 404.
5. `visibility.publish` denied to a contributor **and to the default
   `project_lead`**, allowed to `owner`/`admin` and to a custom role holding it,
   and `PATCH` cannot set `visibility`/`published_at`.
6. `visibility.unpublish` removes the task from every client list, detail,
   dashboard aggregate, search result and comment listing.
7. Assignment to a user outside the responsible team is rejected by the service,
   the form, the API and `Task.clean()`.
8. A task whose team is not connected to its project is rejected.
9. Role deactivation empties effective permissions on the next request.
10. Membership deactivation empties `PROJECT_PERMS`/`TEAM_PERMS`.
11. External member cannot create a `TeamMembership`, and an existing one grants
    nothing.
12. `open_notification` for a task the user can no longer see lands in the inbox.
13. Comment-level publish state is respected by both HTML and API.
14. Custom role from organization A cannot be assigned in organization B.
15. Role authoring cannot grant a permission the author does not hold, including
    `organization.access_all_projects` and `visibility.publish`.
16. A membership converted internal → external loses every internal permission on
    the next request, including with the pre-conversion session still open, and
    its project/team assignments are deactivated rather than preserved.
17. A notification pointing at an object the recipient can no longer read renders
    without its stored title and body, and its link lands in the inbox.
18. A new notification payload contains no task title, project name, priority,
    comment text or actor email — asserted for the stored row and for the Web
    Push payload.
19. Admission without a permission and a permission without admission both deny;
    a user holding `task.view` in a project role but no `ProjectMembership` sees
    nothing.
20. A custom role with the same `RolePermission` rows as `admin` behaves exactly
    like `admin`, and no code path compares `Role.key`.

---

### AC-22 — No membership-type transition path, so revocation cannot revoke

**Severity:** High (architectural; blocks the safe remediation of AC-05 and
AC-11)

**Files / symbols**
- `apps/organizations/models.py:87-143` `Membership` — no type, no transition
- `apps/organizations/services.py:150-166` `remove_member`
- `apps/organizations/models.py:245-262` `Invitation.accept`
- `apps/notifications/views.py:54-68` `notification_list`, `:84-125`
  `open_notification`
- `apps/notifications/events.py:24-57,108-148` payload text

**Current behaviour.** There is exactly one way to change a person's standing in
an organization: deactivate the membership (`remove_member`) or change its role
through `MembershipRoleForm`. Neither touches project or team rows, and neither
has any notion of an audience change. `Invitation.accept` then silently
reactivates the old membership, restores the old project/team rows and resets
the role to the invitation's value.

**Evidence.** `remove_member` writes only `is_active` and `updated_at`
(`apps/organizations/services.py:158-162`). No model field distinguishes an
internal colleague from an external client (AC-05), so no code path can express
"this person is now a client".

**Risk.** The design's client model requires a conversion path, and the obvious
naive implementation — flip a `membership_type` column — leaves three problems
that outlive the request:

1. Existing `ProjectMembership` rows keep internal roles (`lead`,
   `contributor`), which carry write permissions; a converted client would
   retain them unless the rows are revoked in the same transaction.
2. Existing `TeamMembership` rows keep team scope, which externally is
   forbidden and internally is the very inheritance Observer must not get.
3. Notifications already delivered keep internal titles, project names,
   priorities and comment excerpts (AC-11), and their links point at tasks the
   converted user can no longer open — so the inbox becomes both a leak and a
   dead end.

An open session makes all three worse: nothing in the current stack invalidates
a session when a membership's character changes, because there is no such
character today.

**Required future change.** `convert_membership_type` as the only supported
writer of a membership's *type transition*, in one transaction, with the role as
an explicit part of its signature — membership creation is separate and may
produce `internal` only (AC-25):
`convert_membership_type(*, membership, new_type, actor, reason,
organization_role=None)`. Internal → external rejects a supplied role, clears
`organization_role`, deactivates every project and team assignment (recording the
ids), increments `authorization_version`, and suppresses the user's pending
external deliveries; it writes no notification preference.
External → internal requires a role that is active, organization-scoped, and
owned by the same organization — a seeded instance or a custom role — and
`require_grantable` requires every permission in it to be one the actor already
holds at organization scope, with no hard-coded list of "sensitive" codes.
`organization.manage_roles` is deliberately not part of that check: it governs
creating, editing and deactivating a Role *definition*, while granting an existing
definition needs `organization.manage_members` plus `require_grantable` (design
§7.4, OPEN-7 for the one combination still open). A global System Role template,
a role from another organization, an inactive role
and a project- or team-scoped role are all rejected by the same predicate that
validates every assignment. It never restores a historical role, a project
membership or a team membership, and it never reads or writes a
`NotificationPreference` row. An authorized same-type call is a no-op
with no transition row. Every check runs before the first write, so a rejected
call changes nothing. Exactly one `MembershipTransition` row per real transition
carries the actor, reason, previous/new type, revoked ids and `granted_role`.

**Invitation acceptance is not a transition writer and not a grant of authority.**
It creates or reactivates an internal membership and refuses an existing external
row with `membership_external`. The role it applies is authorized by the persisted
`invited_by`: the inviter's active internal membership,
`organization.manage_members` and `require_grantable` are revalidated at
acceptance, and a failure raises a typed error with no membership change and no
consumed invitation. The invitee's authentication proves identity only and is
never used as the granting authority, and no fallback to their permissions, no
downgrade and no default-role substitution exists (design §9.7). Refusal when the
inviter's authority has lapsed is therefore the **required** behaviour, not an
interim or ambiguous one: an implementation may not re-authorize the invitation
against the invitee or against whoever currently administers the organization.
OPEN-8 records only the future product question of an organization-owned
invitation policy, which no approved requirement decides and which would need a
design revision before it could be built.

**Session invalidation is per organization, and never self-healing.** A fresh
authentication rebuilds `session["authorization_versions"]`; a newly gained
membership adds exactly one entry and preserves every other; switching the active
organization writes `current_organization_id` only. A missing, malformed,
boolean or different value is a mismatch for that tenant and is never repaired from
the database, because a repair would make every revocation and every conversion
invisible to the session (design §9.5). Three writes are kept distinct, and no
part of these documents may merge them: assigning `request.session[...]` mutates
an in-memory object and stores nothing; `SessionMiddleware.process_response`
persists the dict after the view returns; and the membership commit is a database
transaction. An in-memory assignment made inside that transaction survives its
rollback, so the contract validates the absent key **inside** the membership
transaction — a conflict must still abort the membership and `accepted_at` — and
schedules the assignment with `transaction.on_commit`, which a rollback discards.
The registration is guarded, not assumed: `on_commit` does not raise outside an
atomic block while autocommit is enabled — it runs the callback immediately — so
the helper requires `connection.in_atomic_block` on the alias that wrote the
membership, raises `authorization_version_transaction_required` with nothing
registered and nothing mutated otherwise, and passes that same alias to
`on_commit`, because a guard on one connection and a registration on another is the
other way the entry is written early. The contract is ordering plus detection: no
entry can be persisted for a membership that rolled back. If the membership commits and the callback fails or
the session row or response is lost, the membership is already durable and is not
rolled back, the request reports failure rather than success, and the next request
fails closed for that organization only (`organization_required` redirects, the
resolver denies). The other tenants stay usable, and reauthentication is the only
recovery; no flow may write the missing entry implicitly, and a retried acceptance
is refused as `invitation_consumed` (design §9.5).

Notifications are handled at all three layers, not by the preference write:
creation-time refusal (AC-11), render-time resolution of the referenced object,
and a mandatory check immediately before each external send (AC-23). Disabling a
preference is consent bookkeeping and is never the control that stops internal
content reaching an external recipient. See design §5.12, §9.5, §10.2.

**Dependencies.** AC-05, AC-11, AC-15.

---

### AC-23 — A pending delivery is sent without re-checking authorization

**Severity:** Medium today, High the moment an external membership exists
(architectural: the check does not exist, so no downgrade can revoke it)

**Files / symbols**
- `apps/notifications/dispatcher.py` `dispatch_due`, `dispatch_delivery`,
  `_attempt`
- `apps/notifications/models.py` `NotificationDelivery.due`,
  `schedule_retry`
- `apps/notifications/preferences.py` `user_has_channel`,
  `preference_enabled`, `target_channels`
- `apps/notifications/providers/webpush.py:100-118`,
  `providers/telegram.py:45-62`, `providers/whatsapp/provider.py:70-85`

**Current behaviour.** A `NotificationDelivery` is created `PENDING` at
notification time and sent later by a management command. Between those two
moments the dispatcher re-reads only the row and its notification:

```python
# apps/notifications/dispatcher.py
delivery = (
    NotificationDelivery.objects.select_for_update()
    .select_related("notification", "notification__recipient")
    .get(pk=delivery_id)
)
if delivery.status != DeliveryStatus.PENDING:
    continue
_attempt(delivery, report)
```

`_attempt()` asks the provider whether it is configured and then calls
`provider.send(delivery)`, which builds the message from
`notification.title`, `notification.body` and `notification.url`. It never calls
`user_has_channel()` or `preference_enabled()` again either, so a subscription
deactivated or a preference disabled after the row was created is not consulted.

**Risk.** Once membership types exist, a delivery created for an internal member
can be dispatched after that person becomes an external Observer, or after their
`ProjectMembership` is revoked, or after the referenced task is unpublished. No
preference write would help: the row already exists, the dispatcher does not read
preferences anyway, and a preference is account-wide consent rather than a tenant
control (design §10.2g). The
message that leaves the application contains the stored title, project name and
comment excerpt, and it cannot be recalled.

**Required future change.** One check at the top of `_attempt()`, before
`provider.send()`: re-run the audience/visibility policy for the stored
notification, re-check destination validity and preference, and on any failure
mark the row `SKIPPED` with a fixed reason code. A retry must go through the same
check. The transition additionally marks that user's pending external deliveries
suppressed, but that is an optimisation — the dispatch-time check is the
guarantee. State plainly that a message already accepted by a provider cannot be
recalled, and keep payloads free of object text for that reason. Do not add a
queue, broker or new scheduling component; the existing outbox is sufficient.

**Dependencies.** AC-11, AC-22, AC-05.

---

### AC-24 — `Role` ownership cannot distinguish a template from a grant

**Severity:** Medium (architectural: no `Role` table exists at this revision, so
the finding is about the design the migration would create, not about live code)

**Files / symbols**
- `apps/organizations/roles.py:18-32` — three string vocabularies and a rank
- `apps/organizations/models.py:87-143` `Membership.role` (CharField)
- `apps/teams/models.py` `TeamMembership.role`, `apps/projects/models.py`
  `ProjectMembership.role` — the same shape at two more scopes
- `docs/ACCESS_CONTROL_DESIGN.md` revision 4 §5.2, §8.1, §12, §14 item 3

**Current behaviour.** A role is a string on three membership models, and the
three vocabularies share the value `"member"` with different meanings
(`§1.2`). There is no row, so there is nothing that could own a role, and
`"admin"` means the same thing in every organization. Anything that needs to
know "which tenant may use this role" has to answer it from the string plus the
caller's organization.

**Evidence.** `role_at_least` and `ROLE_RANK` (`apps/organizations/roles.py:18-32`)
compare integers; no model field references an organization on any of the three
role columns. The proposed `Role` model introduced a nullable `organization` FK to
mean "system role", which is the only reason a global row can be discussed at
all.

**Risk.** A nullable FK invites two readings of `organization_id IS NULL`, and
revision 4 contained both:

1. the conversion resolver treated it as a narrow allowlist — `owner`, `admin`,
   `member` only;
2. permission resolution used `PM.role.organization_id in {None, O.pk}`, which
   admits **every** global role into **every** tenant's project permission union.

Reading 2 is the dangerous one because it is a shape, not a list. Any later
global row — a role seeded for an unrelated feature, a role whose organization
was cleared by a data repair, a fixture — becomes assignable and effective in
every tenant without touching a permission check. It also reproduces trivially in
a list endpoint: a QuerySet filter written as
`Q(role__organization__isnull=True) | Q(role__organization=O)` looks like a
tenant filter and is not one. The two readings coexisting is the defect; neither
is safe to leave as the less-specific one.

**Corrected architectural requirement.** `organization_id IS NULL` marks a
System Role **template**, which is never assignable, never referenced by
`Membership.organization_role`, `ProjectMembership.role`, `TeamMembership.role`
or `MembershipTransition.granted_role`, and never consulted during permission
resolution. Each organization receives its own **instance** of every seeded
role, and that instance is what a membership references. One predicate,
`resolve_assignable_role(role, *, organization, scope_type)` at write time and
`usable_role(role, *, organization, scope_type)` at read time, decides
assignability with five ordered checks: resolves, `organization_id` is not
`NULL`, same organization, exact `scope_type`, `is_active`. No resolver contains
`in {None, …}` or `isnull=True` in a role filter. The required change is
design §5.2, §8.1 and §12, plus migration plan §3.3 (templates and provisioning)
and §5.1 (map to an instance, never a template).

**Tests the implementation must carry.** A template is rejected on all three
assignment paths; another organization's role is rejected; a project role cannot
satisfy an organization-scope permission and a team role cannot satisfy a
project-scope permission; an inactive role referenced by an existing row resolves
to an empty permission set. Each is a write-time assertion and, where applicable,
a read-time `has_permission` assertion — see the migration plan §5.7.

**Dependencies.** AC-07, AC-08.

---

### AC-25 — The external-membership prohibition has no enforcement point

**Severity:** High (architectural; a documented prohibition that no code path
checks)

**Files / symbols**
- `apps/organizations/models.py:87-143` `Membership` — no type field
- `apps/organizations/services.py:28-40,44-113` `create_organization`,
  `add_or_invite_member`
- `apps/organizations/models.py:236-262` `Invitation.accept`
- `apps/organizations/admin.py` `MembershipAdmin`
- `config/settings/base.py` — no rollout setting

**Current behaviour.** `membership_type` does not exist, so nothing can set it.
That is the whole of the current protection, and it disappears the moment Phase 3
ships the column. There is no flag, no readiness check, no settings entry and no
service guard that could refuse an external value: a search of `apps/` and
`config/` for a rollout or external-membership setting returns nothing.

**Evidence.** Membership rows are written by `create_organization`,
`add_or_invite_member` (direct add and invitation), `Invitation.accept`,
`remove_member` and `MembershipRoleForm`; `MembershipViewSet` is read-only.
Every one of those writes a role string and an `is_active` flag. `MembershipAdmin`
is registered without `readonly_fields`, so a staff user can edit the model
fields that exist.

**Risk.** The design prohibits creating an external membership before all three
notification layers exist, and revision 4 stated that prohibition only in prose
(§1.2, §14 item 14, migration plan §9.5). Phase 3 ships the column and
`convert_membership_type`; Phase 7 ships `evaluate_notification`, the render
fallback and the dispatch check. In between, the prohibition is a sentence. Any
call that sets the field — a service call from a shell, a management script, an
import, an admin edit, a form added by a later change — produces a client whose
notifications are created, stored and dispatched by the unchanged pipeline: the
three gaps AC-11 and AC-23 record, now reachable by design rather than by
accident. A release checklist is not in the code path and cannot refuse that
call. The same window makes rollback unsafe, because reverting Phase 7 while an
external membership exists restores exactly the unguarded dispatch AC-23
documents.

**Corrected architectural requirement.** One centralized, fail-closed gate:
`EXTERNAL_MEMBERSHIP_ROLLOUT`, default `"disabled"`, with `"enabled"` the only
enabling value, read through `external_membership_enabled()`, which also compares
the deployed notification contract version so a missing, malformed or stale
configuration is disabled rather than trusted. `require_external_rollout(*,`
`new_type)` is called by `convert_membership_type` before its first write.

Enforcement rests on the service and on an enumerated writer policy, not on
`Model.clean()`. `convert_membership_type` is the authoritative **transition**
writer: no other path may change an existing membership's type. Membership
**creation** is a separate obligation with three approved writers, each of which
may produce `internal` only and takes the value as a literal rather than a
caller-supplied argument or request field: `create_organization` (initial owner,
`apps/organizations/services.py:34`), `add_or_invite_member` (direct add,
`apps/organizations/services.py:89`) and `Invitation.accept` (create or
reactivate, `apps/organizations/models.py:271`, where an existing external row is
refused with the typed error `membership_external` and is never flipped or
converted by acceptance — the operator uses the transition service). Phase 3's
backfill is the only other writer and is migration-only. `remove_member` and
`MembershipRoleForm` write other fields and are not type writers.

The API viewset renders `membership_type` read-only; the HTML forms do not have
the field; and `MembershipAdmin` lists it in `readonly_fields`. Outside those
writers, a direct `Membership.objects.create()`, an `update_or_create`, an
unexpected `get_or_create`, `bulk_create()`, `bulk_update()`, a
`QuerySet.update()` that sets the field, and raw SQL are all prohibited —
because `save()`, `objects.create()`, bulk operations and `update()` never call
`full_clean()`. `Membership.clean()` is defensive validation for callers that ask
for it (admin forms, `ModelForm`s, an explicit `full_clean()`) and is not a
universal boundary. A genuine bulk workflow requires its own service that applies
the guard and every transition invariant per record in one transaction.

The manifest that fixes these categories to confirmed locations, and the
repository-wide inventory that proves nothing else writes the field, are
normative in migration plan §9.7. The guarantee they support is scoped: while the
rollout is disabled, external creation is prohibited through every supported
application path, and the service is the only supported way to change an existing
type — it is not a claim that an arbitrary ORM or database write is technically
impossible, and the audit does not describe `external` as unreachable in any
sense beyond that.

The database is not the boundary either: `CHECK` constraints hold structural
rules such as valid types and the type/role pairing, but they cannot read a Django
setting or a notification constant, so the database does not enforce the rollout
state and nothing here claims it does. The guard is the runtime authority for
feature readiness.

`NOTIFICATION_CONTRACT_VERSION` is a **compatibility prerequisite, not a readiness
certificate**: it proves the notification module is the expected one, not that
creation, render and dispatch authorization exist, are enabled, cover every
channel or passed their tests. Enabling the flag therefore requires the normative
External Membership Readiness Gate in migration plan §9.8 — per-control evidence,
recorded test and deployment identity, and an explicit approval — and no setting
change, version match or passing subset is sufficient on its own.

External → internal is never gated. Rollback order is fixed: disable the gate,
withdraw the client surface, deactivate existing external memberships with a
reversible command, and only then revert the authorization code. Disabling the gate
alone does **not** make an existing external membership safe, and the readiness
record is superseded rather than reused when the flag is re-enabled.

**Tests the implementation must carry.** Default-disabled state; missing,
malformed and contract-mismatched configuration; direct service conversion, admin
form, API write, invitation acceptance and a management-command path each refused
while the gate is closed; internal → internal unaffected; external → internal
allowed; existing external memberships unchanged by disabling the gate; the
deactivation command's scope. For the writer policy: initial owner creation,
direct add and invitation acceptance each produce `membership_type="internal"`;
no creation path accepts a caller-controlled external type; no path other than
`convert_membership_type` changes an existing type; and the writer inventory
includes every approved creation path and the transition writer. The inventory
check itself is tested against fixtures that assign `membership_type` outside the
manifest, that use `bulk_create`/`QuerySet.update`/raw SQL, and that add a new
unapproved writer — each must fail and name the file — while a fixture exercising
only approved paths must pass and leave those paths functional. Those tests
exercise the control that will exist — a static manifest with a review rule — and
deliberately do **not** assert that `save()` or `objects.create()` raises,
because Django does not call `clean()` and such an assertion would be false. They
are planned in migration plan §9.7 and §9.8, and none of them exists today.

**Dependencies.** AC-11, AC-22, AC-23.

---

## 3. Inventory of data-exposure paths

Every path below was opened and read. "Gate" is what actually decides access
today.

| Surface | Path / symbol | Gate | Scoping | Finding |
|---|---|---|---|---|
| Task list (HTML) | `tasks:list` → `apps/tasks/views.py:21` | org membership | organization only | AC-01, AC-02 |
| Task detail (HTML) | `tasks:detail` → `:88` | org membership | organization | AC-01, AC-06 |
| Task edit (HTML) | `tasks:update` → `:115` | org membership | organization | AC-01 |
| Task transition/assign/comment | `:138,155,180` | org membership | organization | AC-01, AC-03 |
| Project list/detail | `apps/projects/views.py:18,75` | org membership | organization | AC-01 |
| Project create/update/add member | `:48,93,113` | `admin` | organization | AC-09 |
| Team list/detail | `apps/teams/views.py:42,78` | org membership | organization | AC-07 |
| Team create | `:52` | `admin` | organization | AC-09 |
| Team membership writes | `:95,119,134` | `can_manage_team` | team | AC-07 |
| Ticket list/detail/edit | `apps/tickets/views.py:22,104,126` | org membership | organization | AC-05 |
| Organization detail / member list | `apps/organizations/views.py:58-88` | org membership | organization | AC-10 |
| Member invite / role / remove | `:109,147,170` | `admin` (`owner` for owner targets) | organization | AC-16 |
| Membership creation / invitation acceptance | `apps/organizations/services.py:28-40,89`; `Invitation.accept` (`models.py:236`) | none for type — no type exists | organization | AC-22, AC-25 (no service-level writer distinction exists today; every write is a model `save()`) |
| Role assignment validation | `apps/organizations/forms.py:63-75` | rank comparison | organization | AC-08, AC-24 |
| Dashboard | `apps/dashboard/views.py:53` | org membership | organization-wide aggregates | AC-01 |
| Notifications inbox | `apps/notifications/views.py:54` | recipient | none (personal) | AC-11 |
| Notification open | `:84` | recipient + same-origin + active org membership | organization only | AC-12 |
| Notification creation | `apps/notifications/services.py:notify` | none beyond active user | none | AC-11 |
| External delivery (Web Push, Telegram, WhatsApp) | `apps/notifications/dispatcher.py:dispatch_due` → `_attempt` | provider configuration only | none | AC-23 |
| API organizations | `apps/api/views.py:72-87` | membership filter | own memberships | — |
| API members | `:89-99` | org membership | organization | AC-10 |
| API teams | `:101-120` | org membership / `admin` writes | organization | AC-09 |
| API projects | `:122-151` | org membership / `admin` writes | organization | AC-01 |
| API tasks | `:153-261` | org membership | organization | AC-01, AC-03 |
| API task comments | `:208-224` | org membership | organization | AC-06, AC-10 |
| API tickets | `:263-328` | org membership | organization | AC-05 |
| API notifications | `:330-347` | recipient | personal | AC-11 |
| Django admin (tenant models) | `apps/*/admin.py` | `is_staff` | **none** | AC-13 |
| Operational admin pages | `apps/dashboard/admin_views.py` | `is_staff`, GET-only | cross-tenant (intended) | AC-13 |
| Task search | `apps/tasks/views.py:27-30` | org membership | inherits task queryset | AC-19 |
| Task-list CSV/export | — | — | — | AC-19 |
| Attachments | — | — | — | AC-18 |
| Webhooks | `apps/notifications/webhooks.py` | provider signature | not a tenant surface | — |
| Service worker | `apps/notifications/views.py:232-258` | public, no data | — | positive |
| Health endpoints | `apps/core/views.py` | public, no tenant data | — | positive |

---

## 4. Positive controls to preserve

These are correct today and the redesign must not weaken them:

1. **Session org id is re-validated per request** against active memberships
   (`apps/organizations/middleware.py:35-58`).
2. **Organization comes from the URL slug, never a body field**
   (`apps/api/views.py:55-70`), with `is_active=True` in the lookup.
3. **Foreign object ids produce 404** through organization-scoped
   `get_object_or_404` (`apps/tasks/views.py:81-86`, `apps/projects/views.py:68-72`,
   `apps/teams/views.py:72-75`).
4. **Recipient-only notifications** (`apps/notifications/views.py:71-79,84-90`;
   `apps/api/views.py:330-347`).
5. **Safe redirect validation** in `apps/core/http.py`, used by
   `open_notification`, `mark_read` and `organization_switch`.
6. **Comment target organization check** in
   `apps/activity/services.py:64-70`.
7. **Immutable activity ledger** — `ActivityAdmin` disables add/change/delete
   (`apps/activity/admin.py:26-45`).
8. **Transactional service boundary** for task mutations, with row locks
   (`apps/tasks/services.py:90-100,131-135,168-172`).
9. **No credential in admin channel health** — only booleans and reasons
   (`apps/dashboard/admin_views.py:118-140`).
10. **Push subscription ownership refusal** instead of silent takeover
    (`apps/notifications/views.py:300-330`).

---

## 5. Documentation vs. implementation

| Document claim | Verified reality |
|---|---|
| `docs/SECURITY.md:144-146` "Object scoping: `get_object_or_404(Task, pk=pk, organization=request.organization)`" | True, and it is the *entire* object-level control. The document does not claim project scoping, so it is accurate but incomplete for the new product model. |
| `docs/SECURITY.md:147-152` "The REST API uses the same model through `IsOrganizationMember`/`IsOrganizationAdmin`" | True. Both are organization-level only. |
| `docs/SECURITY.md:169-174` "Team and project membership forms only offer users who are active members of the organization" | True (`apps/teams/forms.py:47-50`, `apps/projects/forms.py:53-58`). It does not claim those memberships grant anything. |
| `docs/SECURITY.md:176-181` project creation writes project + lead membership atomically | True (`apps/projects/views.py:54-61`, `apps/api/views.py:141-150`). Note the membership is inert (AC-07). |
| `docs/API.md` "Administrative writes require the `admin` role" | True. No document claims project-level API authorization. |
| `docs/DATABASE_DESIGN.md:73-77` project/team membership tables | Accurate as schema description; contains no authorization claim. |
| `docs/PROJECT_STATUS.md` "Current phase 00–17, 19, 20 complete" | Accurate at audit time; it does not mention Phase 22 (`d87b4f2` is that work) or this design phase. Updating it is out of scope for a read-only phase. |
| `PRODUCT_ROADMAP.md:316-321` (roadmap Phase 23) requires "Membership removal leaves no active-looking team/project membership" | Not implemented — see AC-15. Note this roadmap numbering is unrelated to the Phase 23 label of the current design brief. |
| `apps/projects/models.py:28` comment "A closed project keeps its existing tasks editable, but accepts no new ones" | True (`apps/tasks/services.py:47-51`, `apps/api/serializers.py:106-121`). |

No documentation claims a capability that does not exist. The gap is the
opposite: the documents describe exactly the organization-level model that the
audit found, and none of them anticipates project scope, roles as permissions, or
client visibility.

---

## 6. Repository coverage checklist

| Area | Inspected | Notes |
|---|---|---|
| Git state | Yes | `master`, HEAD `d87b4f2`, clean tree, no staged/unstaged/untracked files |
| `apps/accounts` models, middleware, admin | Yes | Identity only; no tenant role logic |
| `apps/organizations` models, roles, permissions, middleware, services, views, forms, admin | Yes | Core of the current model |
| `apps/projects` models, views, forms, admin, urls | Yes | No services module exists |
| `apps/teams` models, views, forms, admin, urls | Yes | No services module exists |
| `apps/tasks` models, views, forms, services, transitions, admin, urls | Yes | |
| `apps/tickets` models, views, forms, services, transitions, admin, urls | Yes | Ticket views read by name/route; service bodies read for assign rule |
| `apps/activity` models, services, admin | Yes | No `views.py` exists (activity is rendered from task detail) |
| `apps/notifications` models, events, services, views, linking, admin, context processor, dispatcher, provider payload builders | Yes | `dispatcher.py` and the three providers read statically to establish what is sent and that no authorization check exists. No dispatch was executed and no provider was contacted |
| `apps/dashboard` views, admin_views, admin_forms, urls | Yes | |
| `apps/api` permissions, views, serializers, urls, exceptions | Yes | `pagination.py` inspected for page-size cap only |
| `apps/core` middleware, http, identifiers, views | Yes | `safe_redirect_target` read |
| Templates (all 38) | Yes, listed and the authorization-relevant ones read in full | `task_detail`, `project_detail`, `base.html`, `notification_list`, list pages |
| Migrations (10 files) | Yes | Constraint and column inventory; no migration executed |
| `config/settings/base.py`, `config/urls.py` | Yes | Middleware order, DRF defaults, media serving |
| Tests (8 access-relevant files) | Yes, counts and class inventory | **Not executed** |
| `docs/` set | Yes, targeted | `SECURITY.md`, `API.md`, `DATABASE_DESIGN.md`, `PROJECT_STATUS.md`, headings of others |
| `PRODUCT_ROADMAP.md` | Yes, Phase 22/23 sections | Roadmap numbering differs from the brief's Phase 23 |
| Background commands / management commands | Yes, filenames and purposes | `dispatch_notifications`, `purge_throttle_counters`, `generate_vapid_keys` — none touch authorization |
| Runtime behaviour, browser, query counts | **No** | Out of scope for a read-only design phase |
| Live database state | **No** | No connection or query was made against project data |
| Git history beyond `d87b4f2` and the two preceding commits | Partially | `git log --oneline -8` inspected; no file blame analysis |

---

## 7. Finding → required-change index

| Finding | Addressed by (design section) | Migration phase |
|---|---|---|
| AC-01 | §8.1, §8.3, §12, §13.2 | 6 |
| AC-02 | §12, §13.1 | 6 |
| AC-03 | §5.9, §9.3, §13.2 | 4 |
| AC-04 | §5.8 | 2 |
| AC-05 | §5.5, §5.6, §9.3–9.5 | 3 |
| AC-06 | §5.10, §10, §11 | 5, 7 |
| AC-07 | §5.6, §5.7, §7 | 3 |
| AC-08 | §4, §5.4, §8 | 3 |
| AC-09 | §13 | 6 |
| AC-10 | §10, §13.2 | 6 |
| AC-11 | §10.1, §10.2 | 7 |
| AC-12 | §10.1, §10.2, §11.3 | 7 |
| AC-13 | §14 | 8 |
| AC-14 | §13.2 | 6 |
| AC-15 | §8.4, §9.5 | 3 |
| AC-16 | §7.4, §8.4 | 3 |
| AC-17 | §11.3 | 7 |
| AC-18 | §10 | — (no action) |
| AC-19 | §6.4 | — (no action) |
| AC-20 | — | all phases |
| AC-21 | — | 1–8 (test plan per phase) |
| AC-22 | §5.12, §9.5, §10.2g | 3, 7 |
| AC-23 | §10.2f–g | 7 |
| AC-24 | §5.2, §8.1, §12, §14 | 1, 3, 6 |
| AC-25 | §9.6, §14 | 3, 7 |

`ACCESS_CONTROL_MIGRATION_PLAN.md` carries one phase per group above and a test
plan that closes AC-21.
