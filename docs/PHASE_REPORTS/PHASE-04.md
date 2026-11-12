# PHASE 04 — Teams

**Status:** `COMPLETED`
**Date:** 2026-11-12
**Commit:** `f557e9a`

## Objective

Group organization members into teams without creating a second, competing
permission system.

## Implemented

- `Team` — organization, name (unique per organization), description, `created_by`.
- `TeamMembership` — team, user, `manager`/`member` role; unique pair; role CHECK.
- `TeamMembership.clean()` asserts the user is an **active member of the
  organization** — a cross-table rule that cannot be a CHECK constraint.
- Views: list (with member counts), create (admin only), detail, add member,
  role update, remove member.
- Forms: `TeamForm` (organization-scoped duplicate-name check),
  `TeamMemberForm` (offers only organization members not already on the team),
  `TeamMembershipRoleForm`.

## Database changes

`teams.0001_initial`: two tables, three constraints.

## Verification (actual output)

`tests/test_teams_projects.py` — `TeamMembershipTests`, `TeamViewsTests`:

- organization member can join a team; outsider is rejected by `full_clean()`
- duplicate team name in one organization raises `IntegrityError`
- admin creates a team (302, row exists); member is refused (**403**, no row)

Fixture note: the first test run surfaced a **test bug**, not an app bug — I had
created the user before the invitation in two invitation tests, so the service
added them directly and returned a `Membership`. The tests were corrected to
create the invitation first; the application behaviour was right.

## Security considerations

- Team creation/management requires `admin` in the active organization.
- Queries are scoped by `organization=request.organization`; a foreign team id
  yields 404.
- Team roles do **not** grant organization permissions; they are organizational
  metadata used for display and (later) routing.

## Limitations

- No automatic team lead from project creation.
- Team membership changes write no activity entry (only organization-level
  membership changes are described in the roadmap).
- No pagination: team lists are page-level and expected to be small.

## Decisions

Teams do not participate in authorization. Keeping one permission axis
(organization role) prevents "why can this person edit that?" investigations.

## Next phase

05 — Projects.
