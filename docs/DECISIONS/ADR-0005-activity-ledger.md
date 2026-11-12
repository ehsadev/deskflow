# ADR-0005 — Explicit activity recording instead of signals

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 07

## Context

Users need an audit trail: who changed what, when, and on which object. Comments
also need to appear in that trail.

## Options considered

1. **Django signals (`post_save`, `pre_save`).** No call-site changes; but the
   actor is not available, bulk operations fire inconsistently, `update()` and
   `bulk_create()` bypass them, and debugging means chasing an invisible graph.
2. **`django-simple-history`.** Complete field-level history, but adds a
   dependency, a table per tracked model, and still does not capture *who* did it
   without extra plumbing.
3. **Explicit calls from services.** Every state change goes through a service,
   which calls `record_activity()` with the actor and a human-readable summary.
4. **Database triggers.** Strongest guarantee, but the logic leaves Python,
   becomes hard to test, and cannot express intent.

## Decision

Option 3. `record_activity(actor=…, verb=…, summary=…, task=/ticket=/project=…)`
is called by `create_task`, `change_task_status`, `assign_task`, `add_comment`,
`create_ticket`, and `change_ticket_status`.

## Why

- The actor is a first-class argument, which signals cannot supply.
- The summary is written for humans ("Alice moved 'Fix login' from To do to In
  progress"), and structured data goes into `metadata` JSONB for later analysis.
- Activity is written inside the same transaction as the change, so the trail
  cannot disagree with the state.
- The ledger is append-only in practice: the admin disables add and change.

## Consequences

- **Every new mutation must call the service.** Setting `task.status` directly
  would skip the trail — which is why status is excluded from forms and read-only
  in the API, and why `change_task_status` is the only writer.
- Bulk operations would need an explicit loop or a batched recorder; none exist
  today.
- `Activity` rows grow without pruning. Not an issue at current scale; if it
  becomes one, archive old rows rather than deleting them silently.
- Comments use explicit nullable FKs (`task` XOR `ticket`) rather than a
  `GenericForeignKey`, so referential integrity and indexing stay in the
  database and a CHECK constraint enforces the XOR.
