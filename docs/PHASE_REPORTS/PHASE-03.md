# PHASE 03 — Organizations and membership

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

The tenancy boundary, role model, invitation flow, and — most importantly —
organization-level data isolation that is enforced on the server and proven by
tests.

## Implemented

- `Organization` — name, unique generated slug, description, active flag,
  `created_by`; CHECK constraint that the name is non-empty.
- `Membership` — organization + user + ranked role + active flag; unique pair;
  role CHECK; deactivation rather than deletion so history keeps attribution.
- `Invitation` — email, role, UUID token, `expires_at` (+14 days), `accepted_at`,
  `revoked_at`; **partial** unique constraint allowing only one pending invitation
  per (organization, email); `accept()` locks the invitation, verifies the email,
  creates or reactivates the membership, and marks acceptance — in one transaction.
- `roles.py` — `Role` choices and ranked helpers (`role_at_least`,
  `roles_at_least`).
- `permissions.py` — `get_membership`, `require_role`, and the
  `organization_required` / `role_required` view decorators.
- `middleware.py` — `CurrentOrganizationMiddleware`: one query loads active
  memberships, resolves the session's organization id against them, and attaches
  `organization`, `membership`, `organization_role`, `memberships`.
- `services.py` — `create_organization` (owner membership in the same
  transaction), `add_or_invite_member`, `remove_member` (last-owner protection).
- Views for list/create/detail/switch/invite/role-update/remove/accept.
- `context_processors.organization_context` for templates.

## Database changes

`organizations.0001_initial`: three tables, two unique constraints, one partial
unique constraint, two role CHECK constraints, one membership index.

## Verification (actual output)

`tests/test_organizations.py` (23 tests) — all passing, including:

- creator becomes owner; slug collision produces `same-name-2`
- non-member gets **403** on the organization detail; member gets 200
- member cannot invite (**403**, no invitation row created); admin can add an
  existing user directly
- invitation accept creates membership with the invited role and marks the token
  consumed; wrong email **403**/**ValidationError**; expired invitation refused
- duplicate pending invitation refused
- last owner cannot be removed; removal deactivates and preserves the row;
  self-removal refused
- middleware: first membership becomes active; switching requires membership
  (foreign slug → 404); a user with no membership is redirected to the
  organization list and has no session key

```
Ran 114 tests in ~90s
OK
```

## Security considerations

- Session organization id is **re-validated on every request**; editing the
  cookie cannot grant access.
- Invitation acceptance is bound to the invited email and re-checked under
  `select_for_update`, so concurrent accepts cannot double-consume.
- Role escalation is constrained: only an owner may grant or modify owner.
- Foreign organization slugs return 404 from the switch view.

## Correction applied after Phase 15

The original `organization_required` raised `PermissionDenied` for a signed-in
user with no membership. That was correct for authorization but wrong for the
product: a freshly registered account was sent to `/dashboard/` and shown a bare
403 with no way forward. It now redirects to the organization list. The test that
asserted the 403 was updated to assert the redirect plus a reachable
destination (`test_user_without_membership_is_sent_to_organization_list`).

No isolation property changed: with no membership there is no tenant data in
scope either way.

## Limitations

- Removing a membership does not revoke a pending invitation for the same email
  (noted as technical debt).
- Invitation emails are not sent; the link is displayed in the UI and the message
  so an administrator can deliver it out of band.

## Decisions

ADR-0004 (isolation strategy: denormalized organization column, session
re-validation, scoped lookups, ranked roles).

## Next phase

04 — Teams.
