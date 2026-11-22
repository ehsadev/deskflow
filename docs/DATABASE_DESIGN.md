# Database design

PostgreSQL 17 is the only supported database. Migrations are authoritative; this
document explains intent and the constraints that carry invariants into the
database rather than leaving them to application code.

## Entity map

```
accounts_user
   │ 1                                    
   ├──< organizations_membership >── organizations_organization
   │                                        │ 1
   │                                        ├──< teams_team >── teams_teammembership
   │                                        ├──< projects_project >── projects_projectmembership
   │                                        │        │ 1
   │                                        │        └──< tasks_task
   │                                        ├──< tickets_ticketcategory
   │                                        ├──< tickets_ticket
   │                                        ├──< activity_activity
   │                                        ├──< activity_comment
   │                                        ├──< notifications_notification
   │                                        └──< organizations_invitation
   │
   ├──< notifications_notificationdelivery (via notification)
   ├──< notifications_notificationpreference
   ├──< notifications_pushsubscription
   ├── notifications_telegramlink (1:1)
   └── notifications_whatsapplink (1:1)
```

## Tables

### `accounts_user`
Custom user model, present before the first migration (ADR-0003).

| Column | Notes |
|---|---|
| `email` | `unique`, `db_index`, normalised to lowercase in `save()` and the manager |
| `full_name` | optional display name |
| `is_active`, `is_staff`, `is_superuser`, `date_joined` | standard |
| `password`, `last_login` | from `AbstractBaseUser` |

`USERNAME_FIELD = "email"`. No username column exists.

### `organizations_organization`
`name`, `slug` (unique, generated from name with collision suffixing),
`description`, `is_active`, `created_by`.
Constraint: `organization_name_not_empty`.

### `organizations_membership`
`organization`, `user`, `role`, `is_active`.
- `unique_membership_per_organization (organization, user)`
- `membership_role_valid` — CHECK against the three role values
- index `membership_user_active_idx (user, is_active)`

Membership is deactivated rather than deleted when someone leaves, so their
history keeps its attribution.

### `organizations_invitation`
`organization`, `email`, `role`, `token` (UUID, unique), `invited_by`,
`expires_at`, `accepted_at`, `revoked_at`.
- `unique_pending_invitation_per_email` — **partial** unique on
  `(organization, email)` where `accepted_at IS NULL AND revoked_at IS NULL`
- `invitation_role_valid`

### `teams_team` / `teams_teammembership`
- `unique_team_name_per_organization (organization, name)`
- `unique_team_membership (team, user)`, `team_membership_role_valid`
- `TeamMembership.clean()` asserts the user is an active member of the team's
  organization (cross-table, so it cannot be a CHECK constraint).

### `projects_project` / `projects_projectmembership` / `projects_projectteam`
Status check, `unique_project_name_per_organization`, index
`project_org_status_idx (organization, status)`. `clean()` enforces that `team`
belongs to the same organization and that `due_date >= start_date`.
`ProjectTeam` is the durable many-to-many team relationship:
`unique_project_team (project, team)` and index
`projectteam_team_idx (team, project)`. `ProjectTeam.clean()` and
`connect_team_to_project()` refuse a cross-organization pair (it spans two
tables, so it cannot be a `CHECK`). `Project.save()` mirrors the compatibility
column `Project.team` into a link, and `disconnect_team_from_project()` refuses
to remove a link that a task of the project still uses.

### `tasks_task`
Denormalizes `organization` (see below). `team` is the single responsible team
(`PROTECT`, nullable only for rows that pre-date Phase 4), indexed
`(team, status)`. Constraints: `task_status_valid`, `task_priority_valid`,
`task_title_not_empty`. Indexes: `(organization, status)`, `(project, status)`,
`(assignee, status)`, `(due_date)`.

`clean()` enforces project/organization agreement and a team from the same
organization that is connected to the project. A new task must name a team; a
legacy `NULL` stays until the reconciliation workflow assigns one. Assignee
eligibility is **not** a row invariant: it is time-dependent and checked by the
operations that introduce an assignment (`apps/tasks/services.py`, the task form,
the API serializer and the admin form), so a person who leaves a team keeps the
tasks they already hold (migration plan §6.10).

`tasks_taskteambackfilllog` (`task_id`, `team_id`, unique `task_id`) records the
rows `tasks/0003` assigned, so its reverse can undo only what it created. It is
dropped with the compatibility window in Phase 8.

### `activity_activity` / `activity_comment`
`Activity`: `organization`, `actor` (SET_NULL), `verb`, `summary`, optional
`task`/`ticket`/`project`, `metadata` JSONB. Indexes on
`(organization, -created_at)` and per-target `(-created_at)`.

`Comment`: `organization`, `author`, `body`, `task` XOR `ticket` — enforced by
`comment_has_exactly_one_target`; `comment_body_not_empty`.

### `tickets_ticket` / `tickets_ticketcategory`
- `unique_ticket_number_per_org (organization, number)`
- `ticket_number_positive`, `ticket_status_valid`, `ticket_priority_valid`
- indexes `(organization, status)`, `(assignee, status)`, `(requester)`

### Notification tables
- `notifications_notification`: recipient, actor, organization, event_type,
  title, body, url, is_read, read_at, optional task/ticket;
  index `notif_recipient_read_idx (recipient, is_read, -created_at)`.
- `notifications_notificationdelivery`: channel, status, attempts,
  max_attempts, last_error, next_attempt_at, sent_at;
  `unique_delivery_per_notification_channel` is the idempotency key;
  index `delivery_due_idx (status, next_attempt_at)`.
- `notifications_notificationpreference`: unique
  `(user, channel, event_type)`.
- `pushsubscription.endpoint` unique; `telegram_link.chat_id` unique;
  `whatsapp_link.phone_number` unique.

## Denormalization: `organization` on Task and Ticket

Every task has `organization` even though `project.organization` exists. Why:

1. Isolation filters stay single-column (`WHERE organization_id = %s`) and cannot
   be defeated by a wrong project join.
2. Composite indexes `(organization, status)` cover the dashboard and list
   queries without a join.
3. `clean()` keeps the redundant column honest at the model layer, and the only
   write path (`create_task`) sets both from the same request context.

The cost is a small amount of duplication; the benefit is that the most
security-critical predicate in the system is trivially auditable.

## Migration policy

- One initial migration per app, generated from the models and reviewed.
- A custom user model was in place before the first `migrate` (ADR-0003), which
  avoids the expensive swap-after-the-fact migration.
- Constraint and index names are explicit so future `AlterField` operations do
  not produce unpredictable names. Index names are kept under PostgreSQL's
  30-character identifier limit (`models.E034` catches violations early).
- Never edit an applied migration; add a new one.

## Verification

```bash
manage.py makemigrations --check --dry-run   # must report "No changes detected"
manage.py migrate
docker exec deskflow-db psql -U deskflow -d deskflow -c '\dt'
```

`schema` was applied on 2026-11-12 to PostgreSQL 17; all 12 domain tables plus
Django's own tables exist.
