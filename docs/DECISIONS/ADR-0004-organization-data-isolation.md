# ADR-0004 — Organization-level isolation via membership, session, and scoped lookups

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 03

## Context

Multiple organizations share one database. A leak between tenants is the most
serious failure this product can have, and it must be prevented structurally,
not by remembering to add `WHERE` clauses.

## Problem

How is "which organization is this request acting in" determined, and how is it
enforced for every read and write?

## Options considered

1. **Schema per tenant.** Strong isolation, but migrations run N times, and
   cross-tenant reporting or a shared user becomes awkward. Too heavy for this
   scale.
2. **Row-level security in PostgreSQL.** Very strong, but requires setting a
   session variable per request and complicates the ORM, admin, and tests.
3. **Organization id on every row, resolved per request, filtered in every
   queryset.** Standard Django multi-tenant approach.
4. **Filter only through relationships** (e.g. `Task.objects.filter(project__organization=…)`).

## Decision

Option 3, with four reinforcing mechanisms:

1. **`organization` column on `Task` and `Ticket`**, denormalized from the
   parent, so isolation is a single indexed predicate that cannot be
   short-circuited by a wrong join.
2. **`CurrentOrganizationMiddleware`** resolves the active organization from the
   session id, re-validated against the user's active memberships on every
   request. A forged or stale session value is discarded.
3. **Object lookups always include the organization**
   (`get_object_or_404(Model, pk=…, organization=request.organization)`), so a
   foreign id returns 404 rather than revealing existence.
4. **Role checks** (`role_required`) gate administrative actions, and services
   re-validate cross-table facts (assignee must be a member, team must belong to
   the organization).

## Why not option 4 alone

Relying on relationship traversal makes every query a place where a mistake can
leak data, and it prevents composite indexes on `(organization, status)`.
Denormalization plus a model-level `clean()` keeps the redundant column honest
while making the security-critical filter trivial to audit.

## Consequences

- One extra column on two tables, kept consistent at the single write path
  (`create_task`, `create_ticket`).
- Tests explicitly assert 404 / list-absence for foreign objects, and 403 for
  foreign role actions (`tests/test_organizations.py`, `tests/test_tasks.py`,
  `tests/test_tickets.py`, `tests/test_api.py`).
- A user may belong to many organizations; switching is an explicit POST that
  re-checks membership.
- PostgreSQL RLS remains an option to layer on later without changing the schema.
