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
| Rate limiting / lockout | `DEFERRED` | Should be added at the proxy or with `django-axes` before exposure to the internet |
| Email verification on registration | `DEFERRED` | Registration alone grants no data access |
| Password reset flow | `DEFERRED` | Needs an SMTP backend; console backend is used locally |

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
- An invitation can only be accepted by the invited email address.

See `tests/test_organizations.py`, `tests/test_tasks.py`,
`tests/test_tickets.py`, `tests/test_api.py`.

## Data isolation details

- `organization` is denormalized onto `Task` and `Ticket` so isolation is a
  single indexed predicate and does not depend on a join being written
  correctly.
- Team and project membership forms only offer users who are active members of
  the organization, and the model `clean()` methods re-check on save.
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

## Secrets

- `.env` holds the secret key and database credentials, is git-ignored, and is
  never committed. `.env.example` documents every variable with placeholders.
- Settings refuse to start without `DJANGO_SECRET_KEY` rather than falling back
  to a default.
- Telegram/WhatsApp tokens and VAPID keys are read from the environment only.
  No integration credential is ever sent to the browser or logged.
- `manage.py check --deploy` is part of the production checklist.

## Logging and privacy

- Notification logging records event type, recipient id, and channels — never
  message bodies or credentials.
- HTTP transport failures log the URL and exception type; provider error bodies
  are stored on the delivery row for operators, truncated to 2000 characters.

## Production checklist (summary)

Full detail in `DEPLOYMENT.md`: `DEBUG=False`, explicit `ALLOWED_HOSTS`, TLS
redirect and HSTS on, secure cookies on, `collectstatic` executed, database
credentials rotated from the development defaults, and the notification
dispatcher scheduled.
