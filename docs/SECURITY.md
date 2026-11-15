# Security

## Threat model in one line

The primary risk is **horizontal privilege escalation**: a legitimate user of one
organization reading or mutating another organization's data by guessing ids or
editing parameters. Everything below is built around preventing that, plus the
ordinary web risks (CSRF, XSS, credential leakage).

## Authentication

- Custom user model keyed on email (`USERNAME_FIELD = "email"`), email
  normalised to lowercase on write and matched case-insensitively on read.
- Passwords handled exclusively by Django's hashers. No custom hashing, no
  reversible storage.
- `EmailBackend` performs a dummy hash on unknown emails to reduce the timing
  difference between "no such account" and "wrong password".
- Inactive accounts cannot authenticate (`ModelBackend.user_can_authenticate`).
- Password validators: minimum length 10, common-password, numeric, and
  similarity checks.
- Session cookies are `HttpOnly`, `SameSite=Lax`; `Secure` is forced in
  production settings.
- Changing a password calls `update_session_auth_hash` so the user is not
  logged out, without weakening the session.

### Not implemented (deliberate, tracked)

| Item | Status | Note |
|---|---|---|
| Multi-factor authentication | `DEFERRED` | Not required by current scope |

### Login abuse protection

Failed authentication is counted in the database (`accounts.ThrottleCounter`),
not in a process-local cache, so every application worker enforces the same
limit.

- Two counters are kept: the (normalised email, client IP) pair and the client
  IP alone. A pair lockout stops one client guessing one password; an IP lockout
  stops one client spraying many accounts.
- **There is no email-only lockout** on purpose: it would let anyone lock a
  victim out by submitting wrong passwords for their address.
- Defaults: 5 failures per pair in 15 minutes, 20 per IP in 15 minutes, each
  followed by a 15-minute temporary lockout. Every value is configurable
  (`DJANGO_LOGIN_MAX_FAILURES`, `DJANGO_LOGIN_IP_MAX_FAILURES`,
  `DJANGO_LOGIN_FAILURE_WINDOW`, `DJANGO_LOGIN_LOCKOUT_DURATION`).
- A successful login deletes the counter, and every failure inside an active
  lockout returns the same generic form error as a wrong password. The lockout
  therefore cannot be used to test whether an address exists.
- `X-Forwarded-For` is ignored unless `DJANGO_LOGIN_TRUST_X_FORWARDED_FOR` is
  enabled for a proxy that overwrites the header; only the last entry is used
  and it must parse as an IP literal. A missing or malformed address falls back
  to `REMOTE_ADDR`.
- Resend and password-reset allowances are consumed atomically: the admission
  check and the increment share one transaction and the same row locks, so
  concurrent requests cannot all pass the check.
- Throttle infrastructure errors fail open and are logged: a broken counter
  must not take the login page down with it.
- Expired counters do not block anyone but still occupy rows. Retention is
  explicit: `manage.py purge_throttle_counters --retention-days 7` deletes only
  rows whose lockout has ended and whose last update is older than the window.
  Schedule it (see `DEPLOYMENT.md`); it is safe to re-run.

Distributed credential stuffing from many addresses is **not** solved by
per-IP counters alone. Keep a rate limit at the reverse proxy/CDN as the outer
layer; the application limit is the second one.

### Email verification

Registration creates an **unverified** account and does not start a session.
The account can sign in (the address is not a login credential beyond being
the identifier), but it cannot create an organization until the link is
opened.

- The link carries a token from `EmailVerificationTokenGenerator`, a
  `PasswordResetTokenGenerator` subclass whose hash includes
  `email_verified_at`. It is therefore single-use, expires with the same
  24-hour timeout, and is invalidated by a password change.
- Tokens are bound to the account: a token issued for one user cannot verify
  another user's id.
- Resending uses the same address and always answers with the same page. The
  send is throttled per IP and per address (`DJANGO_VERIFICATION_RESEND_MAX`,
  `DJANGO_VERIFICATION_RESEND_WINDOW`) using the same database counters as
  login throttling.
- **Membership requires a verified address.** `add_or_invite_member()` adds an
  existing account directly only when that account has verified its email. An
  unverified account claiming an address is an unproven claim on it, so the
  action produces an invitation instead. Membership is granted only after the
  account verifies that address **and** presents the invitation.
- **Invitation acceptance requires a verified address.** The invitation link is
  created for the inviter to share; the application does not email it, so the
  token is not proof of mailbox ownership. `Invitation.accept()` requires the
  signed-in user's address to match and that address to be verified, re-reading
  `email_verified_at` inside the transaction. A rejected attempt leaves the
  invitation pending, and the HTTP view redirects an unverified user to
  `/accounts/verify/pending/`.
- **Verification is bound to one address.** Changing an account's email
  (including through Django admin) clears `email_verified_at`; the old token
  also stops matching because its hash includes the address. The new address
  must be verified before the account can create an organization or accept an
  invitation.
- **Queryset writes are guarded too.** `QuerySet.update()` and `bulk_update()`
  bypass `Model.save()`, so `UserQuerySet` overrides both: any write that
  includes `email` clears `email_verified_at` in the same statement (or adds the
  field to `bulk_update`). The guard is conservative — it also clears the flag
  when an update writes the same address — which keeps the model the single
  boundary for email changes without database triggers.

### Password recovery

`/accounts/password-reset/` uses Django's own `PasswordResetView`,
`PasswordResetConfirmView`, and token generator; nothing is hand-rolled.

- The request form answers with the same redirect whether or not the address
  exists, and mail is only generated for active accounts with a usable
  password.
- Tokens are single-use: the token hash covers the password and last-login
  state, so completing a reset invalidates the link. They expire after 24 hours
  (`DJANGO_PASSWORD_RESET_TIMEOUT`).
- The `SetPasswordForm` runs the same `AUTH_PASSWORD_VALIDATORS` as the rest of
  the application.
- Completing a reset changes the password hash, which makes Django flush every
  other session through its session auth hash check. The new password must then
  be used to sign in.
- The token is stored in the session and the browser is redirected to a
  token-free URL, so it is not sent in a `Referer` header or rendered into the
  page.
- Requests are bounded per IP and per address
  (`DJANGO_PASSWORD_RESET_REQUEST_MAX`, `DJANGO_PASSWORD_RESET_REQUEST_WINDOW`).
  Over-limit requests still receive the same redirect and no mail.
- Production sends mail through the SMTP settings in `DEPLOYMENT.md`; the
  development backend prints to the console.
- **Residual, not solved in-process:** known and unknown addresses execute
  different work (one delivers mail synchronously, the other does not), so a
  timing observer can still distinguish them even though the response is
  identical. Measure this against the real relay and keep an edge request
  limit; moving delivery off the request path would close it and is not
  implemented here.

## Authorization

Three layers, all server-side:

1. **Tenant context.** `CurrentOrganizationMiddleware` resolves the active
   organization from the session and re-validates it against active memberships
   on *every* request. A stale or forged session id is ignored, not trusted.
2. **Role checks.** `role_required(minimum)` compares ranked roles
   (`member` 10 < `admin` 20 < `owner` 30). Administrative actions require
   `admin`; granting or changing an `owner` requires `owner`.
3. **Object scoping.** Object lookups include the organization:
   `get_object_or_404(Task, pk=pk, organization=request.organization)`. A
   foreign id therefore produces 404, not a 403 that confirms existence.

The REST API uses the same model through `IsOrganizationMember` /
`IsOrganizationAdmin`, and resolves the organization from the URL slug — never
from a client-supplied id. `request.membership` is attached by the permission
class so viewsets cannot accidentally skip the check.

### Invariants protected by tests

- A user from organization B cannot read, list, or transition a task or ticket
  in organization A (404 / absent from list).
- A member cannot invite, create teams, create projects, or change roles (403).
- A foreign user cannot switch the session to an organization they do not
  belong to (404).
- The last owner cannot be removed, and nobody can remove themselves.
- An invitation can only be accepted by the invited, **verified** email
  address; unverified, revoked, expired, and already-accepted invitations
  create no membership. Acceptance locks the account row and re-reads both the
  address and its proof, so a stale instance or a concurrent email change
  cannot slip through.
- Creating an organization requires a verified owner in the service. The
  account is re-read with `select_for_update()` inside the transaction, so a
  stale instance, a changed email, or revoked verification cannot create an
  owner membership. Lock order is account-only, which cannot deadlock against
  invitation acceptance's invitation→account order.
- A comment target must belong to the organization passed to the service; a
  cross-organization task or ticket is rejected before anything is written.

See `tests/test_organizations.py`, `tests/test_tasks.py`,
`tests/test_tickets.py`, `tests/test_api.py`.

## Data isolation details

- `organization` is denormalized onto `Task` and `Ticket` so isolation is a
  single indexed predicate and does not depend on a join being written
  correctly.
- Team and project membership forms only offer users who are active members of
  the organization, and the model `clean()` methods re-check on save.
- Project creation through HTML and the REST API writes the project and the
  creator's `lead` membership in one transaction; a failure while recording the
  membership leaves no project behind.
- Notifications are scoped to `recipient=request.user`; another user's
  notification id yields 404.

## Web application hardening

- CSRF middleware is enabled for all state-changing views; every form includes
  `{% csrf_token %}`. Organization switching, role changes, removal, status
  transitions, and assignment are all POST-only (`@require_POST`).
- Templates auto-escape by default. The only `|safe` usage is on field help
  text supplied by Django itself; comment bodies are rendered with
  `linebreaksbr`, which escapes first.
- `X_FRAME_OPTIONS = "DENY"` and `SECURE_CONTENT_TYPE_NOSNIFF` in production.
- Logout is POST-only (Django 5+ behaviour), so a link cannot sign users out.
- The Django admin requires `is_staff`; it is not reachable by ordinary members.
- Redirect targets taken from a request body (`next`) are validated with
  Django's `url_has_allowed_host_and_scheme` through `apps.core.http`. Absolute
  URLs for another host and protocol-relative values such as `//evil.example`
  fall back to a safe default.
- `/healthz/live/` reports process liveness without touching the database;
  `/healthz/` reports readiness and only `ok`/`unavailable`. Exception text is
  written to the server log, never to the public response. Both are
  `Cache-Control: no-store`.
- The REST API renders JSON only in production; the browsable API is enabled by
  `development.py` alone.
- Production sends a `Content-Security-Policy` with `script-src 'self'`,
  `object-src 'none'`, `base-uri 'self'`, `form-action 'self'` and
  `frame-ancestors 'none'`. `style-src` still allows inline styles because the
  templates use `style` attributes; extracting those rules into `app.css` is the
  remaining step before that exception can be removed. Admin paths are exempt
  because Django's admin depends on inline script.

### Session lifetime

A session is valid for 12 hours from sign-in (`DJANGO_SESSION_COOKIE_AGE`,
configurable), instead of Django's two-week default. This is an **absolute**
deadline: Django rewrites the session row's expiry whenever the session is
modified, so `AbsoluteSessionTimeoutMiddleware` stamps the sign-in time in the
session and ends it once the configured age has elapsed, regardless of later
writes such as switching organizations. Sessions created before the stamp
existed start their clock on the next request rather than being logged out.
Logout ends the session immediately, and a password change or reset invalidates
other sessions through the session auth hash. Sessions are not tied to browser
close, so reopening the browser within the window keeps the user signed in.

## Secrets

- `.env` holds the secret key and database credentials, is git-ignored, and is
  never committed. `.env.example` documents every variable with placeholders.
- Settings refuse to start without `DJANGO_SECRET_KEY` rather than falling back
  to a default. Production also rejects keys shorter than 50 characters, with fewer
  than 5 distinct characters, or with a `django-insecure-` prefix; a wildcard
  `ALLOWED_HOSTS`; a non-HTTPS `SITE_BASE_URL` or CSRF origin; the console/locmem
  email backend; SMTP without a host; and the placeholder sender.
- Telegram/WhatsApp tokens and VAPID keys are read from the environment only.
  No integration credential is ever sent to the browser or logged. WhatsApp
  sends its access token as a bearer header, not in the URL.
- `manage.py generate_vapid_keys --write-env` writes the private key to a file
  and prints only the public key; the private key never appears in terminal
  output, so it cannot reach a log or a transcript.
- `manage.py check --deploy` is part of the production checklist.

## Web Push

A push subscription is a **capability URL**: whoever holds the endpoint and keys
can trigger notifications in that browser. Three rules follow from that.

1. **Ownership is enforced, not taken over.** `push_subscribe` looks up the
   endpoint first. If it belongs to another account the request is refused with
   `403`; it is never reassigned. Taking it over would divert another user's
   notifications to the attacker's browser.
2. **The endpoints are narrow.** Authentication, POST-only, CSRF-protected,
   shape-validated, `https`-only endpoints, base64url keys, a per-user cap, and
   deactivation scoped to `user=request.user`.
3. **Data flows one way.** Only `WEBPUSH_VAPID_PUBLIC_KEY` reaches a page. The
   private key stays in settings, and the provider records only a subscription id
   and HTTP status on failure — never the endpoint or the push service's body.

**Open-redirect protection.** The notification URL is untrusted input rendered
into a privileged browser surface. `sw.js` resolves it against
`self.location.origin` and discards anything that is not same-origin `http(s)`,
falling back to `/notifications/`. `notificationclick` only focuses clients on
the same origin and only calls `openWindow` with the sanitised path.

**Service worker headers.** `/sw.js` is public (it contains no user data) and is
served with `Service-Worker-Allowed: /` and `Cache-Control: no-store`, so a
deployment cannot leave a browser running stale worker code.

**Limitations.** Web Push requires a secure context. A `denied` browser
permission cannot be undone by the application; the UI says so instead of
re-prompting. Real delivery requires a reachable push service, which the test
suite deliberately never contacts.

## Logging and privacy

- Production attaches the rotating file handler to the `apps`, `django`, and
  `django.db.backends` loggers as well as root; those loggers set
  `propagate = False`, so a root-only file handler would have hidden
  application and security diagnostics from `deskflow.log`.
- Notification logging records event type, recipient id, and channels — never
  message bodies or credentials.
- HTTP transport failures log only the provider hostname and exception class.
  The full URL is never logged because Telegram embeds its bot token in the path.
  Provider error bodies are stored on the delivery row for operators, truncated
  to 2000 characters; the dispatcher does not log request headers or URLs.

## Production checklist (summary)

Full detail in `DEPLOYMENT.md`: `DEBUG=False`, explicit `ALLOWED_HOSTS`, TLS
redirect and HSTS on, secure cookies on, `collectstatic` executed, database
credentials rotated from the development defaults, and the notification
dispatcher scheduled.
