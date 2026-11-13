# PHASE 09 — Dashboard and reporting

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Answer "what needs my attention" and "how loaded is the organization" without
loading tables into Python.

## Implemented

- `apps/dashboard/views.py` — one view, `organization_required`.
- Personal figures: open tasks assigned to me, overdue tasks, tickets assigned to
  me, my open requests.
- Organization figures: open tasks (todo/in progress/blocked/in review), open
  tickets (open/in progress/waiting).
- Task status distribution via `values("status").annotate(Count("id"))`.
- Recent activity (12 rows, `select_related("actor")`).
- Bounded lists: up to 10 overdue tasks, 10 of my tasks, 10 of my tickets, all
  with `select_related` and slices.
- Template shows stat cards, two tables, distribution, activity timeline, and an
  overdue panel.

## Query strategy

Every figure is a `count()` over an indexed, organization-scoped filter. Lists
are sliced with `select_related` so no N+1 occurs on rendering. The page's query
count is therefore constant in data volume — though **not asserted by a test**,
which is logged as technical debt.

## Verification (actual output)

- `tests/test_smoke_pages.py` renders `/dashboard/` for a user with an
  organization, a project, a task, and a ticket: **200**
- `tests/test_organizations.py::MiddlewareTests` asserts the dashboard is the
  landing page after login and that a user with no membership is redirected to
  the organization list (see the correction note in PHASE-03)
- `/dashboard/` as an anonymous visitor returns **302** to
  `/accounts/login/?next=/dashboard/` (verified with `curl` against Uvicorn)

## Security considerations

- No cross-tenant data: every queryset starts from `request.organization`.
- No personal data beyond the caller's own assignments.

## Limitations

- No date-range filtering, export, or charts.
- No organization-wide admin dashboard beyond the counts shown.
- Query count not yet guarded by `assertNumQueries`.

## Decisions

Aggregate in the database rather than in Python; slice lists instead of paginating
inside a dashboard, because a dashboard is a summary, not a browsing surface.

## Next phase

10 — Notification core.
