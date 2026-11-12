# ADR-0001 — Modular monolith with domain apps

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 00

## Context

DeskFlow spans several related capabilities (identity, tenancy, teams, projects,
tasks, help desk, notifications, API). The initial repository was empty, so the
overall shape had to be chosen before any code was written.

## Problem

How should the system be split so that it stays maintainable as features grow,
without paying for distributed-systems complexity?

## Options considered

1. **Single Django app with everything in it.** Fastest to start, but models,
   views, and templates for eight domains would share one namespace and one
   `models.py`. Test files and imports degrade quickly.
2. **Microservices per domain.** Independent scaling and deployment; also
   requires service discovery, network failure handling, distributed
   transactions across tenants, and significantly more operational work than the
   team has.
3. **Modular monolith — one deployment, domain-focused apps.** One database, one
   process, but clean module boundaries and per-domain tests.

## Decision

Option 3. One Django project; apps split by domain; strict rules about what each
app may import.

## Consequences

**Positive**

- One deployable unit, one migration stream, one transaction boundary. Tenant
  consistency (membership + organization + task) is enforced by the database.
- Boundaries are cheap to enforce with review and imports, and cheap to change.
- Testing is straightforward: `manage.py test tests`.

**Negative / accepted costs**

- All domains scale together; a hot endpoint cannot be scaled independently.
- Discipline is required: nothing mechanically prevents an app from importing
  another's models. The dependency rules in `ARCHITECTURE.md` are enforced by
  review, not by tooling (no import linter yet).

## Follow-up

If a future requirement genuinely needs asynchronous fan-out or independent
scaling, extract that boundary with a new ADR rather than pre-emptively.
