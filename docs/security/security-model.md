# Security Model

DeskFlow's security architecture is designed around **tenant isolation** and **preventing horizontal privilege escalation**. The primary risk is a legitimate user of one organization reading or mutating another organization's data by guessing IDs or editing parameters. All controls are built around preventing that, plus ordinary web risks (CSRF, XSS, credential leakage).

## Threat Model (One Line)

Horizontal privilege escalation: a legitimate user of one organization reading or mutating another organization's data by guessing ids or editing parameters.

## Authentication

- **Custom user model** keyed on email (`USERNAME_FIELD = "email"`), normalized to lowercase on write, matched case-insensitively on read.
- **Passwords** handled exclusively by Django's hashers. No custom hashing, no reversible storage.
- **EmailBackend** performs a dummy hash on unknown emails to reduce the timing difference between "no such account" and "wrong password".
- **Inactive accounts** cannot authenticate (`ModelBackend.user_can_authenticate`).
- **Password validators**: minimum length 10, common-password, numeric, and similarity checks.
- **Session cookies**: `HttpOnly`, `SameSite=Lax`; `Secure` is forced in production settings.
- **Password change** calls `update_session_auth_hash` so the user is not logged out, without weakening the session.

### Not implemented (deliberate, tracked)

| Item | Status | Note |
|---|---|---|
| Multi-factor authentication | `DEFERRED` | Not required by current scope |

## Login Abuse Protection

Failed authentication is counted in the database (`accounts.ThrottleCounter`), not in a process-local cache, so every application worker enforces the same limit.

### Two counters are kept:

1. **Per (email, IP) pair** — stops one client from guessing one account's password.
2. **Per IP alone** — stops one client from spraying many accounts.

### Defaults (configurable via environment):

| Variable | Meaning | Default |
|---|---|---|
| `LOGIN_MAX_FAILURES` | Max failures per (email, IP) pair | `5` |
| `LOGIN_IP_MAX_FAILURES` | Max failures per IP alone | `20` |
| `LOGIN_FAILURE_WINDOW` | Window in seconds | `900` (15 min) |
| `LOGIN_LOCKOUT_DURATION` | Lockout duration in seconds | `900` (15 min) |

### Key properties:

- **No email-only lockout** on purpose: it would let anyone lock a victim out by submitting wrong passwords for their address.
- A **successful login deletes** the counter.
- Inside an active lockout, a failure returns the **same generic form error** as a wrong password. The lockout cannot be used to test whether an address exists.
- `X-Forwarded-For` is ignored unless `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` is enabled for a proxy that overwrites the header; only the last entry is used, and it must parse as an IP literal. A missing or malformed address falls back to `REMOTE_ADDR`.
- **Resend and password-reset allowances** are consumed atomically: the admission check and the increment share one transaction and the same row locks, so concurrent requests cannot all pass the check before any increment lands.
- **Throttle infrastructure errors fail open**: a broken counter must not take the login page down with it.
- **Expired counters do not block anyone** but still occupy rows. Retention is explicit: `manage.py purge_throttle_counters --retention-days 7` deletes only rows whose lockout has ended and whose last update is older than the window.

### Distributed credential stuffing:

Per-IP counters alone do not solve distributed credential stuffing from many addresses. A rate limit at the reverse proxy/CDN is required as the outer layer; the application limit is the second one.

## Email Verification

- **Registration creates an unverified account** and does not start a session. The account can sign in (the address is the identifier), but cannot create an organization until the link is opened.
- **Verification link** carries a token from `EmailVerificationTokenGenerator`, a `PasswordResetTokenGenerator` subclass whose hash includes `email_verified_at`. It is single-use, expires with the same 24-hour timeout, and is invalidated by a password change.
- **Tokens are bound to the account**: a token issued for one user cannot verify another user's id.
- **Resending** uses the same address and is throttled per IP and per address using the same database counters as login throttling (`VERIFICATION_RESEND_MAX`, `VERIFICATION_RESEND_WINDOW`).
- **Membership requires a verified address**: `add_or_invite_member()` adds an existing account directly only when that account has verified its email. An unverified account claiming an address is an unproven claim on it, so the action produces an invitation instead.
- **Invitation acceptance requires a verified address**: `Invitation.accept()` requires the signed-in user's address to match and that address to be verified, re-reading `email_verified_at` inside the transaction. A rejected attempt leaves the invitation pending, and the HTTP view redirects an unverified user to `/accounts/verify/`.

## Authorization

### Organization-Scoped Data Access

Every query, page, and API response is scoped to the active organization. The `CurrentOrganizationMiddleware` resolves `request.organization` from the session and re-validates it against the user's memberships on every request. Object lookups use `get_object_or_404(... organization=request.organization)` so a foreign ID yields 404 rather than a leak.

### Role Hierarchy

| Role | Rank | Inherits |
|---|---|---|
| `owner` | highest | — |
| `admin` | above member | owner |
| `member` | lowest | — |

- Roles are ranked so authorization reads as "at least admin".
- A user may belong to several organizations and switches between them.

### API Permission Gate

The API uses the same gate as the HTML views (`decision()` from `apps/access/integration.py`). The API must never be the weaker door. Scope codes (`HasPermission("project.update", scope="project")`) are checked against the resolved project/object, and a scoped code with no scope object denies rather than widening to the organization.

### Shadow Mode (Phase 6, implemented, not observed)

- The resolver (`apps/organizations/permissions.py`) and per-request mode switch (`apps/access/mode.py`) compute a shadow decision at every converted call site.
- Shadow Mode returns the **legacy decision** at every site, so no user's access has changed, no membership was created, and no session was repaired.
- Evidence is bound to the deployed commit and observation window; a missing, foreign, or mixed tenant is refused rather than re-labelled.
- No real Shadow Mode cycle has been run against deployed data, so `ACCESS_CONTROL_MODE` remains `legacy` and `EXTERNAL_MEMBERSHIP_ROLLOUT` remains `disabled`.

### Access Control Migration Status

| Phase | Status | Notes |
|---|---|---|
| 1–5 | `COMPLETED` | Schema is inert until Phase 6; behaviour tested, not deployed. |
| 6 | `IMPLEMENTED`, not operationally observed | Resolver, mode switch, middleware, call-site conversion, queryset policies, and Shadow Mode tooling exist and are tested, but no Shadow Mode cycle has run. `ACCESS_CONTROL_MODE` = `legacy`; `EXTERNAL_MEMBERSHIP_ROLLOUT` = `disabled`. |
| 7–8 | `PLANNED` | Client surfaces, publishing services, notification audience and payload authorization; cleanup of compatibility columns. |

## Known Security Concerns (from `SECURITY.md`)

- **Session-only API authentication**: no scoped tokens for integrations.
- **No multi-factor authentication**: deferred to later scope.
- **Distributed credential stuffing**: per-IP counters live in the application; a proxy/CDN rate limit is still required as the outer layer.
- **Proxy trust boundary**: documented with reference Nginx config, but no real proxy/TLS deployment observed. Application must remain loopback-only; direct exposure lets a client spoof `X-Forwarded-Proto`.
- **Password-responses**: identical for known and unknown addresses, but known addresses still perform synchronous delivery, so timing can differ.
- **Throttle reads and writes fail open** when the counter table is unavailable; external request limits remain the outer defence.
- **Django admin and direct `Membership` writes** are operator-trusted paths and do not repeat the verified-email gate that `add_or_invite_member()` enforces.
- **Admin pages** are exempt from the application CSP pending browser-verified compatibility work; inline `style` attributes keep `style-src` permissive on application pages.
- **Data backups** contain personal data and are git-ignored but unencrypted at rest.

## Security Testing

The test suite includes:

- `tests.test_security` — sequential login throttle tests (`LOGIN_THRESHOLD` = 3/99).
- `tests.test_auth_hardening` — concurrency tests for login failure counting (`ConcurrentLoginTests`).
- `tests.test_security_regressions` — regression tests ensuring no prior fixes were lost.
- `tests.test_auth_hardening` — `ConcurrentResendTests` (asserts post-race counter state).
- `tests.test_shadow_mode` — Shadow Mode observation tests (Phase 6).
- `tests.test_authorization_integration` — API authorization integration tests.
- `tests.test_organization_html_authorization` — HTML authorization tests.
- `tests.test_api_authorization` — API authorization tests.
- `tests.test_access_control_settings` — access control settings tests.
- `tests.test_permissions` — permission catalog tests.
- `tests.test_legacy_role_compat` — legacy role compatibility tests.

All authorized-access and denied-access scenarios are tested, including concurrent race conditions and boundary cases.