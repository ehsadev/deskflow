# PHASE 00 — Repository audit and planning

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `ffd4689` (planning documents; implementation commit `f557e9a`)

## Objective

Establish what already existed before writing any code, and decide the shape of
the project from evidence rather than assumption.

## Audit findings

| Check | Command | Result |
|---|---|---|
| Contents | `ls -la`, `find` | Only `.freebuff/` (tooling metadata: `project-id`, `.gitignore`). Zero `.py`, zero `.md`. |
| Git | `git status` | `fatal: not a git repository (or any of the parent directories)` — no parent repo either |
| Python | `python --version` | 3.13.7, a **uv-managed** interpreter (project policy forbids uv) |
| System Pythons | `py -0p` | 3.13 (system) and 3.15 also available |
| Packages | `pip list` | No Django/psycopg/DRF installed |
| Docker CLI / Compose | `docker --version` | 29.9.3 / v5.7.0 installed |
| Docker daemon | `docker info` | **Not running** — Docker Desktop was closed |
| PostgreSQL client | `psql --version` | **Not found** on PATH |
| Port 5432 | `netstat` | Later found occupied by an unrelated PostgreSQL |
| Git identity | `git config --get user.name` | Configured (`EhsanSaberi`) |

**Conclusion:** greenfield repository. The provided project brief described an
*intended* product; there was no implementation, so no existing work could
conflict with it.

## Scope of this phase

Planning artefacts only — no application code.

## Deliverables

- `docs/PROJECT_OVERVIEW.md` — product scope.
- `docs/ARCHITECTURE.md` — modular monolith, app responsibilities, dependency rules.
- `docs/ROADMAP.md` — 21 phases with statuses.
- `docs/PROJECT_STATUS.md` — initial state.
- `docs/DECISIONS/ADR-0001`, `ADR-0002`, `ADR-0003` — architecture, database, user model.
- This report.

## Decisions taken

1. **Modular monolith** over microservices (ADR-0001).
2. **PostgreSQL only**, including for tests; no SQLite fallback (ADR-0002).
3. **Custom email user model before the first migration** (ADR-0003).
4. **Dependency order** for later phases: identity → tenancy → teams → projects →
   tasks/activity → tickets → notifications → interfaces.
5. **Do not use uv**, despite the default `python` being uv-managed: the venv is
   created from the system Python 3.13.

## Risks identified

| Risk | Mitigation |
|---|---|
| Docker daemon down | Start Docker Desktop before Phase 01 |
| Port 5432 occupied | Publish PostgreSQL on 5433 |
| Custom user model ordering | Implement it in Phase 02 before any data exists |
| No `psql` client | Route all DB tooling through `docker compose exec` |

## Verification

No tests existed to run. The findings above are the output of the commands
listed, not assumptions.

## Next phase

01 — Project foundation: settings, environment, Compose, ASGI, logging.
