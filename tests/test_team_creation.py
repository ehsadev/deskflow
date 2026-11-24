"""Phase 6 — team creation bootstraps the creator as its first manager.

``team.manage_members`` is team-scoped, so a team created without a manager row
has no member who can add the first member. Creation grants the creator the
organization's seeded ``team_manager`` instance in the same transaction as the
team, and refuses the whole operation when that role is not usable.
"""

from __future__ import annotations

from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access.models import Role
from apps.access.services import role_instance_for_key
from apps.organizations.models import Membership, MembershipType
from apps.teams.models import Team, TeamMembership
from apps.teams.services import add_team_member, create_team

from .factories import add_member, make_org, make_user


class TeamCreationServiceTests(TestCase):
    def setUp(self):
        self.owner = make_user("bootstrap-owner@example.com")
        self.organization = make_org("Bootstrap", self.owner)

    def create(self, name="Delivery", **kwargs):
        return create_team(
            organization=self.organization,
            name=name,
            description="",
            actor=kwargs.pop("actor", self.owner),
            **kwargs,
        )

    def manager_role(self):
        return Role.objects.get(organization=self.organization, key="team_manager")

    def test_the_creator_is_the_only_member_with_the_seeded_manager_role(self):
        team = self.create()

        memberships = TeamMembership.objects.filter(team=team)
        self.assertEqual(memberships.count(), 1)
        membership = memberships.get()
        self.assertEqual(membership.user, self.owner)
        self.assertTrue(membership.is_active)
        self.assertEqual(membership.role_id, self.manager_role().pk)
        self.assertEqual(membership.role.organization_id, self.organization.pk)
        self.assertEqual(membership.role.scope_type, "team")
        self.assertTrue(membership.role.is_active)
        self.assertEqual(team.created_by, self.owner)
        self.assertEqual(team.organization, self.organization)

    def test_a_duplicate_membership_is_not_created(self):
        team = self.create()
        add_team_member(
            team=team,
            user=self.owner,
            role=self.manager_role(),
            actor=self.owner,
        )
        self.assertEqual(
            TeamMembership.objects.filter(team=team, user=self.owner).count(), 1
        )

    def test_a_missing_manager_role_aborts_the_creation(self):
        Role.objects.filter(organization=self.organization, key="team_manager").update(
            key="retired_team_manager"
        )
        with self.assertRaises(ValidationError) as caught:
            self.create("Unmanaged")
        self.assertEqual(caught.exception.code, "role_missing")
        self.assertFalse(Team.objects.filter(name="Unmanaged").exists())
        self.assertFalse(TeamMembership.objects.filter(user=self.owner).exists())

    def test_an_inactive_manager_role_aborts_the_creation(self):
        Role.objects.filter(organization=self.organization, key="team_manager").update(
            is_active=False
        )
        with self.assertRaises(ValidationError) as caught:
            self.create("Inactive manager")
        self.assertEqual(caught.exception.code, "inactive_role")
        self.assertFalse(Team.objects.filter(name="Inactive manager").exists())
        self.assertFalse(TeamMembership.objects.filter(user=self.owner).exists())

    def test_a_foreign_manager_role_cannot_be_assigned(self):
        other_owner = make_user("bootstrap-foreign@example.com")
        other = make_org("Bootstrap foreign", other_owner)
        foreign_role = role_instance_for_key(organization=other, key="team_manager")
        with patch(
            "apps.teams.services.role_instance_for_key", return_value=foreign_role
        ):
            with self.assertRaises(ValidationError) as caught:
                self.create("Foreign manager")
        self.assertEqual(caught.exception.code, "wrong_organization")
        self.assertFalse(Team.objects.filter(name="Foreign manager").exists())
        self.assertFalse(Team.objects.filter(organization=self.organization).exists())

    def test_a_wrong_scope_role_is_refused(self):
        wrong_role = role_instance_for_key(
            organization=self.organization, key="project_lead"
        )
        with patch(
            "apps.teams.services.role_instance_for_key", return_value=wrong_role
        ):
            with self.assertRaises(ValidationError) as caught:
                self.create("Wrong scope")
        self.assertEqual(caught.exception.code, "wrong_scope")
        self.assertFalse(Team.objects.filter(name="Wrong scope").exists())

    def test_an_external_member_cannot_create_a_team(self):
        external = make_user("bootstrap-external@example.com")
        Membership.objects.create(
            organization=self.organization,
            user=external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        with self.assertRaises(ValidationError) as caught:
            self.create("External team", actor=external)
        self.assertEqual(caught.exception.code, "membership_external")
        self.assertFalse(Team.objects.filter(name="External team").exists())
        self.assertFalse(TeamMembership.objects.filter(user=external).exists())

    def test_a_non_member_cannot_create_a_team(self):
        outsider = make_user("bootstrap-outsider@example.com")
        with self.assertRaises(ValidationError) as caught:
            self.create("Outsider team", actor=outsider)
        self.assertEqual(caught.exception.code, "membership_inactive")
        self.assertFalse(Team.objects.filter(name="Outsider team").exists())


class TeamCreationHtmlTests(TestCase):
    """The view delegates to the service; its authorization is unchanged."""

    def setUp(self):
        self.owner = make_user("bootstrap-html-owner@example.com")
        self.member = make_user("bootstrap-html-member@example.com")
        self.organization = make_org("Bootstrap html", self.owner)
        add_member(self.organization, self.member)

    def test_an_administrator_creates_the_team_with_a_manager_row(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("teams:create"), {"name": "Support", "description": ""}
        )
        self.assertEqual(response.status_code, 302)
        team = Team.objects.get(organization=self.organization, name="Support")
        membership = TeamMembership.objects.get(team=team, user=self.owner)
        self.assertEqual(membership.role.key, "team_manager")
        self.assertTrue(membership.is_active)

    def test_a_plain_member_cannot_create_a_team(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("teams:create"), {"name": "Shadow", "description": ""}
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Team.objects.filter(name="Shadow").exists())

    def test_a_missing_manager_role_reports_the_refusal_and_creates_nothing(self):
        Role.objects.filter(organization=self.organization, key="team_manager").update(
            key="retired_team_manager"
        )
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("teams:create"), {"name": "Unmanaged", "description": ""}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assertFalse(Team.objects.filter(name="Unmanaged").exists())


@override_settings(ACCESS_CONTROL_MODE="enforce")
class TeamCreationAdmissionTests(TestCase):
    def setUp(self):
        self.owner = make_user("bootstrap-auth-owner@example.com")
        self.member = make_user("bootstrap-auth-member@example.com")
        self.organization = make_org("Bootstrap auth", self.owner)
        add_member(self.organization, self.member)

    def created_team(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("teams:create"), {"name": "Delivery", "description": ""}
        )
        self.assertEqual(response.status_code, 302)
        return Team.objects.get(organization=self.organization, name="Delivery")

    def test_the_creator_opens_and_manages_the_new_team(self):
        team = self.created_team()
        detail = self.client.get(reverse("teams:detail", args=[team.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.context["can_manage"])

        candidate = make_user("bootstrap-auth-candidate@example.com")
        add_member(self.organization, candidate)
        response = self.client.post(
            reverse("teams:add_member", args=[team.pk]),
            {"user": str(candidate.pk), "role": "team_member"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            TeamMembership.objects.filter(team=team, user=candidate).exists()
        )

    def test_another_member_gets_no_admission_from_the_creation(self):
        team = self.created_team()
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[team.pk])).status_code, 404
        )
        self.assertEqual(
            self.client.post(reverse("teams:add_member", args=[team.pk])).status_code,
            404,
        )
        self.assertFalse(
            TeamMembership.objects.filter(team=team, user=self.member).exists()
        )

    def test_an_external_member_is_refused_before_the_team_is_reached(self):
        external = make_user("bootstrap-auth-external@example.com")
        Membership.objects.create(
            organization=self.organization,
            user=external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        team = self.created_team()
        self.client.force_login(external)
        self.assertEqual(self.client.get(reverse("teams:list")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("teams:detail", args=[team.pk])).status_code, 403
        )
        self.assertFalse(
            TeamMembership.objects.filter(team=team, user=external).exists()
        )
