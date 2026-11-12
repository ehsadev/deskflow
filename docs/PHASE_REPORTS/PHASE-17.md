# PHASE 17 — Advanced testing and performance

**Status:** `IN_PROGRESS`
**Date:** 2026-11-12
**Commits:** `73318a9` (suite), `f557e9a` (code under test)

## Objective

Prove the behaviour that matters — especially isolation and lifecycle rules —
and identify the performance work still outstanding.

## Test suite

114 tests, all passing, run against **PostgreSQL** (no SQLite fallback, so
constraints, partial indexes, and row locks behave as in production).

| Module | Tests | Focus |
|---|---|---|
| `test_accounts.py` | 18 | user model, authentication, registration, profile, health check |
| `test_organizations.py` | 23 | roles, creation, access, invitations, removal, middleware |
| `test_teams_projects.py` | 9 | team membership validation, project rules, admin-only creation, annotations |
| `test_tasks.py` | 20 | transition table, services, isolation, queries |
| `test_tickets.py` | 12 | numbering, lifecycle, isolation, views |
| `test_notifications.py` | 19 | creation, channel resolution, dispatcher, access |
| `test_api.py` | 17 | auth, tenancy, transitions, comments, numbering, scoping |
| `test_smoke_pages.py` | 4 | every primary template renders |

## Coverage of the risky areas

- **Cross-organization access**: asserted for task detail, task status change,
  ticket detail, lists, API detail, and API permissions — each expects 404/403
  rather than data.
- **Invalid transitions**: asserted at the service, the view, and the API.
- **Concurrency-sensitive paths**: numbering and invitation acceptance are
  exercised functionally; the row-lock behaviour itself is reasoned about, not
  load-tested.
- **External failures**: fake providers cover success, transient failure, retry
  exhaustion, permanent failure, and exceptions.

## Failures found and fixed during this phase

All three were **test defects**, not application defects, and were fixed in the
tests rather than by weakening assertions:

1. Two invitation tests created the user before the invitation, so the service
   correctly added them directly and returned a `Membership`; the tests then
   called `accept()` on it. Fixed by creating the invitation first and asserting
   the outcome.
2. `test_ticket_creates_activity_entry` referenced `self.ticket` in a class whose
   fixture is `self.ticket_a`.

Plus one expectation bug: the smoke test demanded 200 for `/`, which is designed
to redirect. The test now asserts the redirect explicitly.

Earlier, `models.E034` (index name over 30 characters) was caught by
`manage.py check` and fixed before migrations were generated.

## Performance work done

- `select_related` on task, ticket, membership, project, and delivery lists.
- `Count` annotations for project and team lists instead of per-row queries.
- Database-side aggregation on the dashboard.
- Pagination on every collection (25 UI, 20 API).
- Composite indexes matching the actual filters: `(organization, status)`,
  `(assignee, status)`, `(status, next_attempt_at)`, `(recipient, is_read, -created_at)`.

## Performance work NOT done

- **No measurement.** No load test, no timing, no `assertNumQueries`. Claims
  about efficiency here are structural, not measured.
- No `EXPLAIN ANALYZE` review.
- No profiling of the activity or notification tables under growth.

## Known debt carried forward

Password reset, API rate limiting, query-count assertions, admin custom pages,
offline bundle generation, and `.gitattributes` hygiene — all recorded in
`PROJECT_STATUS.md`.

## Next phase

18 — Production readiness (documented; deployment not performed).
