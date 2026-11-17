# DeskFlow — Product Findings Register

Companion to `PRODUCT_AUDIT.md` (sections 5–14) and `PRODUCT_ROADMAP.md`.
Audit date: 2026-11-17. HEAD: `a2080f8e2eee9d8cd47ce84a7abcdf9eea3c7cac`, branch `master`, clean tree.

Severity: **P0** critical, **P1** high, **P2** medium, **P3** low.
Confidence: **Verified** (code/reproducible inspection), **Strongly indicated** (multiple evidence, no runtime check), **Unverified**.

---

## F-01 — Expired invitations block re-inviting the same address

- **Priority:** P1
- **Category:** Workflow / invitation lifecycle
- **Area:** Organizations, membership, onboarding
- **Evidence:**
  - `apps/organizations/models.py:145-147` — `InvitationQuerySet.pending()` filters only `accepted_at__isnull=True, revoked_at__isnull=True`; it does not consider `expires_at`.
  - `apps/organizations/services.py:71-77` — `add_or_invite_member()` raises "An invitation for that email address is already pending." whenever `pending()` matches.
  - `apps/organizations/models.py:180-184` — the partial unique constraint on `(organization, email)` uses the same accepted/revoked condition, so even bypassing the service would hit the database constraint.
- **Observed behavior:** Once an invitation expires (default 14 days), the organization cannot invite that email again. The invite view reports "An invitation for that email address is already pending." The expired invitation is also rejected at `/invitations/<uuid>/` with "This invitation is no longer valid."
- **Expected behavior:** An expired invitation must not block issuing a new one; expiry should end the invitation's claim on the address.
- **Why it matters:** A colleague who misses the 14-day window can never be onboarded without operator/database intervention or a different address. There is no revoke UI either (F-07).
- **Suggested remediation:** Treat expiry as terminal in `pending()` (either query by `expires_at__gt=now` or lazily mark expired invitations revoked), align the partial unique constraint accordingly (requires a migration), and update the duplicate check. Add tests for invite → expire → re-invite → accept.
- **Dependencies:** Migration; F-07 (revoke) shares the same lifecycle work.
- **Related roadmap item:** PR-001
- **Confidence:** Verified

---

## F-02 — Notification links from another organization return 404

- **Priority:** P1
- **Category:** Workflow / UX
- **Area:** Notifications, organization switching
- **Evidence:**
  - `apps/notifications/views.py:53-72` — `notification_list()` filters only by `recipient=request.user`; the template states "Messages addressed to you across every organization" (`templates/notifications/notification_list.html`).
  - `apps/notifications/views.py:83-88` — `open_notification()` marks read and redirects to `notification.url` (for tasks/tickets this is `/tasks/<uuid>/` or `/tickets/<uuid>/`, built in `apps/notifications/events.py`).
  - `apps/tasks/views.py:84-90` and `apps/tickets/views.py:112-118` — detail lookups are scoped to `request.organization`.
  - `apps/organizations/middleware.py` — the active organization comes from the session and defaults to the first membership.
- **Observed behavior:** A user who belongs to two organizations sees notifications from both. Opening a notification created for the non-active organization leads to an organization-scoped detail route and returns 404. Nothing offers to switch.
- **Expected behavior:** Opening a notification should activate the organization that owns it (then redirect), or the inbox should be labeled and filtered by active organization with a switch control per item.
- **Why it matters:** Multi-organization users — an expected use case given the switcher and the "across every organization" copy — lose the primary purpose of the inbox.
- **Suggested remediation:** Resolve the notification's organization, verify an active membership, set `SESSION_KEY`, then redirect; keep the URL allow-listed to internal task/ticket routes. Add a two-organization regression test.
- **Dependencies:** None.
- **Related roadmap item:** PR-002
- **Confidence:** Verified

---

## F-03 — Edit forms change assignment (and other fields) without activity or notification

- **Priority:** P1
- **Category:** Data integrity / audit trail
- **Area:** Tasks, tickets
- **Evidence:**
  - `apps/tasks/views.py:121-137` — `task_update()` calls `form.save()` directly; `TaskForm` includes `assignee` and `project` (`apps/tasks/forms.py:20`, `:36-40`).
  - `apps/tasks/services.py:119-158` — `assign_task()` is the only path that writes the ASSIGNED activity row and calls `notification_events.task_assigned()`.
  - `apps/tickets/views.py:136-152` — `ticket_update()` calls `form.save()`; `TicketForm` includes `assignee` (`apps/tickets/forms.py:13`, `:30-34`).
  - `apps/tickets/services.py:63-110` — `assign_ticket()` writes activity and notifies.
- **Observed behavior:** Changing the assignee through "Edit task"/"Edit ticket" updates the row silently: no ASSIGNED activity, no notification to the new assignee. Changing title/priority/project/description is likewise not recorded as an update, despite `ActivityVerb.UPDATED` existing (`apps/activity/models.py:17`).
- **Expected behavior:** All assignment changes go through the assignment service, or the edit form excludes `assignee` and directs users to the dedicated control. Material field edits should produce an activity entry.
- **Why it matters:** The audit trail is a core product promise; whether an assignment is visible depends on which form was used. New assignees may never learn about the work.
- **Suggested remediation:** Remove `assignee` from the edit ModelForms (keep the dedicated assign endpoint), or have the view diff and delegate to the services; record an `UPDATED` activity when tracked fields change. Add tests for both HTML and API paths.
- **Dependencies:** Decide the role policy (F-16).
- **Related roadmap item:** PR-003
- **Confidence:** Verified

---

## F-04 — Tasks in completed/archived projects cannot be edited

- **Priority:** P1
- **Category:** Workflow
- **Area:** Tasks, projects
- **Evidence:**
  - `apps/tasks/forms.py:33-35` — the `project` queryset is `Project.objects.filter(organization=organization, status__in=["planned", "active", "on_hold"])`.
  - `apps/tasks/views.py:121-137` — `task_update()` binds `TaskForm(instance=task, ...)`; Django validates the submitted/initial `project` against that queryset.
  - `apps/tasks/models.py` — tasks remain attached to their project when the project moves to `completed`/`archived`; nothing archives or detaches them.
- **Observed behavior:** Opening "Edit" on a task whose project is completed or archived renders a project select without the current project. Submitting fails with "Select a valid choice. That choice is not one of the available choices." The task cannot be edited at all (title, priority, due date) unless the user reassigns it to another open project, silently moving the work.
- **Expected behavior:** Editing an existing task must keep its current project selectable, even if that project is closed to new task creation. Closed projects should only be excluded when choosing a project for a *new* task.
- **Why it matters:** Completing or archiving a project freezes its unfinished tasks; users cannot fix titles, dates, or priorities, and the natural workaround moves tasks between projects.
- **Suggested remediation:** Include the instance's current project in the edit queryset (union of open projects plus `instance.project`), or validate on an explicit project-change rule; add a regression test for a task in an archived project.
- **Dependencies:** None.
- **Related roadmap item:** PR-004
- **Confidence:** Verified (logic); not executed through the browser.

---

## F-05 — Removed organization members remain in team and project membership lists

- **Priority:** P2
- **Category:** Data integrity
- **Area:** Organizations, teams, projects
- **Evidence:**
  - `apps/organizations/services.py:82-100` — `remove_member()` only sets `Membership.is_active = False`.
  - `apps/teams/views.py:86-101` — team detail lists `team.memberships` with no join against active organization membership.
  - `apps/projects/views.py:81-99` — project detail lists `project.memberships` similarly.
  - `apps/teams/models.py` — `TeamMembership.clean()` enforces membership at creation only; no cascade on removal.
- **Observed behavior:** A removed user still appears in team and project member lists (and their `ProjectMembership`/`TeamMembership` rows remain), while they can no longer sign into that organization's data because middleware ignores inactive memberships.
- **Expected behavior:** Removing someone from the organization should also remove or mark inactive their team and project memberships, or the lists should clearly show them as former members.
- **Why it matters:** Administrators see an inaccurate roster; a re-added member silently regains old team/project roles.
- **Suggested remediation:** Deactivate/delete team and project memberships in `remove_member()` inside the existing transaction (or add `is_active` to those models), and render membership lists joined to active organization membership. Add tests.
- **Dependencies:** Migration only if `is_active` is added to team/project memberships.
- **Related roadmap item:** PR-006
- **Confidence:** Verified

---

## F-06 — No organization edit, deactivate, or ownership transfer

- **Priority:** P2
- **Category:** Product gap / administration
- **Area:** Organizations
- **Evidence:**
  - `apps/organizations/urls.py` — routes exist for list, create, switch, invite, role, remove, detail, accept; there is no `edit`/`update` route.
  - `apps/organizations/forms.py` — `OrganizationForm` exists and is used only by create.
  - `apps/organizations/services.py:59-63` — `add_or_invite_member()` rejects owner assignment with "Transfer of ownership requires an explicit transfer action"; no such action exists anywhere in `apps/` or `templates/`.
- **Observed behavior:** An owner can never rename the organization, change its description, deactivate it, or transfer ownership as a deliberate action. Ownership can only be granted by an owner editing a membership role (`MembershipRoleForm`), which is an implicit transfer/multi-owner mechanism.
- **Expected behavior:** Owners can edit organization metadata and, if ownership transfer is a product rule, perform it explicitly.
- **Why it matters:** The organization detail page is the workspace's identity; a typo in the name is permanent through the product UI. The service message advertises a capability that does not exist.
- **Suggested remediation:** Add an admin-only organization edit view/form reusing `OrganizationForm` (slug stays stable), clarify multi-owner semantics in `docs/`, and either implement explicit transfer or remove the misleading message.
- **Dependencies:** Decision on ownership model (single vs multiple owners).
- **Related roadmap item:** PR-005
- **Confidence:** Verified

---

## F-07 — Invitations cannot be revoked; `revoked_at` is never written

- **Priority:** P2
- **Category:** Product gap
- **Area:** Organizations / invitations
- **Evidence:**
  - `apps/organizations/models.py:173` defines `revoked_at`; no assignment exists anywhere (repository-wide search finds it only in queries/filters).
  - `apps/organizations/urls.py` has no revoke route; `templates/organizations/organization_detail.html` lists pending invitations without a revoke control.
- **Observed behavior:** An invitation sent to the wrong address, or with the wrong role, cannot be cancelled. It remains valid for 14 days and (per F-01) also blocks re-inviting that address.
- **Expected behavior:** Administrators can revoke a pending invitation, after which the link is rejected and the address can be invited again.
- **Why it matters:** Mistyped invitations are a normal administrative event; the only current remedy is waiting or direct database work.
- **Suggested remediation:** Add a POST-only revoke view (admin role) setting `revoked_at`, surface it in the pending list, and test link rejection plus re-invite.
- **Dependencies:** Shares lifecycle work with F-01/PR-001.
- **Related roadmap item:** PR-005
- **Confidence:** Verified

---

## F-08 — Adding an existing project member silently ignores the chosen role

- **Priority:** P2
- **Category:** UX / integrity
- **Area:** Projects
- **Evidence:** `apps/projects/views.py:118-131` — `ProjectMembership.objects.get_or_create(project=..., user=..., defaults={"role": ...})`. If the membership already exists, the role from the form is discarded, yet the view always reports "Project member added."
- **Observed behavior:** Selecting "Lead" for someone already on the project appears to succeed but leaves their role unchanged; the success message is misleading.
- **Expected behavior:** Adding an existing member should update the role (or report that they are already a member without claiming a change).
- **Why it matters:** Project leads cannot be changed through the UI at all (no role-edit endpoint), so this is the only apparent path and it silently fails.
- **Suggested remediation:** `update_or_create` with the submitted role, or reject duplicates explicitly; add a role-change control and tests. Coordinate with project member removal (PR-006).
- **Dependencies:** F-05 (membership lists), PR-006.
- **Related roadmap item:** PR-006
- **Confidence:** Verified

---

## F-09 — Task pagination links do not URL-encode active filters

- **Priority:** P2
- **Category:** UX
- **Area:** Tasks
- **Evidence:** `templates/tasks/task_list.html:66,70` — links are built by iterating `request.GET.items` and concatenating `key=value&` directly.
- **Observed behavior:** A search containing spaces, `&`, `#`, or non-ASCII characters corrupts the next/previous page link; the filter is lost or misinterpreted. Tickets solved this correctly with `_pagination_query()` (`apps/tickets/views.py:104-110`, used in `templates/tickets/ticket_list.html`).
- **Expected behavior:** Pagination preserves filters exactly, using proper URL encoding.
- **Why it matters:** Common searches ("billing issue & refund") break paging; the two list pages behave differently.
- **Suggested remediation:** Reuse the ticket approach (context-provided encoded query string) for tasks; test a multi-word/`&` search through page 2.
- **Dependencies:** None.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-10 — Documentation is stale on test counts, phase state, API identifiers and formatting

- **Priority:** P2
- **Category:** Documentation
- **Area:** Repository-wide
- **Evidence:**
  - `README.md:20` — "326 automated tests"; actual suite is 521.
  - `docs/PROJECT_STATUS.md:31` — "498 tests, OK in 470.822 s"; actual run on this machine: 521 tests, OK, 510.223 s.
  - `docs/PROJECT_STATUS.md` header — last updated 2026-11-16; HEAD is 2026-11-17 and Phase 21 is absent from the phase list.
  - `docs/ROADMAP.md:29` — Phase 17 recorded as "170 tests" without marking it historical.
  - `docs/API.md:103,112` — examples use `/tasks/12/` and `"id": 12`; every primary key is a UUID (`apps/core/identifiers.py`, `docs/PROJECT_STATUS.md`).
  - `docs/PROJECT_STATUS.md` technical debt #5 — says preferences store 32 rows; the code writes 9 events × 4 channels = 36.
  - `ruff format --check .` at HEAD — "2 files would be reformatted, 207 files already formatted" (`tests/test_team_permissions.py:83`, `tests/test_tickets.py:234`), while the status snapshot records "195 files already formatted".
- **Observed behavior:** Operators and future agents reading the docs get incorrect counts, an outdated phase list, invalid API examples, and a formatting claim CI would not reproduce.
- **Expected behavior:** The single source of truth reflects HEAD.
- **Why it matters:** This project deliberately uses documentation as operational memory; drift undermines that and can mislead release decisions.
- **Suggested remediation:** Update counts/date/phase, replace integer ids with UUIDs, correct the preference row count, format the two files (or record the exception), and add a documentation check to the release phase.
- **Dependencies:** PR-008 should land after code changes so counts are final.
- **Related roadmap item:** PR-008
- **Confidence:** Verified

---

## F-11 — Notification preference matrix contains an inert event and a wrong documented row count

- **Priority:** P2 (low impact, but misleading)
- **Category:** UX
- **Area:** Notifications
- **Evidence:**
  - `apps/notifications/views.py:114,140` — the matrix iterates all `EventType.choices`, including `CHANNEL_TEST`.
  - `apps/notifications/channels.py:47-74` — `send_test_message()` creates the notification and delivery directly and never consults preferences.
  - `docs/PROJECT_STATUS.md` technical debt #5 — states 32 preference rows; 9 event types × 4 channels = 36.
- **Observed behavior:** Users can toggle "Channel test" for every channel with no effect; the page and documentation disagree about how preferences are stored.
- **Expected behavior:** The matrix lists only events that can actually notify a user, or the test action respects the preference.
- **Why it matters:** A control that does nothing erodes trust in the other toggles.
- **Suggested remediation:** Exclude `CHANNEL_TEST` from the preference matrix (keep the enum for the notification record) and correct the documented count.
- **Dependencies:** None.
- **Related roadmap item:** PR-008
- **Confidence:** Verified

---

## F-12 — Admin query-count tests depend on the effective log level

- **Priority:** P2
- **Category:** Test reliability
- **Area:** Operational admin tests
- **Evidence:**
  - `tests/test_admin_ops.py:680-700` — exact `assertNumQueries(14)` for `admin_ops:overview`.
  - `apps/dashboard/admin_views.py:243-262` — the overview passes a sliced `recent_activity` QuerySet to the template.
  - `templates/admin/ops/base.html` extends Django's admin base, which resolves variables (`is_popup`, `is_nav_sidebar_enabled`, `subtitle`) that this context does not define; Django logs each `VariableDoesNotExist` at DEBUG with the template context, whose `repr` re-evaluates the sliced queryset (`QuerySet.__repr__` queries `self[:11]`).
  - Reproduced in this session: with the effective log level at DEBUG, the two `QueryCountTests` fail with "21 != 14"; with `DJANGO_LOG_LEVEL=INFO` they pass.
- **Observed behavior:** Whether these tests pass depends on the local environment's log level (the developer `.env` sets DEBUG), even though the view is unchanged.
- **Expected behavior:** Query-count tests measure the view, not the logging configuration.
- **Why it matters:** A noisy local failure invites people to skip or weaken guards; CI (INFO) would not catch a local regression.
- **Suggested remediation:** Evaluate `recent_activity` into a list in the view before rendering the admin page (also cheaper), or override the `django.template` logger during these tests; add a regression assertion independent of logging.
- **Dependencies:** None.
- **Related roadmap item:** PR-009
- **Confidence:** Verified (reproduced).

---

## F-13 — Destructive actions have no confirmation step

- **Priority:** P2
- **Category:** UX / safety
- **Area:** Organization members, team members, channels
- **Evidence:** `templates/organizations/organization_detail.html:57-63`, `templates/teams/team_detail.html:39-45`, `templates/notifications/preferences.html` (disconnect buttons) — each is a single POST form with no confirmation.
- **Observed behavior:** One click removes a member or disconnects a channel. Member removal is reversible only by re-inviting/adding; a WhatsApp disconnect records an opt-out and requires re-verification.
- **Expected behavior:** Destructive or consent-changing actions require an explicit confirmation.
- **Why it matters:** Misclicks are easy on dense member tables; recovery differs per action. Combining with F-05 (stale memberships), re-adding is not even clean.
- **Suggested remediation:** Add a confirmation page or `onsubmit` confirmation for these forms, with server-side POST enforcement unchanged. Keep it dependency-free.
- **Dependencies:** PR-007 UX pass.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-14 — Several lists lack pagination and search

- **Priority:** P2
- **Category:** UX / scalability
- **Area:** Projects, teams, organizations, members, project detail
- **Evidence:** `apps/projects/views.py:18-49` (no paginator); `apps/teams/views.py:48-57`; `apps/organizations/views.py:23-31,59-84`; `apps/projects/views.py:81-99` slices project tasks to 25 without paging. Only tasks, tickets, notifications and admin reports paginate.
- **Observed behavior:** Every project/team/organization/member row renders on one page; project detail shows the 25 newest tasks with no way to see the rest.
- **Expected behavior:** Lists that can grow use the same pagination pattern as tasks/tickets.
- **Why it matters:** Query counts and page weight grow with organization size; older project tasks become unreachable from the project page (although reachable through the filtered task list).
- **Suggested remediation:** Add `Paginator` and the shared pagination block to projects, teams, organizations and members; link project detail to the filtered task list for the full task history. Measure query counts.
- **Dependencies:** PR-007.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-15 — API PATCH changes the assignee without activity or notification

- **Priority:** P2
- **Category:** Data integrity / API consistency
- **Area:** REST API, tasks
- **Evidence:**
  - `apps/api/serializers.py:78-108` — `TaskSerializer` exposes writable `assignee_id` with `validate_assignee_id`.
  - `apps/api/views.py:144-209` — `TaskViewSet` defines no `update`/`partial_update` override; DRF's `ModelViewSet.update()` calls `serializer.save()`.
  - `apps/tasks/services.py:119-158` — only `assign_task()` records ASSIGNED activity and notifies.
- **Observed behavior:** `PATCH /api/v1/organizations/{slug}/tasks/{id}/` with `{"assignee_id": "<uuid>"}` reassigns the task silently. The dedicated `assign` action behaves correctly.
- **Expected behavior:** One rule for assignment, same side effects, whichever endpoint is used.
- **Why it matters:** API clients produce assignments invisible in the activity feed and absent from notifications.
- **Suggested remediation:** Make `assignee_id` read-only on the serializer and require the `assign` action, or route PATCH through the service when the field changes. Add API regression tests.
- **Dependencies:** F-03 (same policy), F-16.
- **Related roadmap item:** PR-003
- **Confidence:** Verified

---

## F-16 — Work permissions are flat across roles and undocumented

- **Priority:** P2
- **Category:** Authorization clarity / product policy
- **Area:** Tasks, tickets
- **Evidence:** `apps/tasks/views.py:55-183` and `apps/tickets/views.py:71-194` use `organization_required` only; `apps/api/views.py:144-299` restricts only teams/projects writes to admins. Role helpers exist (`apps/organizations/permissions.py`) but are not applied to work items.
- **Observed behavior:** Any member can create, edit, assign, and transition any task or ticket in the organization, including ones they did not create and are not assigned to. Owners/admins have no additional control beyond team/project/membership administration.
- **Expected behavior:** Either this is the intentional "everyone is an operator" model and should be documented as such (and reflected in persona docs), or actions should be scoped (creator/assignee/project lead/admin).
- **Why it matters:** The audit cannot say the role matrix is wrong, only that it does not match the persona expectations in `docs/PROJECT_OVERVIEW.md` ("Administrator … triage tickets") and is not stated anywhere.
- **Suggested remediation:** Decide and document the policy; if roles matter, add `require_role` or object-level predicates consistently in HTML and API, with tests. Do not add complexity without an explicit product decision.
- **Dependencies:** Blocks F-03/F-04 policy details.
- **Related roadmap item:** PR-003
- **Confidence:** Verified

---

## F-17 — Team creation response omits `member_count`

- **Priority:** P3
- **Category:** API consistency
- **Area:** Teams API
- **Evidence:** `apps/api/serializers.py:37-50` — `member_count = serializers.IntegerField(read_only=True)`; the list queryset annotates it (`apps/api/views.py:107-112`), but `TeamViewSet.perform_create()` saves a plain instance, and DRF skips a read-only field whose attribute is missing (the field is not `required`).
- **Observed behavior:** `POST .../teams/` likely returns a representation without `member_count`, while `GET` includes it. (Not executed; derived from DRF semantics.)
- **Expected behavior:** Create and retrieve representations have the same shape.
- **Why it matters:** Clients written against the GET shape may treat the key as missing/zero.
- **Suggested remediation:** Annotate the created instance or give the field a default of 0.
- **Dependencies:** None.
- **Related roadmap item:** PR-010
- **Confidence:** Strongly indicated

---

## F-18 — No styled error pages

- **Priority:** P3
- **Category:** UX
- **Area:** Global
- **Evidence:** `templates/` contains no `404.html` or `500.html`; `templates/base.html` exists but is not used by Django's handler templates.
- **Observed behavior:** Production 404/500 responses are Django's default plain pages, outside the application's navigation.
- **Expected behavior:** Custom 404/500 pages that keep the app chrome and a path back.
- **Why it matters:** Dead ends feel like a broken deployment; also relevant to F-02 where 404 is reachable in normal use.
- **Suggested remediation:** Add `templates/404.html` and `500.html` extending a minimal base (no tenant context), with a home/dashboard link.
- **Dependencies:** None.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-19 — No email-change capability

- **Priority:** P2
- **Category:** Product gap
- **Area:** Account management
- **Evidence:** `apps/accounts/forms.py:96-101` — `ProfileForm` exposes only `full_name`; `apps/accounts/views.py:174-199` — profile handles name and password only. Verification reset on email change is implemented in `User.save()`, `UserQuerySet.update()` and `bulk_update()`, and `docs/PROJECT_STATUS.md` advertises "Changing the address clears verification" — but there is no UI that changes the address.
- **Observed behavior:** A user cannot change the email they sign in with; only staff can do it in Django admin (which correctly clears verification).
- **Expected behavior:** Users can request an address change and re-verify the new address.
- **Why it matters:** Joining/leaving organizations is email-based; a wrong address requires operator intervention.
- **Suggested remediation:** Add an email-change form with current-password confirmation and verification mail to the new address, reusing the existing token and reset machinery. Document the flow.
- **Dependencies:** PR-005 (account administration).
- **Related roadmap item:** PR-005
- **Confidence:** Verified

---

## F-20 — No organization-wide overdue/attention view for admins

- **Priority:** P3
- **Category:** Product gap
- **Area:** Dashboard
- **Evidence:** `apps/dashboard/views.py:92-123` — overdue tasks are computed only for `assignee=user`; the dashboard shows organization open counts and a status breakdown, but no organization overdue list, unassigned queue, or ticket aging.
- **Observed behavior:** Owners/admins see organization totals but cannot see which tasks across the organization are overdue or unassigned from the dashboard.
- **Expected behavior:** An attention panel for admins with organization-wide overdue and unassigned work.
- **Why it matters:** The dashboard's stated purpose is "what needs attention"; today that is personal only.
- **Suggested remediation:** Add an admin-visible section (conditional on role) reusing existing querysets; keep the query-count guard updated.
- **Dependencies:** F-16 (role policy).
- **Related roadmap item:** PR-012
- **Confidence:** Verified

---

## F-21 — No browser/E2E tests; detail and API query counts unguarded

- **Priority:** P2
- **Category:** Test coverage
- **Area:** Whole product
- **Evidence:** `tests/test_smoke_pages.py` asserts `200` for primary pages only; no Playwright/Selenium/browser dependency exists; `tests/test_query_counts.py` covers list/dashboard views (`README`/status confirm six views), not detail pages or API.
- **Observed behavior:** Template regressions that still render 200 (broken layout, missing control, dead link) are not caught. Detail-page query regressions are unmeasured.
- **Expected behavior:** A small browser-level acceptance suite for the critical journeys and query guards for high-traffic detail pages.
- **Why it matters:** Several findings here (F-02, F-03, F-04) would have been caught by one end-to-end journey test.
- **Suggested remediation:** Add a lightweight browser test layer for onboarding, organization invite, task assignment, ticket lifecycle and notification open; extend `assertNumQueries` to task/ticket detail and the API list endpoints.
- **Dependencies:** PR-009.
- **Related roadmap item:** PR-009
- **Confidence:** Verified

---

## F-22 — Ticket categories are manageable only in Django admin

- **Priority:** P3
- **Category:** Product gap / admin-only capability
- **Area:** Help desk
- **Evidence:** `apps/tickets/admin.py:8-13` registers `TicketCategory`; `apps/tickets/urls.py` has no category routes; `TicketForm` offers existing categories (`apps/tickets/forms.py:23-29`).
- **Observed behavior:** An organization cannot create or rename categories unless a staff user uses Django admin (which is global, not tenant-scoped by role).
- **Expected behavior:** Organization admins manage their own category list, or the feature is documented as staff-managed.
- **Why it matters:** Categories are a normal help-desk configuration task; requiring platform staff breaks tenant self-service.
- **Suggested remediation:** Add a small admin-only CRUD for categories scoped to the active organization, or document the staff-managed decision in the product docs.
- **Dependencies:** F-16.
- **Related roadmap item:** PR-010
- **Confidence:** Verified

---

## F-23 — Project detail "New task" does not preselect the project

- **Priority:** P3
- **Category:** UX
- **Area:** Projects → tasks
- **Evidence:** `templates/projects/project_detail.html` links to `{% url 'tasks:create' %}` with no query parameter; `task_create()` accepts no project parameter (`apps/tasks/views.py:55-82`).
- **Observed behavior:** Creating a task from a project requires reselecting the project from all organization projects.
- **Expected behavior:** The project context carries into the task form.
- **Why it matters:** Small friction in the most common project action; also increases mis-filing.
- **Suggested remediation:** Accept `?project=<uuid>` scoped to the organization and set the form initial value; keep server validation unchanged.
- **Dependencies:** None.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-24 — Two files fail the format check at HEAD

- **Priority:** P2
- **Category:** Quality gate
- **Area:** Tests
- **Evidence:** `ruff format --check .` → "2 files would be reformatted, 207 files already formatted"; reported locations `tests/test_team_permissions.py:83` and `tests/test_tickets.py:234`. The status document records "195 files already formatted" and CI runs a format check.
- **Observed behavior:** The documented formatting gate does not pass on a clean checkout.
- **Expected behavior:** HEAD is format-clean, or the gate documents exclusions.
- **Why it matters:** A red gate invites bypassing it; recorded snapshot is inaccurate (F-10).
- **Suggested remediation:** Run `ruff format` on the two files in a dedicated commit; update the snapshot.
- **Dependencies:** None.
- **Related roadmap item:** PR-008
- **Confidence:** Verified

---

## F-25 — External channel delivery is unverified live

- **Priority:** P3 (documented, but a product risk)
- **Category:** Operations
- **Area:** Web Push, Telegram, WhatsApp
- **Evidence:** `docs/PROJECT_STATUS.md` "Partially implemented" table; tests use fake transports (`tests/test_channels.py`, `tests/test_webpush.py`); `apps/notifications/availability.py` gates channels on configuration.
- **Observed behavior:** With no credentials, channels report unavailable; no real message, receipt, or push has been observed.
- **Expected behavior:** A staged validation with real credentials before claiming delivery readiness.
- **Why it matters:** Webhook signature formats, template approval, and push encryption are exactly where mocked tests cannot prove behavior.
- **Suggested remediation:** Execute the live checklist in `docs/NOTIFICATIONS.md`; record results and failure modes.
- **Dependencies:** External accounts/credentials.
- **Related roadmap item:** PR-011
- **Confidence:** Verified (as a limitation); runtime behavior Unverified.

---

## F-26 — Membership-change notification type is defined but never emitted

- **Priority:** P3
- **Category:** Integrity / notifications
- **Area:** Organizations → notifications
- **Evidence:** `apps/notifications/models.py:40` defines `MEMBERSHIP_CHANGED`; no call site exists (repository search finds only the enum). Role changes and removals produce no notification.
- **Observed behavior:** A user removed from an organization (or promoted) learns nothing unless they notice access changes.
- **Expected behavior:** Either emit the notification on membership/role changes or remove the unused event type and preference row.
- **Why it matters:** Dead enum members create useless preference rows and imply a feature that does not exist.
- **Suggested remediation:** Emit on role change/removal (respecting preferences) or remove the choice in a migration.
- **Dependencies:** PR-005 (invitation/membership work).
- **Related roadmap item:** PR-012
- **Confidence:** Verified

---

## F-27 — No sorting controls on lists

- **Priority:** P3
- **Category:** UX
- **Area:** Tasks, tickets, projects, teams
- **Evidence:** List views use model default ordering (`Task.Meta.ordering = ["-created_at"]`, `Ticket` same, `Project`/`Team` by name) and expose no sort parameter.
- **Observed behavior:** Users cannot sort tasks by due date/priority or tickets by age from the list pages (the dashboard offers a priority-ordered slice only).
- **Expected behavior:** At least due-date/priority sorting for tasks and age for tickets.
- **Why it matters:** Triage workflows need "oldest/most urgent first".
- **Suggested remediation:** Add an allow-listed `sort` query parameter applied per view, preserving it in pagination links; test.
- **Dependencies:** PR-007.
- **Related roadmap item:** PR-007
- **Confidence:** Verified

---

## F-28 — Notification redirect target is not same-origin validated

- **Priority:** P3
- **Category:** Security hardening
- **Area:** Notifications
- **Evidence:** `apps/notifications/views.py:83-88` — `redirect(notification.url)`. `url` is written by `apps/notifications/events.py` using `reverse()`, and `notify()` truncates it, so no current path lets a user set it. Channel test notifications leave it empty.
- **Observed behavior:** If a future code path or admin edit stores an external URL, opening the notification becomes an open redirect (Django admin can edit `Notification.url`).
- **Expected behavior:** Only internal paths are redirected to; everything else falls back to the inbox.
- **Why it matters:** Defense in depth; the notification model is admin-editable, which is a trusted but broad surface.
- **Suggested remediation:** Reuse `apps.core.http.safe_redirect_target` with a same-host check, or validate at write time.
- **Dependencies:** None.
- **Related roadmap item:** PR-012
- **Confidence:** Verified (hardening opportunity, not an exploitable vulnerability today).

---

## Findings intentionally not raised

- **Member list shows removed members.** The template labels them "removed" and preserves history; this appears deliberate. The related stale team/project rows are F-05.
- **No task/ticket delete in the browser.** Deletion cascades (project → tasks → activity), so its absence from the UI is defensible; API/admin deletion should be documented as destructive.
- **No realtime/WebSockets, no Celery/Redis, no billing.** Explicit non-goals; not deficiencies.
- **Session-only API auth.** Documented trade-off with an ADR requirement.
- **Inline styles / permissive `style-src`.** Documented CSP limitation; a future CSS pass, not a product gap.
