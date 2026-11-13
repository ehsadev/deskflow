# PHASE 17 — Advanced testing and performance

**Status:** `COMPLETED`
**Date:** 2026-11-13
**Previous state:** `IN_PROGRESS` — a suite existed, but performance claims were
structural and unmeasured.

## Objective

Measure the database behaviour that matters, lock it down so it cannot regress
silently, and optimize only what the measurements actually demonstrate.

## Method

A throwaway harness (deleted afterwards) built a representative organization and
counted queries per view with `CaptureQueriesContext`, at two data volumes, then
dumped the SQL and ran `EXPLAIN (ANALYZE, BUFFERS)` on each primary statement.
Only after the numbers were in hand were assertions written.

Every count below is an **exact measured value** against PostgreSQL 17, not a
round number chosen to leave slack.

## Query counts

All views sit behind `organization_required`, so each request also pays for
session lookup, user lookup, and the middleware's membership resolution — three
queries that no view optimization can remove.

| View | Before | After | Composition after |
|---|---|---|---|
| `dashboard:index` | **15** | **11** | 3 auth/middleware + 1 unread-notification (context processor) + 2 aggregates + 1 status breakdown + 4 row queries |
| `tasks:list` | 7 | 7 | 3 auth/middleware + COUNT + page + filter-form project choices + 1 |
| `projects:list` | 5 | 5 | 3 auth/middleware + annotated list + 1 |
| `tickets:list` | 6 | 6 | 3 auth/middleware + COUNT + page + 1 |
| `teams:list` | 5 | 5 | 3 auth/middleware + annotated list + 1 |
| `notifications:list` | 6 | 6 | 3 auth/middleware + COUNT + page + 1 |

### What changed (and why)

The dashboard issued **six separate `COUNT(*)` queries** — three over tasks, three
over tickets — one round trip per figure. Six counts on two tables is the same
shape as an N+1, just at statement level, so it was consolidated into one
`aggregate()` per model. Django renders each filtered `Count` as
`COUNT(...) FILTER (WHERE ...)`, so PostgreSQL computes all three figures in a
single scan:

```sql
SELECT COUNT("tasks_task"."id") FILTER (WHERE assignee_id = … AND NOT (status IN …)),
       COUNT("tasks_task"."id") FILTER (WHERE assignee_id = … AND due_date < …),
       COUNT("tasks_task"."id") FILTER (WHERE status IN (…))
FROM "tasks_task" WHERE organization_id = …
```

Result: **dashboard 15 → 11 queries**, with identical context values (the
existing dashboard and smoke tests verify the rendered figures).

Nothing else was touched. The other five views were already constant-cost, and
inventing optimizations there would have been unmeasured churn.

## Evidence that the cost is constant

The same six views were measured at two very different sizes:

| Data set | Tasks | Projects | Tickets | Teams | Notifications |
|---|---|---|---|---|---|
| Small | 4 | 2 | 5 | 2 | 5 |
| Large | 40 | 5 | 25 | 5 | 30 |

Every view returned **identical query counts** in both, so cost does not grow
with the number of listed rows — the property an N+1 regression destroys.

Three further shapes are covered because they are the usual places a hidden
query appears:

- **Empty organization.** Django's `Paginator` runs the `COUNT`, and when it is
  zero it returns an empty page *without* executing the row query — so paginated
  tenant views cost exactly one query less (`tasks:list` 7 → 6, `tickets:list`
  6 → 5). Unpaginated views and the dashboard are unchanged.
- **Page 2.** Costs the same as page 1: pagination is a `LIMIT`/`OFFSET`, not a
  second pass over already-rendered rows.
- **A busy neighbouring tenant.** A user in a 1-task organization pays 7 queries
  for `tasks:list` even though another tenant holds 24 tasks, and sees none of
  them.

One asymmetry is intentional and now documented by a test: `notifications:list`
does **not** drop to 5 on an empty organization, because notifications are scoped
to the recipient rather than to a tenant. Switching organizations does not empty
a user's inbox.

## PostgreSQL execution plans

Captured with `EXPLAIN (ANALYZE, BUFFERS)` on the 40-task / 25-ticket data set.

**Dashboard task aggregate** — `Aggregate` over `Index Scan using
task_org_status_idx`, `Index Cond: organization_id = 1`, 40 rows, 2 shared
buffers, 0.049 ms execution. The composite `(organization, status)` index is
doing the work.

**Dashboard ticket aggregate** — `Aggregate` over `Index Scan using
tickets_ticket_organization_id_…`, 25 rows, 2 buffers, 0.042 ms.

**Status breakdown** — `GroupAggregate` fed directly by `task_org_status_idx`
with `Group Key: status`: the index already supplies the required ordering, so
there is no explicit sort step.

**Task list** — `Limit → Sort (quicksort, 45 kB) → Nested Loop Left Join` chain
(the `select_related` joins), returning 25 of 40 rows across 242 shared buffers.
The sort is over the whole tenant's rows.

**Ticket list** — same shape: `Limit → Sort (quicksort, 34 kB) → Nested Loop`,
25 rows, 76 shared buffers.

### What the plans say about indexes

- The `(organization, status)` index is genuinely used by the aggregates and by
  the grouped breakdown — confirmed, not assumed from its existence.
- There is **no** `(organization, created_at DESC)` index, so the list pages sort
  the tenant's rows in memory before applying `LIMIT`. At 40 rows this is
  invisible (quicksort over 45 kB, sub-millisecond). It is the first thing to
  revisit if a tenant grows into the tens of thousands of rows — and it should be
  revisited *with* a measurement at that size, not added pre-emptively.

## Tests added

`tests/test_query_counts.py` — 6 tests, all exact-count assertions:

1. Small organization: all six views at their measured counts.
2. Large organization: the same counts (the anti-N+1 assertion).
3. Empty organization: the paginator behaviour above.
4. Page 2: same cost as page 1.
5. Cross-tenant: a foreign tenant's rows are absent and do not change the cost.
6. Cross-tenant switch: the same holds from the other side.

These are deliberately brittle in the useful direction: a single extra query
fails a test with the exact SQL printed, so adding one becomes a decision that
updates a documented number rather than a silent regression.

## Existing suite review

| Concern | Coverage |
|---|---|
| Organization isolation | Task/ticket detail, lists, status changes, API detail and permissions — each asserts 404/403 rather than data |
| Permission boundaries | Role checks on invites, project/team creation, role changes |
| Invalid state transitions | At service, view, and API layers |
| Empty and large result sets | Empty: added here. Large: 40 tasks / 24-task neighbour |
| Pagination | Added here (page 2 cost); existing API tests cover page shape |
| Notification delivery | Fakes for success, transient failure, retry exhaustion, permanent failure, provider exceptions |
| Query regressions | Added here |

No existing assertion was weakened.

### Behavioural coverage added after this phase

Query counts prove a page is cheap; they say nothing about whether its figures
are right. That distinction is not academic: the organization-wide open-task
count introduced in this phase used a hand-written status list that omitted
`backlog` (every other definition — `TaskQuerySet.open()`, the transition
constant — excludes only `done` and `cancelled`). The page stayed fast and
started under-counting by every backlog task.

Fixed in the follow-up commit `fix(dashboard): include backlog tasks in open
counts`:

- `OPEN_TASK_STATUSES` / `CLOSED_TASK_STATUSES` now live in `apps.tasks.models`
  and are shared by the queryset, the lifecycle constant, and the dashboard, so a
  third copy cannot drift from them.
- `tests/test_dashboard.py` asserts rendered values rather than SQL shape: all
  five open statuses count toward the organization total, `done` and `cancelled`
  do not, the personal count applies the same rule, unassigned work counts for
  the organization but not for a person, and another tenant's open tasks are
  excluded.

Query counts were unaffected by the fix — the same two aggregate statements, with
one status added to a `WHERE` clause.

## Verification

```
manage.py check                              → System check identified no issues (0 silenced).
manage.py makemigrations --check --dry-run   → No changes detected
manage.py test tests                         → 170 tests, OK
ruff format --check .                        → 169 files already formatted
ruff check .                                 → 124 findings (pre-existing, see below)
```

`ruff check` is reported honestly rather than silenced: with no configuration
file, Ruff applies its defaults to a codebase that predates them. The findings are
**124** — dominated by `RUF012` (78, mutable class attributes without
`ClassVar`), then `UP037` (20, quoted annotations that `from __future__ import
annotations` makes redundant), `RUF100` (11, unused `noqa`), plus a handful of
`F401`/`I001`/`BLE001`/`SIM`. None are correctness defects. Fixing them is a
separate, reviewable change with an agreed rule set; suppressing them would hide
real ones later.

## Limitations (not measured, not claimed)

- **No load testing.** No concurrency, no sustained traffic, no latency
  percentiles. Query *counts* are measured; wall-clock behaviour under load is
  not.
- **Small data only.** 40 tasks and 25 tickets is enough to expose N+1 and to
  observe plans, but it is not production scale. The planner may choose
  different strategies at 10⁵ rows.
- **Detail pages, API endpoints, and the dispatcher are not count-guarded.**
  Only the six list/dashboard views are locked down.
- **`EXPLAIN` was run on a test database inside a transaction**, so statistics
  are those of freshly inserted rows without an `ANALYZE` on the tables.
- **No timing assertions**: CI timing is environment-dependent and would be a
  flaky test, not a measurement.

## Next phase

18 — Production readiness (settings and checklist exist; never deployed). Phase
16 (custom admin pages) remains in progress.
