"""Phase 6 — team HTML surfaces under enforcement (design §8.1, §7.3)."""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.teams import views as team_views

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


@override_settings(ACCESS_CONTROL_MODE="enforce")
class TeamHtmlAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("team-owner@example.com")
        self.member = make_user("team-member@example.com")
        self.manager = make_user("team-manager@example.com")
        self.organization = make_org("Team auth", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.manager)
        self.team = make_team(self.organization, name="Auth team", creator=self.owner)
        add_team_member(self.team, self.manager, role="team_manager")
        add_team_member(self.team, self.member, role="team_member")

    def test_rank_and_key_predicates_are_gone(self):
        self.assertFalse(hasattr(team_views, "can_manage_team"))
        self.assertFalse(hasattr(team_views, "require_team_manager"))

    def test_a_member_without_a_team_row_cannot_open_the_team(self):
        stranger = make_user("team-stranger@example.com")
        add_member(self.organization, stranger)
        self.client.force_login(stranger)
        listing = self.client.get(reverse("teams:list"))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(list(listing.context["teams"]), [])
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[self.team.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("teams:add_member", args=[self.team.pk])
            ).status_code,
            404,
        )

    def test_a_plain_team_member_reads_but_does_not_manage(self):
        self.client.force_login(self.member)
        detail = self.client.get(reverse("teams:detail", args=[self.team.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertIsNone(detail.context["member_form"])
        self.assertEqual(
            self.client.post(
                reverse("teams:add_member", args=[self.team.pk])
            ).status_code,
            403,
        )
        membership = self.team.memberships.get(user=self.member)
        for name in ("teams:update_member", "teams:remove_member"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        reverse(name, args=[self.team.pk, membership.pk])
                    ).status_code,
                    403,
                )

    def test_a_team_manager_manages_this_team_only(self):
        other = make_team(self.organization, name="Other team", creator=self.owner)
        add_team_member(other, self.member)
        self.client.force_login(self.manager)
        detail = self.client.get(reverse("teams:detail", args=[self.team.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertIsNotNone(detail.context["member_form"])
        # The other team is not visible to this manager (no row, no grant).
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[other.pk])).status_code,
            404,
        )

    def test_the_organization_grant_admits_the_team_but_not_its_roster(self):
        self.client.force_login(self.owner)
        detail = self.client.get(reverse("teams:detail", args=[self.team.pk]))
        self.assertEqual(detail.status_code, 200)
        # ``team.manage_members`` is a team-scope code (design §7.3) and the
        # organization presets do not hold it, so the grant admits the viewer
        # without letting an administrator edit the roster.
        self.assertIsNone(detail.context["member_form"])

    def test_an_organization_admin_can_create_a_team_but_a_member_cannot(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("teams:create")).status_code, 200)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("teams:create")).status_code, 403)

    def test_a_foreign_team_is_404(self):
        other_owner = make_user("team-foreign@example.com")
        other = make_org("Team foreign", other_owner)
        foreign = make_team(other, name="Foreign team", creator=other_owner)
        self.client.force_login(self.owner)
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[foreign.pk])).status_code,
            404,
        )

    def test_team_membership_never_admits_a_project_or_task(self):
        project = make_project(self.organization, self.owner, name="Team project")
        connect_team(project, self.team)
        task = make_task(self.organization, project, self.owner, title="Team work")
        self.client.force_login(self.manager)
        self.assertEqual(
            self.client.get(reverse("projects:detail", args=[project.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("tasks:detail", args=[task.pk])).status_code,
            404,
        )
