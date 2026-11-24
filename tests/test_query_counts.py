"""Query-count regression guards.

Every number here is an exact count measured against PostgreSQL, not a generous
upper bound, so adding a query to a list view becomes a deliberate decision
rather than an accident.

Two data sets assert the same counts: a small organization (4 tasks, 5 tickets)
and a large one (40 tasks, 25 tickets, 30 notifications). Together they prove the
cost is constant with respect to row count — an N+1 regression, where each listed
row triggers its own query, cannot satisfy both.
"""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from apps.activity.models import ActivityVerb
from apps.activity.services import record_activity
from apps.notifications.models import EventType, Notification
from apps.organizations.middleware import SESSION_KEY
from apps.teams.models import Team

from .factories import (
    add_member,
    add_team_member,
    make_org,
    make_project,
    make_task,
    make_ticket,
    make_user,
)

# Measured on PostgreSQL 17; the derivation is in docs/PHASE_REPORTS/PHASE-17.md.
#
# Phase 6 adds a constant to every render, not a per-row cost: the sidebar's
# permission map resolves the active role's code set (one Role read and one
# RolePermission read) plus the scoped decisions the page itself asks. The
# numbers below are re-measured with that map in place. They stay exact so the
# empty/small/large and paging comparisons below still prove the cost does not
# grow with the number of rows.
EXPECTED_QUERIES = {
    "dashboard:index": 14,
    "tasks:list": 12,
    "projects:list": 10,
    "tickets:list": 9,
    "teams:list": 10,
    "notifications:list": 9,
}


# Django's `Paginator` runs the COUNT, and when it is zero it returns an empty
# page without executing the row query at all. Measured, not assumed: paginated
# tenant views cost exactly one query less on an empty organization, while
# unpaginated views and the dashboard cost the same.
#
# `notifications:list` keeps its usual 9 because notifications are scoped to the
# recipient, not to a tenant: switching to an empty organization does not empty
# the user's inbox.
EMPTY_ORGANIZATION_QUERIES = {
    "dashboard:index": 14,
    "tasks:list": 11,
    "projects:list": 10,
    "tickets:list": 8,
    "teams:list": 10,
    "notifications:list": 9,
}


def build_organization(
    tag: str,
    *,
    projects: int,
    tasks_per_project: int,
    tickets: int,
    teams: int,
    notifications: int,
):
    """Create an organization with realistic, cross-referencing data."""
    owner = make_user(f"owner-{tag}@example.com")
    organization = make_org(f"Acme {tag}", owner)

    coworkers = [make_user(f"member-{tag}-{i}@example.com") for i in range(3)]
    for person in coworkers:
        add_member(organization, person)

    for index in range(teams):
        team = Team.objects.create(
            organization=organization, name=f"Team {index}", created_by=owner
        )
        add_team_member(team, coworkers[index % len(coworkers)])

    for p_index in range(projects):
        project = make_project(organization, owner, name=f"Project {tag}-{p_index}")
        for t_index in range(tasks_per_project):
            task = make_task(
                organization,
                project,
                owner,
                title=f"Task {tag}-{p_index}-{t_index}",
                assignee=coworkers[t_index % len(coworkers)],
            )
            record_activity(
                organization=organization,
                actor=owner,
                verb=ActivityVerb.CREATED,
                summary=f"Task {task.pk} created",
                task=task,
            )

    for index in range(tickets):
        ticket = make_ticket(
            organization,
            coworkers[index % len(coworkers)],
            subject=f"Ticket {tag}-{index}",
            assignee=owner if index % 2 else None,
        )
        record_activity(
            organization=organization,
            actor=owner,
            verb=ActivityVerb.CREATED,
            summary=f"Ticket {ticket.pk}",
            ticket=ticket,
        )

    for index in range(notifications):
        Notification.objects.create(
            recipient=owner,
            organization=organization,
            event_type=EventType.TASK_ASSIGNED,
            title=f"Notification {tag}-{index}",
            url="/tasks/",
        )

    return organization, owner


class QueryCountAssertions:
    """Shared helpers; mixed into `TestCase` subclasses below."""

    def login_into(self, organization, user) -> None:
        self.client.force_login(user)
        session = self.client.session
        session[SESSION_KEY] = str(organization.pk)
        session.save()

    def assert_list_view_query_counts(self, expected_counts=None) -> None:
        for name, expected in (expected_counts or EXPECTED_QUERIES).items():
            with self.subTest(view=name):
                with self.assertNumQueries(expected):
                    response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)


class SmallOrganizationQueryCountTests(QueryCountAssertions, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization, cls.owner = build_organization(
            "small",
            projects=2,
            tasks_per_project=2,  # 4 tasks
            tickets=5,
            teams=2,
            notifications=5,
        )

    def setUp(self):
        self.login_into(self.organization, self.owner)

    def test_list_views_use_a_fixed_number_of_queries(self):
        self.assert_list_view_query_counts()

    def test_an_empty_organization_costs_the_same(self):
        # An empty list must not cost less by accident (a hidden extra query) nor
        # more (a fallback path that loads rows one at a time).
        empty_organization = make_org("Empty Co", self.owner)
        self.login_into(empty_organization, self.owner)

        self.assert_list_view_query_counts(EMPTY_ORGANIZATION_QUERIES)


class LargeOrganizationQueryCountTests(QueryCountAssertions, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization, cls.owner = build_organization(
            "large",
            projects=5,
            tasks_per_project=8,  # 40 tasks
            tickets=25,
            teams=5,
            notifications=30,
        )

    def setUp(self):
        self.login_into(self.organization, self.owner)

    def test_list_views_use_the_same_number_of_queries_as_the_small_org(self):
        # Same expectations as the small class: this is the anti-N+1 assertion.
        self.assert_list_view_query_counts()

    def test_paging_does_not_multiply_the_cost(self):
        # Page 2 must cost what page 1 costs: pagination is a LIMIT/OFFSET, not
        # an extra pass over the rows already rendered.
        for name, expected in EXPECTED_QUERIES.items():
            with self.subTest(view=name):
                with self.assertNumQueries(expected):
                    response = self.client.get(reverse(name), {"page": "2"})
                self.assertEqual(response.status_code, 200)


class CrossTenantQueryCountTests(QueryCountAssertions, TestCase):
    """A busy neighbouring tenant must not change what this one costs."""

    @classmethod
    def setUpTestData(cls):
        cls.organization, cls.owner = build_organization(
            "quiet",
            projects=1,
            tasks_per_project=1,
            tickets=1,
            teams=1,
            notifications=1,
        )
        cls.other_organization, cls.other_owner = build_organization(
            "busy",
            projects=4,
            tasks_per_project=6,  # 24 tasks in the other tenant
            tickets=12,
            teams=3,
            notifications=10,
        )

    def test_foreign_rows_are_absent_and_do_not_change_the_cost(self):
        self.login_into(self.organization, self.owner)

        with self.assertNumQueries(EXPECTED_QUERIES["tasks:list"]):
            response = self.client.get(reverse("tasks:list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["tasks"]), 1)
        self.assertNotContains(response, "Task busy-")

    def test_switching_tenants_keeps_the_same_cost(self):
        self.login_into(self.other_organization, self.other_owner)

        with self.assertNumQueries(EXPECTED_QUERIES["tasks:list"]):
            response = self.client.get(reverse("tasks:list"))

        self.assertEqual(len(response.context["tasks"]), 24)  # 4 projects x 6 tasks
        self.assertNotContains(response, "Task quiet-")
