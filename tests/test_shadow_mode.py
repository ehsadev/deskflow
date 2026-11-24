"""Phase 6 — Shadow Mode (design §8.8, migration plan §9.7).

``shadow`` computes the new answer but returns the legacy one, so nobody's
access changes; the only new effect is one safe log line per denial. Enforcement
is exercised here through a settings override in the test, never operationally.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access.integration import decision
from apps.organizations.models import Membership
from apps.projects.models import ProjectMembership

from .factories import (
    add_member,
    add_project_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)


@override_settings(ACCESS_CONTROL_MODE="shadow")
class ShadowModeTests(TestCase):
    def setUp(self):
        self.owner = make_user("shadow-owner@example.com")
        self.member = make_user("shadow-member@example.com")
        self.contributor = make_user("shadow-contributor@example.com")
        self.organization = make_org("Shadow", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(
            self.organization, self.owner, name="Shadow project"
        )
        self.team = make_team(self.organization, name="Shadow team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(
            self.organization, self.project, self.owner, title="Confidential title"
        )
        add_project_member(self.project, self.contributor, role="project_contributor")

    def test_shadow_preserves_the_legacy_answer(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            response = self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        # Legacy admits every organization member, so the page still renders.
        self.assertEqual(response.status_code, 200)
        self.assertTrue(logs.output)
        record = logs.output[0]
        self.assertIn("code=task.view", record)
        self.assertIn("legacy=allow", record)
        self.assertIn("new=deny", record)
        self.assertIn(str(self.member.pk), record)
        self.assertIn(str(self.organization.pk), record)
        self.assertIn(str(self.task.pk), record)

    def test_the_record_never_contains_object_content(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        joined = "\n".join(logs.output)
        self.assertNotIn("Confidential title", joined)
        self.assertNotIn(self.member.email, joined)
        self.assertNotIn("shadow-member", joined)

    def test_matching_allow_is_not_recorded(self):
        self.client.force_login(self.contributor)
        with self.assertNoLogs("apps.access.shadow", level="WARNING"):
            response = self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)

    def test_shadow_never_repairs_a_membership(self):
        self.client.force_login(self.member)
        before = ProjectMembership.objects.count()
        with self.assertLogs("apps.access.shadow", level="WARNING"):
            self.client.get(reverse("projects:detail", args=[self.project.pk]))
        self.assertEqual(ProjectMembership.objects.count(), before)
        self.assertFalse(
            ProjectMembership.objects.filter(
                project=self.project, user=self.member
            ).exists()
        )

    def test_an_invalid_mode_falls_back_to_legacy(self):
        with self.settings(ACCESS_CONTROL_MODE="enforced-ish"):
            self.client.force_login(self.member)
            with self.assertNoLogs("apps.access.shadow", level="WARNING"):
                response = self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)

    def test_enforcement_mode_returns_the_new_answer(self):
        # A test-only override: operational enforcement is a release decision.
        with self.settings(ACCESS_CONTROL_MODE="enforce"):
            self.client.force_login(self.member)
            self.assertEqual(
                self.client.get(
                    reverse("tasks:detail", args=[self.task.pk])
                ).status_code,
                404,
            )

    def test_legacy_mode_records_nothing(self):
        with self.settings(ACCESS_CONTROL_MODE="legacy"):
            self.client.force_login(self.member)
            with self.assertNoLogs("apps.access.shadow", level="WARNING"):
                self.assertEqual(
                    self.client.get(
                        reverse("tasks:detail", args=[self.task.pk])
                    ).status_code,
                    200,
                )

    def test_the_comparison_helper_reports_both_answers(self):
        membership = Membership.objects.get(
            organization=self.organization, user=self.member
        )
        request = type(
            "Request",
            (),
            {
                "user": self.member,
                "organization": self.organization,
                "membership": membership,
            },
        )()
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            allowed = decision(
                request, "task.view", project=self.project, legacy="member"
            )
        self.assertTrue(allowed)
        self.assertIn("legacy=allow", logs.output[0])
        self.assertIn("legacy_rule=member", logs.output[0])
