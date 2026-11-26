# DeskFlow documentation

This directory is the project's memory. A new session should be able to continue
work from these documents plus the repository, without any prior conversation.

## Read in this order

1. [`PROJECT_STATUS.md`](PROJECT_STATUS.md) — what exists right now, verified.
2. [`ROADMAP.md`](ROADMAP.md) — what is planned and what is deliberately deferred.
3. [`ARCHITECTURE.md`](ARCHITECTURE.md) — module boundaries and the rules that keep them.
4. [`DATABASE_DESIGN.md`](DATABASE_DESIGN.md) — the schema and its constraints.
5. [`SECURITY.md`](SECURITY.md) — the authorization model, which is the most
   important thing not to break.

Then, depending on the task: `SYSTEM_DESIGN.md` for workflow detail,
`NOTIFICATIONS.md` before touching delivery, `API.md` before changing endpoints,
`DEVELOPMENT_GUIDE.md` / `RUNBOOKS/` for environment work,
`OFFLINE_DEVELOPMENT.md` when there is no network.

## Conventions

- **Status vocabulary** (used everywhere): `NOT_STARTED`, `IN_PROGRESS`,
  `IMPLEMENTED`, `TESTED`, `COMPLETED`, `BLOCKED`, `DEFERRED`.
  `COMPLETED` requires passing verification, not just written code.
- **Phase reports** are written after the implementation, from real command
  output. They never contain expected results presented as actual ones.
- **ADRs** record decisions that would be expensive to reverse. Trivial choices
  do not get one.

## Document index

| File | Contents |
|---|---|
| `PROJECT_OVERVIEW.md` | Product scope, personas, capabilities |
| `ARCHITECTURE.md` | Modular monolith, app responsibilities, layering |
| `SYSTEM_DESIGN.md` | Request lifecycle, tenancy, task/ticket workflows, notifications |
| `DATABASE_DESIGN.md` | Tables, keys, constraints, indexes, denormalization rationale |
| `SECURITY.md` | Authentication, roles, isolation, threat notes |
| `DEVELOPMENT_GUIDE.md` | Setup, commands, testing, code conventions |
| `DEPLOYMENT.md` | Production checklist and configuration |
| `OFFLINE_DEVELOPMENT.md` | Wheel/Docker caches, backup/restore, recovery |
| `API.md` | Endpoints, auth, errors, versioning |
| `NOTIFICATIONS.md` | Channels, outbox, dispatcher, provider contract |
| `ROADMAP.md` | Phase plan and completion ledger |
| `PROJECT_STATUS.md` | Single source of truth for progress |
| `CHANGELOG.md` | Notable changes per version |
| `DECISIONS/` | ADR-0001 … ADR-0006 |
| `PHASE_REPORTS/` | One report per completed phase |
| `RUNBOOKS/` | Operational procedures |
| `RUNBOOKS/PHASE6_SHADOW_OBSERVATION.md` | Preparing, running and evidencing a Phase 6 Shadow Mode observation cycle |
