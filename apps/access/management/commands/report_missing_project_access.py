"""Read-only worklist for the Phase 6 access narrowing (migration plan §8.2a).

Enforcement stops an organization member from seeing a project unless an active
``ProjectMembership`` admits them or their organization role holds
``organization.access_all_projects``. That narrowing is a data decision, not a
migration: no ``RunPython`` may create a ``ProjectMembership``, because doing so
would re-create the implicit inheritance the design removes.

This command is the operator's worklist instead. It lists internal members whose
*historical* work (assigned tasks, authored task comments) sits in a project they
are not admitted to, so an administrator can grant the intended rows one project
at a time through the existing UI.

It is strictly read-only: no membership is created, repaired or deactivated, no
role is edited, and no membership type changes. Output contains identifiers and
counts only — never a task title, a comment body or an email address.
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from apps.access.models import RolePermission
from apps.activity.models import Comment
from apps.organizations.models import Membership, MembershipType, Organization
from apps.projects.models import ProjectMembership
from apps.tasks.models import Task

ACCESS_ALL_PROJECTS = "organization.access_all_projects"


class Command(BaseCommand):
    help = (
        "List internal members whose task history is in a project they are not "
        "admitted to. Read-only: it never grants or repairs access."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--organization",
            required=True,
            help="Organization slug to report.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Emit one JSON object per member/project pair.",
        )

    def handle(self, *args, **options) -> None:
        slug = options["organization"]
        organization = Organization.objects.filter(slug=slug).first()
        if organization is None:
            raise CommandError(f"No organization with slug {slug!r}.")
        if not organization.is_active:
            raise CommandError(f"Organization {slug!r} is inactive.")

        grant_role_ids = set(
            RolePermission.objects.filter(
                permission_id=ACCESS_ALL_PROJECTS
            ).values_list("role_id", flat=True)
        )

        admitted: dict[object, set] = {}
        for user_id, project_id in ProjectMembership.objects.filter(
            project__organization=organization, is_active=True
        ).values_list("user_id", "project_id"):
            admitted.setdefault(user_id, set()).add(project_id)

        history: dict[tuple, dict[str, int]] = {}

        def note(user_id, project_id, field: str) -> None:
            if user_id is None or project_id is None:
                return
            entry = history.setdefault(
                (user_id, project_id), {"assigned_tasks": 0, "comments": 0}
            )
            entry[field] += 1

        for user_id, project_id in Task.objects.filter(
            organization=organization, assignee__isnull=False
        ).values_list("assignee_id", "project_id"):
            note(user_id, project_id, "assigned_tasks")
        for user_id, project_id in Comment.objects.filter(
            organization=organization, task__isnull=False, author__isnull=False
        ).values_list("author_id", "task__project_id"):
            note(user_id, project_id, "comments")

        memberships = {
            membership.user_id: membership
            for membership in Membership.objects.filter(
                organization=organization,
                is_active=True,
                membership_type=MembershipType.INTERNAL,
            ).select_related("organization_role")
        }

        rows = []
        for (user_id, project_id), counts in sorted(
            history.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))
        ):
            membership = memberships.get(user_id)
            if membership is None:
                # Not an active internal member: nothing to provision.
                continue
            if membership.organization_role_id in grant_role_ids:
                # The organization-wide grant already admits them.
                continue
            if project_id in admitted.get(user_id, set()):
                continue
            rows.append(
                {
                    "organization": organization.slug,
                    "user_id": str(user_id),
                    "project_id": str(project_id),
                    "assigned_tasks": counts["assigned_tasks"],
                    "comments": counts["comments"],
                }
            )

        if options["as_json"]:
            for row in rows:
                self.stdout.write(json.dumps(row, sort_keys=True))
        else:
            self.stdout.write(
                f"organization={organization.slug} missing_project_access={len(rows)}"
            )
            for row in rows:
                self.stdout.write(
                    "user_id={user_id} project_id={project_id} "
                    "assigned_tasks={assigned_tasks} comments={comments}".format(**row)
                )
