"""Read-only reconciliation report for ``Task.team`` (migration plan §6.3).

Every task whose responsible team is missing, ambiguous or inconsistent with its
project is listed with one reason, so an operator has a worklist instead of a
guess. Nothing is written: this command opens no transaction that changes data,
assigns no team, and clears no assignee.

Identifiers only — the organization slug plus project, task and team ids. No
titles, email addresses or other tenant content is printed.

The rows read are scoped to the tasks in the report: team assignments only for
the teams those tasks reference, and organization memberships only for the
organizations in scope, so a large installation does not load every membership
in the database (plan §6.10).
"""

from __future__ import annotations

import csv

from django.core.management.base import BaseCommand, CommandError

from apps.organizations.models import Membership, Organization
from apps.projects.models import ProjectTeam
from apps.tasks.models import Task
from apps.teams.models import Team, TeamMembership

#: One reason per task. ``unassigned_reconcilable`` is the only case a
#: deterministic rule could repair, and it is still a human decision: a project
#: may have gained its first team after the migration ran. ``cross_org_team``
#: covers both a task whose own team belongs to another organization and a
#: team-less task whose only connected teams do — neither can be repaired
#: through ``set_task_team()``, so neither is reported as reconcilable.
NO_CONNECTED_TEAM = "no_connected_team"
UNASSIGNED_RECONCILABLE = "unassigned_reconcilable"
AMBIGUOUS_TEAM = "ambiguous_team"
CROSS_ORG_TEAM = "cross_org_team"
TEAM_NOT_CONNECTED = "team_not_connected"
ASSIGNEE_NOT_IN_TEAM = "assignee_not_in_team"

REASONS = (
    NO_CONNECTED_TEAM,
    UNASSIGNED_RECONCILABLE,
    AMBIGUOUS_TEAM,
    CROSS_ORG_TEAM,
    TEAM_NOT_CONNECTED,
    ASSIGNEE_NOT_IN_TEAM,
)

COLUMNS = ("organization", "project_id", "task_id", "team_id", "reason")


class Command(BaseCommand):
    help = (
        "Report tasks whose responsible team is missing or inconsistent "
        "(read-only; nothing is assigned)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization",
            metavar="SLUG",
            default=None,
            help="Limit the report to one organization by slug.",
        )
        parser.add_argument(
            "--format",
            choices=("table", "csv"),
            default="table",
            help="Output format for the rows (default: table).",
        )

    def handle(self, *args, **options):
        tasks = Task.objects.select_related("project", "team", "organization").order_by(
            "organization__slug", "project_id", "created_at", "pk"
        )
        slug = options["organization"]
        if slug:
            organization = Organization.objects.filter(slug=slug).first()
            if organization is None:
                raise CommandError(f"No organization with slug {slug!r}.")
            tasks = tasks.filter(organization=organization)

        links = self._links(tasks)
        scope = tasks.order_by()
        team_ids = {
            team_id
            for team_id in scope.values_list("team_id", flat=True).distinct()
            if team_id
        }
        organization_ids = set(
            scope.values_list("organization_id", flat=True).distinct()
        )
        members = self._team_members(team_ids)
        people = self._active_organization_members(organization_ids)
        team_organizations = self._team_organizations(
            team_ids | {team_id for ids in links.values() for team_id in ids}
        )
        rows = []
        counts = {reason: 0 for reason in REASONS}
        inspected = 0
        for task in tasks.iterator(chunk_size=500):
            inspected += 1
            reason = self._reason(task, links, members, people, team_organizations)
            if reason is None:
                continue
            counts[reason] += 1
            rows.append(
                {
                    "organization": task.organization.slug,
                    "project_id": task.project_id,
                    "task_id": task.pk,
                    "team_id": task.team_id or "",
                    "reason": reason,
                }
            )

        if options["format"] == "csv":
            writer = csv.DictWriter(self.stdout, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        else:
            self._write_table(rows)

        self._write_summary(inspected, len(rows), counts)

    # -- helpers ------------------------------------------------------------

    def _links(self, tasks) -> dict:
        """Connected team ids per project, for the projects in scope."""
        project_ids = set(
            tasks.order_by().values_list("project_id", flat=True).distinct()
        )
        links: dict = {}
        pairs = (
            ProjectTeam.objects.filter(project_id__in=project_ids)
            .values_list("project_id", "team_id")
            .iterator(chunk_size=500)
        )
        for project_id, team_id in pairs:
            links.setdefault(project_id, set()).add(team_id)
        return links

    def _team_members(self, team_ids) -> dict:
        """Active team assignments for the teams in scope, keyed by team id."""
        members: dict = {}
        if not team_ids:
            return members
        pairs = (
            TeamMembership.objects.filter(is_active=True, team_id__in=team_ids)
            .values_list("team_id", "user_id")
            .iterator(chunk_size=500)
        )
        for team_id, user_id in pairs:
            members.setdefault(team_id, set()).add(user_id)
        return members

    def _active_organization_members(self, organization_ids) -> set:
        """Active memberships in scope, as ``(organization_id, user_id)`` pairs.

        Team membership alone is not eligibility: the person must still be an
        active member of the organization the task belongs to.
        """
        if not organization_ids:
            return set()
        pairs = (
            Membership.objects.active()
            .filter(organization_id__in=organization_ids)
            .values_list("organization_id", "user_id")
            .iterator(chunk_size=500)
        )
        return set(pairs)

    def _team_organizations(self, team_ids) -> dict:
        """The owning organization of each team in scope, keyed by team id."""
        organizations: dict = {}
        if not team_ids:
            return organizations
        pairs = (
            Team.objects.filter(pk__in=team_ids)
            .values_list("pk", "organization_id")
            .iterator(chunk_size=500)
        )
        return dict(pairs)

    def _reason(self, task, links, members, people, team_organizations) -> str | None:
        connected = links.get(task.project_id, set())
        if task.team_id is None:
            if not connected:
                return NO_CONNECTED_TEAM
            # Only a team of this task's own organization can be chosen: a
            # foreign candidate makes the task look reconcilable when no
            # remediation through `set_task_team()` can succeed.
            candidates = {
                team_id
                for team_id in connected
                if team_organizations.get(team_id) == task.organization_id
            }
            if not candidates:
                return CROSS_ORG_TEAM
            if len(candidates) > 1:
                return AMBIGUOUS_TEAM
            return UNASSIGNED_RECONCILABLE
        if (
            task.team.organization_id != task.organization_id
            or task.team.organization_id != task.project.organization_id
        ):
            return CROSS_ORG_TEAM
        if task.team_id not in connected:
            return TEAM_NOT_CONNECTED
        if task.assignee_id and not (
            (task.organization_id, task.assignee_id) in people
            and task.assignee_id in members.get(task.team_id, set())
        ):
            return ASSIGNEE_NOT_IN_TEAM
        return None

    def _write_table(self, rows) -> None:
        widths = {
            column: max(len(column), *(len(str(row[column])) for row in rows))
            if rows
            else len(column)
            for column in COLUMNS
        }
        self.stdout.write(
            "  ".join(column.ljust(widths[column]) for column in COLUMNS).rstrip()
        )
        for row in rows:
            self.stdout.write(
                "  ".join(
                    str(row[column]).ljust(widths[column]) for column in COLUMNS
                ).rstrip()
            )

    def _write_summary(self, inspected: int, reported: int, counts: dict) -> None:
        self.stderr.write(
            f"inspected={inspected} valid={inspected - reported} reported={reported}"
        )
        for reason in REASONS:
            self.stderr.write(f"{reason}={counts[reason]}")
