"""Dashboard aggregate behaviour.

`tests/test_query_counts.py` proves the page is cheap; these prove it is
*correct*. The two are independent — a page can be fast and wrong, which is
exactly what happened when the organization-wide open count used its own status
list and silently dropped `BACKLOG`.
"""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from apps.organizations.middleware import SESSION_KEY
from apps.tasks.models import Task, TaskStatus
from apps.tasks.services import create_task

from .factories import (
    add_member,
    add_team_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)

OPEN_STATUSES = (
    TaskStatus.BACKLOG,
    TaskStatus.TODO,
    TaskStatus.IN_PROGRESS,
    TaskStatus.BLOCKED,
    TaskStatus.IN_REVIEW,
)
CLOSED_STATUSES = (TaskStatus.DONE, TaskStatus.CANCELLED)

# Five in the open set, plus one unassigned open task.
EXPECTED_ORGANIZATION_OPEN = len(OPEN_STATUSES) + 1
EXPECTED_PERSONAL_OPEN = len(OPEN_STATUSES)


def place_task(organization, project, actor, title, status, assignee=None):
    """Create a task and settle it into `status`.

    `update()` is deliberate: the transition table governs real lifecycle moves,
    whereas this is fixture placement. Walking backlog → done through the table
    would need intermediate steps and would test the transitions rather than the
    aggregate under test.
    """
    task = make_task(organization, project, actor, title=title, assignee=assignee)
    Task.objects.filter(pk=task.pk).update(status=status)
    return task


class DashboardTaskCountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = make_user("owner@example.com")
        cls.organization = make_org("Acme", cls.owner)
        cls.assignee = make_user("assignee@example.com")
        add_member(cls.organization, cls.assignee)
        cls.project = make_project(cls.organization, cls.owner)

        for status in OPEN_STATUSES:
            place_task(
                cls.organization,
                cls.project,
                cls.owner,
                f"open-{status}",
                status,
                assignee=cls.assignee,
            )

        for status in CLOSED_STATUSES:
            place_task(
                cls.organization,
                cls.project,
                cls.owner,
                f"closed-{status}",
                status,
                assignee=cls.assignee,
            )

        # Open, but nobody owns it: counts for the organization, not for a person.
        place_task(
            cls.organization,
            cls.project,
            cls.owner,
            "unassigned-open",
            TaskStatus.TODO,
            assignee=None,
        )

        # A second tenant whose open work must never be counted here.
        cls.other_owner = make_user("other@example.com")
        cls.other_organization = make_org("Globex", cls.other_owner)
        cls.other_project = make_project(cls.other_organization, cls.other_owner)
        for index in range(3):
            place_task(
                cls.other_organization,
                cls.other_project,
                cls.other_owner,
                f"theirs-{index}",
                TaskStatus.TODO,
                assignee=cls.other_owner,
            )

    def login(self, organization, user) -> None:
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(organization.pk)
        session.save()

    def dashboard_context(self) -> dict:
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.status_code, 200)
        return response.context

    def test_fixture_actually_contains_every_status(self):
        # Guards the tests below: if the fixture stopped creating a status, the
        # aggregate assertions would pass for the wrong reason.
        statuses = set(
            Task.objects.filter(organization=self.organization).values_list(
                "status", flat=True
            )
        )
        self.assertEqual(statuses, set(OPEN_STATUSES) | set(CLOSED_STATUSES))

    def test_organization_open_count_includes_every_open_status(self):
        self.login(self.organization, self.assignee)
        context = self.dashboard_context()

        self.assertEqual(context["org_open_tasks"], EXPECTED_ORGANIZATION_OPEN)

    def test_organization_open_count_excludes_finished_work(self):
        self.login(self.organization, self.assignee)
        context = self.dashboard_context()

        # One DONE and one CANCELLED exist in this organization.
        closed = Task.objects.filter(
            organization=self.organization, status__in=CLOSED_STATUSES
        ).count()
        self.assertEqual(closed, 2)
        total = Task.objects.filter(organization=self.organization).count()
        self.assertEqual(context["org_open_tasks"], total - closed)

    def test_backlog_specifically_counts_as_open(self):
        # The regression: BACKLOG was omitted from the organization-wide list.
        place_task(
            self.organization,
            self.project,
            self.owner,
            "extra-backlog",
            TaskStatus.BACKLOG,
            assignee=None,
        )
        self.login(self.organization, self.assignee)
        context = self.dashboard_context()

        self.assertEqual(context["org_open_tasks"], EXPECTED_ORGANIZATION_OPEN + 1)

    def test_personal_open_count_follows_the_same_rule(self):
        self.login(self.organization, self.assignee)
        context = self.dashboard_context()

        # Every open status, assigned to this user; the closed pair and the
        # unassigned task are excluded.
        self.assertEqual(context["open_task_count"], EXPECTED_PERSONAL_OPEN)

    def test_user_without_assignments_sees_zero_but_the_organization_count_holds(self):
        self.login(self.organization, self.owner)
        context = self.dashboard_context()

        self.assertEqual(context["open_task_count"], 0)
        self.assertEqual(context["org_open_tasks"], EXPECTED_ORGANIZATION_OPEN)

    def test_another_tenants_open_tasks_are_never_counted(self):
        self.login(self.organization, self.assignee)
        self.assertEqual(
            self.dashboard_context()["org_open_tasks"], EXPECTED_ORGANIZATION_OPEN
        )

        self.login(self.other_organization, self.other_owner)
        self.assertEqual(self.dashboard_context()["org_open_tasks"], 3)

    def test_closed_statuses_do_not_appear_in_the_personal_task_list(self):
        self.login(self.organization, self.assignee)
        response = self.client.get(reverse("dashboard:index"))

        listed = {task.status for task in response.context["my_tasks"]}
        self.assertTrue(listed)
        self.assertFalse(listed & set(CLOSED_STATUSES))
        self.assertIn(TaskStatus.BACKLOG, listed)


class DashboardTaskOrderingTests(TestCase):
    """`my_tasks` is ordered urgent → high → medium → low, then by due date."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = make_user("owner@example.com")
        cls.organization = make_org("Acme", cls.owner)
        cls.assignee = make_user("assignee@example.com")
        add_member(cls.organization, cls.assignee)
        cls.project = make_project(cls.organization, cls.owner)
        cls.team = make_team(cls.organization, name="Platform", creator=cls.owner)
        connect_team(cls.project, cls.team)
        add_team_member(cls.team, cls.assignee)
        add_team_member(cls.team, cls.owner)

    def login(self):
        self.client.force_login(self.assignee)
        session = self.client.session
        session[SESSION_KEY] = str(self.organization.pk)
        session.save()

    def place(self, title, priority, *, assignee=None, due_date=None):
        return create_task(
            organization=self.organization,
            project=self.project,
            team=self.team,
            title=title,
            priority=priority,
            assignee=assignee or self.assignee,
            due_date=due_date,
            actor=self.owner,
        )

    def listed_titles(self):
        self.login()
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.status_code, 200)
        return [task.title for task in response.context["my_tasks"]]

    def test_priorities_are_ordered_from_urgent_to_low(self):
        # Created in a deliberately unhelpful order; alphabetical ordering of
        # the stored strings would put high first and urgent last.
        self.place("medium-task", "medium")
        self.place("urgent-task", "urgent")
        self.place("low-task", "low")
        self.place("high-task", "high")

        self.assertEqual(
            self.listed_titles(),
            ["urgent-task", "high-task", "medium-task", "low-task"],
        )

    def test_priority_groups_are_secondary_sorted_by_due_date(self):
        from datetime import date

        self.place("urgent-nodate", "urgent")
        self.place("urgent-later", "urgent", due_date=date(2026, 12, 3))
        self.place("urgent-sooner", "urgent", due_date=date(2026, 12, 1))
        self.place("high-task", "high")  # must still come after every urgent task

        self.assertEqual(
            self.listed_titles(),
            ["urgent-sooner", "urgent-later", "urgent-nodate", "high-task"],
        )

    def test_only_partially_populated_priorities_still_order(self):
        self.place("low-task", "low")
        self.place("urgent-task", "urgent")

        self.assertEqual(self.listed_titles(), ["urgent-task", "low-task"])

    def test_other_assignees_and_other_tenants_are_excluded(self):
        teammate = make_user("teammate@example.com")
        add_member(self.organization, teammate)
        add_team_member(self.team, teammate)
        self.place("mine", "medium")
        self.place("not-mine", "urgent", assignee=teammate)

        other_owner = make_user("other@example.com")
        other_org = make_org("Other", other_owner)
        other_project = make_project(other_org, other_owner)
        other_team = make_team(other_org, name="Foreign team", creator=other_owner)
        connect_team(other_project, other_team)
        create_task(
            organization=other_org,
            project=other_project,
            team=other_team,
            title="foreign",
            priority="urgent",
            actor=other_owner,
        )

        self.assertEqual(self.listed_titles(), ["mine"])

    def test_empty_task_list_renders(self):
        self.assertEqual(self.listed_titles(), [])
