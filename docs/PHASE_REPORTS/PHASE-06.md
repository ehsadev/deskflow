# PHASE 06 — Task management

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Tasks that behave predictably: enforced lifecycle, safe assignment, efficient
listing, and no path that bypasses the rules.

## Implemented

- `Task` — denormalized `organization`, `project`, title, description, status,
  priority, assignee, `created_by`, due date, `completed_at`; four indexes,
  three CHECK constraints.
- `transitions.py` — the state machine as data:

```
BACKLOG → TODO, CANCELLED
TODO → IN_PROGRESS, BLOCKED, CANCELLED
IN_PROGRESS → IN_REVIEW, BLOCKED, DONE, CANCELLED
BLOCKED → TODO, IN_PROGRESS, CANCELLED
IN_REVIEW → IN_PROGRESS, DONE
DONE → IN_PROGRESS
CANCELLED → TODO
```

- `services.py` — `create_task`, `change_task_status`, `assign_task`, each in a
  transaction, each locking the row with `select_for_update`, each recording
  activity and emitting notifications.
- `TaskQuerySet` — `for_organization`, `open`, `with_relations`, `visible_to`.
- Views — list with search/status/priority/assignee/project filters and
  pagination, create, detail (transitions, assign, comments, activity), edit.
- `TaskForm` deliberately **excludes status**; it changes only through the
  transition action, which is also read-only in the API.

## Database changes

`tasks.0001_initial`: table, three CHECK constraints, four indexes.

## Verification (actual output)

`tests/test_tasks.py` (20 tests) — all passing:

- `DONE` can only reopen to `IN_PROGRESS`; `BACKLOG → DONE` is refused;
  same-status is a no-op; unknown status has no transitions
- creation writes a `created` activity row
- completing sets `completed_at`; reopening clears it
- an invalid transition raises and leaves the row unchanged
- assigning a non-member or using a foreign project raises `ValidationError`
- assignment records activity and notifies the assignee
- empty comment body refused; comment creates activity
- isolation: foreign task detail **404**, absent from list, status change **404**
- invalid transition via the view shows an error and does not change state
- `open()` excludes done/cancelled; `is_overdue` respects terminal states

## Security considerations

- `_get_task` always filters by `request.organization`, so a guessed id from
  another tenant returns 404.
- Assignee must be an active member of the organization (model `clean()` plus
  form queryset).
- Status cannot be set from a form field, so the state machine cannot be skipped.

## Limitations

- `TaskViewSet` exposes no delete; tasks are cancelled, not removed. The web UI
  likewise offers no deletion.
- No bulk operations (which would need a batched activity recorder — see ADR-0005).
- No optimistic concurrency token; concurrent edits resolve last-write-wins.

## Decisions

ADR-0005 (explicit activity instead of signals) and the transition table as data.
Status excluded from forms is the structural guarantee that the table is used.

## Next phase

07 — Comments and activity history.
