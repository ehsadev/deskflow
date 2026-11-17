# DeskFlow — Product Completion Roadmap

Derived from `PRODUCT_AUDIT.md` (Phase 21) and the findings in `PRODUCT_FINDINGS.md`.
Audit date: 2026-11-17. Baseline: `master` at `a2080f8`.

This roadmap completes the existing product. It does not add new architecture, new infrastructure, billing, realtime, or speculative features, and it does not require Redis, Celery, Kubernetes, WebSockets, or a service split.

---

## 1. Product objectives

1. An organization owner can administer the workspace without a platform operator or Django admin: edit organization details, invite/revoke/re-invite, remove members cleanly, manage projects and team membership.
2. Every write that changes assignment or lifecycle state produces the same activity and notification, regardless of entry point (HTML form, dedicated action, API).
3. A user can reach the work behind any notification, in any organization they belong to.
4. The task/ticket lifecycle does not freeze work when a project is completed or archived.
5. Documentation and quality gates match HEAD, so the next phase starts from an accurate picture.

## 2. Current product state (summary)

- Core loop works: verified account → organization → invite → teams/projects → tasks/tickets → dashboard → in-app notifications; API and staff operations pages are functional.
- Tenant isolation and authentication are the strongest areas; no verified cross-tenant exposure.
- Workspace administration is incomplete (organization edit, invitation revoke, team edit/delete, project member removal, email change, ticket categories).
- Some write paths bypass domain services (assignment through edit forms and API PATCH).
- Multi-organization notification navigation is broken.
- Documentation counts and API examples are stale; two files fail the format gate.
- External channel delivery is implemented and mock-tested but never validated live.

## 3. Priority definitions

| Level | Meaning | Release rule |
|---|---|---|
| P0 | Security exposure, data loss, or a broken core workflow blocking any use | Must be fixed before any release |
| P1 | Important workflow defect that blocks normal daily use for some users | Must be fixed in the completion milestone |
| P2 | UX/administrative gap, consistency, maintainability, audit integrity | Should be fixed before a general release |
| P3 | Polish, optional capability, non-essential improvement | Can ship after release |

No P0 item exists in this audit. P1 items are the gate for calling the product "complete enough for an organization to adopt".

## 4. Development phases

| Phase | Theme | Items | Exit condition |
|---|---|---|---|
| 22 | Close P1 workflow defects | PR-001…PR-004 | All P1 findings closed with regression tests |
| 23 | Complete workspace administration | PR-005, PR-006 | Owner/admin can run the workspace from the browser |
| 24 | UX and consistency | PR-007 | Lists, confirmations, links, labels, error pages consistent |
| 25 | Test infrastructure and live validation | PR-009, PR-011 | Browser acceptance suite; live channel checklist recorded |
| 26 | Documentation, metadata and hardening | PR-008, PR-010, PR-012 | Docs match HEAD; gates green; polish closed |

Implementation order inside a phase follows the dependency column; phases 22 and 23 may overlap only where noted.

---

## 5. Roadmap items

### PR-001 — Make expired invitations end their claim on an address

| Field | Value |
|---|---|
| Priority | P1 |
| Product area | Organizations / invitations |
| Current problem | `pending()` ignores `expires_at`, so an expired invitation blocks re-inviting the same address and the link is already rejected; see F-01 |
| Desired outcome | Invite → expiry → re-invite → accept works without operator intervention |
| Proposed scope | Treat expired invitations as not pending (lazy revocation or `expires_at__gt=now` in the service and queryset), align the partial unique constraint, keep the single-use token rules unchanged |
| Out of scope | Invitation email delivery, invitation UI redesign, role changes |
| Dependencies | None (PR-005 adds revoke on top) |
| Affected files | `apps/organizations/models.py`, `apps/organizations/services.py`, `apps/organizations/views.py`, one migration, `tests/test_organizations.py` |
| Acceptance criteria | An expired invitation no longer blocks `add_or_invite_member`; accepting an expired token still fails; re-invited address can accept; the partial unique constraint permits the new pending invitation and still prevents two live invitations |
| Required tests | invite → expire → re-invite; accept expired; duplicate live invitations still rejected; concurrent re-invite after expiry |
| Effort | S |
| Confidence | Verified |

### PR-002 — Activate the notification's organization when opening a notification

| Field | Value |
|---|---|
| Priority | P1 |
| Product area | Notifications |
| Current problem | Inbox spans organizations; detail routes are active-organization scoped; cross-organization notifications 404 (F-02) |
| Desired outcome | Clicking any notification opens the referenced task/ticket in its own organization |
| Proposed scope | Resolve `notification.organization`, verify an active membership, set `SESSION_KEY`, redirect to an allow-listed internal path; fall back to the inbox when no membership or no URL |
| Out of scope | Notification grouping, per-organization inbox filtering, realtime badges |
| Dependencies | None |
| Affected files | `apps/notifications/views.py`, `apps/notifications/models.py` (helper if useful), `apps/core/http.py`, `templates/notifications/notification_list.html`, `tests/test_notifications.py` |
| Acceptance criteria | A member of two organizations opens a notification from either and lands on the correct detail page with the correct active organization; a revoked membership still 404/redirects safely; external or malformed URLs never redirect off-site |
| Required tests | Two-organization open for task and ticket; revoked membership; URL-less notification; safety test for a non-internal URL |
| Effort | S |
| Confidence | Verified |

### PR-003 — Unify assignment and edit writes through services

| Field | Value |
|---|---|
| Priority | P1 |
| Product area | Tasks, tickets, API |
| Current problem | Edit forms and API PATCH change assignee (and other fields) without activity/notification; role policy is undefined (F-03, F-15, F-16) |
| Desired outcome | One assignment policy: every assignment change writes ASSIGNED activity and notifies the new assignee; edits are recorded; role policy is explicit |
| Proposed scope | Remove `assignee` from task/ticket edit ModelForms (dedicated controls remain) or delegate to services; make task `assignee_id` read-only in the API (require `/assign/`) or route PATCH through `assign_task`; record an `UPDATED` activity when tracked fields change; write down the work-permission policy and enforce it consistently or explicitly document the flat model |
| Out of scope | New roles, per-field audit history, notifications for every field |
| Dependencies | Product decision on F-16 must be recorded before enforcing restrictions |
| Affected files | `apps/tasks/views.py`, `apps/tasks/forms.py`, `apps/tickets/views.py`, `apps/tickets/forms.py`, `apps/tasks/services.py`, `apps/tickets/services.py`, `apps/api/serializers.py`, `apps/api/views.py`, templates for task/ticket forms, tests |
| Acceptance criteria | No path changes an assignee without the ASSIGNED activity and notification; API PATCH cannot silently reassign; editing a task/ticket records an update entry; the documented role policy matches the code and its tests |
| Required tests | Edit-form assignment; API PATCH assignment (rejected or serviced); update activity; role matrix tests for task/ticket actions |
| Effort | M |
| Confidence | Verified |

### PR-004 — Allow editing tasks whose project is closed

| Field | Value |
|---|---|
| Priority | P1 |
| Product area | Tasks / projects |
| Desired outcome | A task in a completed or archived project can be edited without moving it |
| Current problem | The edit form's project queryset excludes completed/archived projects, so submission fails (F-04) |
| Proposed scope | Include the instance's current project in the edit queryset; keep closed projects excluded from new-task choices; validate project changes as today |
| Out of scope | Reopening/archiving UX, bulk task moves |
| Dependencies | None |
| Affected files | `apps/tasks/forms.py`, `tests/test_tasks.py` |
| Acceptance criteria | Opening and saving a task in an archived project succeeds; choosing a different open project still works; new-task form still excludes closed projects; server validation unchanged |
| Required tests | Edit-in-archived-project; edit-in-completed-project; new-task exclusion; cross-organization project rejected |
| Effort | XS |
| Confidence | Verified |

### PR-005 — Complete organization administration

| Field | Value |
|---|---|
| Priority | P2 |
| Product area | Organizations / account |
| Current problem | No organization edit/deactivate/transfer, no invitation revoke, no email change; transfer message references a nonexistent action (F-06, F-07, F-19, F-26) |
| Desired outcome | Owners can maintain the workspace identity, correct invitations, and users can change their email |
| Proposed scope | Admin-only organization edit form (name/description; slug stable); POST-only invitation revoke setting `revoked_at`; explicit ownership transfer or a documented multi-owner policy replacing the misleading message; user email-change form with current-password confirmation and verification of the new address; emit `MEMBERSHIP_CHANGED` on role changes/removal (or remove the unused event) |
| Out of scope | Organization deletion, billing, custom domains |
| Dependencies | PR-001 for invitation lifecycle; email-change reuses `accounts` token machinery |
| Affected files | `apps/organizations/{urls,views,forms,services}.py`, `templates/organizations/*`, `apps/organizations/models.py`, `apps/accounts/{forms,views,services}.py`, `templates/accounts/profile.html`, tests |
| Acceptance criteria | Owner edits name/description and sees it everywhere; revoking an invitation rejects its link and frees the address; ownership semantics are explicit and enforced; changing email signs the user in after re-verification (or clear flow); membership changes notify when configured |
| Required tests | Edit permissions (owner/admin/member/foreign tenant); revoke + link rejection + re-invite; ownership transfer/last-owner rules; email change clears verification, old address cannot reset; membership notification |
| Effort | L |
| Confidence | Verified |

### PR-006 — Complete team and project administration

| Field | Value |
|---|---|
| Priority | P2 |
| Product area | Teams / projects |
| Current problem | No team edit/delete, no project member removal or role change; adding an existing member ignores the selected role; removed org members remain in lists (F-05, F-08) |
| Desired outcome | Admins can maintain teams and project rosters; rosters reflect active organization membership |
| Proposed scope | Team edit and delete (admin), with a confirmation view; project member remove and role change (admin or project lead per policy); `update_or_create` role on add or explicit duplicate message; deactivate/remove team and project memberships when an organization membership is removed; show a "former member" state if rows are retained |
| Out of scope | Bulk membership operations, team-level permissions beyond manager |
| Dependencies | PR-005 for remove-member transaction changes |
| Affected files | `apps/teams/{urls,views,forms}.py`, `apps/projects/{urls,views,forms}.py`, `apps/organizations/services.py`, templates, tests |
| Acceptance criteria | Rename/delete team works and cascades as documented; project member removal and role change work; adding an existing member updates the role or reports it; removing an org member updates team/project rosters |
| Required tests | Team edit/delete authorization and cascade (projects SET_NULL); project member add/update/remove; org removal cascade; foreign tenant denials |
| Effort | M |
| Confidence | Verified |

### PR-007 — UX and consistency pass

| Field | Value |
|---|---|
| Priority | P2 |
| Product area | Global browser UX |
| Current problem | Task pagination drops malformed filters (F-09); destructive actions unconfirmed (F-13); large lists unpaginated/unsearchable (F-14); no styled 404/500 (F-18); project "New task" loses context (F-23); no sorting (F-27); assign selects lack labels |
| Desired outcome | Predictable lists, safe destructive actions, intact filters, and accessible controls |
| Proposed scope | Encoded pagination context for tasks; confirmation step for member removal/disconnect; paginate projects/teams/organizations/members; add sorting (allow-list) for tasks/tickets; add `?project=` initial to task create; label the assignee selects; add `404.html`/`500.html` |
| Out of scope | Visual redesign, dark mode, JavaScript framework, animation |
| Dependencies | PR-006 for any new member-removal UI |
| Affected files | `templates/tasks/*`, `templates/tickets/*`, `templates/projects/*`, `templates/teams/*`, `templates/organizations/*`, `templates/404.html`, `templates/500.html`, `static/css/app.css`, `apps/*/views.py`, tests |
| Acceptance criteria | Filters survive pagination with spaces/`&`; destructive posts require a confirmation page; lists paginate with preserved ordering; 404/500 render with app chrome; task create preselects the project; selects have accessible names |
| Required tests | Pagination encoding; pagination page 2; confirmation GET/POST behavior; sort allow-list rejects arbitrary values; 404/500 render; form initial project |
| Effort | M |
| Confidence | Verified |

### PR-008 — Reconcile documentation and format gates

| Field | Value |
|---|---|
| Priority | P2 |
| Product area | Documentation / quality |
| Current problem | Test counts, phase list, API examples, preference row count and formatting snapshot are stale; two files fail format check (F-10, F-11, F-24) |
| Desired outcome | `PROJECT_STATUS.md`, README, ROADMAP, API docs and service documentation describe HEAD |
| Proposed scope | Update counts/date/phase 21/22; UUID API examples; matrix row count; exclude `CHANNEL_TEST` from preferences or document it; format the two files; add a release-checklist step that verifies doc counts and `ruff format --check` |
| Out of scope | Rewriting architecture docs, adding generated docs |
| Dependencies | Land after code phases so counts are final |
| Affected files | `README.md`, `docs/PROJECT_STATUS.md`, `docs/ROADMAP.md`, `docs/API.md`, `docs/NOTIFICATIONS.md`, `tests/test_team_permissions.py`, `tests/test_tickets.py` |
| Acceptance criteria | Every recorded count matches a fresh run; API examples use UUIDs; `ruff format --check .` passes; Phase 21/22 reflected |
| Required tests | Documentation review; full suite count captured; format check |
| Effort | S |
| Confidence | Verified |

### PR-009 — Test infrastructure: log independence, detail guards, browser acceptance

| Field | Value |
|---|---|
| Priority | P2 |
| Product area | Test suite |
| Current problem | Admin query-count tests fail under DEBUG logging (F-12); no browser/E2E tests; detail/API query counts unguarded (F-21) |
| Desired outcome | Deterministic tests independent of local logging; critical journeys exercised through a browser |
| Proposed scope | Materialize `recent_activity` in the overview view or pin the `django.template` logger in tests; extend `assertNumQueries` to task/ticket detail and API lists; add a minimal Playwright/Selenium layer (or Django `LiveServerTestCase` + browser driver) for onboarding, invite, assignment, ticket lifecycle, cross-org notification; provide a documented way to skip browser tests when no browser is available |
| Out of scope | Load testing, visual regression tooling, CI infrastructure changes beyond running the new layer |
| Dependencies | PR-002/PR-003 behavior must be final before E2E assertions |
| Affected files | `tests/test_admin_ops.py`, `tests/test_query_counts.py`, new `tests/test_e2e_*.py`, `requirements/dev.txt` (only if a driver is added), `docs/DEVELOPMENT_GUIDE.md` |
| Acceptance criteria | Admin query tests pass at DEBUG and INFO; detail views have exact counts; browser journey tests pass locally and are skipped cleanly when unavailable; CI records the skip |
| Required tests | The above layers themselves |
| Effort | M–L |
| Confidence | Verified (F-12 reproduced); browser layer Unverified until built |

### PR-010 — Ticket category management and API polish

| Field | Value |
|---|---|
| Priority | P3 |
| Product area | Help desk / API |
| Current problem | Categories exist only in Django admin (F-22); team create omits `member_count` (F-17) |
| Desired outcome | Organization admins manage categories in-product; API representations are stable |
| Proposed scope | Admin-only category list/create/rename/delete scoped to the active organization, with a guard against deleting categories in use (SET_NULL); annotate or default `member_count` on team create |
| Out of scope | Category hierarchies, SLA policy, ticket tags |
| Dependencies | PR-003 for role policy consistency |
| Affected files | `apps/tickets/{urls,views,forms}.py`, templates, `apps/api/serializers.py`, tests |
| Acceptance criteria | Admin can manage categories; members cannot; deletion behavior explicit; team create/retrieve shape identical |
| Required tests | Category CRUD authorization and tenant scope; deletion in use; API team create shape |
| Effort | S–M |
| Confidence | Verified |

### PR-011 — Live validation of Web Push, Telegram and WhatsApp

| Field | Value |
|---|---|
| Priority | P3 |
| Product area | Notifications / operations |
| Current problem | All three channels are mock-tested only (F-25) |
| Desired outcome | One real message and receipt observed per channel, with failure modes recorded |
| Proposed scope | Follow the checklists in `docs/NOTIFICATIONS.md`: bot webhook registration and `/start` link; Meta test number, approved template, inbound verification code, receipt webhook; secure-origin push subscription and delivery. Record results, timings and anomalies in the status document |
| Out of scope | New providers, WhatsApp provider changes, template management UI |
| Dependencies | External accounts and credentials; PR-009 browser layer for push |
| Affected files | No application code expected; `docs/NOTIFICATIONS.md`, `docs/PROJECT_STATUS.md`, runbooks |
| Acceptance criteria | One successful real delivery per enabled channel; receipt status visible in the UI; failures diagnosed and documented |
| Required tests | Manual checklist evidence; automated tests unchanged |
| Effort | M (external coordination) |
| Confidence | Unverified until executed |

### PR-012 — Operational polish and hardening

| Field | Value |
|---|---|
| Priority | P3 |
| Product area | Dashboard / notifications / security |
| Current problem | No org-wide overdue attention view (F-20); membership notifications defined but unused (F-26, if not handled in PR-005); notification redirect not same-origin validated (F-28); no visual review of admin ops |
| Desired outcome | Admins can see organization attention points; notification redirects are constrained; operational pages are reviewed |
| Proposed scope | Role-gated organization overdue/unassigned panel; emit or remove `MEMBERSHIP_CHANGED`; validate `notification.url` with `safe_redirect_target`; open `/admin/ops/` in a browser and record layout findings |
| Out of scope | New analytics, charts, exports |
| Dependencies | PR-003 (role policy), PR-005 (membership notifications) |
| Affected files | `apps/dashboard/views.py`, `templates/dashboard/index.html`, `apps/notifications/views.py`, tests, status docs |
| Acceptance criteria | Admin sees organization overdue list; redirect only follows internal paths; membership change produces a notification when enabled; admin ops visual review recorded |
| Required tests | Dashboard role visibility and tenant isolation; redirect safety; membership notification |
| Effort | S |
| Confidence | Verified |

---

## 6. Dependency graph

```text
PR-001 ──┐
         ├─> PR-005 ──> PR-006 ──> PR-007
PR-002 ──┘                         │
PR-004 ──> PR-003 ──> PR-009 ──> PR-011
              │           │
              └─> PR-010  └─> PR-012
PR-008 (after code phases, before release)
```

- PR-003 depends on a recorded product decision for F-16; do not enforce a role model that the team has not chosen.
- PR-009's browser layer should assert PR-002/003/004 behavior after those land.
- PR-008 runs once code counts are final.

## 7. Explicit non-goals

- No microservices, Kubernetes, Redis, Celery, WebSockets, or event streaming.
- No billing/subscriptions/payments.
- No new roles beyond owner/admin/member without a product decision.
- No file attachments, chat, realtime presence, or custom domains.
- No API token/JWT auth unless a concrete external consumer requires it (needs an ADR).
- No visual redesign; changes are usability and consistency fixes.
- No data deletion or destructive migration without a documented backup step.

## 8. Suggested implementation sequence

1. **PR-004** (XS): unblock archived-project tasks immediately.
2. **PR-001 + PR-002** (S each): fix the two P1 workflow traps.
3. **PR-003** (M): decide role policy, unify assignment writes, add regressions.
4. **PR-005** (L): organization edit/revoke/transfer + email change.
5. **PR-006** (M): team/project administration + membership cascade.
6. **PR-007** (M): pagination, confirmations, encoded links, error pages, labels.
7. **PR-009** (M–L): deterministic tests, detail query guards, browser acceptance.
8. **PR-008** (S): documentation and format reconciliation.
9. **PR-010 / PR-012** (S each): categories, API shape, dashboard attention, redirect hardening.
10. **PR-011**: live channel validation when credentials are available (can run in parallel with 8–9).

## 9. Definition of Done

### Per item

- Implementation follows existing conventions (services for domain writes, decorators for authorization, templates through `form_fields.html`).
- Tests cover the positive path, the authorization failure, and the cross-tenant failure where applicable; new behavior has an explicit persisted-state assertion, not only a response code.
- `manage.py check`, `makemigrations --check --dry-run`, `ruff check` (blocking subset), `ruff format --check`, and the focused tests pass.
- Documentation touched by the change is updated in the same commit.
- No unrelated refactor is bundled.

### Phase 22 (P1 complete)

- An expired invitation can be reissued; no cross-organization notification dead end; assignment/edit paths produce identical audit and notification effects; archived-project tasks are editable.
- Regression tests exist for each, including one two-tenant case and one API case.
- Full suite green; no documentation claim contradicts the new behavior.

### Phase 23 (administration complete)

- Owner/admin can edit the organization, revoke an invitation, manage team metadata, and manage project membership from the browser.
- Membership removal leaves no active-looking team/project membership.
- Email change is self-service and re-verifies.
- Authorization matrix in `PRODUCT_AUDIT.md` is updated to match.

### Phase 24 (UX complete)

- All lists that can grow are paginated and preserve filters with correct encoding.
- Destructive actions require confirmation; 404/500 use application chrome.
- Assignee controls have accessible names.
- No regression in query-count guards.

### Phase 25 (verification complete)

- Browser acceptance suite covers onboarding, invitation, assignment, ticket lifecycle and cross-organization notification.
- Detail views have query guards.
- Live channel checklist executed and recorded, or explicitly deferred with the reason.

### Phase 26 (release documentation)

- `PROJECT_STATUS.md`, README, ROADMAP and API docs match HEAD; counts are freshly measured.
- `ruff format --check .` passes.
- `PRODUCT_FINDINGS.md` statuses are updated (closed/won't-fix with rationale).

## 10. Release readiness checklist (after all phases)

- [ ] No open P0/P1 finding.
- [ ] Full suite green on PostgreSQL 17; counts recorded.
- [ ] Migrations generated, reviewed, and applied in a rehearsal database.
- [ ] Backup/restore rehearsal repeated after schema changes.
- [ ] SMTP, TLS/proxy, static files and health probes rehearsed on a real host.
- [ ] Live channel validation recorded (or explicitly out of scope for the release).
- [ ] Documentation reconciled and format/lint gates green.
- [ ] No unpushed local work; release commit reviewed by a second person.
