# Security verification

Verification dates: 2026-11-14 through 2026-11-15, Asia/Tehran.

Reviewed HEAD: `ffc1110bc4221017d4f52c49a67766c0360deb8e` on `master`.
This report records independent observations against that revision and the current
local environment. Historical status documents are not evidence for these results.

## A. Executive summary

**NOT READY.** Password policy, token handling, most membership checks, production
headers, and the existing regression suite work in the tested environment. However,
an unverified account claiming somebody else's email can receive direct membership
and read organization data. The project API also accepts a foreign organization's
team ID and exposes that team's name. Both issues were reproduced against PostgreSQL.

The current Django installation is clean relative to the official pinned wheel.
The previously reported password-validator bypass is absent. This verification
did not reinstall Django or change application security logic.

The full suite passed: **264 tests in 258.130 seconds**, exit 0. A separate focused
rerun passed **93 tests in 86.933 seconds**, exit 0. Seventeen additional diagnostic
tests reproduced both working protections and security failures. Diagnostic tests
that assert the observed vulnerability can pass; their success does not mean the
requirement passed. Formatting passes; lint fails with 128 findings.

## B. Verification matrix

VERIFIED means directly tested or independently confirmed for the stated scope.
PARTIALLY VERIFIED identifies material coverage or deployment limitations. FAILED
means a requirement was demonstrably unmet.

| Area | Status | Evidence and limits |
|---|---|---|
| Django installation integrity | VERIFIED | Django 6.1.3 matches the pin, all 3,699 RECORD hashes match, and 3,689 package files match the wheel authenticated by PyPI's SHA-256. Historical repair provenance is unknown. |
| Password validation | VERIFIED | Real validator aggregation, registration HTTP requests, and reset HTTP submissions reject short/common/numeric/similar passwords. Strong form and registration samples accepted; repository tests exercise a successful reset. |
| Login abuse protection | PARTIALLY VERIFIED | Pair/IP increments, normalization, lockout, expiry, and clearing pass tests. Successful login also clears the entire IP counter; shared-NAT and distributed attack limitations remain. |
| Counter concurrency and cleanup | FAILED | Three rounds of eight concurrent inserts plus eight updates had no lost increments. Resend admission allowed eight requests at limit two. Expired records persist; no cleanup routine found. |
| IP trust configuration | PARTIALLY VERIFIED | Default ignores XFF; trusted mode selects last literal IP. IPv6, empty, malformed, bracketed and port-bearing inputs tested. Actual proxy/header replacement and network access restrictions untested. |
| Password recovery | PARTIALLY VERIFIED | Same public redirects, expiry, replay rejection, password/session invalidation and real validators verified. Synchronous email introduces an observable timing branch; no reset-request rate limit exists in the application. |
| Email verification | PARTIALLY VERIFIED | Registration does not authenticate automatically. Account binding, timeout, password/state invalidation, replay and invalid-token rejection verified. Resend concurrency fails. |
| Organization verification enforcement | PARTIALLY VERIFIED | Unverified ordinary users cannot create through HTML; API organization POST returns 405. Direct-add membership grants access without verified identity. Service/admin operations are trusted paths, not universal verification gates. |
| Invitation compatibility | PARTIALLY VERIFIED | Verified invitation flow, wrong-email rejection and expiry pass. An unverified matching-email account can accept if it possesses the token; direct-add bypasses inbox/token proof entirely. Acceptance mutates state on GET. |
| CSP | PARTIALLY VERIFIED | Actual production-setting response headers checked on six representative pages. Application policy present, admin and admin operations absent. Browser execution/console checks not performed. |
| Session security | FAILED | Secure/HttpOnly/Lax cookies, 43,200-second age, logout and reset invalidation work. Session writes extend expiration, contradicting the documented absolute lifetime. |
| API renderer | VERIFIED | Actual production-setting authenticated requests return JSON; Accept: text/html returns 406. Development retains BrowsableAPIRenderer. |
| Health endpoint | VERIFIED | Success payload and simulated 503 payload checked. Exception details stay out of public response and remain in diagnostic logs. Real infrastructure failure and log retention not exercised. |
| Tenant isolation | FAILED | Most object/slug/query access checks pass, including revoked membership. Foreign team payload creates a cross-tenant project relation and discloses the team name. |
| Full regression suite | VERIFIED | Current HEAD: 264 tests, exit 0, 258.130 seconds. Focused rerun: 93 tests, exit 0, 86.933 seconds. |
| Production configuration checks | VERIFIED | check and production check --deploy pass with no warnings; migration drift check passes with database access. This is configuration verification, not deployed infrastructure verification. |

## C. Findings

### SV-01 — Unverified email claims can acquire organization membership

- **Severity:** Critical.
- **Location:** `apps/organizations/services.py:31`, `add_or_invite_member()`;
  `apps/accounts/backends.py:18`, `EmailBackend.authenticate()`;
  `apps/organizations/views.py:191`, `accept_invitation()`.
- **Evidence:** Created an unverified account for `victim@example.com`. An owner
  adding that address caused `add_or_invite_member()` to return `membership`, not
  an invitation. The account signed in with its chosen password and received HTTP
  200 for organization detail without opening a verification link or possessing an
  invitation token. The normal invite view delegates to this service.
- **Impact:** An attacker who registers a victim's address before an administrator
  adds it can obtain the victim's intended access. Member access was directly
  reproduced. Administrator access is an inference from the same service accepting
  and assigning the administrator role. Exploitation requires the later legitimate
  membership-add action; knowing an arbitrary address alone grants no membership.
- **Recommended action:** Do not directly grant membership to an unverified email
  claim. Require proof of the intended mailbox before membership activation, and
  review both existing-account addition and invitation acceptance consistently.
  Keep correct-email and invitation-token checks. Any change requires approval.
- **Blocks production:** Yes.

### SV-02 — Project API accepts foreign team IDs and leaks team names

- **Severity:** High.
- **Location:** `apps/api/serializers.py:47`, `ProjectSerializer`;
  `apps/api/views.py:112`, `ProjectViewSet`; `apps/projects/models.py`,
  `Project.clean()`; `templates/projects/project_detail.html`.
- **Evidence:** Authenticated organization A's owner, POSTed a project under A's
  API slug with organization B's team ID, and received HTTP 201. The saved project
  belongs to A while its team belongs to B. Opening A's project detail rendered B's
  confidential team name. The model has a same-organization check, but ordinary
  serializer save does not call `full_clean()` and the serializer has no team scope
  validation. The update path shares this serializer; update exploitation was not
  separately executed.
- **Impact:** Cross-tenant relationship injection, foreign-object existence probing
  and confirmed disclosure of another organization's team name. Broader access to
  that team's members or other records was not demonstrated.
- **Recommended action:** Scope and validate the team relationship on API create
  and update, preserving the model invariant and returning a controlled 400 for a
  foreign ID. Add focused regression coverage with an approved correction.
- **Blocks production:** Yes.

### SV-03 — Session lifetime is renewed by session writes

- **Severity:** Medium.
- **Location:** `config/settings/base.py:157`, session policy;
  `apps/organizations/views.py`, `organization_switch()`;
  Django `SessionBase.get_expiry_date()`.
- **Evidence:** Recorded a logged-in session's database expiry. Advanced the clock
  one hour and switched organizations. Database expiry advanced approximately one
  hour too. No absolute `_session_expiry` deadline is established at sign-in.
  `SESSION_SAVE_EVERY_REQUEST=False` prevents read-only refreshes but does not
  prevent refreshes when the session is modified. Logout deleted the session.
- **Impact:** A session can survive beyond the documented twelve hours from
  sign-in if it is modified. It is not a conventional sliding expiry on every
  request; it is renewed on writes.
- **Recommended action:** Decide whether an absolute sign-in deadline is required.
  If so, enforce an absolute timestamp. Otherwise explicitly approve and document
  the actual lifetime policy. Do not claim the current setting is absolute.
- **Blocks production:** Yes until the security policy discrepancy is resolved.

### SV-04 — Concurrent verification resends bypass admission limits

- **Severity:** Medium.
- **Location:** `apps/accounts/throttling.py:217`,
  `verification_resend_allowed()` and `record_attempt()`.
- **Evidence:** Eight independent database connections reached the allowance check
  concurrently with `VERIFICATION_RESEND_MAX=2`. All eight returned True. The probe
  synchronized read boundaries using a barrier; it retained real PostgreSQL writes.
  Eight actual SMTP deliveries were not attempted. Counters themselves stop
  incrementing once locked, but callers still return True after that point.
- **Impact:** Concurrent requests can trigger more verification emails than the
  configured limit. Ordinary sequential tests do not establish admission safety.
- **Recommended action:** Make allowance consumption and its allow/deny result
  atomic, including both applicable scopes, with consistent locking order.
- **Blocks production:** Yes unless an independently verified external limit
  mitigates the burst and the residual behavior is explicitly accepted.

### SV-05 — Expired throttle records accumulate

- **Severity:** Medium.
- **Location:** `apps/accounts/throttling.py:76`, `seconds_remaining()`;
  `apps/accounts/models.py`, `ThrottleCounter`.
- **Evidence:** A counter expired for 89 days no longer blocked requests but
  remained after lookup. Source search found no purge command, scheduled cleanup,
  retention policy or TTL. Reuse resets the window, not the row; successful login
  deletes only its current pair and IP rows. Resend rows have no success deletion.
- **Impact:** Attackers can grow persistent database state by varying email/IP
  identifiers. Operational impact depends on traffic and database capacity.
- **Recommended action:** Define retention and arrange bounded periodic cleanup
  of obsolete counters without removing live lockouts. No new infrastructure is
  necessary merely to define and operate cleanup.
- **Blocks production:** Yes until retention and edge request limits are provided
  or the capacity risk is explicitly accepted.

### SV-06 — Password reset exposes a timing branch and lacks request throttling

- **Severity:** Medium.
- **Location:** `apps/accounts/views.py:49`, `DeskFlowPasswordResetView`;
  installed Django `PasswordResetForm.save()` and `send_mail()`.
- **Evidence:** Known and unknown addresses have the same HTTP redirect and public
  destination. However, known accounts synchronously execute email delivery while
  unknown accounts do not. Injecting 200 ms delivery latency measured approximately
  224 ms versus 2 ms. This is controlled branch evidence, not a real SMTP timing
  measurement. The view and form have no application reset-request rate limit.
- **Impact:** Public-body equality does not guarantee timing indistinguishability.
  Requests can also cause repeated reset emails and consume SMTP/worker capacity.
  Account takeover through tokens was not demonstrated.
- **Recommended action:** Verify edge abuse limits, define reset-request limits
  and evaluate response timing under representative SMTP conditions. Select a
  bounded delivery/timing strategy based on evidence; do not add infrastructure
  or split timeout settings without a requirement.
- **Blocks production:** Yes until abuse controls are demonstrated and the
  enumeration risk is addressed or explicitly accepted.

### SV-07 — CSP exemption includes custom operational pages

- **Severity:** Low.
- **Location:** `config/settings/base.py:169`,
  `CONTENT_SECURITY_POLICY_EXEMPT_PREFIXES`; `apps/core/middleware.py`.
- **Evidence:** Production-setting HTTP 200 responses from `/admin/ops/` and
  `/admin/` have no CSP. Application pages include script-src self, object-src none,
  base-uri self, form-action self and frame-ancestors none. Inline style attributes
  in project/application templates substantiate the retained style exception.
- **Impact:** The application policy meaningfully constrains scripts and embedding,
  but provides no CSP protection on exempt pages. Inline styles remain permitted.
  Installed admin templates include nonce-aware script attributes; the need for a
  blanket exemption across every admin path has not been proven.
- **Recommended action:** Retain exceptions pending compatibility work. Exercise
  admin and operational pages in a browser and assess narrower exemptions or
  nonce-compatible coverage in an approved follow-up. Do not remove exceptions
  automatically.
- **Blocks production:** No by itself; browser compatibility verification remains
  a deployment prerequisite.

### SV-08 — Throttle resilience and successful-login clearing have limits

- **Severity:** Informational.
- **Location:** `apps/accounts/throttling.py`, `seconds_remaining()`,
  `record_attempt()`, `clear_login_failures()`; `EmailBackend.authenticate()`.
- **Evidence:** Database-error injection confirmed logged, fail-open reads and
  clears. Writes also catch DatabaseError in source. Successful login deletes the
  source IP counter as well as its email/IP pair; existing tests require this.
- **Impact:** A counter-specific outage removes throttling. A complete user-database
  outage still prevents authentication: fail-open does not make the whole login
  system available. From source inspection, an attacker with a working account
  can reset an IP's spraying budget before reaching its limit. Requests already
  in flight may pass a lockout read before another request locks the counter;
  no strict concurrent login-admission cap was established.
- **Recommended action:** Monitor throttle failures and keep independent edge
  request limits. Consider whether successful login should clear a global IP
  failure budget in a separately approved policy change.
- **Blocks production:** No by itself; an external abuse-control layer is required.

### SV-09 — Production file logging does not capture the apps logger hierarchy

- **Severity:** Low.
- **Location:** `config/settings/base.py:230`, LOGGING loggers;
  `config/settings/production.py:77`, file handler and root handlers.
- **Evidence:** Production attaches the rotating file handler to root only.
  `apps`, `django` and `django.db.backends` explicitly use console handlers with
  propagation disabled. Health/throttle diagnostics therefore reach console, not
  the root file handler. Health tests verified exception diagnostic content.
- **Impact:** Operators relying solely on `deskflow.log` would miss relevant
  application/security diagnostics. Exception traces may contain sensitive data;
  access and retention of console logs need controls.
- **Recommended action:** Verify durable console collection or approve explicit
  file-handler routing. Validate access controls, retention and redaction in staging.
- **Blocks production:** Only if no durable, controlled console-log collection exists.

### SV-10 — Quality checks and security-test coverage need follow-up

- **Severity:** Informational.
- **Location:** Existing tracked Python files and
  `tests/test_password_reset.py`, `test_password_validators_are_enforced()`.
- **Evidence:** Ruff reports 128 findings: RUF012 83, UP037 20, RUF100 12, F401 6,
  I001 4, BLE001 1, SIM102 1, SIM117 1. No fixes were applied. The original reset
  validator test mocks the aggregate validator; that test alone cannot detect a
  bypass inside Django. Independent HTTP probes now confirm actual runtime policy.
- **Impact:** A green historical suite did not establish all security requirements.
  Lint is not clean at HEAD, independently of this report.
- **Recommended action:** Retain behavioral regression cases for these findings
  when approved fixes are made. Handle unrelated lint cleanup separately.
- **Blocks production:** No by itself.

## D. Test evidence

### Repository and dependency evidence

`git status --short` at resumed inspection showed `M .gitignore` and `?? CLAUDE.md`.
The current user diff adds `docs/` and `AGENTS.md` ignore entries. Both files were
preserved. The earlier conversation had a different .gitignore diff; this resumed
verification treats the current user state as authoritative.

`git log -7 --oneline` confirmed these consecutive commits, newest first:

```text
ffc1110 style(security): tidy test imports
3ffeefe docs(security): record completed hardening phases
7b521f4 fix(security): harden production configuration
b2cce4a feat(accounts): add email verification
5f3826c feat(accounts): implement secure password recovery
dd68bf6 feat(security): add login abuse protection and hardening fixes
995a130 feat(admin): complete operational administration
```

The security diff from `995a130` to HEAD and relevant implementation files were
inspected. The final cleanup diff changes test imports only.

All runtime commands used `.venv/Scripts/python.exe`: Python 3.13.7, Django 6.1.3.
The earlier bare-python/system-pip mismatch is not evidence about the venv used
here. `requirements/base.txt` pins Django 6.1.3. `pip check` exited 0.

Inspection of `.venv/Lib/site-packages/django/contrib/auth/password_validation.py`
found no error-discarding assignment. SHA-256:

```text
eccaf8bc084009e006abc45eade4c08fe753420dc0015a8138b1b95b37282a21
```

The earlier transcript recorded the modified file as
`7ef0eb3a22e89ddfc2f9cb2ea3411a999c3b3da2efbbc015b40fd93a198a2102`.
Who repaired it and how is not established. No repair was needed in this run.

Independent artifact command, exit 0:

```powershell
.venv/Scripts/python.exe -m pip download --no-deps --only-binary=:all: --index-url https://pypi.org/simple --dest .ruff_cache/security-package-evidence Django==6.1.3
```

The cached download was authenticated independently against the digest fetched
over HTTPS from [PyPI's version metadata](https://pypi.org/pypi/Django/6.1.3/json).
Wheel SHA-256 matched exactly:

```text
a0530e3fdac55d34ccc5893c36f6c57d7a7083064f3d414537e51473648b3290
```

All 3,689 Django package files compared byte-for-byte to that artifact; no
mismatches. Separately, all 3,699 installed RECORD file hashes matched.
If tampering recurs, first preserve the affected package, dist-info, file hashes
and environment metadata; obtain and authenticate the exact pinned wheel; then
restore only Django using `--force-reinstall --no-deps` from that artifact and
repeat the hash and runtime checks. Do not upgrade or patch the application around
a damaged dependency.

### Commands and results

All commands below run from the repository root. No password validators, middleware
or production transport protections were disabled. SMTP delivery was not invoked
against a real mailbox; Django test mail capture applies during test runs.

| Exact command | Exit | Result |
|---|---:|---|
| `.venv/Scripts/python.exe manage.py check` | 0 | No issues; 0 silenced. |
| `.venv/Scripts/python.exe manage.py makemigrations --check --dry-run` | 0 | No changes detected with PostgreSQL access. |
| `.venv/Scripts/python.exe manage.py check --deploy` | 0 | Actual production module, no issues; 0 silenced. Environment below. |
| `.venv/Scripts/python.exe manage.py test tests --noinput` | 0 | 264 tests, OK, 258.130 seconds. |
| `.venv/Scripts/python.exe manage.py test tests.test_security tests.test_password_reset tests.test_email_verification tests.test_production_hardening tests.test_organizations tests.test_api --noinput` | 0 | 93 tests, OK, 86.933 seconds. Includes invitation/tenant cases. |
| `.venv/Scripts/python.exe .ruff_cache/deskflow_security_verification_20261114.py` | 0 | 11 diagnostic tests, 11.936 seconds; runner total 13.895 seconds. |
| `.venv/Scripts/python.exe .ruff_cache/deskflow_production_verification_20261114.py` | 0 | 1 production-response test with multiple assertions, 1.793 seconds; runner total 4.005 seconds. |
| `.venv/Scripts/python.exe .ruff_cache/deskflow_supplemental_verification_20261114.py` | 0 | 5 diagnostic tests, 2.976 seconds; runner total 4.331 seconds. |
| `.venv/Scripts/python.exe -m ruff format --check .` | 0 | 143 files already formatted. |
| `.venv/Scripts/python.exe -m ruff check . --output-format concise` | 1 | 128 findings; 43 fixable, no fixes applied. |
| `.venv/Scripts/python.exe -m pip check` | 0 | No broken requirements. |

Tracked-file formatting was additionally checked with
`$trackedPython = @(git ls-files '*.py')` followed by
`.venv/Scripts/python.exe -m ruff format --check --no-respect-gitignore @trackedPython`:
140 files, exit 0. The equivalent `ruff check --no-respect-gitignore --statistics`
on those files returned the same 128 findings, exit 1. This prevents the user's
ignore change from masking tracked Python files. Ruff version: 0.17.5.

Deploy-check process environment (existing secret and DATABASE_URL loaded from
the local environment/.env, neither printed nor changed):

```powershell
$env:DJANGO_SETTINGS_MODULE='config.settings.production'
$env:DJANGO_ALLOWED_HOSTS='deskflow.example.com'
$env:DJANGO_CSRF_TRUSTED_ORIGINS='https://deskflow.example.com'
.venv/Scripts/python.exe manage.py check --deploy
```

An initial sandboxed migration check could not access PostgreSQL: Windows socket
error 10013, emitted as a migration-history warning. The same command rerun with
authorized local-database access had no warning and no changes. Initial wheel
download also hit sandbox socket restrictions; the authorized retry succeeded.
These were environment access restrictions, not application test failures.
No deploy-check warning was suppressed.

### Diagnostic methodology and coverage limits

The diagnostic scripts are retained locally under ignored `.ruff_cache/` and are
not application-source changes. Each creates/removes its own named test database:
`test_deskflow_security_verification_20261114`,
`test_deskflow_production_verification_20261114`, and
`test_deskflow_supplemental_verification_20261114`. Live application records were
not edited. The normal suites used Django's standard test database lifecycle.

The production response script loads `config.settings.production`, sets test host
and CSRF origin, and collects static files into `.ruff_cache/security-static` using
the production manifest storage. It retains the production middleware and security
settings. HTTPS requests are Django test-client `secure=True` requests, not network
TLS connections. It verifies 200 responses for login, registration, dashboard,
organization detail, admin operations and Django admin; application CSP matches the
configured policy. Cookies were checked on a real login response. API content
negotiation, HTTP-to-HTTPS redirect and health success/failure were also exercised.

Additional runtime policy checks produced:

```text
abc                      -> rejected: too short/common
password123              -> rejected: common
123456789012345           -> rejected: entirely numeric
alexander@example.com     -> rejected: similar to identifying information
v7!River-Cobalt-93-Maple   -> accepted
```

These are synthetic test values. All four weak categories were also submitted
through registration and password-reset HTTP forms without mocking validation.
The reset retained the old password after each rejected submission. Existing tests
exercise valid reset completion, invalid/expired tokens, replay rejection, removal
of the token from the form URL and invalidation of other authenticated sessions.
The installed reset view removes its session token after successful completion.

Both token generators reject tokens older than the configured timeout and accept
tokens just inside it. Email verification invalidates on password change and
verification-state change. The shared `PASSWORD_RESET_TIMEOUT` is intentional and
documented in `docs/SECURITY.md` and `docs/DEPLOYMENT.md`; default 86,400 seconds.
No separate timeout is warranted by this verification.

Counter updates use transactions, row locks, uniqueness and savepoint recovery for
concurrent first insertion. Forty-eight concurrent increments across three fresh
keys produced exactly 16 per key. This verifies those tested insertion/update
interleavings, not all races involving successful-login deletion or outages.
Public requests without a validated IP share the empty-IP pair bucket; malformed
trusted XFF does not restore the IP-level spraying counter. Separate-IP attackers
cannot email-only lock a victim, but users sharing an IP/NAT share its lockout.

Organization middleware revalidates active memberships per request. HTML lookups
scope task/ticket/project/team IDs; API slug permissions require active membership.
Revocation was directly tested on HTML and API. Existing tests cover foreign IDs,
foreign organization switching, member/admin roles, recipient-only notifications,
invitation identity and expiry, and staff-only operations. SV-02 is the confirmed
payload exception; authorization is not universally verified merely because reads
are scoped. The organization creation service itself trusts its caller, and Django
admin remains an operator-privileged path.

Reset/verification token-bearing URLs are not explicitly logged by application
views. Initial requests necessarily contain tokens and may be recorded by web
server/proxy access logs or browser history. No deployment log-redaction evidence
exists. Production's same-origin Referrer-Policy is not evidence that no same-origin
request can ever carry a token URL. Verification redirects to login; reset moves
the token into the session before showing its form.

## E. Deployment verification gaps

No real production or staging deployment was tested. The following are **NOT
VERIFIED**, and cannot be inferred from test-client checks:

- SMTP delivery to a real mailbox, deliverability, and representative SMTP timing.
- HTTPS certificate validity, TLS configuration and external HTTP routing.
- HSTS enforcement behind the production reverse proxy. Only generated headers
  were tested; actual browser/proxy behavior was not.
- Trusted proxy configuration. XFF trust must be enabled only when the proxy
  replaces the header, the backend cannot be reached directly by untrusted clients,
  and the selected last address represents the intended client. Multi-proxy chains
  need explicit review. Production also trusts X-Forwarded-Proto; the proxy must
  overwrite it and prevent direct backend spoofing. The flag alone validates no
  proxy source address.
- Backup restoration, scheduled dispatcher execution and failure alerting.
- Browser-based CSP execution, console violations and full UI interaction.
  Browser tooling was inventoried, but no representative deployed TLS/browser
  session was exercised. Header tests and template inspection do not prove browser
  compatibility or the necessity of every admin exception.
- Production monitoring, durable log collection, access controls and redaction of
  credentials or reset/verification tokens in access/error logs.
- Edge login/reset/resend request limits and behavior under distributed traffic.

## F. Final assessment

**1. NOT READY — critical security issues remain.**

SV-01 and SV-02 require approved, isolated corrective changes and behavioral
regression tests before deployment. Resolve the session-policy discrepancy and
abuse-control findings, then complete representative staging verification. Passing
264 existing tests does not override reproduced identity and tenant-boundary flaws.

## G. Remediation status (2026-11-15)

The findings above are preserved as recorded. They were re-checked against the
code and remediated in Phase 20; evidence is in `PHASE_REPORTS/PHASE-20.md`.

| Finding | Status | Change | Regression tests |
|---|---|---|---|
| SV-01 unverified membership | **FIXED** | `add_or_invite_member()` requires a verified address before direct addition; unverified claims receive an invitation | `tests/test_security_regressions.py::UnverifiedMembershipTests` (5) |
| SV-01 follow-up: invitation acceptance | **FIXED** | The initial remediation assumed the token proved mailbox ownership, but the link is shared by the inviter, not emailed. `Invitation.accept()` now requires `is_email_verified` as well as an address match, inside the locked transaction | `UnverifiedMembershipTests` acceptance cases, `ConcurrentInvitationAcceptanceTests` (1); full suite 288 tests |
| SV-02 foreign team in project API | **FIXED** | `ProjectSerializer.validate_team()` scopes `team` to the active organization on create and update | `ProjectTeamIsolationTests` (4) |
| SV-03 session renewed by writes | **FIXED** | `AbsoluteSessionTimeoutMiddleware` + `user_logged_in` stamp enforce an absolute deadline | `tests/test_auth_hardening.py::AbsoluteSessionTests` (3) |
| SV-04 concurrent resend admission | **FIXED** | `consume_attempts()` checks and increments both scopes under row locks in one transaction | `ResendAdmissionTests`, `ConcurrentResendTests` (2) |
| SV-05 expired counter retention | **FIXED** | `purge_throttle_counters` with retention, dry-run, and active-lockout preservation | `ThrottleRetentionTests` (2) |
| SV-06 reset abuse and timing | **PARTIALLY FIXED** | Per-IP/address reset limits added, same public response; synchronous-delivery timing branch remains | `PasswordResetThrottleTests` (3) |
| SV-07 CSP exemption | **ACCEPTED** | Not changed; needs browser evidence before narrowing | — |
| SV-08 throttle fail-open | **ACCEPTED** | Unchanged by design; edge limits still required | — |
| SV-09 log routing | **FIXED** | Production file handler attached to `apps`, `django`, `django.db.backends` | configuration check only |
| SV-10 quality gates | **PARTIALLY FIXED** | CI added with blocking format + error-level lint; 129 advisory findings documented, not suppressed | workflow not yet run on GitHub |

Production is still not claimed ready: the external verification gaps in
section E remain open, and no deployment was performed.

### Change integrity

No application source, dependency version, installed Django package, user ignore
rule or existing guidance file was changed in this verification. No commit, push,
amend, reset, Git configuration change or attribution trailer was introduced.
The report is locally ignored by the user's `docs/` rule; it has not been staged.
Local evidence scripts, wheel and collected static files remain under ignored
`.ruff_cache/`. No environment files or secrets were staged.

Preserved-file SHA-256 values recorded during verification:

```text
.gitignore  0834e9f87d3e4ef500a3700476dff44e4c7e8ebf34853157f75d30e2aab42899
CLAUDE.md   3142f90e7fb5bf6773b03c3b35d04d3140ae9c568dd12d96688696ece7564288
```

## H. Master audit findings (2026-11-15)

Independent audit at revision `41d6c4b`. These are new findings; sections A–G
above are preserved as recorded.

| ID | Area | Severity | Finding | Status |
|---|---|---|---|---|
| F-01 | Authentication | High | Changing an account's email kept `email_verified_at`, so Django admin could attach a verified state to an address nobody proved | **FIXED** — `User.save()` clears verification whenever the address changes |
| F-02 | Invitations | Medium | `Invitation.accept()` re-read only `email_verified_at`; a stale user instance or a concurrent email change could pass the address check | **FIXED** — the account row is locked and both address and proof are re-read inside the transaction |
| F-03 | Membership | Medium | `create_organization()` trusted its caller; the verified gate existed only in the HTTP view, so a direct service caller could create an owner membership for an unverified account | **FIXED** — the service now requires a verified owner |
| F-04 | Comments | Low | `add_comment()` accepted a task or ticket from another organization when called directly | **FIXED** — the target's organization must match the service argument |
| F-05 | API consistency | Low | API project creation omitted the creator's lead membership that the HTML path creates | **FIXED** — both surfaces now add the creator as lead |
| F-06 | Admin | Informational | Django admin can create or activate a `Membership` for an unverified account | **ACCEPTED** — operator-trusted path; documented in `SECURITY.md` |
| F-07 | Enumeration | Informational | Registration reports that an email is already registered | **ACCEPTED** — deliberate UX trade-off; reset and verification responses remain non-enumerating |
| F-08 | Email delivery | Informational | No real SMTP is configured; verification, invitations, and reset depend on the console backend locally | **DEFERRED** — deployment prerequisite, documented in `DEPLOYMENT.md` |

Verification for this audit: `manage.py check` clean, `makemigrations --check`
clean, focused security suites 31 tests OK, full suite **296 tests, OK** in
285.405 s. Ruff formatting clean; `ruff check .` still reports the 129
pre-existing advisory findings, unchanged in category and count.

## I. Follow-up hardening (2026-11-15)

Second-pass review at `cec553c`; sections A–H are unchanged.

| ID | Severity | Finding | Status |
|---|---|---|---|
| F-09 | Medium | `QuerySet.update()` and `bulk_update()` bypass `User.save()`, so an email written that way kept the previous verification | **FIXED** — `UserQuerySet` clears `email_verified_at` for both paths |
| F-10 | Medium | `create_organization()` trusted the caller's `User` instance, so a stale verified object could create an owner membership for an account now unverified or on a different address | **FIXED** — the account is re-read under `select_for_update()` inside the transaction and that row becomes the owner |
| F-11 | Low | API project creation wrote the project and the creator's lead membership as separate statements | **FIXED** — both API and HTML paths use one transaction |

Verification: `manage.py check` clean, `makemigrations --check` clean, focused
security suites 37 tests OK, full suite **303 tests, OK** in 269.288 s.
Formatting clean; `ruff check .` still reports the same 129 pre-existing
advisory findings.

Release-gate follow-up at `b5d6f74` (2026-11-15): `bulk_update()` iterated a
caller-supplied generator while clearing verification, then passed the exhausted
iterator to Django, so a generator input updated nothing. The iterable is now
materialized once and the same list reaches the guard and the update; a
two-account generator regression test locks it. The installed Django 6.1.3
`password_validation.py` was compared with the pinned wheel and is byte-identical
(SHA-256 `eccaf8bc084009e006abc45eade4c08fe753420dc0015a8138b1b95b37282a21`), and
a real registration POST with a weak password is rejected. Full suite at that
revision: **314 tests, OK** in 301.783 s; formatting clean for 195 files; the 129
advisory Ruff findings are unchanged. No new security finding was introduced by
the public homepage: anonymous `/` renders static product copy, while any
authenticated request redirects to the dashboard before the template is used.

## J. Production-readiness review (2026-11-15)

Review at `bb0579b`, with the production settings loaded under a safe CI-style
environment. No production deployment or real SMTP relay was available; findings
that require external infrastructure remain limitations, not passes.

| ID | Severity | Finding | Status |
|---|---|---|---|
| F-12 | Medium | A notification transport failure logged the full provider URL. Telegram places its bot token in the path, so `deskflow.log` could receive a live credential. | **FIXED** — `post_json()` logs only the hostname and exception class; a regression test asserts the token never appears in captured logs. |
| F-13 | Medium | The WhatsApp provider built the Cloud API request but never sent the configured access token, so a configured integration could not authenticate. | **FIXED** — the token is sent as `Authorization: Bearer …`; tests assert the header and that the token is absent from the URL. Live delivery remains unverified. |
| F-14 | Medium | Production accepted a wildcard `ALLOWED_HOSTS`, a short, low-entropy, or `django-insecure-` secret key, the localhost `SITE_BASE_URL`, the placeholder sender, and SMTP with no host. These fail at runtime or permit host-header abuse instead of failing at startup. | **FIXED** — production settings reject each case with `ImproperlyConfigured`; eight validation tests cover them. |
| F-15 | Low | `/healthz/` combined liveness and readiness, and health responses carried no cache directive. A database outage could cause process restarts, and an intermediary could cache a probe. | **FIXED** — `/healthz/live/` is database-independent; `/healthz/` remains readiness; both send `Cache-Control: no-store`. |

Verification at the final revision: `manage.py check` clean;
`manage.py check --deploy` clean with the CI-style production environment;
`makemigrations --check --dry-run` reports no changes; full suite **326 tests,
OK** in 275.582 s against PostgreSQL 17; `ruff format --check .` clean for 195
files; blocking Ruff subset clean; default ruleset still reports the same 129
advisory findings. `collectstatic` produced 161 hashed files and the production
homepage referenced the hashed `app`/`home` CSS. A 133,978-byte dump was restored
into a disposable database: migrations were in sync, `check` was clean, counts
matched, and `/healthz/` plus `/` returned 200; the rehearsal database and dump
were removed.

Residual risks are unchanged and explicit: the proxy must overwrite forwarded
headers and keep Uvicorn loopback-only; SMTP, TLS, real proxy behavior, provider
delivery, and production-scale/off-host recovery have not been exercised. Backup
files are unencrypted at rest by the local scripts. The `b5d6f74` historical
verification above remains historical; the current counts are the ones in this
section.

Accepted limitations are unchanged: admin may create memberships directly
(operator-trusted), registration reports an existing address by design, there is
no SMTP delivery locally, and invitation acceptance remains a GET on a
token-bearing link.
