"""The eight System Role presets (design §7.1–7.3).

These are the definitions a migration writes as global templates
(``organization_id IS NULL, is_system=True``). Each organization then receives
its own instance per template; the template itself is never assignable.

No preset is derived from a role name or a rank: every granted capability is the
explicit permission-code row below. ``member`` holds nothing below
``organization.*``, no project preset holds ``visibility.publish`` or
``visibility.unpublish``, and team roles hold no project or task permission.
"""

from __future__ import annotations

from typing import Final, NamedTuple


class SystemRolePreset(NamedTuple):
    key: str
    name: str
    description: str
    scope_type: str
    permission_codes: tuple[str, ...]


# Design §7.1 — organization scope.
_OWNER: Final = (
    "organization.view",
    "organization.update",
    "organization.view_members",
    "organization.manage_members",
    "organization.manage_roles",
    "organization.transfer_ownership",
    "organization.deactivate",
    "organization.manage_teams",
    "organization.manage_projects",
    "organization.access_all_projects",
    "organization.access_all_teams",
    "project.view",
    "task.view",
    "comment.view",
    "activity.view",
    "team.view",
    "visibility.publish",
    "visibility.unpublish",
)

_ADMIN: Final = (
    "organization.view",
    "organization.update",
    "organization.view_members",
    "organization.manage_members",
    "organization.manage_roles",
    "organization.manage_teams",
    "organization.manage_projects",
    "organization.access_all_projects",
    "organization.access_all_teams",
    "project.view",
    "task.view",
    "comment.view",
    "activity.view",
    "team.view",
    "visibility.publish",
    "visibility.unpublish",
)

# Requirement: an ordinary member sees no project, task, comment, activity or
# team until an explicit ProjectMembership or TeamMembership exists.
_MEMBER: Final = (
    "organization.view",
    "organization.view_members",
)

# Design §7.2 — project scope. No preset holds visibility.publish/unpublish.
_PROJECT_LEAD: Final = (
    "project.view",
    "project.view_members",
    "project.update",
    "project.change_status",
    "project.manage_members",
    "project.manage_teams",
    "task.view",
    "task.create",
    "task.update",
    "task.assign",
    "task.change_status",
    "task.change_priority",
    "task.delete",
    "comment.view",
    "comment.create",
    "comment.manage",
    "activity.view",
    "report.view",
)

_PROJECT_CONTRIBUTOR: Final = (
    "project.view",
    "project.view_members",
    "task.view",
    "task.create",
    "task.update",
    "task.assign",
    "task.change_status",
    "task.change_priority",
    "comment.view",
    "comment.create",
    "activity.view",
    "report.view",
)

# Read-only by construction: exactly the four view permissions, and deliberately
# not project.view_members — a client must never enumerate the internal roster.
_OBSERVER: Final = (
    "project.view",
    "task.view",
    "comment.view",
    "activity.view",
)

# Design §7.3 — team scope. No project or task permission.
_TEAM_MANAGER: Final = (
    "team.view",
    "team.update",
    "team.manage_members",
)

_TEAM_MEMBER: Final = ("team.view",)

SYSTEM_ROLE_PRESETS: Final[tuple[SystemRolePreset, ...]] = (
    SystemRolePreset(
        "owner",
        "Owner",
        "Full administrative control of the organization.",
        "organization",
        _OWNER,
    ),
    SystemRolePreset(
        "admin",
        "Administrator",
        "Administrative control, except ownership transfer and deactivation.",
        "organization",
        _ADMIN,
    ),
    SystemRolePreset(
        "member",
        "Member",
        "Organization membership only; project and team access is granted separately.",
        "organization",
        _MEMBER,
    ),
    SystemRolePreset(
        "project_lead",
        "Project Lead",
        "Runs the project record, its members, and its tasks.",
        "project",
        _PROJECT_LEAD,
    ),
    SystemRolePreset(
        "project_contributor",
        "Project Contributor",
        "Works on tasks and comments inside the project.",
        "project",
        _PROJECT_CONTRIBUTOR,
    ),
    SystemRolePreset(
        "observer",
        "Observer",
        "Read-only project, task, comment, and activity access.",
        "project",
        _OBSERVER,
    ),
    SystemRolePreset(
        "team_manager",
        "Team Manager",
        "Runs the team record and its members.",
        "team",
        _TEAM_MANAGER,
    ),
    SystemRolePreset(
        "team_member",
        "Team Member",
        "Team membership only.",
        "team",
        _TEAM_MEMBER,
    ),
)

SYSTEM_ROLE_KEYS: Final[tuple[str, ...]] = tuple(
    preset.key for preset in SYSTEM_ROLE_PRESETS
)
