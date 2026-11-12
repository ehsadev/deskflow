# PHASE 07 — Comments and activity history

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

An audit trail that answers "who did what, when, and to which object", plus
comments that appear in it.

## Implemented

- `Activity` — organization, actor (SET_NULL), verb (enum), human-readable
  summary, optional task/ticket/project, `metadata` JSONB; indexes on
  `(organization, -created_at)` and per target.
- `Comment` — organization, author, body, **exactly one** of task/ticket,
  enforced by `comment_has_exactly_one_target`; `comment_body_not_empty`.
- `activity/services.py` — `record_activity()` and `add_comment()`
  (transactional; validates body and target; records activity; triggers
  notification of interested parties).
- Admin: `Activity` is registered read-only (`has_add_permission` and
  `has_change_permission` return False).

## Why not signals or a history library

Documented in ADR-0005. In short: signals cannot identify the actor, bulk
operations bypass them, and a field-level history package adds a dependency and a
table per model without solving attribution.

## Database changes

`activity.0001_initial`: two tables, three constraints, five indexes.

## Verification (actual output)

- `tests/test_tasks.py`: empty body raises `ValidationError`; a valid comment
  persists and produces a `commented` activity row
- `tests/test_tickets.py`: ticket creation produces a `created` activity row
- `tests/test_smoke_pages.py`: task and ticket detail pages render the comment
  list, form, and activity timeline
- API: `POST /tasks/{id}/comments/` returns 201 and the comment appears in a
  subsequent `GET`

## Security considerations

- Comments are only created through services, which are reached only after the
  organization-scoped object lookup.
- Comment bodies are escaped by the template layer (`linebreaksbr` after
  autoescape); no `|safe` is used on user content.
- The activity admin cannot be used to fabricate entries.

## Limitations

- Activity rows are never pruned or archived.
- No edit/delete for comments; no threading or mentions.
- Ticket comments have a model and UI but no REST endpoint yet (documented in
  `API.md`).

## Decisions

Explicit nullable FKs instead of `GenericForeignKey`, so the database enforces
integrity and the XOR rule.

## Next phase

08 — Internal help desk.
