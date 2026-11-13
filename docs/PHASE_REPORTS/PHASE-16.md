# PHASE 16 — Custom Django administration

**Status:** `COMPLETED`
**Date:** 2026-11-13
**Previous state:** `IN_PROGRESS` — model administration existed; the operational
dashboard, reports, and help pages did not.

## Objective

Make the admin usable for operational work: finding a record, seeing its
relationships, understanding the health of the platform at a glance, and not
accidentally corrupting history.

## What already existed (kept, not rebuilt)

| Model | Administration |
|---|---|
| `User` | Re-declared fieldsets/add form for the email-based model; filters on staff/superuser/active; read-only `date_joined`, `last_login` |
| `Organization` | Slug prepopulation, search, membership inline |
| `Membership` | Role/active filters, autocomplete user and organization |
| `Invitation` | Token and timestamps read-only, `invited_by` excluded (it is not editable meaningfully) |
| `Team` / `TeamMembership` | Inline members, role filters |
| `Project` / `ProjectMembership` | Status filters, inline members |
| `Task` | Status/priority filters, `date_hierarchy`, `list_select_related`, autocomplete, `completed_at` read-only |
| `Ticket` / `TicketCategory` | Number and timestamps read-only, status filters, autocomplete |
| `Activity` | Read-only: add and change refused |
| `Notification` | Delivery inline (read-only children), event/read filters |
| `NotificationDelivery` | Channel/status filters for diagnosing delivery |
| `NotificationPreference`, `PushSubscription`, `TelegramLink`, `WhatsAppLink` | Filters and search; used to activate integrations |

## What this phase added

All pages live under `/admin/ops/` and are reached from the navigation bar each
one renders. The URL include is placed **before** `admin.site.urls` in
`config/urls.py`, so `/admin/ops/...` resolves to these views and every other
`/admin/` path still belongs to Django's admin site unchanged.

### A. Operational overview — `/admin/ops/`

Seven headline figures (users, organizations, open tasks, overdue tasks, open
tickets, unread notifications, failed deliveries), three status breakdowns
(projects, tasks, tickets), and the ten most recent activity entries.

Every breakdown lists **all** declared statuses, including those with no rows, so
an empty status is visible as zero rather than silently absent.

### B. Reports

| Page | Contents |
|---|---|
| `/admin/ops/reports/tasks/` | Tasks per status, plus workload per assignee (total, open, overdue). Filters: organization, status |
| `/admin/ops/reports/tickets/` | Tickets per status, plus unresolved tickets per organization with unassigned count and oldest open date. Filter: organization |
| `/admin/ops/reports/notifications/` | Channel × status delivery matrix, plus the delivery records with attempts, next attempt, and last error. Filters: channel, status |

Both workload-style tables are paginated (20 assignees, 25 organizations, 25
delivery records). The filters are `django.forms.Form` subclasses in
`apps/dashboard/admin_forms.py`: three reports with a handful of choices did not
justify a filtering dependency, and a form already provides validation and
repopulation from the query string.

### C. Help pages

`/admin/ops/help/` plus four topic pages: users and organizations, tasks and
tickets, notification delivery troubleshooting, and operational precautions.
Plain templates extending Django's admin chrome. **No embedded video**: nothing
in the requirements established a need for it, and it would add media handling to
the admin for no verified benefit. It remains not built, deliberately.

## Where the code lives

`apps/dashboard/admin_views.py`, `admin_urls.py`, and `admin_forms.py`, with
templates under `templates/admin/ops/`. No new app: the reporting domain already
owns platform aggregates, and "apps are domains, not pages". The views reuse
`OPEN_TASK_STATUSES` / `CLOSED_TASK_STATUSES` from `apps.tasks.models` and the
ticket sets from `apps.dashboard.views`, so the admin cannot hold a third opinion
about what "open" means.

## Architectural decisions

- **Django's permission model, not a parallel one.** Every view uses
  `staff_member_required`, so anonymous and non-staff users are redirected to the
  admin login exactly as they would be for any admin page, and an inactive staff
  account is refused. No custom `is_superuser` checks were introduced: there are
  no superuser-only operations here because there are no write operations.
- **Read-only by construction.** Every view is decorated `require_GET`, so a
  `POST` returns `405` before any handler runs. There is no state-changing
  operation to protect with CSRF, and none was added.
- **The activity ledger is now immutable, not merely uneditable.** Phase 16
  previously refused add and change; `has_delete_permission` now also returns
  `False`, because deleting an audit row is editing it with fewer steps. This is
  the only change to a pre-existing admin registration.
- **Aggregates, not loops.** Each table is one grouped query; each summary card is
  one `aggregate()` of conditional counts rendered as `COUNT(...) FILTER (...)`;
  the delivery matrix is one grouped query pivoted in Python; the only
  `select_related` is on the paginated delivery list, which is bounded by the page
  size.
- **`admin.site.each_context()` was deliberately not used.** It builds the full
  admin app list for the sidebar, which costs a permission query per installed
  app. These pages need the site title, site header, and `has_permission`, which
  are passed explicitly, so page cost does not depend on the number of apps.
- **Labels and empty rows are computed in Python.** Templates render values;
  they do not decide that `cancelled` should appear with zero.
- **Platform-wide by design, staff-only in practice.** Admin is a global surface:
  these pages aggregate across tenants rather than scoping to one. Their
  protection is staff access. The help pages state this explicitly, including
  that report contents are still personal data.

## Tests

`tests/test_admin_ops.py` — 35 tests:

| Group | What it asserts |
|---|---|
| Access (7) | Anonymous → admin login with `next`; authenticated non-staff → admin login; inactive staff refused; staff gets `200` on all nine pages; `POST` → `405` on all nine; unknown help slug → `404`; `/admin/` and `/admin/login/` still resolve to Django's admin |
| Overview metrics (9) | Users total/active/staff; organizations; tasks total/open/unassigned/overdue with backlog counted as open; tickets total/open/unassigned; notifications unread; delivery sent/failed/skipped/pending/due; all seven task statuses with exact counts; project and ticket breakdowns; rendered figures and admin chrome; recent activity capped at 10 |
| Task report (5) | Scope across tenants; organization filter isolates a tenant; status filter narrows the workload; overdue column ignores closed work; invalid filters fall back to the unfiltered scope |
| Ticket report (3) | Every status counted; per-organization unresolved backlog with unassigned and oldest; organization filter returns one row |
| Delivery report (4) | Matrix pivoted per channel; channel filter; status filter; recipient reachable via `select_related` |
| Empty database (2) | All nine pages render with zero rows, zero totals, and status rows still present; empty states rendered |
| Pagination (2) | 28 failed deliveries → 2 pages with 3 on page 2; page 99 clamps to the last page; 28 organizations → 2 pages |
| Read-only admin (2) | Activity add → `403`; change → `200` read-only but `POST` → `403`; delete → `403`; record unchanged; permission methods return `False` |
| Query counts (2) | Exact counts for five views at the fixture size and again after adding 36 tasks, 12 members, 30 tickets, 60 deliveries |

No existing test was weakened or removed.

## Query counts (measured, exact)

`assertNumQueries` assertions, not estimates. Four queries are paid by every
request before any view runs: session lookup, user lookup, the organization
middleware's membership resolution, and the unread-notification context
processor. Django's admin pages pay their own equivalent, so this is the same
baseline the tenant views were measured against in Phase 17.

| View | Queries | Composition |
|---|---|---|
| `admin_ops:overview` | **14** | 4 base + 6 `aggregate()` cards + 3 status breakdowns + 1 recent activity |
| `admin_ops:task_report` | **8** | 4 base + 1 organization choices + 1 status breakdown + 1 paginator count + 1 workload page |
| `admin_ops:ticket_report` | **8** | 4 base + 1 organization choices + 1 status breakdown + 1 paginator count + 1 page of organizations |
| `admin_ops:delivery_report` | **7** | 4 base + 1 matrix + 1 paginator count + 1 page of deliveries |
| `admin_ops:help_index` | **4** | 4 base; the view itself touches no database |

Adding 36 tasks, 12 members, 30 tickets, and 60 deliveries leaves every count
unchanged, which is the anti-N+1 assertion. Nothing here was `EXPLAIN`-analysed:
the aggregates are the same `COUNT(...) FILTER (...)` shapes already measured in
Phase 17 against `task_org_status_idx`.

## Verification

```
manage.py check                              → System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run   → No changes detected
manage.py test tests.test_admin_ops          → 35 tests, OK
manage.py test tests                         → 205 tests, OK
ruff format --check .                        → 173 files already formatted
ruff check .                                 → 124 findings (unchanged from before this phase)
```

`ruff check` is reported as it stands. The 124 findings are pre-existing Ruff
defaults with no configuration file; this phase added two files' worth of rules
compliance and removed the one unused import and one unused `noqa` it introduced,
so the count is exactly what it was before. Nothing was suppressed.

## Limitations

- **The pages have been rendered, not clicked through.** The 35 tests exercise
  them through Django's test client, including the admin chrome, but no human has
  opened `/admin/ops/` in a browser. Layout and the small amount of custom CSS are
  therefore unverified visually.
- **No charts.** Tables only. A charting dependency was not justified.
- **The organization filter is a full dropdown.** At hundreds of organizations
  this stays reasonable; at tens of thousands it would need an autocomplete
  widget. No measurement was taken at that size.
- **Reports are platform-wide.** They do not scope by the requester's own
  organization, because staff accounts need not belong to one. Access control is
  staff-only; per-tenant reports remain a tenant-page concern.
- **No export.** CSV/Excel output was not requested and adds a download surface
  (content type, filename, formula injection) that would need its own tests.
- **No admin change audit.** `django_admin_log` records what the admin does; these
  read-only pages deliberately write nothing to it.
- **Bulk actions remain Django's defaults** (mostly delete), which is conservative
  but still not a considered workflow.

## Next phase

18 — production readiness (settings and checklist exist; never deployed).
