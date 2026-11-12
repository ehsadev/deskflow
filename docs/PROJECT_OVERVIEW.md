# Project overview

## What DeskFlow is

DeskFlow is a web application that gives one organization a single place to run
its internal operations: who is on which team, what projects are underway, who
is doing which task, and what internal requests are waiting for help.

It combines three normally separate tools — lightweight project management, a
team directory, and an internal help desk — because the same people, the same
permissions, and the same activity history apply to all three.

## Who uses it

| Persona | Needs |
|---|---|
| Organization owner | Control membership and roles; see everything |
| Administrator | Manage teams, projects, members; triage tickets |
| Member | Work assigned tasks, open tickets, comment, follow activity |

## Capabilities

### Organizations and identity
Organizations are the tenancy boundary. A user may belong to several
organizations and switches between them; every query, page, and API response is
scoped to the active organization. Roles are `owner`, `admin`, and `member`,
ranked so authorization reads as "at least admin".

Members are added directly (existing accounts) or invited by email through a
single-use, expiring token tied to the invited address.

### Teams and projects
Teams group organization members and carry an optional team-level role. Projects
belong to one organization and may be associated with a team; they track status,
dates, and members.

### Tasks
Tasks belong to a project and therefore to an organization. They have a status,
priority, assignee, due date, and an explicit lifecycle. Status changes are
validated against a transition table and recorded in the activity ledger.

### Activity and comments
Every meaningful change writes an `Activity` row: who, what, when, and a
reference to the task, project, or ticket. Comments attach to exactly one target
and are validated by a database constraint.

### Internal help desk
Tickets are numbered sequentially per organization (`#1`, `#2`, …), carry a
category, priority, requester, assignee, and a validated lifecycle from open to
resolved or closed. Comments and activity work the same way as on tasks.

### Dashboards
The dashboard answers "what needs my attention" (assigned open tasks, overdue
items, assigned tickets) and "how loaded is the organization", using aggregate
queries rather than loading rows into Python.

### Notifications
A notification is a durable record addressed to one person. Delivery to a
channel is a separate row with its own status and retry bookkeeping, so an
external outage never affects business data. Channels: in-app, Web Push,
Telegram, WhatsApp.

### API and administration
A versioned REST API exposes the same resources with the same permission rules.
The Django admin is customized for operational work.

## Explicit non-goals

- Not a multi-tenant SaaS with self-service billing; there is no payment code.
- Not real-time collaborative editing; there are no WebSockets.
- Not a file/document manager; there are no uploads yet.
- No Celery/Redis, no microservices, no event streaming — nothing that the
  current requirements do not justify.
