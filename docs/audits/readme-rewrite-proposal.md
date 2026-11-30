# README Improvement Proposal — DeskFlow

> **Status:** proposal for review. This is **not** the live `README.md`. It is a complete, drop-in replacement draft built only from verified repository facts (source, settings, URLs, workflow, dependency files). It adds the sections the current README lacks and states status honestly. Apply it only after review, and only after the stale-check-name and licensing items in `docs/audits/public-repository-audit.md` are resolved.

---

## Proposed `README.md`

````markdown
# DeskFlow

DeskFlow is a modular team-workflow and internal help-desk platform built as a single
Django + PostgreSQL application. Organizations get one tenant-isolated workspace for
teams, projects, tasks, internal support tickets, an activity ledger, dashboards, and
multi-channel notifications — with server-side authorization enforced on every request.

It is a **modular monolith**: one deployment, one database, and clear domain boundaries.
Business rules live in transactional services, and access decisions are resolved centrally
rather than in templates or ad-hoc view code.

---

## Project status

DeskFlow is an **actively developed internal application**, not a finished, hosted product.

| Area | State |
|---|---|
| Core domains (auth, organizations, teams, projects, tasks, tickets, activity, dashboard) | Implemented and covered by an automated test suite |
| Versioned REST API (`/api/v1/`) | Implemented (session-authenticated) |
| Notifications (in-app, email, Web Push, Telegram, WhatsApp) | Implemented; live external delivery **not verified in an operational environment** |
| Access-control migration | Phases 1–5 complete; Phase 6 implemented but **not yet observed in Shadow Mode**; enforcement **not approved** |
| Build attestation (ADR-0007) | **Accepted architecture only** — no manifest, signature, verifier, or trust policy exists |
| Branch protection / signed commits | **Not configured** |
| Real-time/WebSocket, file attachments, Celery job queue | **Not implemented** |

The default rollout is deliberately conservative: `ACCESS_CONTROL_MODE=legacy` and
`EXTERNAL_MEMBERSHIP_ROLLOUT=disabled`. Shadow Mode observation and enforcement have not
been approved. Treat "implemented" as "present in code and tested locally", not
"production-proven".

---

## Features

- Email-based authentication with case-insensitive lookup and email verification.
- Organizations with owner/admin/member roles, invitations, and membership lifecycle.
- Teams scoped by organization membership.
- Projects with status, team assignment, and membership tracking.
- A seven-state task lifecycle (`backlog → todo → in_progress → blocked / in_review → done / cancelled`) with priorities and assignees.
- Internal help-desk tickets with sequential per-organization numbering.
- Activity ledger and task comments (explicitly recorded, not signal-based).
- Read-only dashboards with per-user and per-organization aggregates.
- In-app notifications plus optional email (SMTP), Web Push, Telegram, and WhatsApp channels, delivered from a durable database outbox.
- Versioned REST API over the same authorization model as the HTML views.
- Database-backed login throttling (per email+IP pair and per IP).
- UUIDv7 primary keys on first-party models.

---

## Technology stack

| Component | Version | Notes |
|---|---|---|
| Python | 3.13 | CI uses 3.13 |
| Django | 6.1.3 | |
| Django REST Framework | 3.18.3 | JSON renderer in production |
| psycopg | 3.3.9 (`[binary]`) | PostgreSQL driver |
| django-environ | 0.14.0 | 12-factor configuration |
| Uvicorn | 0.54.0 | ASGI server |
| PostgreSQL | 17 | `postgres:17-alpine` via Docker Compose |
| Ruff | 0.17.5 (dev) | Formatting and lint |

Dependencies are fully pinned in `requirements/base.txt` (runtime) and
`requirements/dev.txt` (adds Ruff, includes `base.txt`).

---

## Architecture overview

```
config/                 project configuration only (settings, URLs, ASGI/WSGI)
apps/
  core/                 shared base model, HTTP helpers, health probes, landing page
  accounts/             User, authentication backend, tokens, throttling, sessions
  access/               authorization resolver, policies, legacy projection, rollout mode
  organizations/        Organization, Membership, roles, tenancy middleware
  teams/                Team, TeamMembership
  projects/             Project, ProjectMembership
  tasks/                Task, state machine, transactional services
  activity/             Activity ledger, comments
  tickets/              help-desk lifecycle, ticket numbering
  notifications/        events, preferences, providers, outbox dispatcher, webhooks
  dashboard/            read-only aggregation and admin ops pages
  api/                  DRF serializers, viewsets, permissions, pagination
templates/              server-rendered UI
static/                 CSS and a small optional service worker (no JS build step)
tests/                  cross-app test suite
docs/                   documentation set
```

Dependency direction is intentional; `notifications` never imports `tasks`/`tickets` models
(event helpers use duck typing), and `activity` imports `notifications.events`, not the
reverse.

### System architecture

```mermaid
flowchart TB
    Browser["Browser (server-rendered HTML)"]
    API["API clients (/api/v1/)"]
    Admin["Admin / ops pages"]

    subgraph Django["Django application (modular monolith)"]
        MW["Security + Session + CSRF + Auth middleware"]
        Tenant["CurrentOrganizationMiddleware"]
        Web["HTML views (apps/*)"]
        DRF["DRF viewsets (apps/api)"]
        Auth["Authorization core (apps/access + organizations.permissions)"]
        Svc["Transactional domain services"]
        Disp["Notification dispatcher (management command)"]
        WH["Provider webhooks"]
    end

    PG[("PostgreSQL 17")]
    SMTP["SMTP relay"]
    TG["Telegram Bot API"]
    WA["WhatsApp Cloud API"]
    Push["Web Push service"]

    Browser --> MW --> Tenant --> Web
    API --> MW
    Admin --> MW
    Web --> Auth --> Svc
    DRF --> Auth
    Svc --> PG
    Disp --> PG
    Disp --> SMTP
    Disp --> TG
    Disp --> WA
    Disp --> Push
    WH --> PG
    Svc --> Disp
```

### Request lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant M as Middleware
    participant V as View / ViewSet
    participant A as Authorization gate
    participant S as Domain service
    participant DB as PostgreSQL

    C->>M: HTTP request
    M->>M: Security → session → CSRF → authentication
    M->>DB: Load active memberships + validate session authorization versions
    M-->>V: request.organization / request.membership
    V->>A: decision(request, permission_code, scope)
    A-->>V: allow / deny (fail-closed)
    V->>S: call transactional service
    S->>DB: write (atomic) + record activity
    DB-->>S: commit
    S-->>V: result
    V-->>C: HTML or JSON
```

---

## Domain module responsibilities

| Module | Responsibility | Boundaries |
|---|---|---|
| `core` | Shared base model, safe redirects, health probes, landing page | No business rules |
| `accounts` | Identity, credentials, email verification, password reset, login throttling | Knows nothing about organizations |
| `access` | One authorization gate (`can`/`decision`), query policies, legacy projection, rollout mode | Consults membership/roles; never repairs them |
| `organizations` | Tenancy, membership, roles, invitations, tenancy middleware | Does not own tasks or tickets |
| `teams` | Team membership | Does not grant organization permissions |
| `projects` | Project lifecycle and membership | No task business rules |
| `tasks` | Seven-state machine, assignment, transactional services | Does not send email directly |
| `tickets` | Help-desk lifecycle and sequential numbering | Does not own notification delivery |
| `activity` | Activity ledger and comments | Decides nothing about recipients |
| `notifications` | Events, preferences, providers, outbox, retries, webhooks | Does not know task/ticket rules |
| `dashboard` | Read-only aggregation and admin ops pages | Mutates nothing |
| `api` | HTTP contract (serializers, viewsets, permissions, pagination) | No models |

---

## Local setup

### Prerequisites

- Python 3.13
- Docker (for the PostgreSQL container)
- Git

> **Docker Compose starts PostgreSQL only.** Django runs directly in a local virtual
> environment; there is no application container.

### 1. Clone and start PostgreSQL

```bash
git clone https://github.com/ehsadev/deskflow.git
cd deskflow
docker compose up -d
```

Compose binds PostgreSQL to `127.0.0.1:5433` (not the LAN) using the `deskflow` database and user.

### 2. Create the environment file

```bash
cp .env.example .env          # Linux / macOS
```
```powershell
Copy-Item .env.example .env   # Windows PowerShell
```

Generate a secret key and put it in `.env`:

```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

A missing `DJANGO_SECRET_KEY` fails fast; there is no insecure default.

### 3. Create a virtual environment and install

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements/dev.txt
```
```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/dev.txt
```

There is also `scripts/setup_local.sh`, which starts PostgreSQL, writes `.env` with a
generated key, installs dependencies, runs checks, and applies migrations. It supports an
offline mode (`OFFLINE=1`) that installs from `offline/wheels` and loads a bundled image.

### 4. Apply migrations

```bash
python manage.py migrate
```

### 5. Run

```bash
python manage.py runserver 8000
```
Open <http://127.0.0.1:8000/>.

ASGI alternative:

```bash
python -m uvicorn config.asgi:application --reload
```

Health probes: `/healthz/` (database readiness) and `/healthz/live/` (liveness).

---

## Environment configuration

Configuration is environment-variable driven (`.env` locally). Secrets never have insecure
fallbacks. Key groups in `.env.example`:

- **Django core:** `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`.
- **Database:** `DATABASE_URL` (also `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST_PORT` for Compose).
- **Site:** `SITE_BASE_URL` (HTTPS origin in production, used in notification links).
- **Login abuse protection:** `DJANGO_LOGIN_THROTTLE_ENABLED`, `DJANGO_LOGIN_MAX_FAILURES`, `DJANGO_LOGIN_IP_MAX_FAILURES`, `DJANGO_LOGIN_FAILURE_WINDOW`, `DJANGO_LOGIN_LOCKOUT_DURATION`, `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR`.
- **Email:** `DJANGO_EMAIL_HOST`, `DJANGO_EMAIL_PORT`, `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`, `DJANGO_EMAIL_USE_TLS`, `DJANGO_EMAIL_USE_SSL`, `DJANGO_DEFAULT_FROM_EMAIL`.
- **Rollout:** `ACCESS_CONTROL_MODE` (default `legacy`), `ACCESS_ROLE_DUAL_WRITE` (default `False`), `EXTERNAL_MEMBERSHIP_ROLLOUT` (default `disabled`), `DJANGO_DEPLOYED_COMMIT`.
- **Optional channels:** `TELEGRAM_*`, `WHATSAPP_*`, `WEBPUSH_VAPID_*` (empty by default; credentials alone do not enable a channel — `TELEGRAM_ENABLED` / `WHATSAPP_ENABLED` also apply).

Production settings (`config/settings/production.py`) refuse to boot with a weak secret, a
wildcard host, a non-HTTPS CSRF/site origin, or a placeholder SMTP sender.

---

## Database setup

- PostgreSQL 17 is required (the app uses `django.contrib.postgres`).
- The default DATABASE_URL points at `127.0.0.1:5433` (`deskflow`/`deskflow`) for local development.
- Apply schema with `python manage.py migrate`; verify drift with `python manage.py makemigrations --check --dry-run`.
- First-party models use UUIDv7 primary keys; the schema is defined by per-app migrations.

---

## Testing and CI

```bash
# Full suite (PostgreSQL required)
python manage.py test tests --noinput

# Focused module
python manage.py test tests.test_tasks -v 2

# Static checks
python manage.py check
python manage.py check --deploy         # production configuration validation
python manage.py makemigrations --check --dry-run
python -m ruff format --check .
python -m ruff check . --select E9,F63,F7,F82   # blocking subset
python -m ruff check .                          # full ruleset (advisory)
```

**CI:** `.github/workflows/ci.yml` (workflow name `CI`) runs on pushes to `master` and on
pull requests. Job **`DeskFlow-CI`** provisions PostgreSQL 17, installs pinned
dependencies on Python 3.13, and runs system checks, production checks, `collectstatic`,
the migration check, the full test suite on PostgreSQL, Ruff format/error checks, and an
advisory full-lint pass. Workflow permissions are read-only (`contents: read`).

Ensure any branch-protection rule requires the check named **`DeskFlow-CI`**. (This README
does not claim the project has passed CI recently; verify a run before presenting it as
CI-verified.)

---

## REST API overview

Base path: `/api/v1/`. Authentication is session-based and reuses the same session gate and
authorization model as the HTML views. Responses are JSON (the browsable API is enabled only
in development). Pagination is page-number based (page size 20).

Resource collections are nested under an organization slug:

| Resource | Endpoints (under `/api/v1/`) |
|---|---|
| Organizations | `GET organizations/`, `GET organizations/<slug>/` |
| Members | `GET organizations/<org_slug>/members/` |
| Teams | `GET/POST organizations/<org_slug>/teams/`, `GET/PUT/PATCH/DELETE organizations/<org_slug>/teams/<uuid>/` |
| Projects | `GET/POST organizations/<org_slug>/projects/`, `GET/PUT/PATCH/DELETE organizations/<org_slug>/projects/<uuid>/` |
| Tasks | `GET/POST organizations/<org_slug>/tasks/`, `GET/PATCH organizations/<org_slug>/tasks/<uuid>/` |
| Task actions | `GET/POST …/tasks/<uuid>/comments/`, `POST …/tasks/<uuid>/transition/`, `POST …/tasks/<uuid>/assign/` |
| Tickets | `GET/POST organizations/<org_slug>/tickets/`, `GET/PATCH organizations/<org_slug>/tickets/<uuid>/`, `POST …/<uuid>/transition/` |
| Notifications | `GET notifications/`, `GET notifications/<id>/`, `POST notifications/<id>/read/` |

The API is never a weaker door than the UI: list endpoints are tenant-scoped in the query,
and object access is refused when the caller lacks membership/admission.

---

## Notification architecture

Notifications use a **database outbox**, not a task queue:

1. Domain events create `Notification` rows and per-channel delivery rows.
2. `python manage.py dispatch_notifications` claims pending deliveries in bounded batches
   and sends them through the configured providers, recording attempts and outcomes.
3. Each delivery is retried a bounded number of times; Web Push without its optional
   dependency is recorded as `SKIPPED` rather than failing forever.

Channels: **in-app** (always), **email** (SMTP), **Web Push** (VAPID), **Telegram**
(bot + webhook), **WhatsApp** (Meta Cloud API, HMAC-verified webhooks). The dispatcher must
be scheduled (cron/systemd timer) in any real deployment; SMTP and live external delivery
have not been verified operationally.

---

## Security model

- **Tenancy:** one active organization per request, resolved from the session and
  re-validated against the user's active memberships and per-organization authorization
  versions every request. Foreign identifiers yield 404, not 403.
- **Admission vs action:** admission to a project requires an explicit `ProjectMembership`
  or the `organization.access_all_projects` grant; a team requires `TeamMembership` or
  `organization.access_all_teams`. Organization membership or team membership alone does
  **not** admit. External membership never grants team admission. Admission and action
  permission are separate checks.
- **Central resolver:** one `can()`/`decision()` engine answers HTML, API, and template
  questions and fails closed. Unknown or malformed contexts deny; memberships are never
  auto-created to repair a denial.
- **Authentication:** email verification gates organization creation and membership;
  password reset and login responses are non-enumerating; reset tokens are single-use and
  expiring; completing a reset invalidates other sessions.
- **Abuse protection:** database-backed login throttling per (email, IP) and per IP, with no
  email-only lockout (so attackers cannot lock a victim out). Fails open only on database
  errors — deploy an edge rate limit as defense in depth.
- **Transport:** strict production settings (HSTS, secure/HttpOnly/SameSite cookies, CSP,
  frame denial, HTTPS-only origins). `style-src` still allows inline styles; `/admin/` is
  CSP-exempt.
- **Webhooks:** constant-time secret comparison (Telegram) and HMAC-SHA256 body signatures
  (WhatsApp), size-bounded and never logged.
- **No uploads, no raw SQL, no unsafe deserialization, no user-controlled outbound URLs.**

Known limitations are tracked in `docs/SECURITY.md` and the audit under `docs/audits/`.

---

## Deployment limitations

- **Docker Compose runs PostgreSQL only**; there is no application container image in the repo.
- **Reverse proxy:** `deploy/nginx.conf.example` is a reference (TLS termination, static
  serving, loopback upstream), not a deployed configuration.
- **Static files:** run `collectstatic`; production uses `ManifestStaticFilesStorage` behind
  a proxy/CDN.
- **Dispatcher:** `dispatch_notifications` must be scheduled for any real notification delivery.
- **Not implemented:** build attestation (ADR-0007), branch protection, real-time transport,
  file attachments, and a Celery-style job queue.
- **Unverified in production:** SMTP relay, Telegram/WhatsApp live delivery, TLS/proxy, and
  CI status.

---

## Documentation index

- `docs/README.md` — GitHub-ready project overview.
- `docs/architecture/` — overview, system architecture, module map, data flow, integrations.
- `docs/workflows/` — main workflows and sequence diagrams.
- `docs/database/schema.md` — entity-relationship diagram and model constraints.
- `docs/api/api-reference.md` — endpoints, permissions, error codes, throttling.
- `docs/security/security-model.md` — threat model and authorization model.
- `docs/deployment/deployment-guide.md` — deployment checklist and rollback.
- `docs/development/` — getting started and contribution guide.
- `docs/DECISIONS/` — architecture decision records (including ADR-0007, build attestation).
- `docs/audits/` — this repository's security and documentation audits.

---

## License and repository usage terms

**This repository currently has no license file**, and GitHub reports no detected license.
Under default copyright, the source is **all rights reserved** and is **not** open source:
viewing is not a grant to use, modify, or redistribute. If you intend to publish this as open
source, add a `LICENSE` (for example MIT or Apache-2.0) and update this section; if it is
meant to stay proprietary, state the permitted use here explicitly.
````

---

## What changed vs the current README, and why

| Change | Rationale |
|---|---|
| Added "Project status" with an honest state table | Current README marks features "Verified ✅" without scoping; this distinguishes implemented / tested / live-verified / not implemented. |
| Added sequence diagram and expanded architecture diagram | Current README has only an ASCII tree; reviewers benefit from a request-lifecycle view. |
| Added Environment configuration and Database setup sections | Current README omits the environment groups and PostgreSQL requirements beyond the Docker line. |
| Added REST API overview table | Endpoints exist in `apps/api/urls.py`; the current README only names `/api/v1/`. |
| Added Notification architecture | Explains the outbox model and the required dispatcher scheduling. |
| Added Security model | States the real invariants (admission vs action, tenant scoping, throttling). |
| Added Deployment limitations | Prevents the "Docker runs the app" and "production-ready" misreadings. |
| Added Documentation index and License/usage terms | Repository has no license; must not imply open source. |
| Removed unqualified "Verified ✅" markers | Compliance with evidence-based status reporting. |

**Facts used, and their sources:** stack versions (`requirements/*.txt`), workflow/job names
(`.github/workflows/ci.yml`), API routes (`apps/api/urls.py`), task states
(`apps/tasks/models.py`), channels (`apps/notifications/providers/`), env names
(`config/settings/base.py`, `.env.example`), health routes (`apps/core/urls.py`), Compose
scope (`compose.yaml`), license status (GitHub API `license=null` and absence of `LICENSE`).

**Deliberately not claimed:** open-source status, CI green, production readiness, live
external delivery, file attachments, real-time, or build attestation.
