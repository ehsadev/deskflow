# Project status

> **Single source of truth.** If this file and any other document disagree, this
> file is correct. Update it at the end of every phase.

**Last updated:** 2026-11-27
**Version:** 0.1.0
**Current phase:** 00–17, 19 and 20 complete; 18 has every application-level item
complete with deployment verification still outstanding (see `ROADMAP.md`)

## Overall progress

**96% of the phase plan**, by phase weight:

| Status | Weight | Phases | Contribution |
|---|---|---|---|
| `COMPLETED` | 1.0 | 00–12, 15, 16, 17, 19, 20 (18 phases) | 18.0 |
| `IMPLEMENTED` | 0.75 | 13, 14, 18 | 2.25 |
| **Total** | | 21 phases | **20.25 / 21 = 96%** |

This number measures progress against the phase plan. It is **not** a measure of
production readiness, which is "not ready" — see the checklist in `DEPLOYMENT.md`.

## Verification snapshot

| Check | Command | Result |
|---|---|---|
| System checks | `manage.py check` | `System check identified no issues (0 silenced).` |
| Migrations in sync | `manage.py makemigrations --check --dry-run` | No changes detected |
| Migrations applied | `manage.py migrate` | **Historical**, from the 901-test snapshot: all applied on PostgreSQL 17. The local primary database now reports **26 of 50** applied — the access-control migrations (`access 0001`–`0005`, `tasks 0002`–`0005`, `activity 0002`–`0004`, `notifications 0002`/`0003`) are not applied there yet. The Phase 5 rehearsal restored that state, migrated it forward and back, and left the primary untouched |
| Test suite | `manage.py test tests` | **954 tests, OK** in 1,354.455 s (PostgreSQL 17) at `48274e0`, 2026-11-23. The 913-test / 1,580.352 s figure at `4e2876f` and the 901-test / 1,226.195 s figure in the phase 4 row are **historical** |
| Phase 6 shadow observation (unattested build blocker) | `manage.py test tests.test_shadow_observation` | **122 tests, OK** in 100.137 s, exit 0. `evidence_problems()` reports the unattested-provenance blocker for every record: matching runtime and event commits, a trusted approval callback, a saved-then-reloaded record and a relabelled `deployed_commit_source` all stay blocked, while undeclared, malformed and mismatched runtime commits still block as before |
| Phase 6 shadow observation (build provenance) | `manage.py test tests.test_shadow_observation` | **114 tests, OK** in 88.810 s, exit 0, at `df487ca`. Adds build-identity and timestamp provenance, mixed-build and out-of-window refusal, old-format rejection, undeclared-runtime-identity blocking and logging-failure isolation (historical, before the unattested-provenance blocker) |
| Phase 6 authorization modules (unattested build blocker) | `manage.py test tests.test_shadow_mode tests.test_authorization_integration tests.test_access_control_settings tests.test_organization_html_authorization tests.test_internal_surfaces tests.test_api_authorization` | **64 tests, OK** in 128.560 s, exit 0 |
| Phase 6 authorization modules (build provenance) | `manage.py test tests.test_shadow_mode tests.test_authorization_integration tests.test_access_control_settings tests.test_organization_html_authorization tests.test_internal_surfaces tests.test_api_authorization` | **64 tests, OK** in 116.826 s, exit 0 at `df487ca` (historical) |
| Full suite (unattested build blocker) | `manage.py test tests --noinput` | **1307 tests, OK** in 1,897.629 s, exit 0. Local execution only — GitHub Actions has not been checked, so this is not CI evidence |
| Full suite (build provenance) | `manage.py test tests --noinput` | **1299 tests, OK** in 1,755.862 s at `df487ca`, exit 0 (historical). Local execution only — GitHub Actions has not been checked, so this is not CI evidence |
| Access-control phase 5 focused tests | `manage.py test tests.test_visibility_schema`; 8 related modules | 41 OK (35.4 s) focused; 305 OK (517.176 s) across `test_tasks`, `test_task_team`, `test_tickets`, `test_notifications`, `test_admin_ops`, `test_api`, `test_query_counts`, `test_smoke_pages` |
| Access-control phase 5 rehearsal | `pg_dump`, restore into `deskflow_phase5_rehearsal`, `migrate` forward / reverse / forward | 121,140-byte dump (sha256 `8fb9a5cb…`) verified with `pg_restore --list` (29 `TABLE DATA` entries); 26 → 50 → 46 → 50 applied migrations; the one task kept `visibility=internal`, no publication state and an empty client title/summary; every Phase 5 constraint and `task_visibility_idx` present after each forward; the reverse (`tasks 0003`, `activity 0002`) dropped all Phase 5 columns with every row count intact and `Task.team` still set; the disposable database and dump were removed and the primary still reports 26 applied migrations and 1 task |
| Access-control phase 4 review fixes | `manage.py test tests.test_task_team`; 14 related modules; `manage.py test tests` | 120 OK (202 s) focused; 395 OK (711 s) across `test_tasks`, `test_api`, `test_dashboard`, `test_query_counts`, `test_smoke_pages`, `test_admin_ops`, `test_security_regressions`, `test_identifiers`, `test_organizations`, `test_team_permissions`, `test_access`, `test_access_phase3`, `test_legacy_role_compat`, `test_organization_invariants`; 901 OK in 1,226 s full **at that round** (historical, superseded by every later full run above). The follow-up commit adds one `update_task` boundary test, verified with `tests.test_tasks` and `test_task_team.TaskUpdateIntegrityTests` (40 OK) instead of repeating the full run. A two-connection `TransactionTestCase` proves the disconnect waits for the task write's project lock |
| Query-count guards | `manage.py test tests.test_query_counts` | 6 tests: 6 views at 4 data shapes, exact counts |
| Dashboard behaviour | `manage.py test tests.test_dashboard` | 8 tests: every task status, both open counts, tenant isolation |
| Admin pages | `manage.py test tests.test_admin_ops` | 35 tests: staff-only access, metrics, filters, pagination, empty states, exact query counts |
| Formatting | `ruff format --check .` | 263 files already formatted |
| Lint | `ruff check .` | 145 advisory findings on Ruff defaults (RUF012 138, SIM117 3, BLE001 2, SIM102 2); the 10 over the previous 135 are RUF012 on the new models' `Meta` lists and the new migrations' `operations`, the same pattern every existing model and migration has; CI blocks only E9/F63/F7/F82, which passes |
| CI workflow | `.github/workflows/ci.yml` | PostgreSQL 17 service, `contents: read`, checks, `check --deploy`, static collection, migration drift, full suite, Ruff format + blocking subset. The Django job's `timeout-minutes` is **45**, raised from 20 on 2026-11-23 because the verified 1,580.352 s full suite plus dependency install, service startup, Django checks, static collection and Ruff exceeds 20 minutes. Not yet executed by GitHub; each step run locally |
| Production config validation | `manage.py check --deploy` with CI-style env | Clean. Fail-fast tests cover wildcard hosts, short/low-entropy/prefixed secrets, non-HTTPS site/CSRF origins, console/locmem mail, missing SMTP host, and placeholder sender |
| Production static | `manage.py collectstatic --noinput`; production `Client` | 161 files copied/post-processed; homepage references hashed `app.<hash>.css` and `home.<hash>.css`; HSTS header present |
| Health endpoints | `Client` requests | `/healthz/live/` 200 without DB access; `/healthz/` 200 with DB; both `Cache-Control: no-store` |
| Backup/restore rehearsal | `scripts/backup_db.sh`; restore into disposable PostgreSQL 17 DB | 133,978-byte dump verified with `pg_restore --list`; restore about 1 s; migrations/check clean; counts matched; health/homepage 200; rehearsal DB and dump removed |
| Access-control phase 3 rehearsal | `pg_dump`, restore into `deskflow_phase3_rehearsal`, `migrate` forward / reverse / forward | 121,054-byte dump verified with `pg_restore --list`; 26 → 39 → 33 → 39 applied migrations; role keys, `is_active` and Role-instance counts matched at every step; the primary database still reports 26 applied migrations and unchanged row counts |
| Access-control phase 4 rehearsal | `pg_dump`, restore into `deskflow_phase4_rehearsal`, `migrate` forward / report / reverse / forward | 121,140-byte dump (sha256 `2ec96daa…`) verified with `pg_restore --list` (29 `TABLE DATA` entries); 26 → 45 → 43 → 45 applied migrations; the one task was assigned the project's single declared team (`assigned=1`), `TaskTeamBackfillLog` held 1 row and `ProjectTeam` stayed at 1; `report_task_teams` reported `inspected=1 valid=1 reported=0`; the reverse dropped the column and the log (`reverted=1 preserved=0`) with every row count intact; the primary still reports 26 applied migrations, no `tasks_task.team` column and 1 task |
| ASGI serving | `uvicorn config.asgi:application` | `/healthz/` 200 `{"status":"ok","database":"ok"}`; `/accounts/login/` 200; `/dashboard/` 302 to login; `/api/v1/organizations/` 403 anonymous |

## Technology actually in use

| Component | Version | Verified |
|---|---|---|
| Python | 3.13.7 (system interpreter, not uv-managed) | yes |
| Django | 6.1.3 | yes |
| Django REST Framework | 3.18.3 | yes |
| psycopg | 3.3.9 (binary) | yes |
| django-environ | 0.14.0 | yes |
| Uvicorn | 0.54.0 | yes |
| PostgreSQL | 17-alpine in Docker, host port **5433** | yes (healthy) |

## Completed phases

| Phase | Status |
|---|---|
| 00 Repository audit and planning | `COMPLETED` |
| 01 Project foundation | `COMPLETED` |
| 02 Identity and authentication | `COMPLETED` |
| 03 Organizations and membership | `COMPLETED` |
| 04 Teams | `COMPLETED` |
| 05 Projects | `COMPLETED` |
| 06 Tasks | `COMPLETED` |
| 07 Comments and activity | `COMPLETED` |
| 08 Internal help desk | `COMPLETED` |
| 09 Dashboard and reporting | `COMPLETED` |
| 10 Notification core | `COMPLETED` |
| 11 Notification reliability | `COMPLETED` |
| 12 Web Push | `COMPLETED` (automated; live delivery unverified) |
| 15 REST API | `COMPLETED` |
| 16 Custom Django administration | `COMPLETED` (operational pages tested; not clicked through in a browser) |
| 17 Advanced testing and performance | `COMPLETED` (measured list views; no load testing) |
| 19 Offline development | `COMPLETED` for Windows x86_64 / Python 3.13 (bundle, offline install, image load, isolated restore verified; other platforms require their own bundle) |
| 20 Final review | `COMPLETED` (review performed; production deployment remains unverified, as recorded in `DEPLOYMENT.md`) |

## Implemented features

### Public entry point — `TESTED`
`/` renders a standalone landing page for anonymous visitors covering the
implemented capabilities, the real four-step onboarding flow, a dashboard-style
product preview, and the application-level security properties. Authenticated
visitors still redirect to `/dashboard/` before any page is rendered, so the
landing page never receives authenticated data. The page is usable without
JavaScript, collapses from four to two to one column, and exposes one H1, unique
IDs, a meta description, and Open Graph title/description. Nine tests in
`tests/test_homepage.py`; desktop and mobile layouts (including the mobile menu)
were checked in a browser at 1440×1000 and 390×844.

### Identity — `TESTED`
Custom email user model, manager, case-insensitive backend, registration, login,
logout, profile edit, password change with session hash update, inactive-account
rejection.

### Tenancy — `TESTED`
Organizations with unique slugs; owner/admin/member roles ranked for checks;
direct member addition and expiring single-use invitations; membership
deactivation preserving history; last-owner protection; per-request organization
resolution re-validated from the database; session-based switching.

### Work management — `TESTED`
Teams with organization-membership validation; projects with status, team,
members and date validation; tasks with priority, assignee, due date, and a
seven-state machine; comments; append-only activity ledger.

### Identifiers — `TESTED`
Every first-party model uses an immutable UUIDv7 primary key (`id`) from its
initial migration, exposed consistently through URL converters, the REST API,
forms, and admin. The migration history was rebuilt UUIDv7-first: no first-party
migration ever creates an integer primary key, and no integer-to-UUID conversion
or `public_id` shadow column exists. Generation prefers `uuid.uuid7` and falls
back to the pinned `uuid6` package on Python 3.13, behind the
`apps.core.identifiers.uuid7` wrapper that migrations serialize. A database
migrated from zero confirmed every first-party primary key and all 45
referencing foreign-key columns (including Django's admin log and the implicit
user/group and user/permission through tables) are PostgreSQL `uuid`.

### Help desk — `TESTED`
Per-organization sequential ticket numbers assigned under a row lock; open →
in progress → waiting → resolved → closed lifecycle with timestamps; categories;
assignment.

### Notifications — `TESTED`
Channel-independent notification and delivery records; default-on preferences
with an event × channel matrix; in-app delivery; bounded retry with exponential
backoff; idempotency constraint; dispatcher command; recipients scoped to the
owning user.

Telegram and WhatsApp are now end-to-end connection workflows rather than
provider stubs: availability is derived from operator configuration, Telegram
linking uses a single-use hashed token completed by the bot webhook, WhatsApp
numbers are verified by an inbound code signed by the provider with recorded
opt-in/opt-out, both webhooks are authenticated and idempotent, delivery receipts
are tracked monotonically, and users can send a real test message per channel.
Unavailable channels cannot be enabled. Staff see configuration health,
connected counts, failure categories, and the last successful send at
`/admin/ops/channels/`, and terminal failures can be requeued deliberately. No
live Telegram or WhatsApp delivery has been observed; see `NOTIFICATIONS.md`.

### Security hardening — `TESTED`
Database-backed login throttling (per email+IP and per IP, temporary lockout,
no email-only lockout, opt-in `X-Forwarded-For`); Django-native password
recovery with single-use expiring tokens, SMTP configuration, and per-IP/address
request limits; email verification that gates organization creation, direct
membership addition, and invitation acceptance, and cannot be reused; atomic
resend admission; explicit
retention for expired throttle counters; absolute 12-hour session lifetime;
validated `next` redirects; JSON-only API rendering in production; sanitized
health check; CSP.

Membership now requires proof of the mailbox: an existing but unverified
account is invited rather than added, and an invitation can only be accepted by
an account that has verified the matching address. Verification is bound to the
address — changing an email clears it — and acceptance re-reads the locked
account row. Organization creation enforces a verified owner in the service,
and comment creation rejects a target from another organization. Queryset and
bulk email writes clear verification as well, owner verification is re-read
under a row lock, and project creation writes the project plus the creator's
lead membership atomically. The project API
validates `team` against the active organization on create and update, closing a
cross-tenant relation and name-disclosure path.

### API — `TESTED`
`/api/v1/` with session authentication, slug-scoped organizations, membership and
role permissions, transitions, comments, pagination, and normalized errors.

### Admin — `TESTED`
Registered models with list displays, filters, search, autocomplete, inlines,
and an immutable activity ledger (add, change, and delete all refused).
Staff-only operational pages under `/admin/ops/`: an overview with platform
aggregates, task/ticket/notification-delivery reports with filters and
pagination, and five internal help pages. All are read-only (`GET` only), and
query counts are asserted exactly at two data volumes.

### Access control migration (phases 1–5) — `COMPLETED`

Phases 1–5 are complete. Phase 5 was independently code-reviewed with no blocking
issues and approved for closure by the user on 2026-11-23. The schema is inert
until Phase 6, so the phase 5 behaviour described here is tested, not deployed.

`apps/access` carries the permission catalog, eight system Role templates and one
provisioned Role instance per organization. Phase 3 adds
`Membership.membership_type`, `Membership.organization_role` and the
`ProjectMembership`/`TeamMembership` role foreign keys; `legacy_role` and the
legacy string columns stay in place as compatibility columns
(`apps/organizations/services.py`, `apps/projects/services.py`,
`apps/teams/services.py`).

Those columns hold a documented legacy value or `NULL` — never a role key
(`apps/access/legacy.py`). A seeded preset of the right scope keeps the value the
pre-Phase-3 schema used (`owner`/`admin`/`member`, `lead`, `manager`); a custom
role, the read-only `observer` preset and an external membership store `NULL`, and
every legacy rank reader denies it rather than guessing a permission set. A
`CHECK` per table enforces that, `legacy_role` is read-only in the admin, and the
reverse migrations refuse — with the affected ids and the remedy, before writing
anything — a custom role or external membership the old schema cannot represent.

Removing a member, or converting them to `external`, revokes their project and
team assignments (`is_active=False`) instead of deleting them, and
`convert_membership_type` writes a `MembershipTransition` audit row in the same
transaction; it is the only writer of an existing membership's type. Accepting an
invitation re-authorizes against the persisted inviter, and the session's
`authorization_versions` entry is registered only inside the membership
transaction and assigned after commit.

Phase 4 adds the single responsible team. `Task.team` is a `PROTECT` FK,
nullable only for rows that pre-date the phase; a new task cannot be created
without one (HTML, API and admin all reach `Task.clean()`), and the team must
belong to the task's organization and be connected through `ProjectTeam`.

Assignee eligibility is **not** a `Task.clean()` rule — it is time-dependent, so
it is enforced by the operations that introduce or re-validate an assignment
(`create_task`, `assign_task`, a team change through
`set_task_team`/`update_task`, the HTML form, the API serializer and the admin
form). The contract has two conditions — an active `Membership` in the task's
organization and an active `TeamMembership` on the responsible team — and every
path checks both. A team change re-decides eligibility for the assignee it
retains, under the `Membership` → `TeamMembership` locks `remove_member()` also
takes. A person who leaves a team keeps the tasks they hold: transitions, edits
and comments still work, and re-submitting the current assignee is not
re-validated; a new assignment to them, or a team move that leaves them
ineligible (including because the organization membership is gone), is still
refused. `set_task_team()`
is the only path that changes an existing task's team and refuses to drop an
ineligible assignee without the explicit `clear_assignee` flag.

`Project.save()` mirrors its legacy `team` column into a `ProjectTeam` link only
when the save persisted that column (`update_fields` is honoured), the project
edit form writes both in one transaction, and
`connect_team_to_project()`/`disconnect_team_from_project()` are the explicit
association services. `POST /projects/<id>/teams/<team>/disconnect/` is the
organization-admin-only unlink surface; it refuses while tasks reference the
team. Task writes and the disconnect take the same project row lock (a new
assignment also locks the membership rows), so a link cannot be removed between
the connection check and the task write.

`manage.py report_task_teams` is a read-only worklist of tasks with
`no_connected_team`, `unassigned_reconcilable`, `ambiguous_team`,
`cross_org_team`, `team_not_connected` or `assignee_not_in_team`; it requires an
active organization membership as well as a team assignment, never calls a
foreign-only candidate reconcilable, and loads only the memberships in scope. The
backfill (`tasks/0003`) assigned a team only when the project declared exactly
one, and recorded what it changed so its reverse is honest.

`task.assign` enforcement remains Phase 6 work: Phase 4 authorizes task writes
with organization membership (`organization_required`), as every existing surface
does. Phase 4 is **approved at `4e2876f`**: its blocking review findings were
fixed in the review-fix commits up to that revision, and the independent
re-review approved it.

The external-membership gate ships closed: `EXTERNAL_MEMBERSHIP_ROLLOUT` accepts
only `"enabled"`, and even then `apps.notifications.audience`'
`NOTIFICATION_CONTRACT_VERSION` must equal 1. Phase 6 of
`ACCESS_CONTROL_MIGRATION_PLAN.md` (resolver, the middleware's
`authorization_version` comparison, call-site conversion, queryset policies and
Shadow Mode) **is** implemented — see "Access control migration phase 6" below.
Phases 7–8 (publishing services, notification authorization, cleanup) are not.
`ACCESS_CONTROL_MODE` remains `legacy` and no observation cycle has run.

Phase 5 adds the visibility/publication schema and nothing that reads it (design
§5.10, migration plan §7). `Task` gains `visibility`
(`internal`/`project`/`client`, default `internal`), `published_at`,
`published_by` (`SET_NULL`, `published_tasks`), `client_title` and
`client_summary`, with `task_visibility_valid`, the paired
`task_publication_consistent` CHECK and `task_visibility_idx`. `Comment` gains
`visibility` (`internal`/`client`), `published_at` and `published_by`
(`published_comments`) with `comment_publication_consistent` and the separate
`comment_visibility_valid`; `comment_has_exactly_one_target` and
`comment_body_not_empty` are untouched, and no client-title column is added
because a comment publishes through its existing `body`. `Activity` gains
`is_client_visible=False` and a non-null `client_summary` defaulting to `""`.
`Notification` gains `audience` (`internal`/`client`, default `internal`) with
`notification_audience_valid`, `object_type` (blank and deliberately
unconstrained until Phase 7, where `""` means "no reference"), `object_id` and
`payload_safe=True`; `task`/`ticket` remain lifecycle foreign keys.

The backfill migrations (`tasks/0005`, `activity/0004`) write no rows: they
assert the schema defaults are the only state that exists and raise with the
offending counts and sample ids, before the migration is recorded, if any row is
already client-facing. Their reverse is `RunPython.noop`. Publication state
(`visibility`, `published_at`, `published_by`) is read-only in `TaskAdmin` and
`CommentAdmin`, and the activity ledger stays immutable, so the admin offers no
publishing path. No serializer, view, route, queryset filter or service reads the
new columns yet, and no existing content was published.

Phase 5 is implemented at `48274e0`, and its documentation/status update is
`818c774`. An independent code review inspected that diff and found no blocking
issues, and the user approved phase 5 closure on 2026-11-23, so phases 1–5 are
`COMPLETED`. The evidence above is retained unchanged: the 954-test full suite at
`48274e0` and the disposable-database rehearsal. Its limitations are unchanged —
GitHub Actions status was not verified; the independent review inspected the
GitHub diff but did not rerun the test suite or the migration rehearsal; the
rehearsal used a disposable restored database, not the primary one; the primary
local database still reports 26 of 50 applied migrations, so the phase 5
migrations have not been applied there; and no production migration or
deployment has been performed. Phase 5 was not deployed, and CI is not claimed
to have passed.

### Access control migration phase 6 — `IMPLEMENTED`, not operationally observed

Phase 6's code exists and is tested: the one resolver
(`apps/organizations/permissions.py`), the per-request mode switch
(`apps/access/mode.py`), the tenant middleware that compares
`authorization_version` (`apps/organizations/middleware.py`), call-site
conversion through the single gate (`apps/access/integration.py`), the queryset
policies, and Shadow Mode with denial classification and observation-evidence
tooling (`apps/access/observation.py`, `report_shadow_evidence`). It was
committed as `a8b4928` (implementation), `b36fa08` (runbook), and corrected by
the review-fix commits in "Latest commits".

Operationally, **nothing has been observed**. No real Shadow Mode cycle has run
against deployed data, so `ACCESS_CONTROL_MODE` remains `legacy` and
`EXTERNAL_MEMBERSHIP_ROLLOUT` remains `disabled`. Shadow Mode returns the legacy
decision at every converted call site, so no user's access has changed, no
membership was created and no session was repaired.

The evidence workflow is hardened where the first implementation was too
trusting:

- evidence is bound to an organization resolved from its UUID, and a missing,
  foreign or mixed tenant is refused rather than re-labelled;
- covered role and workflow categories are derived from the
  `authorization_shadow_coverage` lines the middleware and the gate actually
  wrote, not from `--roles`/`--workflows` declarations (those options are gone);
- every observation event now carries the deployed commit and a UTC emission
  timestamp generated by the application. The commit comes from
  `DJANGO_DEPLOYED_COMMIT` → `settings.DEPLOYED_COMMIT`
  (`apps/access/build_identity.py`), the only deployment-controlled build
  identity the deployment model offers. It is **declared, not attested**: the
  application can show that all events share the commit its process was started
  with, not that the files on disk match that commit, and the record says so
  (`deployed_commit_source=deployment_declared_environment`);
- the evidence command derives the commit and the observed event span from the
  captured lines, treats `--commit` as an assertion that must match, rejects
  mixed-build logs, events outside `--start`/`--end`, malformed or non-UTC
  timestamps, and pre-provenance log lines (those must be recollected). A
  process that declares no commit, or a different one, keeps the record blocked
  with an explicit problem;
- declared provenance is an independent readiness blocker, not only a caveat:
  `evidence_problems()` reports the unattested-build problem for every record,
  so `rollout_ready` is false even when the runtime and event commits agree,
  every role and workflow category is covered and an approval verifies. A saved
  record keeps the blocker when read back, an approval trust callback cannot
  clear it, and a `deployed_commit_source` other than
  `deployment_declared_environment` is refused;
- an absent `ProjectMembership`/`TeamMembership` is classified
  `missing_intended_membership`, while an inactive (revoked) row, an inactive
  organization membership or a stale session version is
  `invalid_stale_or_revoked_membership_or_session`;
- `--review` records a review but never approves. An approval document is bound
  to the evidence digest and deployed commit, and still needs a release-owner
  trust source; this project has none, so a claimed approval is reported as
  "release-owner approval cannot be verified" and `rollout_ready` stays false.
  Even with a trust source, an approval authorizes the evidence without
  attesting the build, so the unattested-provenance blocker would remain.

Test evidence: the previous round's full suite was reported by the executing
agent as `Ran 1224 tests ... OK`. That is an execution report, **not
independently verified CI evidence**, and GitHub Actions has not been checked.
The corrective rounds' counts are in the verification snapshot. Known limits: no
CI run, no deployed observation, no release-owner approval, and readiness is
blocked by two independent prerequisites — a release-owner approval trust anchor
and an attested build identity. The deployed commit is deployment-declared, not
attested, and that limitation is now its own blocker in `evidence_problems()`,
so no record is rollout-ready while it holds. An image or build pipeline that
attests the running artefact, rather than a value the deployment declares, is the
prerequisite for stronger provenance. That decision is now recorded — see
ADR-0007 below — but it is an architecture decision only: nothing is implemented,
so the blocker still holds. Phase 7 remains out of scope.

## Partially implemented

| Feature | State | What is missing |
|---|---|---|
| Telegram | `IMPLEMENTED` | Complete connection lifecycle (single-use `/start` token, verified bot webhook, disconnect/reconnect), availability gating, test message, error classification. No bot token was available, so live delivery is unverified; every path is tested with fake transports. |
| WhatsApp | `IMPLEMENTED` | Provider-neutral adapter contract with one implemented adapter (`meta_cloud`), explicit provider selection, inbound-code ownership verification with opt-in/opt-out, signed idempotent webhooks, delivery receipts, availability gating, test message. No Meta account, approved template, or phone number was available, so live delivery is unverified. |
| Production readiness | `IMPLEMENTED` | Production configuration validation, static manifest verification, reference proxy, and a local PostgreSQL 17 backup/restore rehearsal are complete. No real deployment, SMTP delivery, TLS/proxy, or production-scale restore has been exercised. |

## Missing / not started

- Access control migration phases 6–8, with phases 1–5 complete: phase 6's
  resolver, queryset policies, call-site conversion and Shadow Mode are
  implemented and tested, but no Shadow Mode observation cycle (§8.8) has been
  run, and its evidence cannot become rollout-ready until the project defines a
  release-owner approval trust source and observes the required role and
  workflow categories, so `ACCESS_CONTROL_MODE` remains `legacy`; phase 7 is the
  client surfaces, publishing services, and notification audience and payload
  authorization; phase 8 drops the compatibility columns. Phase 5's columns
  exist but nothing reads them yet. ADR-0007
  (`DECISIONS/ADR-0007-build-attestation.md`, accepted 2026-11-27) records the
  architecture for the attested build identity — an offline-signed release
  manifest re-verified in the running process, with an independent root-owned
  trust policy outside the release tree that carries the reviewed public keys, so
  a key can be revoked without a new release and no key material comes from the
  release itself, a separate high-water mark that refuses a rolled-back policy, a
  privileged installer that alone may update those two files, including the
  single continuation case for an interrupted mark-first installation, which
  needs the mark's recorded `previous` and `target` pairs to match exactly, and
  an authorized abandonment that supersedes a wrong recorded target with a new,
  higher version, a read-only runtime verifier, and a drain-and-restart procedure
  for revoking a key on running workers — as a decision only. Branch protection
  on `master` is a prerequisite it imposes and the repository does not have, so
  no new key can become trusted (a revocation-only change still installs, and only
  in the shape that keeps the key set and definitions and records `revoked_at`),
  and a key revoked in review or in an accepted policy can never be reinstated
  under the same `kid`. No manifest,
  signature, key, reviewed key table, trust policy, high-water mark, installer or
  verifier exists, so `UNATTESTED` still blocks every evidence record.
- `task.assign` (and the rest of the catalog) enforcement on task writes: still
  Phase 6 call-site conversion; Phase 4 uses organization membership.
- Token/JWT API authentication.
- OpenAPI schema generation.
- Load testing and timing measurement.
- Admin report exports (CSV/Excel) and charts.

## Known bugs

None known. The suite passes and the ASGI server serves correctly. "No known
bugs" is a statement about coverage, not a guarantee.

## Technical debt

1. **Query counts are guarded on six list/dashboard views only.** Detail pages,
   the API, and the dispatcher can still regress silently, and nothing is measured
   at production scale (the largest data set here is 40 tasks).
2. **Provider HTTP has no circuit breaking.** Timeouts are configurable
   (`NOTIFICATION_HTTP_TIMEOUT`, default 10 s) and repeated failures rely on
   delivery backoff; there is no per-provider breaker or adaptive throttling.
3. **No Ruff configuration.** `requirements/dev.txt` pins `ruff==0.17.5` and the
   tree is formatted with it, but there is no `[tool.ruff]` file, so lint runs on
   defaults. 129 advisory findings remain (mostly `RUF012`); CI enforces syntax
   errors and undefined names, reports the rest without failing, and documents
   the policy in `DEVELOPMENT_GUIDE.md` rather than suppressing whole rules.
4. **Membership removal does not revoke pending invitations** for the same email.
5. **Notification preferences are stored for every channel × event type** on save
   (32 rows), which is simple but not sparse.
6. **Line endings** are normalised via `.gitattributes` (`eol=lf`), but existing
   working-copy files were committed before it was added; a fresh clone is clean.
7. **Legacy numeric links are not redirected.** URLs now take UUIDs only; an old
   integer link returns 404 rather than resolving to a record. No compatibility
   redirect was added because the project has not been deployed with shared
   links yet.

## Outstanding security concerns

- Session-only API authentication; no scoped tokens for integrations.
- No multi-factor authentication.
- Distributed credential stuffing is only partly addressed: per-IP counters
  live in the application, so a proxy/CDN rate limit is still required.
- The proxy trust boundary is documented and has a reference Nginx config, but
  no real proxy/TLS deployment has been observed. The application must remain
  loopback-only; direct exposure lets a client spoof `X-Forwarded-Proto`.
- Password-reset responses are identical for known and unknown addresses, but
  known addresses still perform synchronous delivery, so timing can differ.
  Measure against the real relay; moving delivery off the request path would
  close it.
- Throttle reads and writes fail open when the counter table is unavailable;
  external request limits remain the outer defence.
- Django admin and direct `Membership` writes are operator-trusted paths and do
  not repeat the verified-email gate that `add_or_invite_member()` enforces.
- Admin pages are exempt from the application CSP pending browser-verified
  compatibility work; inline `style` attributes keep `style-src` permissive on
  application pages.
- `DATA` implications: backups contain personal data and are git-ignored but
  unencrypted at rest.

None of these are hidden; they are listed so the next session starts from an
accurate picture. The isolation model itself has dedicated tests.

## Environment notes

- The machine's PostgreSQL on **5432** belongs to another project. DeskFlow uses
  **5433**; do not stop the other service.
- Docker Desktop must be running; it was **not** running at session start.
- `python` on PATH is a uv-managed interpreter. Project policy forbids uv, so
  `.venv` was created from the system Python 3.13 at
  `C:\Users\Ehsan\AppData\Local\Programs\Python\Python313\python.exe`.
- The installed `django/contrib/auth/password_validation.py` is byte-identical to
  the pinned `Django==6.1.3` wheel (SHA-256
  `eccaf8bc084009e006abc45eade4c08fe753420dc0015a8138b1b95b37282a21`), and
  registration rejects a weak password through the real form. The earlier local
  edit is gone; no environment patch remains.

## Latest commits

Implementation history of this version:

| Commit | Message |
|---|---|
| `23cbad0` | `fix(access): block rollout readiness on unattested build provenance` |
| `df487ca` | `fix(access): bind shadow events to the deployed build and observation window` |
| `01fbec4` | `fix(access): bind shadow evidence to its tenant and observed coverage` |
| `b36fa08` | `docs(access): add Phase 6 shadow observation runbook` |
| `a8b4928` | `feat(access): classify shadow denials and build observation evidence` |
| `4e2876f` | `fix(tasks): revalidate both eligibility conditions on a team change` |
| `04a8e1b` | `fix(tasks): keep refusing an explicit null project in update_task` |
| `19be3f5` | `fix(access): enforce assignee eligibility on assignment and serialize team writes` |

For the current HEAD run `git log -1 --format='%h %s'`; status and report
updates land in their own commits, so a hash written here would be stale before
the file is read.

## Immediate next steps

1. Decide and implement two independent prerequisites: a release-owner approval
   trust anchor, and an attested build identity. Without the first,
   `report_shadow_evidence` reports every claimed approval as unverifiable;
   without the second, `evidence_problems()` reports the unattested-build
   blocker for every record, so `rollout_ready` stays false even when the
   deployment declares the released commit and every captured event agrees with
   it. The architecture for the second prerequisite is decided in ADR-0007;
   implementing it is a separate, reviewed effort and none of it exists yet, so
   the blocker stands. That architecture includes the anti-rollback high-water
   mark that refuses an older trust policy, the privileged installer that is the
   only writer of the policy and mark, the authorized abandonment of a wrong
   recorded target, the read-only runtime verifier, and the worker drain and
   restart that completes a key revocation; none is implemented. It also
   requires enforced branch protection on `master` — pull-request-only merges,
   an independent approval and a required `django` check — before any reviewed
   key may become trusted; the repository does not have it, so no new key can be
   installed as trusted, while a revocation-only change that keeps the key set and
   only removes trust still installs.
   Make the deployment set
   `DJANGO_DEPLOYED_COMMIT` from the released revision in the service
   environment; without it every observation event records
   `deployed_commit=-` and evidence is refused. Diagnostic
   observation may run with declared metadata, but enforcement authorization
   needs both prerequisites. Then run the access-control phase 6
   Shadow Mode observation cycle of §8.8 with representative deployed data,
   following
   `RUNBOOKS/PHASE6_SHADOW_OBSERVATION.md`: every organization and role category,
   every required workflow, one full working cycle, classified denials and one
   complete evidence record per organization. Enforcement stays out of scope
   until the authorized release owner approves that evidence.
   `tasks/0006_team_not_null` remains a later phase.
2. Verify Telegram and WhatsApp live: register the bot webhook, connect a real
   Telegram account, obtain a Meta test number and approved template, verify a
   real phone number, and observe one notification plus its delivery receipts.
   Everything short of that is automated with fake transports.
3. Rehearse `docs/DEPLOYMENT.md` on a real host, including SMTP delivery, TLS,
   proxy headers, and an off-host backup/restore. The local rehearsal is done;
   production infrastructure is not.
4. Observe a real push delivery end to end: a public HTTPS origin (or localhost
   with notifications allowed) and a reachable push service. Everything short of
   that is already automated.
5. Decide on a Ruff rule set: there is no configuration file, so lint currently
   runs on defaults and its 129 findings are not enforced.
6. Extend query-count guards to detail pages, the API, and the admin pages'
   organization filter, and measure once at a larger data volume.
7. Open `/admin/ops/` in a browser and check the layout: the pages are rendered by
   tests but have not been reviewed visually.
