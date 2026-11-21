"""Read-only reconciliation report for ``Task.team`` (migration plan §6.3).

Every task whose responsible team is missing, ambiguous or inconsistent with its
project is listed with one reason, so an operator has a worklist instead of a
guess. Nothing is written: this command opens no transaction that changes data,
assigns no team, and clears no assignee.

Identifiers only — the organization slug plus project, task and team ids. No
titles, email addresses or other tenant content is printed.
"""

from __future__ import annotations

import csv

from django.core.management.base import BaseCommand, CommandError

from apps.organizations.models import Organization
from apps.projects.models import ProjectTeam
from apps.tasks.models import Task
from apps.teams.models import TeamMembership

#: One reason per task. ``unassigned_reconcilable`` is the only case a
#: deterministic rule could repair, and it is still a human decision: a project
#: may have gained its first team after the migration ran.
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
        members = self._team_members()
        rows = []
        counts = {reason: 0 for reason in REASONS}
        inspected = 0
        for task in tasks.iterator(chunk_size=500):
            inspected += 1
            reason = self._reason(task, links, members)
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

    def _team_members(self) -> dict:
        """Active team assignments, keyed by team id."""
        members: dict = {}
        pairs = (
            TeamMembership.objects.filter(is_active=True)
            .values_list("team_id", "user_id")
            .iterator(chunk_size=500)
        )
        for team_id, user_id in pairs:
            members.setdefault(team_id, set()).add(user_id)
        return members

    def _reason(self, task, links, members) -> str | None:
        connected = links.get(task.project_id, set())
        if task.team_id is None:
            if not connected:
                return NO_CONNECTED_TEAM
            if len(connected) > 1:
                return AMBIGUOUS_TEAM
            return UNASSIGNED_RECONCILABLE
        if (
            task.team.organization_id != task.organization_id
            or task.team.organization_id != task.project.organization_id
        ):
            return CROSS_ORG_TEAM
        if task.team_id not in connected:
            return TEAM_NOT_CONNECTED
        if task.assignee_id and task.assignee_id not in members.get(
            task.team_id, set()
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
