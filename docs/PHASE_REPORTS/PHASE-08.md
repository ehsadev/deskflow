# PHASE 08 — Internal help desk and tickets

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Internal support requests with human-friendly per-organization numbering and a
lifecycle that cannot skip states.

## Implemented

- `TicketCategory` — organization-scoped, unique name per organization.
- `Ticket` — organization, `number`, subject, description, category, status,
  priority, requester, assignee, `resolved_at`, `closed_at`.
- Numbering: `create_ticket()` locks the **organization row** with
  `select_for_update`, reads `MAX(number)`, inserts `max + 1`, all in one
  transaction. Unique `(organization, number)` is the backstop.
- `transitions.py`:

```
OPEN → IN_PROGRESS, WAITING_ON_REQUESTER, RESOLVED, CLOSED
IN_PROGRESS → WAITING_ON_REQUESTER, RESOLVED, CLOSED
WAITING_ON_REQUESTER → IN_PROGRESS, RESOLVED
RESOLVED → CLOSED, OPEN
CLOSED → OPEN
```

- `change_ticket_status()` sets `resolved_at`/`closed_at` appropriately and clears
  both on reopen; records activity; notifies requester and assignee.
- Views: list (search, status, priority, scope), create, detail, edit, transition,
  assign, comment.

## Why lock the organization

Numbering is per tenant, so the counter's natural home is the tenant. Locking the
organization row serializes only ticket creation within that tenant — different
organizations proceed in parallel — and needs no extra table. Reading `MAX` under
the lock makes the unique constraint unreachable in normal operation.

## Database changes

`tickets.0001_initial`: two tables, four constraints, three indexes.

## Verification (actual output)

`tests/test_tickets.py` (12 tests) — all passing:

- numbers start at 1 and increment; numbering is **per organization** (two
  organizations both start at 1)
- resolving sets `resolved_at`; closing sets `closed_at`; reopening clears both
- `WAITING_ON_REQUESTER → CLOSED` is refused
- `CLOSED` can only reopen
- a non-member assignee raises `ValidationError`
- foreign ticket detail **404**, absent from list
- creation writes a `created` activity row
- creating through the view sets requester and `OPEN`; empty subject is refused

`tests/test_api.py` confirms numbering through the API comes from the service
(1, 2 for successive creations) and that `status`/`requester` are read-only.

## Security considerations

- Every query is organization-scoped; foreign ids 404.
- The requester is always the authenticated caller (never client-supplied).
- `number` is read-only everywhere.

## Limitations

- Numbering gaps are possible if a transaction rolls back after computing the
  number; numbers are unique, not gapless. Acceptable for support references.
- No SLA timers, escalation, or canned responses.
- Categories are managed via the admin only; no UI for category management.

## Next phase

09 — Dashboard and reporting.
