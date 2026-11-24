"""The authoritative permission catalog (design §6.1–6.3).

Every ``Permission`` row is seeded from this tuple. Permission codes are
application-controlled identifiers: no admin, form or API creates one, and a
code is never reused. Adding a permission is a new migration, never a tenant
action.

Records are ``(code, description, category, scope_type)``:

- ``code`` — ``scope.entity.action``, the stable identifier;
- ``description`` — the human sentence shown by the role editor;
- ``category`` — grouping for the role editor UI;
- ``scope_type`` — the scope at which the permission may be granted. A role may
  hold a permission at its own scope or a narrower one, never a wider one
  (design §5.4).
"""

from __future__ import annotations

from typing import Final

PermissionRecord = tuple[str, str, str, str]

# Category labels used by the role editor, matching design §6.1–6.3.
CATEGORY_ORGANIZATION: Final = "organization"
CATEGORY_ADMISSION: Final = "admission"
CATEGORY_PROJECT: Final = "project"
CATEGORY_TASK: Final = "task"
CATEGORY_COMMENT: Final = "comment"
CATEGORY_ACTIVITY: Final = "activity"
CATEGORY_REPORT: Final = "report"
CATEGORY_VISIBILITY: Final = "visibility"
CATEGORY_TEAM: Final = "team"

PERMISSIONS: Final[tuple[PermissionRecord, ...]] = (
    # --- Design §6.1 — organization scope -----------------------------------
    (
        "organization.view",
        "View the organization's details.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.update",
        "Rename or edit the organization. No surface exists yet.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.deactivate",
        "Deactivate the organization. Reserved for a future surface.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.view_members",
        "View the organization's member list.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.manage_members",
        "Invite, remove, and change the organization role of members.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.manage_roles",
        "Create, edit, and deactivate role definitions.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.transfer_ownership",
        "Transfer organization ownership to another member.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.manage_teams",
        "Create teams and delete existing ones.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.manage_projects",
        "Create projects.",
        CATEGORY_ORGANIZATION,
        "organization",
    ),
    (
        "organization.access_all_projects",
        "Admission to every project of the organization.",
        CATEGORY_ADMISSION,
        "organization",
    ),
    (
        "organization.access_all_teams",
        "Admission to every team of the organization.",
        CATEGORY_ADMISSION,
        "organization",
    ),
    # --- Design §6.2 — project scope ----------------------------------------
    ("project.view", "View the project.", CATEGORY_PROJECT, "project"),
    (
        "project.view_members",
        "View the project's member list.",
        CATEGORY_PROJECT,
        "project",
    ),
    ("project.update", "Edit the project.", CATEGORY_PROJECT, "project"),
    (
        "project.manage_members",
        "Add and remove project members.",
        CATEGORY_PROJECT,
        "project",
    ),
    (
        "project.manage_teams",
        "Change which teams are linked to the project.",
        CATEGORY_PROJECT,
        "project",
    ),
    (
        "project.change_status",
        "Archive or complete the project.",
        CATEGORY_PROJECT,
        "project",
    ),
    ("task.view", "View tasks in the project.", CATEGORY_TASK, "project"),
    ("task.create", "Create tasks in the project.", CATEGORY_TASK, "project"),
    ("task.update", "Edit tasks in the project.", CATEGORY_TASK, "project"),
    ("task.assign", "Assign tasks in the project.", CATEGORY_TASK, "project"),
    (
        "task.change_status",
        "Change a task's status.",
        CATEGORY_TASK,
        "project",
    ),
    (
        "task.change_priority",
        "Change a task's priority.",
        CATEGORY_TASK,
        "project",
    ),
    (
        "task.delete",
        "Delete tasks. No delete surface exists yet.",
        CATEGORY_TASK,
        "project",
    ),
    ("comment.view", "View task comments.", CATEGORY_COMMENT, "project"),
    ("comment.create", "Add task comments.", CATEGORY_COMMENT, "project"),
    (
        "comment.manage",
        "Moderate and delete comments. Reserved for a future surface.",
        CATEGORY_COMMENT,
        "project",
    ),
    ("activity.view", "View a task's activity timeline.", CATEGORY_ACTIVITY, "project"),
    (
        "report.view",
        "View project reports. Reserved for a future surface.",
        CATEGORY_REPORT,
        "project",
    ),
    (
        "report.export",
        "Export project reports. Seeded but not wired to any surface (AC-19).",
        CATEGORY_REPORT,
        "project",
    ),
    (
        "visibility.publish",
        "Publish project content to clients.",
        CATEGORY_VISIBILITY,
        "project",
    ),
    (
        "visibility.unpublish",
        "Retract published project content from clients.",
        CATEGORY_VISIBILITY,
        "project",
    ),
    # --- Design §6.3 — team scope -------------------------------------------
    ("team.view", "View the team.", CATEGORY_TEAM, "team"),
    ("team.update", "Edit the team's metadata.", CATEGORY_TEAM, "team"),
    (
        "team.manage_members",
        "Add, remove, and change the role of team members.",
        CATEGORY_TEAM,
        "team",
    ),
    (
        "team.delete",
        "Delete the team. Reserved for a future surface.",
        CATEGORY_TEAM,
        "team",
    ),
)

# Convenience lookup used by the seed migrations and by tests.
PERMISSION_CODES: Final[tuple[str, ...]] = tuple(code for code, *_ in PERMISSIONS)

#: The maximum permission set an external (client) membership may receive.
#: It is exactly the seeded ``observer`` preset: the four ``*.view`` codes and
#: nothing else (design §7.2, §9.3). A project role assigned to an external
#: member must be a subset of this set, so ``project_lead``,
#: ``project_contributor`` and any custom role that carries a write, publish or
#: roster permission are refused (migration plan §5.3).
EXTERNAL_PERMISSION_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "project.view",
        "task.view",
        "comment.view",
        "activity.view",
    }
)

#: Codes an external (client) membership must never hold, whatever a role row
#: says (design §12 step 3). The design states the set as rules, so the rules
#: are kept here and applied to the catalog instead of hand-copying a second
#: list that could drift from it:
#:
#: * every ``organization``- and ``team``-scoped code — an external membership
#:   holds no organization role and no team assignment (§5.5, §5.7);
#: * ``project.manage_*`` — roster and team-link administration;
#: * ``task.assign`` — assigning colleagues' work;
#: * every ``report`` and ``visibility`` code — reporting and publication.
#:
#: Classification is structural, never name-guessing: scope and category come
#: from each catalog record, and the two code-shaped rules are listed explicitly.
#:
#: This set is defence in depth, not the external boundary.
#: ``EXTERNAL_PERMISSION_ALLOWLIST`` is the boundary (§7.2, §9.3): a code in
#: neither set is still refused for an external member by the allowlist, so the
#: two sets cannot disagree in the permissive direction. They are disjoint, and
#: a test pins that.
INTERNAL_ONLY_SCOPES: Final[frozenset[str]] = frozenset({"organization", "team"})
INTERNAL_ONLY_CATEGORIES: Final[frozenset[str]] = frozenset(
    {CATEGORY_REPORT, CATEGORY_VISIBILITY}
)
INTERNAL_ONLY_CODES: Final[frozenset[str]] = frozenset({"task.assign"})
INTERNAL_ONLY_CODE_PREFIXES: Final[tuple[str, ...]] = ("project.manage_",)


def _is_internal_only(record: PermissionRecord) -> bool:
    """Whether design §12 step 3 forbids this catalog entry to external members."""
    code, _description, category, scope_type = record
    if scope_type in INTERNAL_ONLY_SCOPES:
        return True
    if category in INTERNAL_ONLY_CATEGORIES:
        return True
    if code in INTERNAL_ONLY_CODES:
        return True
    return code.startswith(INTERNAL_ONLY_CODE_PREFIXES)


INTERNAL_ONLY_PERMISSIONS: Final[frozenset[str]] = frozenset(
    record[0] for record in PERMISSIONS if _is_internal_only(record)
)
