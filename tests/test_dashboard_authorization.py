"""Phase 6 — dashboard aggregates use the authorized queryset (design §8.3).

A count must describe only rows the viewer may see, and it must be filtered
before aggregation, not after: the assertions use the aggregate values, not the
list of records that was hidden.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.activity.models import Activity

from .factories import (
    add_member,
    add_project_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_ticket,
    make_user,
)


@override_settings(ACCESS_CONTROL_MODE="enforce")
class DashboardAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("dash-owner@example.com")
        self.member = make_user("dash-member@example.com")
        self.contributor = make_user("dash-contributor@example.com")
        self.organization = make_org("Dashboard auth", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(self.organization, self.owner, name="Dash project")
        self.team = make_team(self.organization, name="Dash team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        add_project_member(self.project, self.contributor, role="project_contributor")
        self.activity = Activity.objects.create(
            organization=self.organization,
            actor=self.owner,
            verb="created",
            summary="Task created",
            task=self.task,
        )
        self.ticket = make_ticket(self.organization, self.member)

    def test_an_unadmitted_member_sees_no_project_figures(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["org_open_tasks"], 0)
        self.assertEqual(response.context["status_breakdown"], [])
        # The member's own ticket activity is internal and still visible; the
        # project activity is not.
        activity_ids = [row.pk for row in response.context["recent_activity"]]
        self.assertNotIn(self.activity.pk, activity_ids)

    def test_an_admitted_member_counts_only_their_project(self):
        self.client.force_login(self.contributor)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["org_open_tasks"], 1)
        self.assertEqual(
            sum(row["total"] for row in response.context["status_breakdown"]), 1
        )
        self.assertIn(
            self.activity.pk,
            [row.pk for row in response.context["recent_activity"]],
        )

    def test_the_organization_grant_counts_every_task(self):
        other = make_project(self.organization, self.owner, name="Second")
        other_team = make_team(
            self.organization, name="Second team", creator=self.owner
        )
        connect_team(other, other_team)
        make_task(self.organization, other, self.owner, title="Second task")
        self.client.force_login(self.owner)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["org_open_tasks"], 2)

    def test_tickets_remain_an_organization_surface(self):
        # The help desk is internal, not project-scoped: every internal member
        # sees its figures regardless of project admission.
        self.client.force_login(self.member)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["org_open_tickets"], 1)

    def test_hiding_the_rows_does_not_hide_the_count(self):
        # Two team members, one task: the unadmitted member's count is zero even
        # though the task exists in their organization.
        self.client.force_login(self.member)
        hidden = self.client.get(reverse("dashboard:index"))
        self.client.force_login(self.contributor)
        visible = self.client.get(reverse("dashboard:index"))
        self.assertEqual(hidden.context["org_open_tasks"], 0)
        self.assertEqual(visible.context["org_open_tasks"], 1)
