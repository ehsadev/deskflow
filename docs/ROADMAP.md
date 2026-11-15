# Roadmap

Status vocabulary: `NOT_STARTED`, `IN_PROGRESS`, `IMPLEMENTED`, `TESTED`,
`COMPLETED`, `BLOCKED`, `DEFERRED`.

`COMPLETED` means implemented **and** verified by tests or a real request.
`IMPLEMENTED` means the code exists but the verification is partial or external
activation is missing.

| # | Phase | Status | Notes |
|---|---|---|---|
| 00 | Repository audit and planning | `COMPLETED` | Empty repository confirmed; architecture, roadmap, ADRs written |
| 01 | Project foundation | `COMPLETED` | Settings split, env config, Compose PostgreSQL 17, ASGI/Uvicorn, logging, checks |
| 02 | Identity and authentication | `COMPLETED` | Custom email user, manager, backend, login/logout/register/profile, password change |
| 03 | Organizations and membership | `COMPLETED` | Roles, invitations, tenant middleware, isolation tests |
| 04 | Teams | `COMPLETED` | Team + membership with organization-membership validation |
| 05 | Projects | `COMPLETED` | Status, team link, members, dates, filtering |
| 06 | Tasks | `COMPLETED` | State machine, reassignment, filters, pagination, query optimization |
| 07 | Comments and activity | `COMPLETED` | Explicit ledger, comment XOR target constraint |
| 08 | Internal help desk | `COMPLETED` | Per-org numbering under row lock, validated lifecycle, categories |
| 09 | Dashboard and reporting | `COMPLETED` | Scoped aggregates, fixed query count |
| 10 | Notification core | `COMPLETED` | Channel-independent models, preferences, event helpers |
| 11 | Notification reliability | `COMPLETED` | Outbox, per-delivery status, bounded retry, idempotency, dispatcher |
| 12 | Web Push | `COMPLETED` | `pywebpush` pinned, VAPID command + keys, service worker at `/sw.js`, browser client and preferences panel, 34 tests. Real browser delivery still unobserved (needs a live push service) |
| 13 | Telegram | `IMPLEMENTED` | Provider, token config, verified links, mocked-testable transport; no live credentials |
| 14 | WhatsApp | `IMPLEMENTED` | Template-based provider, opt-in enforcement; no Meta account or approved template |
| 15 | REST API | `COMPLETED` | v1, session auth, tenant-scoped viewsets, transitions, tests |
| 16 | Custom Django admin | `COMPLETED` | Model admin (list displays, filters, search, inlines), immutable activity ledger, and staff-only operational pages at `/admin/ops/`: overview with platform aggregates, task/ticket/delivery reports with filters and pagination, five help pages. 35 tests, exact query counts. Not clicked through in a browser; no charts, exports, or video |
| 17 | Advanced testing and performance | `COMPLETED` | 170 tests; exact `assertNumQueries` guards on 6 views across 4 data shapes; behavioural dashboard tests for every task status; dashboard 15 → 11 queries; `EXPLAIN ANALYZE` plans recorded. No load testing |
| 18 | Production readiness | `IMPLEMENTED` | Production settings validation, deploy checks, static manifest verification, reference proxy, and a local backup/restore rehearsal complete; no real deployment, SMTP, TLS/proxy, or production restore rehearsed |
| 19 | Offline development | `COMPLETED` | Wheelhouse + `postgres:17-alpine` archive built and checksummed; offline install, image load, setup and isolated backup/restore verified on Windows x86_64 / Python 3.13. Linux/macOS bundles require generation on that platform (documented, not executed) |
| 20 | Final review | `COMPLETED` | Security remediation (SV-01…SV-06), offline image ordering, CI, documentation reconciliation and a 284-test suite. Deployment verification remains external |

## Post-audit security hardening

Delivered after the authentication/security audit in focused reviewed commits.

| Item | Status | Notes |
|---|---|---|
| Login abuse protection | `COMPLETED` | Database-backed per-(email, IP) and per-IP counters, temporary lockout, no email-only lockout, opt-in proxy header trust |
| Password recovery | `COMPLETED` | Django reset views, single-use expiring tokens, SMTP configuration, session invalidation |
| Email verification | `COMPLETED` | Unverified accounts cannot create organizations; single-use token; throttled resend |
| Production hardening | `COMPLETED` | CSP, absolute session lifetime, JSON-only API, sanitized health check, safe redirects |
| SV-01 verified membership | `COMPLETED` | Unverified email claims receive an invitation instead of membership; regression tests cover the service, the invite view, and access denial |
| SV-02 project team isolation | `COMPLETED` | API create and update reject a foreign team with 400; same-organization assignment preserved |
| SV-04 atomic resend admission | `COMPLETED` | Admission and increment share row locks; concurrent probe allows exactly the configured limit |
| SV-05 throttle retention | `COMPLETED` | `purge_throttle_counters` with retention, dry-run, and active-lockout preservation |
| SV-06 reset request limits | `COMPLETED` | Per-IP/address reset limits; identical public response; timing residual documented |
| Email-change verification reset | `COMPLETED` | Changing an address clears verification (save, `update()`, and `bulk_update()`); invitation acceptance re-reads the locked account; organization creation re-reads and locks the owner; comment targets enforce organization scoping |
| Atomic project creation | `COMPLETED` | HTML and API create the project and creator's lead membership in one transaction |
| CI quality gates | `COMPLETED` | GitHub Actions with PostgreSQL, checks, deploy checks, static collection, migrations, tests, formatting and a blocking lint subset; least-privilege permissions |
| Production configuration fail-fast | `COMPLETED` | Wildcard hosts, short secrets, non-HTTPS site/CSRF origins, and unusable SMTP/sender settings are rejected at startup; regression-tested |
| Notification credential handling | `COMPLETED` | Telegram token no longer logged through the request URL; WhatsApp bearer authentication added; both covered by tests |
| Backup and restore rehearsal | `COMPLETED` (local) | PostgreSQL 17 dump restored into a disposable database, migrations and counts verified, health/homepage checked, resources removed. Production host and scale remain unverified |
| Reverse-proxy reference | `COMPLETED` (documented) | `deploy/nginx.conf.example` for TLS termination, loopback Uvicorn, overwritten forwarded headers, hashed static files, and no media route |

Not included: multi-factor authentication, distributed-attack protection beyond
per-IP counters (proxy rate limiting remains the outer layer), and removal of
`style-src 'unsafe-inline'` (blocked by inline `style` attributes in templates).

## Public homepage

| Item | Status | Notes |
|---|---|---|
| Public landing page | `COMPLETED` | Anonymous `/` renders the product sections; authenticated visitors redirect to `/dashboard/`; 9 tests; desktop and mobile layouts checked in a browser |

## Immediate next steps (in order)

1. **Deployment rehearsal**: complete `DEPLOYMENT.md` on a real host, including
   SMTP delivery, TLS, proxy headers, and a restored backup.
2. **Web Push live check**: deliver a real notification to a subscribed browser on
   a secure origin. The code path is tested; the push-service round trip is not.
3. **Visual check of the admin pages**: `/admin/ops/` is covered by rendering
   tests but has never been opened in a browser.
4. **Measurement at scale**: re-run the query-count and `EXPLAIN` harness on a
   larger data volume (the current ceiling is 40 tasks) and decide then whether a
   `(organization, created_at)` index is warranted for list pages.
5. **Offline bundle on Linux**: generate and verify a manylinux bundle on the
   actual target; only Windows x86_64/Python 3.13 has been exercised.

## Deliberately deferred (with reason)

| Item | Why deferred |
|---|---|
| Celery + Redis | The outbox already provides durability and retry; a broker adds an operational component with no current requirement |
| WebSockets / real-time | No requirement; polling/refresh suffices |
| Token/JWT API auth | Session auth covers the current same-origin clients; needs an ADR if introduced |
| OpenAPI schema | Nice-to-have; adds a dependency |
| Multi-factor authentication | Out of scope for the current milestone |
| File attachments | Not requested; adds storage/validation surface |
| Admin charts and CSV exports | Tables and HTML answer the current questions; a charting/export dependency adds a download surface that needs its own tests |
| Embedded video in admin help | No requirement established one, and it would add media handling to the admin |
| Kubernetes | Explicitly out of scope |

## Rules for changing this roadmap

- Do not mark a phase `COMPLETED` without a passing verification recorded in its
  phase report.
- Adding infrastructure requires an ADR.
- If scope grows, add a phase rather than silently widening an existing one.
