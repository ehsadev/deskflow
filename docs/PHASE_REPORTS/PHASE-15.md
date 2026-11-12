# PHASE 15 — Django REST Framework API

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

A versioned API that is never a weaker door than the HTML application.

## Implemented

- `apps/api/` — serializers, viewsets, permissions, pagination, exception
  handler, URL routing. No models live here.
- Base path `/api/v1/`.
- `OrganizationScopedViewSet` resolves the organization from `org_slug` in the
  path and exposes `get_organization()`; `request.membership` is attached by the
  permission class so views cannot bypass it.
- Permissions: `IsOrganizationMember`, `IsOrganizationAdmin` (for writes on teams
  and projects), `IsRecipient` (notifications).
- Endpoints: organizations (read-only, membership-scoped), members (read-only),
  teams, projects, tasks, task comments, task transition, task assign, tickets,
  ticket transition, notifications and mark-read.
- Writes go through the same services as the web UI:
  - task creation → `create_task()` (activity + notifications)
  - ticket creation → `create_ticket()` (**locking numbering**, not `MAX+1` inline)
  - transitions → the state machines
- `status`, `number`, `requester`, `completed_at` are read-only.
- Pagination 20/100; `page_size` query parameter.
- `api_exception_handler` converts Django `ValidationError` / `PermissionDenied`
  into DRF-shaped responses so clients see one error format.

## A bug fixed during implementation

The first draft of `TicketViewSet.perform_create` computed the next number with
an unlocked `MAX(number)` query — a race that the web path had already solved.
It was replaced with `create_ticket()`, which locks the organization row. The API
now cannot produce duplicate ticket numbers under concurrency. Likewise, task
creation was moved from `serializer.save()` to `create_task()` so API-created
tasks also produce activity and notifications.

## Verification (actual output)

`tests/test_api.py` (17 tests) — all passing:

- anonymous → 401/403; non-member of an existing org → **403**; unknown slug → **404**
- organization list contains only the caller's memberships
- API task creation produces a `created` activity row
- a foreign project in the payload → **400** with a `project` error
- transition endpoint rejects `BACKLOG → DONE` (**400**) and accepts `→ TODO` (200)
- a foreign task id returns **404**
- comments: POST 201, GET returns one
- ticket numbers 1 then 2 from the service; `status`/`requester` read-only
- notifications are recipient-scoped (1 vs 0)
- a team `member` can GET teams but gets **403** on POST

Live check against Uvicorn:

```
$ curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8010/api/v1/organizations/
403
```

## Security considerations

- Tenant comes from the URL slug, verified against membership — never from a
  client-supplied id.
- Two users' data cannot mix: every queryset filters by the resolved organization.
- Notifications: object-level permission returns 404 for a foreign id.
- Session authentication means CSRF applies to unsafe methods, which is correct
  for a same-origin client.

## Limitations

- No token/JWT authentication, so third-party clients cannot authenticate.
- No OpenAPI schema or generated docs (documented by hand in `API.md`).
- No API rate limiting.
- Task/ticket DELETE is not exposed.
- No ticket comment endpoint yet.

## Decisions

Explicit URL routing rather than a nested router: the organization segment is a
security boundary, and making it explicit keeps that visible in `urls.py`.

## Next phase

16 — Custom administration.
