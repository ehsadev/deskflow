"""Regression coverage for SV-01 (identity) and SV-02 (tenant relations)."""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from apps.organizations.models import Invitation, Membership
from apps.organizations.roles import Role
from apps.organizations.services import add_or_invite_member
from apps.projects.models import Project
from apps.teams.models import Team

from .factories import add_member, make_org, make_project, make_user


class UnverifiedMembershipTests(TestCase):
    """SV-01: an unverified address claim must not receive membership."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_unverified_existing_account_is_invited_not_added(self):
        attacker = make_user("victim@example.com", verified=False)

        outcome, obj = add_or_invite_member(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )

        self.assertEqual(outcome, "invitation")
        self.assertIsInstance(obj, Invitation)
        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=attacker
            ).exists()
        )

    def test_unverified_account_cannot_read_organization(self):
        attacker = make_user("victim@example.com", verified=False)
        add_or_invite_member(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        self.client.force_login(attacker)

        response = self.client.get(
            reverse("organizations:detail", args=[self.organization.slug])
        )

        self.assertEqual(response.status_code, 403)

    def test_invite_view_reports_an_invitation_for_an_unverified_account(self):
        attacker = make_user("victim@example.com", verified=False)
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse("organizations:invite_member", args=[self.organization.slug]),
            {"email": "victim@example.com", "role": Role.MEMBER},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invitation created")
        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=attacker
            ).exists()
        )

    def test_verified_existing_account_is_still_added_directly(self):
        member = make_user("member@example.com")

        outcome, obj = add_or_invite_member(
            organization=self.organization,
            email="member@example.com",
            role=Role.ADMIN,
            invited_by=self.owner,
        )

        self.assertEqual(outcome, "membership")
        self.assertEqual(obj.user, member)
        self.assertEqual(obj.role, Role.ADMIN)
        self.assertTrue(obj.is_active)

    def test_unverified_account_can_join_with_an_invitation_token(self):
        attacker = make_user("victim@example.com", verified=False)
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )

        membership = invitation.accept(attacker)

        self.assertEqual(membership.organization, self.organization)
        self.assertTrue(membership.is_active)


class ProjectTeamIsolationTests(TestCase):
    """SV-02: the project API must not attach a foreign organization's team."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.other_owner = make_user("other@example.com")
        self.other_organization = make_org("Globex", self.other_owner)
        self.foreign_team = Team.objects.create(
            organization=self.other_organization,
            name="Globex Secret Team",
            created_by=self.other_owner,
        )
        self.own_team = Team.objects.create(
            organization=self.organization,
            name="Acme Platform",
            created_by=self.owner,
        )
        self.client.force_login(self.owner)
        self.list_url = reverse(
            "api-v1:project-list", kwargs={"org_slug": self.organization.slug}
        )

    def test_create_rejects_a_foreign_team(self):
        response = self.client.post(
            self.list_url,
            {"name": "Cross tenant", "team": self.foreign_team.pk},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("team", response.json())
        self.assertFalse(
            Project.objects.filter(
                organization=self.organization, name="Cross tenant"
            ).exists()
        )

    def test_update_rejects_a_foreign_team(self):
        project = make_project(self.organization, self.owner, name="Own project")
        url = reverse(
            "api-v1:project-detail",
            kwargs={"org_slug": self.organization.slug, "pk": project.pk},
        )

        response = self.client.patch(
            url, {"team": self.foreign_team.pk}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 400, response.content)
        project.refresh_from_db()
        self.assertIsNone(project.team)

    def test_same_organization_team_is_accepted(self):
        response = self.client.post(
            self.list_url,
            {"name": "Own team project", "team": self.own_team.pk},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        project = Project.objects.get(
            organization=self.organization, name="Own team project"
        )
        self.assertEqual(project.team, self.own_team)

    def test_update_to_a_same_organization_team_is_accepted(self):
        project = make_project(self.organization, self.owner, name="Unassigned")
        url = reverse(
            "api-v1:project-detail",
            kwargs={"org_slug": self.organization.slug, "pk": project.pk},
        )

        response = self.client.patch(
            url, {"team": self.own_team.pk}, content_type="application/json"
        )

        self.assertEqual(response.status_code, 200, response.content)
        project.refresh_from_db()
        self.assertEqual(project.team, self.own_team)


class MembershipRevocationTests(TestCase):
    """Revoked membership stays revoked on the next request."""

    def test_revoked_membership_cannot_open_the_organization(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        member = make_user("member@example.com")
        add_member(organization, member)

        membership = Membership.objects.get(organization=organization, user=member)
        membership.is_active = False
        membership.save(update_fields=["is_active"])

        self.client.force_login(member)
        response = self.client.get(
            reverse("organizations:detail", args=[organization.slug])
        )
        self.assertEqual(response.status_code, 403)
