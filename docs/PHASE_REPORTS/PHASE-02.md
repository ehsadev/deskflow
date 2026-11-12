# PHASE 02 — Identity and authentication

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

A custom user model and a complete, safe authentication flow, in place before any
tenant data exists.

## Implemented

- `apps/accounts/models.py` — `User(AbstractBaseUser, PermissionsMixin)` keyed on
  a unique `email`; `UserManager` with `create_user` / `create_superuser` and
  `use_in_migrations = True`; email normalized to lowercase on save.
- `apps/accounts/backends.py` — `EmailBackend` with case-insensitive lookup and a
  dummy password hash for unknown addresses.
- Views: login (class-based, `redirect_authenticated_user`), POST-only logout,
  registration, profile with two actions (details, password).
- Forms: `EmailAuthenticationForm`, `RegistrationForm` (duplicate-email check),
  `ProfileForm`, `PasswordChangeForm` (validates the current password and runs
  Django's validators).
- `apps/accounts/admin.py` — admin for the custom model with re-declared fieldsets
  and add form.
- Templates: `accounts/login.html`, `register.html`, `profile.html`, shared
  `base.html`, and a form partial. One stylesheet, no JS build step.

## Database changes

`accounts.0001_initial` — the first domain migration. Because
`AUTH_USER_MODEL` was set before `migrate`, no later swap was needed.

## Verification (actual output)

Covered by `tests/test_accounts.py` (18 tests):

- email normalization, missing-email rejection, display-name fallback, superuser flags
- case-insensitive authentication, wrong password, unknown email, inactive user
- login view sets `_auth_user_id`
- registration creates and signs in the user; duplicate email is refused
- profile requires login; profile update; wrong current password refused;
  successful password change keeps the session valid
- `/healthz/` reports database ok

```
Ran 114 tests in ~90s
OK
```

## Security considerations

- Passwords only ever handled by Django's hashers; no custom crypto.
- Dummy hash on unknown email to reduce user-enumeration timing signal.
- Password minimum length raised to 10 via the validators configuration.
- Registration grants **no** organization access — a deliberate contrast with
  "sign up and see everything" designs.
- Logout is POST-only, so a GET link cannot sign a user out.

## Limitations

- No password reset, no email verification, no rate limiting (listed in
  `SECURITY.md` and `PROJECT_STATUS.md`).
- Registration is open; in a real deployment an invitation-only mode may be
  preferable. Not implemented because it was not requested.

## Decisions

ADR-0003 (custom user model). `display_name` is derived (`full_name` or the email
local part) so templates never render a blank actor.

## Next phase

03 — Organizations: tenancy, roles, invitations, and the isolation model.
