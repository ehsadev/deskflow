# ADR-0003 — Custom email-based user model before the first migration

- **Status:** Accepted
- **Date:** 2026-11-12
- **Phase:** 02

## Context

Django's default `User` is keyed on a username. DeskFlow invites colleagues by
email address and has no use for a separate username. Swapping `AUTH_USER_MODEL`
after migrations exist is a painful, error-prone data migration.

## Options considered

1. **Django's default `User`, email in a profile model.** Least work, but login
   needs a username nobody wants, and email uniqueness is not enforced.
2. **Default `User` with username = email.** Works incidentally; adds a redundant
   column and makes "username" semantics confusing.
3. **Custom `AbstractBaseUser` + `PermissionsMixin` keyed on email.** One
   identifier, uniqueness guaranteed by the schema.

## Decision

Option 3, implemented **before** the first `migrate`:

- `email` is `unique` and normalised to lowercase on write.
- `USERNAME_FIELD = "email"`, `REQUIRED_FIELDS = []`.
- `UserManager.create_user` / `create_superuser` are `use_in_migrations = True`.
- A custom `EmailBackend` provides case-insensitive lookup and performs a dummy
  password hash for unknown emails to blunt timing differences.
- `AUTH_USER_MODEL = "accounts.User"` is set from the very first migration.

## Consequences

- Login, registration, and invitation matching all operate on one identifier.
- Any future authentication method (SSO, magic links) maps onto `email` without
  an identity migration.
- Django's `UserCreationForm` had to be subclassed (`RegistrationForm`) because
  the default is username-oriented.
- The admin's user forms were re-declared accordingly.
- **Cost of getting this wrong** is why it was done in Phase 02, before any data
  existed: swapping later would require a table rewrite and reference updates
  across eight apps.
