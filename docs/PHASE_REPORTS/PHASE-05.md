# PHASE 05 — Projects

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

A container for tasks that belongs unambiguously to one organization, with a
lifecycle and membership of its own.

## Implemented

- `Project` — organization, name (unique per organization), description, status
  (`planned`, `active`, `on_hold`, `completed`, `archived`), optional team, start
  and due dates, `created_by`, `members` through `ProjectMembership`.
- `ProjectMembership` — project, user, `lead`/`member`.
- `Project.clean()` — the team must belong to the same organization; `due_date`
  may not precede `start_date`.
- Views: list (annotated task counts, status filter), create (admin),
  detail (recent tasks, members), update (admin), add member.
- `ProjectForm` — team choices restricted to the organization; duplicate-name
  check.
- Index `(organization, status)`.

## Database changes

`projects.0001_initial`: two tables, three constraints, one index. The `members`
M2M uses an explicit through model so membership can carry a role.

## Verification (actual output)

`tests/test_teams_projects.py` — `ProjectTests`:

- a project whose team belongs to another organization is rejected by `full_clean()`
- `due_date` before `start_date` is rejected
- a `member` cannot create a project (**403**, no row)
- list annotations report `task_count=1`, `open_task_count=1` for a project with
  one open task

`tests/test_smoke_pages.py` renders the project list, detail, create, and edit
pages (200).

## Security considerations

- Creation and editing require `admin`; the form itself is also organization-scoped
  so a crafted POST cannot reference a foreign team.
- `detail` and `update` use `organization=request.organization`, so a foreign id
  returns 404.

## Limitations

- Project membership does not grant any permission beyond being listed; task
  access is organization-wide. This is a deliberate simplification and should be
  revisited if per-project confidentiality is ever required.
- No archival automation.

## Decisions

Status is a free choice on the form (not a state machine) because project status
is descriptive, unlike task and ticket status which drive workflows.

## Next phase

06 — Tasks.
