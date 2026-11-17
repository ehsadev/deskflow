# DeskFlow — Product, UX, Architecture and Workflow Audit

**Phase 21 — audit only**
**Audit date:** 2026-11-17
**Repository:** `D:/projects/DevEhsan/deskflow`
**Branch:** `master` at `a2080f8e2eee9d8cd47ce84a7abcdf9eea3c7cac`
**Method:** source inspection plus read-only verification commands. No application code, templates, migrations, or configuration were changed. No commit was created and nothing was pushed.

> Confidence labels used throughout:
> **Verified** — directly established from implementation or reproducible inspection.
> **Strongly indicated** — several pieces of evidence agree, but no runtime check was performed.
> **Unverified** — cannot be established from the available evidence.

---

## 1. Executive summary

DeskFlow is a coherent Django modular monolith with unusually disciplined server-side authorization and tenancy. The core tenant boundary (active organization resolved from membership, every queryset scoped from the URL or request) held under inspection: no cross-tenant read or write path was found in the browser views, the API, or the notification pipeline. The test suite is substantial (521 tests, passing on the audited tree) and covers cross-tenant regression cases, role checks, state machines, query counts and provider adapters.

The product is nevertheless **not a finished product experience**. The gaps are concentrated in three places:

1. **Administration of the workspace itself is thin.** An organization cannot be renamed or edited, an invitation cannot be revoked, an expired invitation blocks re-inviting the same address, teams cannot be renamed or deleted, project members cannot be removed, ticket categories are only manageable in Django admin, and users cannot change their email address. These are everyday owner/administrator tasks with no browser path.
2. **Some write paths bypass the domain services.** Editing a task or ticket through the generic edit form can change its assignee without the assignment activity entry or notification that `assign_task()` / `assign_ticket()` produce. The API has the same hole through `PATCH assignee_id`. The audit trail therefore depends on which form the user used.
3. **Cross-organization notification navigation dead-ends.** The inbox explicitly aggregates notifications from every organization, but opening one redirects to an organization-scoped detail URL; when the notification belongs to another organization than the active one, the user gets a 404 and no organization switch is offered.

Documentation drift is material: README says 326 tests, `PROJECT_STATUS.md` says 498, `ROADMAP.md` says 170 for Phase 17, and the current suite has 521. `docs/API.md` still shows integer IDs in examples although every primary key is a UUID. `ruff format --check .` reports two unformatted files at HEAD, contradicting the recorded "195 files already formatted" snapshot.

There is no verified P0 security defect. The most consequential findings are product-completeness and audit-integrity issues (P1/P2). Provider integrations (Web Push, Telegram, WhatsApp) are implemented and automated-tested but operationally unverified against the real services, exactly as the status document states.

**Overall judgement:** the backend and tenancy model are ahead of the product surface. The next development phase should complete workspace administration, unify write paths through services, fix the notification/organization navigation, and reconcile documentation — not add new architecture.

---

## 2. Repository snapshot

| Item | Value |
|---|---|
| Python | 3.13.7 (project `.venv`) |
| Django | 6.1.3 |
| Django REST Framework | 3.18.3 |
| PostgreSQL | 17 (Docker, host port 5433) |
| Applications | 11 first-party apps (`core`, `accounts`, `organizations`, `teams`, `projects`, `tasks`, `activity`, `tickets`, `notifications`, `dashboard`, `api`) |
| Templates | 41 HTML files under `templates/` |
| Test modules | 25 files in `tests/`, 8,752 lines |
| Management commands | `purge_throttle_counters`, `dispatch_notifications`, `generate_vapid_keys` |
| CI | `.github/workflows/ci.yml` (PostgreSQL service, checks, deploy check, migrations, suite, format + blocking lint subset) |
| Deployment artifacts | `compose.yaml`, `deploy/nginx.conf.example`, `scripts/*.sh`, `offline/` |

### Initial Git state (recorded before inspection)

```text
git rev-parse --show-toplevel  -> D:/projects/DevEhsan/deskflow
git branch --show-current      -> master
git status --short --branch    -> ## master...origin/master   (clean)
git log -1 --format="%H%n%h%n%cs%n%s"
  a2080f8e2eee9d8cd47ce84a7abcdf9eea3c7cac
  a2080f8
  2026-11-17
  fix(notifications): improve handling of provider timestamps and event ordering rules
git diff --stat        -> (empty)
git diff --cached --stat -> (empty)
git ls-files --others --exclude-standard -> (empty)
remote                 -> origin https://github.com/ehsadev/deskflow.git
```

The expected Phase 2.1 commit `00a9853f5a74924d5aff5f97b42dc8f41157903b` is the parent of HEAD (`git log`: `a2080f8`, `00a9853`, `2f74c09`). The working tree was clean at audit start and at audit end.

---

## 3. Architecture and application inventory

### 3.1 Layering actually used

- **Routing:** `config/urls.py` includes one namespace per app. `/admin/ops/` is mounted before `admin.site.urls`.
- **Tenancy:** `apps.organizations.middleware.CurrentOrganizationMiddleware` loads active memberships once per request and re-validates the session-stored organization id. `request.organization`, `request.membership`, `request.organization_role` are the only tenant inputs downstream.
- **Authorization:** `apps.organizations.permissions` (`organization_required`, `role_required`, `require_role`) and `apps.api.permissions` (`IsOrganizationMember`, `IsOrganizationAdmin`). Templates hide controls, but every mutation re-checks on the server.
- **Domain logic:** services in `organizations`, `tasks`, `tickets`, `activity`, `notifications`; explicit transition tables in `tasks/transitions.py` and `tickets/transitions.py`.
- **Notifications:** transactional outbox (`Notification` + `NotificationDelivery`), drained by `dispatch_notifications`; providers under `apps/notifications/providers/`.
- **Admin:** model admin plus read-only staff operations pages under `/admin/ops/`.

### 3.2 App inventory

| App | Responsibility | Key models | Main views | Services | URL namespaces | Templates | Tests | Dependencies | Status |
|---|---|---|---|---|---|---|---|---|---|
| `core` | Landing page, health probes, response hardening | — | `home`, `healthz`, `livez` | — | `core` | `home.html` | `test_homepage`, `test_production_hardening` | — | Complete |
| `accounts` | Email user, registration, verification, login, password reset, profile | `User`, `ThrottleCounter` | class-based auth views, `register`, `verify_email`, `resend_verification`, `profile` | `send_verification_email`, throttling | `accounts` | `accounts/*` | `test_accounts`, `test_email_verification`, `test_password_reset`, `test_auth_hardening` | organizations (gating) | Complete; no email change |
| `organizations` | Tenant, membership, roles, invitations, switching | `Organization`, `Membership`, `Invitation` | list/create/detail/switch/invite/role/remove/accept | `create_organization`, `add_or_invite_member`, `remove_member` | `organizations` | `organizations/*` | `test_organizations`, `test_organization_invariants`, `test_security_regressions` | accounts, core | Partial (no org edit, no invitation revoke) |
| `teams` | Teams and team roles | `Team`, `TeamMembership` | list/create/detail/add/role/remove | — (view-level) | `teams` | `teams/*` | `test_teams_projects`, `test_team_permissions` | organizations | Partial (no edit/delete) |
| `projects` | Projects, team link, project members | `Project`, `ProjectMembership` | list/create/detail/update/add member | — (view-level) | `projects` | `projects/*` | `test_teams_projects`, `test_query_counts` | teams, organizations | Partial (no member removal) |
| `tasks` | Tasks, transitions, assignment | `Task` | list/create/detail/update/status/assign/comment | `create_task`, `change_task_status`, `assign_task` | `tasks` | `tasks/*` | `test_tasks`, `test_query_counts`, `test_dashboard` | projects, activity, notifications | Mostly complete |
| `activity` | Append-only ledger and comments | `Activity`, `Comment` | — (no own routes) | `record_activity`, `add_comment` | — | — | `test_tasks`, `test_tickets` | tasks, tickets, notifications | Complete |
| `tickets` | Internal help desk | `Ticket`, `TicketCategory` | list/create/detail/update/status/assign/comment | `create_ticket`, `assign_ticket`, `change_ticket_status` | `tickets` | `tickets/*` | `test_tickets` | activity, notifications, organizations | Mostly complete; category UI missing |
| `notifications` | Notification outbox, preferences, links, webhooks | `Notification`, `NotificationDelivery`, `NotificationPreference`, `PushSubscription`, `TelegramLink`, `WhatsAppLink`, challenge/token models | list/open/read/read-all/preferences/push/channel connect/test, webhooks | `notify`, dispatcher, linking | `notifications` | `notifications/*` | `test_notifications`, `test_channels`, `test_webpush`, `test_notification_sanitization` | accounts, tasks, tickets | Implemented; live delivery unverified |
| `dashboard` | User dashboard and staff operations pages | — | `index`, admin ops views | — | `dashboard`, `admin_ops` | `dashboard/*`, `admin/ops/*` | `test_dashboard`, `test_admin_ops`, `test_query_counts` | tasks, tickets, activity, notifications | Complete; admin pages not visually reviewed |
| `api` | REST API v1 | — | viewsets for organizations, memberships, teams, projects, tasks, tickets, notifications | reuses task/ticket services | `api-v1` | — (JSON) | `test_api` | all domain apps | Complete for documented scope |

---

## 4. Product scope and persona analysis

### 4.1 Actual scope reconstructed from code

Implemented end to end in the browser: registration, email verification, login/logout, password reset, profile name/password, organization create/list/detail/switch, member invitation and role change, member removal, teams (create, detail, members), projects (create, update, members add), tasks (create, edit, transition, assign, comment, activity), tickets (create, edit, transition, assign, comment, activity), dashboard, in-app notifications, notification preferences, push subscription management, Telegram/WhatsApp connection flows (configuration-dependent), REST API, Django admin, staff operations pages.

### 4.2 Persona gaps (verified)

| Persona expectation | What the code actually supports | Gap |
|---|---|---|
| Owner configures the organization | Create organization; change members' roles; remove members | No rename/description edit, no deactivate/delete, no ownership transfer action, no invitation revoke |
| Owner manages notification settings for the organization | Only per-user preferences exist | No organization-level defaults (may be deliberate) |
| Admin manages teams and projects | Create teams (no edit/delete), create/update projects, add project members | Cannot rename/delete a team; cannot remove a project member; cannot change a project member's role after creation |
| Admin manages tickets | Create/edit/tickets, change status, assign | Ticket categories exist only in Django admin |
| Member works on assigned tasks | Any member can create/edit **any** task in the organization, assign anyone, and move any task | No project-membership scoping; ownership of task actions is not defined by the product |
| Member manages their account | Full name, password | No email change, no account deletion, no session management |
| Member receives notifications | In-app, push, Telegram, WhatsApp | Cross-organization notification links fail when another organization is active (F-02) |

These are expectations, not permission assumptions; the authorization section establishes what is enforced.

---

## 5. Page and template inventory

Access control abbreviations: **Anon** = anonymous, **Auth** = any authenticated user, **Org** = active membership in the resolved organization, **Admin** = organization role `admin` or `owner`, **Staff** = Django `is_staff`, **Self** = scoped to `request.user`.

| Page ID | URL pattern | URL name | View | Template | Persona | Access control | Main actions | UX status | Evidence |
|---|---|---|---|---|---|---|---|---|---|
| P-01 | `/` | `core:home` | `core.views.home` | `home.html` | Public | Anon (Auth redirects) | Marketing, links to register/login | Complete | `apps/core/views.py:41-47` |
| P-02 | `/accounts/register/` | `accounts:register` | `accounts.views.register` | `accounts/register.html` | Public | Anon | Create account | Complete | `apps/accounts/views.py:85-108` |
| P-03 | `/accounts/login/` | `accounts:login` | `DeskFlowLoginView` | `accounts/login.html` | Public | Anon | Sign in, reset link | Complete | `apps/accounts/urls.py:10` |
| P-04 | `/accounts/logout/` | `accounts:logout` | `DeskFlowLogoutView` | — | Auth | Auth | Sign out (POST) | Complete | `templates/base.html:40-43` |
| P-05 | `/accounts/verify/sent/` | `accounts:verify_sent` | `verification_sent` | `verification_sent.html` | Public | Anon | Resend verification | Complete | `apps/accounts/views.py:111-116` |
| P-06 | `/accounts/verify/pending/` | `accounts:verify_pending` | `verification_pending` | `verification_pending.html` | Auth | Auth | Resend verification | Complete | `apps/accounts/views.py:119-125` |
| P-07 | `/accounts/verify/<uidb64>/<token>/` | `accounts:verify_email` | `verify_email` | — (redirect) | Public | Token | Verify address | Complete | `apps/accounts/views.py:128-152` |
| P-08 | `/accounts/verify/resend/` | `accounts:resend_verification` | `resend_verification` | — (redirect) | Public | Anon (POST) | Send new link | Complete | `apps/accounts/views.py:155-171` |
| P-09 | `/accounts/profile/` | `accounts:profile` | `profile` | `accounts/profile.html` | Auth | Auth | Edit name, change password | Partial: no email change | `apps/accounts/views.py:174-199` |
| P-10–P-13 | `/accounts/password-reset/…` | `accounts:password_reset*` | Django reset views | `accounts/password_reset_*.html` | Public | Anon + token | Request/confirm reset | Complete | `apps/accounts/urls.py:22-37` |
| P-14 | `/organizations/` | `organizations:list` | `organization_list` | `organizations/organization_list.html` | Auth | Auth | List, open, switch | Complete (no pagination) | `apps/organizations/views.py:23-31` |
| P-15 | `/organizations/new/` | `organizations:create` | `organization_create` | `organization_form.html` | Verified user | Auth + verified email | Create org | Complete | `apps/organizations/views.py:34-56` |
| P-16 | `/organizations/<slug>/` | `organizations:detail` | `organization_detail` | `organization_detail.html` | Members | Org | View members, invite, change role, remove, switch | Partial: no edit, no revoke | `apps/organizations/views.py:59-84` |
| P-17 | `/organizations/<slug>/switch/` | `organizations:switch` | `organization_switch` | — | Members | Org (POST) | Set active org | Complete | `apps/organizations/views.py:87-100` |
| P-18 | `/organizations/<slug>/members/invite/` | `organizations:invite_member` | `invite_member` | — | Admin | Admin (POST) | Add/invite | Complete | `apps/organizations/views.py:103-136` |
| P-19 | `/organizations/<slug>/members/<uuid>/role/` | `organizations:update_member_role` | `update_member_role` | — | Admin/Owner | Admin; Owner for owner changes | Change role | Complete | `apps/organizations/views.py:139-160` |
| P-20 | `/organizations/<slug>/members/<uuid>/remove/` | `organizations:remove_member` | `remove_member_view` | — | Admin | Admin (POST) | Deactivate member | Complete | `apps/organizations/views.py:163-177` |
| P-21 | `/invitations/<uuid>/` | `organizations:accept_invitation` | `accept_invitation` | — | Invitee | Auth + matching verified email | Join org | Complete | `apps/organizations/views.py:180-213` |
| P-22 | `/teams/` | `teams:list` | `team_list` | `teams/team_list.html` | Members | Org | List | Complete (no pagination) | `apps/teams/views.py:48-57` |
| P-23 | `/teams/new/` | `teams:create` | `team_create` | `teams/team_form.html` | Admin | Admin | Create team | Complete | `apps/teams/views.py:60-79` |
| P-24 | `/teams/<uuid>/` | `teams:detail` | `team_detail` | `teams/team_detail.html` | Members | Org | View members; manage if admin/manager | Partial: no edit/delete | `apps/teams/views.py:86-101` |
| P-25–P-27 | `/teams/<uuid>/members/...` | `teams:add_member`, `update_member`, `remove_member` | team member views | — | Team manager/Admin | Admin or team manager (POST) | Add, change role, remove | Complete | `apps/teams/views.py:104-140` |
| P-28 | `/projects/` | `projects:list` | `project_list` | `projects/project_list.html` | Members | Org | List, filter by status | Partial: no pagination/search | `apps/projects/views.py:18-49` |
| P-29 | `/projects/new/` | `projects:create` | `project_create` | `project_form.html` | Admin | Admin | Create + lead membership | Complete | `apps/projects/views.py:52-72` |
| P-30 | `/projects/<uuid>/` | `projects:detail` | `project_detail` | `project_detail.html` | Members | Org | View tasks/members, add member | Partial: no member removal, 25-task slice | `apps/projects/views.py:81-99` |
| P-31 | `/projects/<uuid>/edit/` | `projects:update` | `project_update` | `project_form.html` | Admin | Admin | Edit project | Complete | `apps/projects/views.py:102-117` |
| P-32 | `/projects/<uuid>/members/add/` | `projects:add_member` | `project_add_member` | — | Admin | Admin (POST) | Add member | Partial (role ignored for existing) | `apps/projects/views.py:120-131` |
| P-33 | `/tasks/` | `tasks:list` | `task_list` | `tasks/task_list.html` | Members | Org | Filter, search, paginate | Complete (pagination encoding bug F-09) | `apps/tasks/views.py:23-52` |
| P-34 | `/tasks/new/` | `tasks:create` | `task_create` | `tasks/task_form.html` | Members | Org | Create task | Complete | `apps/tasks/views.py:55-82` |
| P-35 | `/tasks/<uuid>/` | `tasks:detail` | `task_detail` | `tasks/task_detail.html` | Members | Org | Move, assign, comment, view activity | Complete | `apps/tasks/views.py:92-118` |
| P-36 | `/tasks/<uuid>/edit/` | `tasks:update` | `task_update` | `tasks/task_form.html` | Members | Org | Edit fields incl. assignee | Partial (bypasses service) | `apps/tasks/views.py:121-137` |
| P-37–P-39 | `/tasks/<uuid>/status|assign|comment/` | `tasks:change_status`, `assign`, `comment` | task actions | — | Members | Org (POST) | Transition, assign, comment | Complete | `apps/tasks/views.py:140-183` |
| P-40 | `/tickets/` | `tickets:list` | `ticket_list` | `tickets/ticket_list.html` | Members | Org | Filter, search, paginate | Complete | `apps/tickets/views.py:24-68` |
| P-41 | `/tickets/new/` | `tickets:create` | `ticket_create` | `tickets/ticket_form.html` | Members | Org | Create ticket | Complete | `apps/tickets/views.py:71-99` |
| P-42 | `/tickets/<uuid>/` | `tickets:detail` | `ticket_detail` | `tickets/ticket_detail.html` | Members | Org | Move, assign, comment, activity | Complete | `apps/tickets/views.py:113-133` |
| P-43 | `/tickets/<uuid>/edit/` | `tickets:update` | `ticket_update` | `tickets/ticket_form.html` | Members | Org | Edit fields incl. assignee | Partial (bypasses service) | `apps/tickets/views.py:136-152` |
| P-44–P-46 | `/tickets/<uuid>/status|assign|comment/` | `tickets:*` | ticket actions | — | Members | Org (POST) | Transition, assign, comment | Complete | `apps/tickets/views.py:155-194` |
| P-47 | `/notifications/` | `notifications:list` | `notification_list` | `notifications/notification_list.html` | Auth | Self | List/filter/paginate | Partial (cross-org dead end) | `apps/notifications/views.py:53-72` |
| P-48 | `/notifications/<uuid>/open/` | `notifications:open` | `open_notification` | — | Auth | Self | Mark read, redirect | Partial (404 across orgs) | `apps/notifications/views.py:83-88` |
| P-49 | `/notifications/<uuid>/read/` | `notifications:mark_read` | `mark_read` | — | Auth | Self (POST) | Mark one read | Complete | `apps/notifications/views.py:75-80` |
| P-50 | `/notifications/read-all/` | `notifications:mark_all_read` | `mark_all_read` | — | Auth | Self (POST) | Mark all read | Complete | `apps/notifications/views.py:93-101` |
| P-51 | `/notifications/preferences/` | `notifications:preferences` | `preferences` | `notifications/preferences.html` | Auth | Self | Matrix, push, Telegram, WhatsApp, test | Complete (minor issues) | `apps/notifications/views.py:104-190` |
| P-52 | `/notifications/push/subscribe/` | `notifications:push_subscribe` | `push_subscribe` | — | Auth | Self (POST JSON) | Register endpoint | Complete | `apps/notifications/views.py:229-300` |
| P-53 | `/notifications/push/unsubscribe/` | `notifications:push_unsubscribe` | `push_unsubscribe` | — | Auth | Self (POST) | Deactivate endpoint | Complete | `apps/notifications/views.py:303-343` |
| P-54–P-59 | `/notifications/channels/...` | `telegram_connect`, `telegram_disconnect`, `whatsapp_connect`, `whatsapp_disconnect`, `channel_test` | channel views | — | Auth | Self (POST) | Connect/disconnect/test | Implemented, live unverified | `apps/notifications/views.py:352-425` |
| P-60–P-61 | `/notifications/webhooks/telegram|whatsapp/` | `notifications:*_webhook` | webhook views | — | Provider | Signature/secret | Receipts, linking | Implemented, live unverified | `apps/notifications/webhooks.py` |
| P-62 | `/dashboard/` | `dashboard:index` | `dashboard.views.index` | `dashboard/index.html` | Members | Org | Personal + org workload | Complete (no org-wide overdue list) | `apps/dashboard/views.py:49-134` |
| P-63 | `/admin/` | Django admin | Django admin | Django admin | Staff | Staff | Model CRUD | Complete | `apps/*/admin.py` |
| P-64 | `/admin/ops/` | `admin_ops:overview` | `overview` | `admin/ops/overview.html` | Staff | Staff (GET) | Aggregates | Complete; not visually checked | `apps/dashboard/admin_views.py:195-264` |
| P-65 | `/admin/ops/channels/` | `admin_ops:channel_health` | `channel_health` | `admin/ops/channels.html` | Staff | Staff (GET) | Config/receipt health | Complete | `apps/dashboard/admin_views.py:81-168` |
| P-66 | `/admin/ops/reports/tasks/` | `admin_ops:task_report` | `task_report` | `admin/ops/task_report.html` | Staff | Staff (GET) | Filter/paginate | Complete | `apps/dashboard/admin_views.py:266-315` |
| P-67 | `/admin/ops/reports/tickets/` | `admin_ops:ticket_report` | `ticket_report` | `admin/ops/ticket_report.html` | Staff | Staff (GET) | Filter/paginate | Complete | `apps/dashboard/admin_views.py:317-370` |
| P-68 | `/admin/ops/reports/notifications/` | `admin_ops:delivery_report` | `delivery_report` | `admin/ops/delivery_report.html` | Staff | Staff (GET) | Filter/paginate | Complete | `apps/dashboard/admin_views.py:372-402` |
| P-69 | `/admin/ops/help/…` | `admin_ops:help_*` | `help_page` | `admin/ops/help/*` | Staff | Staff (GET) | Static guidance | Complete | `apps/dashboard/admin_views.py:404+` |
| P-70 | `/sw.js` | `service_worker` | `service_worker` | `static/js/sw.js` | Public | Anon | Serve worker | Complete | `apps/notifications/views.py:193-221` |
| P-71 | `/healthz/`, `/healthz/live/` | `core:healthz`, `core:livez` | probes | — | Ops | Anon | Readiness/liveness | Complete | `apps/core/views.py:17-38` |

### Shared templates and components

| Component | Path | Notes |
|---|---|---|
| Base layout, top bar, navigation | `templates/base.html` | Active organization badge, nav, unread pill, sign-out form |
| Form field partial | `templates/partials/form_fields.html` | Label/field/help/error; used by all ModelForms |
| Messages | `templates/base.html:47-55` | Django messages rendered with tags |
| Admin ops chrome | `templates/admin/ops/base.html` | Read-only staff navigation |
| Empty states | all list templates | `{% empty %}` on tables/lists |
| Error pages | none | Django defaults in production; no `404.html`/`500.html` |

No orphaned page was found: every named browser route is reachable from navigation, a list, or a notification. The two "dead ends" are workflows rather than orphan routes: cross-organization notifications (F-02) and expired invitations (F-01).

---

## 6. UX and visual consistency audit

Source-level only; the interface was **not** driven in a browser during this phase. The homepage and its mobile menu were previously browser-checked per `docs/PROJECT_STATUS.md`; that claim is historical, not re-verified here.

### 6.1 Navigation and information architecture

- One primary navigation for organization-scoped pages (Dashboard, Tasks, Tickets, Projects, Teams, Organization) plus notifications and profile in the top right (`templates/base.html:17-44`). Labels are consistent with page titles.
- The active organization is always visible as a badge; switching is available from the organization list and detail pages, not from the top bar (acceptable, but two clicks).
- Users without an organization see only "Organizations" in the nav and are redirected to the organization list by `organization_required` — a clear empty-state path, not a 403.
- The organization detail page mixes membership administration and pending invitation links; this is the only invite entry point.
- Notification inbox spans organizations while all other navigation is organization-scoped; the mismatch is the root of F-02.

### 6.2 Page layout and consistency

- Consistent page header (`h1` + subtitle + actions) across list/detail pages.
- Consistent cards, tables, badges, and buttons from `static/css/app.css`.
- Inline `style` attributes are used widely (`templates/tasks/task_detail.html`, `templates/notifications/preferences.html`, form pages for max widths). They work, but block a strict CSP `style-src` (documented as a known limitation).
- `templates/dashboard/index.html` is the densest page; stat cards and two-column grids scale via `auto-fit`.

### 6.3 Forms

- All ModelForms render through `partials/form_fields.html`, so labels, help text and field errors are consistent.
- `novalidate` is used on all forms; server-side validation supplies errors (works, but disables native browser hints).
- Values are preserved on invalid submission because the same bound form is re-rendered.
- No submit button is disabled after the first click, so double submission relies on POST/redirect/GET and idempotent services. Assignment and transition services are idempotent; ticket creation is not (two clicks create two tickets).
- Success and error feedback uses Django messages on every mutation.
- **No destructive action asks for confirmation**: removing an organization member (`templates/organizations/organization_detail.html:57-63`), removing a team member (`templates/teams/team_detail.html:39-45`), disconnecting Telegram/WhatsApp (`templates/notifications/preferences.html`), and "Mark all read" all execute on a single POST. Several are reversible (re-add/invite), but member removal silently deactivates access.

### 6.4 Lists, tables, filters

| List | Pagination | Search | Filters | Empty state |
|---|---|---|---|---|
| Tasks | 25/page | title/description | status, priority, assignee, project | yes |
| Tickets | 25/page | subject/description | status, priority, scope | yes |
| Projects | none | none | status | yes |
| Teams | none | none | none | yes |
| Organizations | none | none | none | yes |
| Organization members | none | none | none (inactive shown with badge) | yes |
| Project detail tasks | hard slice 25 | none | none | yes |
| Notifications | 30/page | none | unread | yes |
| Admin ops reports | yes | filters by status/org | yes | yes |

Sorting controls exist nowhere; every list uses its model's default ordering.

### 6.5 Responsive design

`static/css/app.css` contains **no `@media` queries**; responsiveness comes from `max-width` containers, `flex-wrap` in the top bar/nav/actions, `repeat(auto-fit, minmax(...))` grids, and `overflow-x: auto` on tables (`.table-wrap`, `static/css/app.css:91`). `static/css/home.css` does define breakpoints (940/860/560/1024/900/780 px), so the public homepage is responsive by design.

Consequences at source level (not browser-verified):

- Navigation wraps but the top-right cluster (notifications, name, sign-out) can stack awkwardly on narrow screens; no hamburger menu exists on application pages.
- Wide tables scroll horizontally inside `.table-wrap`, which is usable but hides columns until scrolled.
- Detail pages place side-by-side cards in `grid-2` with `minmax(320px, 1fr)`, so they collapse to one column below ~700 px.
- Task/ticket detail cards contain inline-width selects (`style="width:auto"`), which remain usable.

### 6.6 Accessibility (source level)

Present: skip link (`base.html:9`), semantic `header/nav/main/footer`, one `h1` per page, table headers, labels associated through `form_fields.html` (`for="{{ field.id_for_label }}"`), `aria-label` on unavailable preference checkboxes, `role="status"` + `aria-live` for push feedback, `<noscript>` notice for push.

Gaps:

- The assignee `<select>` on task and ticket detail has **no label or `aria-label`** (`templates/tasks/task_detail.html` "Assign" card, `templates/tickets/ticket_detail.html`).
- Focus styling relies on browser defaults; only `.skip-link:focus` is customised.
- Color contrast could not be measured from source; palette variables are centralised in `app.css` and no obviously low-contrast pair was identified.
- No confirmation dialogs (also an interaction/a11y concern).
- No custom error pages, so production 404/500 are Django's unstyled defaults.

### 6.7 Interaction feedback

Messages exist for success/error/info. Channel operations report provider summaries. No loading states exist (server-rendered). Push management degrades with `<noscript>`. Everything except push subscription management works without JavaScript.

---

## 7. End-to-end workflow audit

Ratings reflect actual code paths, not intentions.

### Workflow A — New user onboarding: **Mostly complete**

`register` creates an unverified user and does not log in (`apps/accounts/views.py:85-108`); verification mail is sent fail-soft; `/accounts/verify/sent/` explains the next step; the token is single-use and bound to the address (`apps/accounts/tokens.py`); verification redirects to login. After login without an organization, `organization_required` redirects to the organization list, which offers create or "ask a colleague". Organization creation requires a verified address (view + service re-check under row lock). Invitation acceptance requires login, matching email, verification, and an actionable invitation. Dead ends: mail delivery is synchronous and not observable in the UI if SMTP fails (message says "check your inbox" regardless); expired invitations cannot be reissued (F-01); an unverified user can sign in but every meaningful action bounces to the verification page, which is explainable but adds a loop.

### Workflow B — Organization management: **Partially complete**

Create → detail → switch → invite/add → role change → remove all exist and are permission-checked. Gaps: no organization edit; no invitation revoke (model field `revoked_at` exists but no code sets it); expired invitations block re-inviting (F-01); removed members are not removed from teams/projects (F-05); pending invitation links are visible to admins (necessary because the app does not email them, but operationally fragile); no ownership-transfer action despite the service message "Transfer of ownership requires an explicit transfer action" (`apps/organizations/services.py:60-63`).

### Workflow C — Team management: **Partially complete**

Create (admin), add organization members with a team role, change role, remove member (admin or team manager) are implemented and tested (`tests/test_team_permissions.py`). Team detail lists members and management controls. Missing: edit name/description, delete team, view projects linked to the team, any team-level activity.

### Workflow D — Project management: **Mostly complete**

Create (admin) writes the project and the creator's `lead` membership atomically in both HTML and API (`apps/projects/views.py:52-72`, `apps/api/views.py:118-137`); team selection is scoped to the active organization and re-validated in the model and serializer; update is admin-only; detail lists tasks and members. Missing: remove a project member, change a project member's role, paginate the task list, and any project activity beyond task events.

### Workflow E — Task management: **Mostly complete**

Create validates project and assignee inside the service; transitions are table-driven with timestamps; assignment and status changes write activity and notifications; comments write activity and notify; dashboard aggregates derive from the same open/closed sets. Two write paths violate the service boundary: `task_update` saves the ModelForm directly, so changing `assignee` (or `project`) writes no activity and sends no notification (`apps/tasks/views.py:121-137`); the API PATCH accepts `assignee_id` through the serializer (`apps/api/serializers.py:78-108`), again without the assignment service. Editing a task whose project is completed/archived is impossible because the project queryset excludes those statuses (`apps/tasks/forms.py:33-35`). Any organization member can perform every task action; see the role matrix.

### Workflow F — Help desk: **Mostly complete**

Ticket creation locks the organization row and assigns a per-organization number; lifecycle transitions set `resolved_at`/`closed_at`; assignment and status changes notify and record activity; list filters and pagination preserve filters (`apps/tickets/views.py:104-110`). Gaps: categories can only be created in Django admin; `ticket_update` bypasses `assign_ticket`, so editing the assignee field sends no notification and records no activity (`apps/tickets/views.py:136-152`); there is no API comment endpoint, and no ticket deletion/cancellation.

### Workflow G — Notifications: **Partially complete (end-to-end unverified)**

The chain is implemented: business services call `notify()` inside their transaction; `notify` writes a notification plus one delivery per eligible channel; `dispatch_notifications` drains due deliveries under row locks with bounded retry and sanitised errors; providers translate outcomes; WhatsApp webhooks advance receipts monotonically with provider-time provenance; preferences gate channels; unavailable channels cannot be enabled. Tested with fake transports. The remaining gaps are operational (no live Telegram/WhatsApp/push delivery observed) and navigational (F-02). Membership changes define an event type but never emit it (`EventType.MEMBERSHIP_CHANGED`, `apps/notifications/models.py:40`), and the preferences matrix includes `channel.test`, which `send_test_message` bypasses.

### Workflow H — Operational administration: **Mostly complete**

`/admin/ops/` is staff-only, GET-only, and read-only by design; overview, task/ticket/delivery reports, channel health and five help pages render with filters and pagination; delivery requeue is an explicit Django admin action restricted to failed deliveries (`apps/notifications/admin.py:65-88`). Query counts are asserted at two data volumes (`tests/test_admin_ops.py:680-700`), but those assertions depend on the effective `DJANGO_LOG_LEVEL` (F-12). The pages have never been reviewed visually, as the status document itself notes.

---

## 8. Authorization matrix

Evidence: decorators and `require_role` calls in views; `get_permissions`/permission classes in the API; templates as a secondary signal only.

Legend: **Allowed**, **Denied**, **Conditional** (state-dependent), **N/A**.

| Action | Owner | Admin | Member | Evidence |
|---|---|---|---|---|
| View organization detail | Allowed | Allowed | Allowed | `apps/organizations/views.py:59-84` |
| Create organization | Allowed (any verified user becomes owner) | Allowed | Allowed | `apps/organizations/views.py:34-56` |
| Edit organization | N/A (no route) | N/A | N/A | `apps/organizations/urls.py` |
| Invite/add member | Allowed | Allowed | Denied | `invite_member` requires `Role.ADMIN` |
| Change member role | Allowed (incl. owner) | Conditional (cannot touch owners, cannot grant owner) | Denied | `update_member_role`; `MembershipRoleForm.clean_role` |
| Remove member | Allowed | Conditional (not owners, not self) | Denied | `remove_member_view` + service |
| Create team | Allowed | Allowed | Denied | `team_create` requires admin |
| Manage team members | Allowed | Allowed | Conditional (only teams where they are team manager) | `can_manage_team` |
| Edit/delete team | N/A (no route/API browser path; API delete admin) | Conditional via API | Denied | `apps/teams/urls.py`; `TeamViewSet.get_permissions` |
| Create project | Allowed | Allowed | Denied | `project_create` |
| Edit project | Allowed | Allowed | Denied | `project_update` |
| Add project member | Allowed | Allowed | Denied | `project_add_member` |
| Remove project member | N/A | N/A | N/A | No route exists |
| Create task | Allowed | Allowed | Allowed | `task_create` (`organization_required` only) |
| Edit any task | Allowed | Allowed | Allowed | `task_update` |
| Assign task | Allowed | Allowed | Allowed | `task_assign`; API `assign` |
| Change task status | Allowed | Allowed | Allowed | `task_change_status` |
| Comment on task | Allowed | Allowed | Allowed | `task_comment` |
| Create ticket | Allowed | Allowed | Allowed | `ticket_create` |
| Edit any ticket | Allowed | Allowed | Allowed | `ticket_update` |
| Assign/transition ticket | Allowed | Allowed | Allowed | `ticket_assign`, `ticket_change_status` |
| Manage ticket categories | Denied (browser) / Allowed (Django admin staff) | same | Denied | Only `TicketCategoryAdmin` |
| Manage own notification preferences | Allowed | Allowed | Allowed | Self-scoped views |
| Test/connect own channels | Allowed | Allowed | Allowed | Self-scoped views |
| Read others' notifications | Denied | Denied | Denied | `recipient=request.user`; API `IsRecipient` |
| Access `/admin/ops/` | Denied (unless staff) | Denied | Denied | `staff_member_required` |
| Access Django admin | Only if `is_staff` | Only if `is_staff` | Denied | Django admin |

The role matrix is internally consistent but product-thin: the only organization-level distinctions are membership administration, team/project creation and project editing. Task and ticket work is flat across roles, and no project-membership scoping exists. That may be a deliberate "everyone is an operator" decision; it is undocumented as such and conflicts with the persona expectations in `docs/PROJECT_OVERVIEW.md` ("Administrator … triage tickets"), where triage is not distinguished from member access.

### API permission differences

- Teams/projects: writes require admin; reads require membership (`apps/api/views.py:102-137`).
- Tasks/tickets: create, PATCH, transition, assign/comments require only membership — same as HTML.
- Memberships: read-only.
- Notifications: recipient-scoped.
- Organization list/detail: membership-scoped, never accepts an organization id in the body.

No API endpoint was found that accepts a foreign organization, project, team, category, or assignee without validation. The tenant model is consistent across browser and API.

---

## 9. Tenant isolation analysis

**Verdict: no cross-tenant exposure identified (Verified).**

| Entry point | Scoping mechanism | Assessment |
|---|---|---|
| Organization detail | `get_object_or_404(Organization, slug=..., is_active=True)` + active membership check | Correct |
| Organization list | `request.memberships` from middleware | Correct |
| Organization switch | Membership lookup keyed by slug + user | Correct |
| Teams list/detail | `filter(organization=request.organization)` / `get_object_or_404(..., organization=...)` | Correct |
| Team member forms | User queryset restricted to active organization members; `TeamMembership.clean` re-validates | Correct |
| Projects list/detail/update | Organization filter | Correct |
| Project team selection | Form queryset and `Project.clean`; API `validate_team` | Correct |
| Project member forms | Users restricted to active organization members | Correct |
| Tasks list/detail | `Task.objects.for_organization(request.organization)` | Correct |
| Task project/assignee | Form querysets and `Task.clean`; service re-checks assignee membership | Correct |
| Tickets list/detail | Organization filter | Correct |
| Ticket category/assignee | Form querysets, `Ticket.clean`, service check | Correct |
| Comments | Target organization compared in `add_comment` | Correct |
| Notification list/open/read | `recipient=request.user` | Correct |
| API organization resolution | Slug from URL + active membership (`IsOrganizationMember`) | Correct |
| API object lookups | Querysets filtered by `get_organization()`; foreign ids 404 | Correct |
| API writes | Serializer `validate_project`, `validate_team`, `validate_category`, `validate_assignee_id` plus service checks | Correct |
| Operational admin | Staff-only; aggregates are global by design (staff context) | Correct |
| Webhooks | Provider signature/secret; message id matched to delivery; destination validated | Correct (per Phase 2.1/2.2 code) |

Residual tenant-adjacent risks (not exposures):

- Removed members retain `TeamMembership`/`ProjectMembership` rows (F-05); they cannot authenticate into the organization, but the membership lists are inaccurate.
- `organization_detail` lists inactive memberships (including emails) to every member; this appears intentional (audit visibility), but it is a privacy trade-off worth documenting.
- Notifications store a `url` string written only by server code; `open_notification` redirects to it without validating that it is same-origin (F-02 context). No user-controlled value reaches it today, so this is defense-in-depth, not a verified vulnerability.

No Critical or High tenant-isolation finding exists.

---

## 10. Data integrity and domain rules

| Invariant | Where enforced | Bypass paths | Concurrency | Missing tests |
|---|---|---|---|---|
| One membership per (org, user) | DB unique constraint; `Invitation.accept` `get_or_create` under locks | Django admin can create duplicates? DB refuses | Row locks on invitation and account | Covered |
| At least one owner | `MembershipRoleForm.clean_role`; `remove_member` | Django admin role edits bypass; API has no role endpoints | Not locked across concurrent demotions (two owners demoting each other could theoretically race) | Covered for forms/services, not admin/race |
| Invitation single-use and expiring | `Invitation.accept` under `select_for_update`, `is_actionable`, email + verification check | Django admin can mark accepted | Correct | Covered |
| Invitation uniqueness | Partial unique constraint; service checks `pending()` | Expired invitations still count as pending → re-invite blocked (F-01) | Insert race caught by constraint (unhandled `IntegrityError` surfaces as 500) | Expiry/re-invite not tested |
| Team membership ⊆ organization membership | `TeamMembership.clean` | Django admin bypasses `full_clean`; removal from org leaves team rows | None | Team manager tests exist; stale-membership case untested |
| Team names unique per org | DB constraint + form check | Admin raises integrity error | — | Covered |
| Project team same organization | `Project.clean`, form queryset, API serializer | Django admin uses `full_clean` via ModelForm | — | Covered |
| Project membership | Form queryset only; no model `clean` | Django admin, direct ORM, future API | None | No removal/role-change tests |
| Task project/assignee same organization | `Task.clean`, form querysets, services, API validators | Direct ORM/admin | — | Covered |
| Task lifecycle | Transition table in service; timestamps | Direct ORM/admin edits; API PATCH status read-only; `task_update` excludes status | Row lock in `change_task_status` | Covered |
| Task assignment audit | `assign_task` writes activity + notification | `task_update` form and API PATCH assignee bypass it (F-03/F-15) | Service locks row | Assign endpoint tested; edit-form path not |
| Ticket numbering per org | Organization row lock + `Max(number)` + unique constraint | Direct ORM | Correct | Covered |
| Ticket lifecycle | Transition table; timestamps | Admin/ORM; `ticket_update` cannot change status but can change assignee | Row lock | Covered |
| Comment exactly one target | DB CHECK + `add_comment` | Admin respects DB constraint | — | Covered |
| Activity immutability | Admin add/change/delete refused | Direct ORM | — | Covered |
| Notification idempotency | Unique (notification, channel); `notify` bulk_create | Repeating a business event creates a new notification (intended) | Transactional with business op | Covered |
| Delivery transitions | Row lock in dispatcher; `schedule_retry`; webhook monotonic rank | Admin can edit deliveries (staff-trusted) | Correct | Covered |
| Provider timestamp provenance | `apply_delivery_status` + `_parse_timestamp` (Phase 2.2) | — | Row lock; deterministic | Covered (Phase 2.2 tests) |
| Webhook destination validation | `_destination_matches` in WhatsApp webhook | — | — | Covered |

Domain-level observations beyond the table:

- `create_organization` re-reads and locks the owner row, then `full_clean(exclude=["slug"])`, and derives a unique slug with a check-then-insert loop; a simultaneous same-name creation can still hit the unique constraint (uncaught → 500). Low likelihood, no test.
- `remove_member` does not revoke pending invitations for the address (documented debt) and does not cascade team/project memberships (F-05).
- `TicketFilterForm` and project list `status` filters ignore unknown values safely; task list reuses GET directly in pagination links (F-09).
- `ProjectMembership` has no `clean()` enforcing organization membership, unlike `TeamMembership`; today the only browser path scopes the form, and the API exposes no membership writes.

---

## 11. API consistency

Inventory (all under `/api/v1/`):

| Endpoint | Methods | Permission | Tenant scope | Validation | Pagination | Tests |
|---|---|---|---|---|---|---|
| `/organizations/` | GET | Auth | Membership | — | yes | yes |
| `/organizations/{slug}/` | GET | Auth | Membership | — | — | yes |
| `/organizations/{slug}/members/` | GET | Membership | Org | — | yes | indirect |
| `/organizations/{slug}/teams/` | GET, POST | Member / Admin | Org | Serializer + model | yes | permission only |
| `/organizations/{slug}/teams/{id}/` | GET, PUT, PATCH, DELETE | Member / Admin | Org | Serializer | — | no |
| `/organizations/{slug}/projects/` | GET, POST | Member / Admin | Org | `validate_team` | yes | yes |
| `/organizations/{slug}/projects/{id}/` | GET, PUT, PATCH, DELETE | Member / Admin | Org | `validate_team` | — | partial |
| `/organizations/{slug}/tasks/` | GET, POST | Member | Org | Project/assignee scoped | yes | yes |
| `/organizations/{slug}/tasks/{id}/` | GET, PATCH | Member | Org | Serializer; status read-only | — | partial |
| `…/tasks/{id}/comments/` | GET, POST | Member | Org | Body via `add_comment` | — | yes |
| `…/tasks/{id}/transition/` | POST | Member | Org | State machine | — | yes |
| `…/tasks/{id}/assign/` | POST | Member | Org | Service | — | yes |
| `/organizations/{slug}/tickets/` | GET, POST | Member | Org | Category scoped | yes | yes |
| `/organizations/{slug}/tickets/{id}/` | GET, PATCH | Member | Org | `validate_category`; status read-only | — | yes |
| `…/tickets/{id}/transition/` | POST | Member | Org | State machine | — | yes |
| `/notifications/`, `/{id}/`, `/{id}/read/` | GET, GET, POST | Self | Recipient | — | yes | yes |

Consistency findings:

1. **Assignment through PATCH bypasses the domain service** (F-15). `TaskSerializer` accepts `assignee_id`; `TaskViewSet` has no custom `update`, so no activity row and no notification are produced. The dedicated `/assign/` action does produce both.
2. **Team create response omits `member_count`** because the annotation is absent on a fresh instance and the read-only field is skipped (F-17, Strongly indicated from DRF field semantics).
3. **Ticket PATCH cannot change the assignee at all**, while the HTML edit form can — opposite inconsistency to tasks. There is no API assignment action for tickets.
4. **No ticket comment endpoint** (documented), no membership writes, no project-member writes, no team-member writes. These are documented omissions, not defects.
5. **API docs are stale**: examples use integer ids (`docs/API.md:103,112`) while all ids are UUID strings.
6. Error handling is consistent: serializer errors and domain `ValidationError` both return 400 with field keys; foreign ids 404; permission failures 403 (`apps/api/exceptions.py`).

---

## 12. Test coverage assessment

**Executed in this session against the audited tree:** `manage.py test tests --noinput` → **521 tests, OK** in 510.223 s on PostgreSQL 17. (Run before HEAD was created from the identical working-tree content; the commit contains exactly those files.)

Static inventory:

| Area | Modules | Quality notes |
|---|---|---|
| Auth, verification, reset, throttling | `test_accounts`, `test_email_verification`, `test_password_reset`, `test_auth_hardening`, `test_security` | Positive/negative paths, token reuse, throttle races |
| Organizations, invitations, roles, isolation | `test_organizations`, `test_organization_invariants`, `test_security_regressions` | Cross-tenant denial, last-owner, invitation expiry/wrong email |
| Teams/projects | `test_teams_projects`, `test_team_permissions` | Role matrix for team managers, foreign team rejection |
| Tasks/tickets | `test_tasks`, `test_tickets` | State machines, numbering, activity, notification side effects, pagination filters |
| Dashboard | `test_dashboard` | Every status, tenant isolation, ordering |
| Notifications/providers/webhooks | `test_notifications`, `test_channels`, `test_webpush`, `test_notification_sanitization` | Adapter outcomes, retries, signature rejection, sanitisation, receipt ordering, locking |
| API | `test_api` | Membership scoping, foreign 404, transitions, read-only fields |
| Admin/ops | `test_admin_ops`, `test_query_counts` | Staff-only, metrics, pagination, exact counts |
| Production/ops | `test_production_hardening`, `test_identifiers`, `test_homepage`, `test_smoke_pages` | Config fail-fast, UUIDv7, page rendering |

Notable gaps (each is a missing test, not proof of a broken feature):

- No test for expired invitation re-invite (F-01's bug is therefore unguarded).
- No test for editing a task/ticket's assignee through the edit form (which is why F-03/F-16 survived).
- No test for a task in an archived/completed project opening in the edit form (F-04).
- No test for cross-organization notification opening (F-02).
- No tests for project member removal/role change, team edit/delete, organization edit/revoke, or email change (features absent).
- No browser/end-to-end tests; templates are covered by rendering smoke tests only.
- Concurrency is tested for ticket numbering, throttling admission, invitation acceptance, notification dispatch and delivery receipts (Phase 2.2). Project/team membership writes have no concurrency tests.
- Query counts cover six list/dashboard views at fixed data sizes; detail pages and API are unguarded.
- `test_admin_ops` query counts depend on the effective log level (F-12).
- No load/performance measurement.

Test quality is above average for a project of this size: assertions check persisted state and side effects rather than only response codes, and cross-tenant cases are explicit.

---

## 13. Documentation reconciliation

| Document | Claim | Reality | Recommended update |
|---|---|---|---|
| `README.md:20` | "326 automated tests" | 521 | State the current count or link to the status table without a number |
| `docs/PROJECT_STATUS.md:31` | "498 tests, OK in 470.822 s" | 521 tests, 510.223 s (this machine) | Refresh after the next phase; avoid pinning duration |
| `docs/ROADMAP.md:29` | Phase 17 "170 tests" | Historical at Phase 17; suite now 521 | Mark as historical or drop the count |
| `docs/PROJECT_STATUS.md` header | Last updated 2026-11-16; current phase list stops at 20 | HEAD is 2026-11-17 and Phase 21 is this audit | Add Phase 21 and date |
| `docs/API.md:103,112` | Integer ids in curl and JSON examples | UUID strings | Replace examples with UUIDs |
| `docs/API.md` | Assignment documented only via `/assign/` | PATCH also changes assignee (F-15) | Document or remove the write path |
| `docs/API.md` | Team/Project DELETE listed | Browser has no delete; API deletes cascade | Clarify data-loss semantics |
| `docs/DEVELOPMENT_GUIDE.md` / CI claim | `ruff format --check .` passes | 2 files would be reformatted at HEAD (`tests/test_team_permissions.py:83`, `tests/test_tickets.py:234`) | Format those files or record the exception |
| `docs/PROJECT_STATUS.md` technical debt #5 | Preferences store "32 rows" | 9 event types × 4 channels = 36 rows | Correct the count or make rows sparse |
| `docs/NOTIFICATIONS.md` | Provider policy updated in Phase 2.2 | Matches code | — |
| `docs/ROADMAP.md` / `PROJECT_STATUS.md` | "Known bugs: none" | Findings F-01…F-04 are defects in user-visible workflows | Link this audit |
| `docs/SECURITY.md` | Role and tenancy description | Matches code; does not state that task/ticket work is flat across roles | Add the deliberate role policy or change it |

Documentation is otherwise strong: architecture, ADRs, runbooks, deployment, offline development and notification design are specific and consistent with the code.

---

## 14. Product completeness matrix

No percentage score is used; states describe verifiable product availability.

| # | Area | State | Evidence | Main gaps |
|---|---|---|---|---|
| 1 | Authentication and account management | Implemented and usable | `accounts` views/forms, tests | No email change, no account deletion, no session list |
| 2 | First-use onboarding | Implemented and usable | register → verify → login → organization list | SMTP failure invisible; expired invitation loop |
| 3 | Organization management | Implemented but UX incomplete | `organizations` views | No edit, no deactivate, no ownership transfer, no invite revoke |
| 4 | Membership and invitations | Partially implemented | services/models/views | Expired re-invite blocked; removal doesn't cascade; no revoke UI |
| 5 | Roles and permissions | Implemented and usable | permissions, tests | Flat work permissions undocumented; no custom roles |
| 6 | Team management | Implemented but UX incomplete | `teams` views | No edit/delete, no projects view, stale members after org removal |
| 7 | Project management | Implemented but UX incomplete | `projects` views | No member removal/role change, no pagination |
| 8 | Task management | Implemented and usable | `tasks` views/services | Edit-form service bypass, archived-project edit failure, no scoping by project membership |
| 9 | Help desk | Implemented but UX incomplete | `tickets` views/services | Category admin only, edit-form assignment bypass, no API comments |
| 10 | Dashboard | Implemented and usable | `dashboard/views.py`, tests | No organization-wide overdue section |
| 11 | Activity and comments | Implemented and usable | activity services, admin immutability test | Edits to tasks/tickets are not recorded as `updated` |
| 12 | In-app notifications | Implemented and usable | notification views/templates | Cross-org open dead end; preferences matrix noise |
| 13 | Web Push | Operationally unverified | webpush provider, service worker, 34+ tests | Real push round trip never observed |
| 14 | Telegram | Operationally unverified | provider, linking, webhook, fake transport tests | No live bot token / delivery |
| 15 | WhatsApp | Operationally unverified | Meta adapter, registry, receipts, 2.2 tests | No Meta account, approved template, or live delivery |
| 16 | REST API | Implemented and usable | viewsets/serializers/tests | Assignment bypass, stale docs, no token auth |
| 17 | Django Admin | Implemented and usable | per-app admin | Trusted-path bypasses of verification/invitation rules |
| 18 | Operational Admin | Implemented but UX incomplete | admin_ops, tests | Visual review never performed; requeue only via model admin |
| 19 | Deployment readiness | Backend only | deployment docs, production settings, CI | No real host, TLS, SMTP, proxy, or production restore exercised |
| 20 | Backup and recovery | Operationally unverified | scripts, runbook, local rehearsal recorded | Only local single-database rehearsal; no off-host restore |

---

## 15. Findings register (summary)

Full details, evidence and remediation live in `PRODUCT_FINDINGS.md`.

| ID | Priority | Category | Summary |
|---|---|---|---|
| F-01 | P1 | Workflow / data | Expired invitation blocks re-inviting the same address |
| F-02 | P1 | Workflow / UX | Cross-organization notification links return 404 |
| F-03 | P1 | Integrity | Task/ticket edit forms change assignment without activity or notification |
| F-04 | P1 | Workflow | Tasks in completed/archived projects cannot be edited |
| F-05 | P2 | Integrity | Removed members stay in team/project membership lists |
| F-06 | P2 | Product gap | No organization edit/deactivate/transfer |
| F-07 | P2 | Product gap | No invitation revoke; `revoked_at` unused |
| F-08 | P2 | UX | Adding an existing project member silently ignores the chosen role |
| F-09 | P2 | UX | Task pagination links do not URL-encode filters |
| F-10 | P2 | Documentation | Test counts, phase status, API examples and formatting snapshot are stale |
| F-11 | P2 | UX | Preferences matrix includes an inert `channel.test` event; row count documented wrongly |
| F-12 | P2 | Test reliability | Admin query-count tests fail when `DJANGO_LOG_LEVEL=DEBUG` |
| F-13 | P2 | UX | Destructive actions have no confirmation step |
| F-14 | P2 | UX | Projects/teams/organizations/members lack pagination and search |
| F-15 | P2 | Integrity | API PATCH changes assignee without activity/notification |
| F-16 | P2 | Authorization clarity | Any member can edit/assign/transition any task/ticket; undocumented policy |
| F-17 | P3 | API | Team creation response omits `member_count` |
| F-18 | P3 | UX | No styled 404/500 templates |
| F-19 | P2 | Product gap | No email-change capability despite verification-reset machinery |
| F-20 | P3 | Product gap | No organization-wide overdue/attention view for admins |
| F-21 | P2 | Test coverage | No browser/E2E or detail-page query-count coverage |
| F-22 | P3 | Product gap | Ticket categories only via Django admin |
| F-23 | P3 | UX | Project detail "New task" does not preselect the project |
| F-24 | P2 | Quality gate | Two files fail `ruff format --check` at HEAD |
| F-25 | P3 | Operations | Provider integrations unverified live (documented, still a product risk) |
| F-26 | P3 | Integrity | Membership-change notification type defined but never emitted |
| F-27 | P3 | UX | No sorting controls on any list |
| F-28 | P3 | Security hardening | `open_notification` redirects to a stored URL without same-origin check |

---

## 16. Risk summary

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Audit trail gaps when assignments are edited through forms/API | High (any user can do it) | Medium | Route both through services (PR-004) |
| Users cannot administer their workspace (rename org, revoke invite, remove project member) | High | Medium | Complete admin workflows (PR-002/003/005) |
| Expired invitation prevents onboarding a colleague | Medium | High support burden | Treat expired invitations as non-blocking (PR-002) |
| Notification click fails for another organization | Medium in multi-org users | Medium | Switch organization from the notification target (PR-006) |
| Documentation misleads operators about test counts, formatting and API ids | Certain | Low–Medium | Documentation reconciliation (PR-010) |
| Query-count CI false failures with DEBUG logging | Medium locally, low in CI | Low | Isolate logging or use `django.template` logger override (PR-009) |
| Live provider failure modes unknown | High | Medium | Staged live validation (PR-007) |
| No E2E tests; UI regressions only caught by smoke rendering | Medium | Medium | Add browser-level acceptance tests (PR-008) |

No Critical security risk was verified. The application's tenant isolation and authentication posture are its strongest parts.

---

## 17. Prioritized development recommendations

Detailed scoping, acceptance criteria and dependencies are in `PRODUCT_ROADMAP.md`.

**P0 (do first):** none — no verified security or data-loss blocker. The P1 items are the practical blockers to calling the product complete.

**P1**
1. PR-001 — Fix expired-invitation re-invite (F-01).
2. PR-002 — Notification navigation across organizations (F-02).
3. PR-003 — Route all task/ticket assignment and edit writes through services (F-03, F-15, F-16).
4. PR-004 — Allow editing tasks in closed projects (F-04).

**P2**
5. PR-005 — Complete organization administration: edit, revoke invitation, ownership transfer (F-06, F-07, F-19).
6. PR-006 — Complete team/project administration: edit/delete team, project member removal and role change (F-05, F-08).
7. PR-007 — UX consistency pass: confirmations, pagination/search, encoded links, labels, empty states (F-09, F-13, F-14, F-18, F-23, F-27).
8. PR-008 — Documentation reconciliation (F-10, F-11, F-24, F-26).
9. PR-009 — Test infrastructure: log-level independence, detail/API query guards, browser acceptance tests (F-12, F-21).

**P3**
10. PR-010 — Ticket category management in-product and API polish (F-17, F-22).
11. PR-011 — Live provider validation (F-25).
12. PR-012 — Operational polish: metadata refresh, redirect hardening, notifications for membership changes (F-28, F-26).

---

## 18. Verification limitations

- No browser was used. Responsive, contrast, keyboard and visual findings are source-level only. The admin ops pages have never been visually reviewed (as the project's own status says).
- No live Meta/Telegram/push delivery was attempted; provider findings remain automated-test evidence.
- The 521-test result was produced earlier in this session on the exact tree content that became HEAD `a2080f8`; the suite was **not** re-run after the audit began. No migrations or database writes were performed during the audit.
- Line references are approximate where a function spans many lines; file paths and symbol names are exact.
- The `member_count` omission on team creation (F-17) is derived from DRF field semantics, not from an executed request; it is labelled Strongly indicated.
- No external penetration testing, load testing, or accessibility tooling was run.

### Commands actually executed during the audit

```text
git rev-parse --show-toplevel; git branch --show-current; git status --short --branch
git log -1 --format="%H%n%h%n%cs%n%s"; git diff --stat; git diff --cached --stat
git ls-files --others --exclude-standard; git status --porcelain=v1; git remote -v
ls / find / grep / wc over apps, templates, docs, tests, config, static, .github
manage.py check                                   -> System check identified no issues (0 silenced)
manage.py makemigrations --check --dry-run        -> No changes detected
ruff format --check .                             -> 2 files would be reformatted, 207 already formatted
ruff check . --select E9,F63,F7,F82               -> All checks passed
git status --short --branch                       -> ## master...origin/master (clean)
```

### Tests executed

`manage.py test tests --noinput` — 521 tests, OK, 510.223 s (executed earlier this session on the audited content; the tree was unchanged afterwards and is now committed as HEAD).

---

## 19. Final conclusions

DeskFlow's engineering foundation is stronger than its product surface. Multi-tenancy, authentication, role enforcement, state machines, notification reliability and provider abstractions are implemented deliberately and covered by meaningful tests. The application can be used today for its core loop: verify an account, create an organization, invite colleagues, run projects and tasks, operate a help desk, and receive in-app notifications.

It cannot yet be handed to a non-technical organization owner without caveats: they cannot rename their organization, revoke a mistaken invitation, remove a project member, manage ticket categories, or change their email address; an expired invitation can prevent re-inviting a colleague; and assignment edits can escape the audit trail. Multi-organization users will hit a dead end when opening a notification from a non-active organization. Documentation overstates the currency of its test counts and formatting snapshot.

The correct next phase is therefore **completion and consolidation**, not expansion: close the P1 workflow defects, finish the administrative surfaces, unify write paths through services, and reconcile the documentation. The architecture does not need new infrastructure to support any of this.

**Audit artifacts:** this file, `PRODUCT_ROADMAP.md`, `PRODUCT_FINDINGS.md`. No application source, template, migration, dependency, or configuration file was modified; no commit was created; nothing was pushed.
