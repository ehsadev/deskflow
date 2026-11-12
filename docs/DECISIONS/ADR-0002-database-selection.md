# ADR-0002 — PostgreSQL as the only database

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 01

## Context

DeskFlow enforces multi-tenant isolation, has sequential per-organization
numbering, and needs reliable locking for concurrent writes. A database must be
chosen before the first migration, because constraints and locking behaviour are
part of the design, not an afterthought.

## Options considered

1. **SQLite for development, PostgreSQL in production.** Zero infrastructure
   locally, but partial indexes, `SELECT … FOR UPDATE`, `JSONB`, and CHECK
   constraint behaviour differ. Bugs found only in production.
2. **MySQL/MariaDB.** Viable, but weaker partial-index support and less
   expressive constraint handling for the conditional-uniqueness rules used by
   invitations.
3. **PostgreSQL everywhere, via Docker.** Same engine in development, tests, and
   production.

## Decision

Option 3. PostgreSQL 17 runs in a container during development and is the only
supported database. Tests run against PostgreSQL, never SQLite.

## Reasons

- **Conditional unique constraints** (`unique_pending_invitation_per_email`)
  need partial indexes.
- **`SELECT … FOR UPDATE`** is required for per-organization ticket numbering and
  for invitation acceptance. SQLite has no row locking.
- **`JSONB`** stores activity metadata without a schema migration per field.
- **CHECK constraints** let status, role, and priority vocabularies be enforced
  in the database, so bad data cannot be written by any code path, including the
  admin.

## Consequences

- Contributors must run Docker. This is documented in `DEVELOPMENT_GUIDE.md`.
- The test suite is slower than SQLite (114 tests ≈ 90 s), an accepted trade for
  fidelity.
- Port 5432 was already occupied on the development machine, so the container
  publishes on **5433**. `DATABASE_URL` and `POSTGRES_HOST_PORT` must change
  together.
