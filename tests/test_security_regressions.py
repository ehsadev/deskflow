"""Regression coverage for SV-01 (identity) and SV-02 (tenant relations)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.activity.models import Comment
from apps.activity.services import add_comment
from apps.organizations.models import Invitation, Membership, Organization
from apps.organizations.roles import Role
from apps.organizations.services import add_or_invite_member, create_organization
from apps.projects.models import Project
from apps.teams.models import Team

from .factories import add_member, make_org, make_project, make_task, make_user
from .testbase import SerializedRollbackTestCase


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

    def test_unverified_account_cannot_accept_an_invitation(self):
        """An unproven address claim cannot turn a shared token into access."""
        attacker = make_user("victim@example.com", verified=False)
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )

        with self.assertRaises(ValidationError):
            invitation.accept(attacker)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=attacker
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)
        self.assertTrue(invitation.is_actionable)

    def test_unverified_http_acceptance_is_redirected_to_verification(self):
        attacker = make_user("victim@example.com", verified=False)
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        self.client.force_login(attacker)

        response = self.client.get(
            reverse("organizations:accept_invitation", args=[invitation.token])
        )

        self.assertRedirects(response, reverse("accounts:verify_pending"))
        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=attacker
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)

    def test_revoked_invitation_cannot_be_accepted_even_when_verified(self):
        member = make_user("member@example.com")
        # Built directly: the account is already verified, so the service would
        # add it instead of creating an invitation.
        invitation = Invitation.objects.create(
            organization=self.organization,
            email="member@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        invitation.revoked_at = timezone.now()
        invitation.save(update_fields=["revoked_at"])

        with self.assertRaises(ValidationError):
            invitation.accept(member)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=member
            ).exists()
        )

    def test_accepted_invitation_cannot_be_reused(self):
        member = make_user("member@example.com")
        invitation = Invitation.objects.create(
            organization=self.organization,
            email="member@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        invitation.accept(member)

        with self.assertRaises(ValidationError):
            invitation.accept(member)

        self.assertEqual(
            Membership.objects.filter(
                organization=self.organization, user=member
            ).count(),
            1,
        )


class ConcurrentInvitationAcceptanceTests(SerializedRollbackTestCase):
    """Concurrent acceptance consumes the invitation exactly once."""

    def test_two_acceptances_create_one_membership(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        member = make_user("member@example.com")
        invitation = Invitation.objects.create(
            organization=organization,
            email="member@example.com",
            role=Role.MEMBER,
            invited_by=owner,
        )
        barrier = threading.Barrier(2)

        def attempt() -> str:
            try:
                fresh_user = User.objects.get(pk=member.pk)
                fresh_invitation = Invitation.objects.get(pk=invitation.pk)
                barrier.wait(timeout=20)
                fresh_invitation.accept(fresh_user)
                return "accepted"
            except ValidationError:
                return "rejected"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _index: attempt(), range(2)))

        self.assertEqual(sorted(outcomes), ["accepted", "rejected"])
        self.assertEqual(
            Membership.objects.filter(organization=organization, user=member).count(),
            1,
        )
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)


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


class EmailChangeInvalidationTests(TestCase):
    """Verification proves one address and must not survive an address change."""

    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.user = make_user("member@example.com")

    def test_changing_the_email_clears_verification(self):
        self.assertTrue(self.user.is_email_verified)

        self.user.email = "changed@example.com"
        self.user.save()

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "changed@example.com")
        self.assertIsNone(self.user.email_verified_at)
        self.assertFalse(self.user.is_email_verified)

    def test_changing_only_the_name_keeps_verification(self):
        self.user.full_name = "Still Verified"
        self.user.save()

        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)

    def test_queryset_update_of_the_email_clears_verification(self):
        User.objects.filter(pk=self.user.pk).update(email="queryset@example.com")

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "queryset@example.com")
        self.assertIsNone(self.user.email_verified_at)

    def test_bulk_update_of_the_email_clears_verification(self):
        self.user.email = "bulk@example.com"

        User.objects.bulk_update([self.user], ["email"])

        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "bulk@example.com")
        self.assertIsNone(self.user.email_verified_at)

    def test_bulk_update_accepts_a_generator_and_clears_verification(self):
        other = make_user("bulk-other@example.com")
        self.user.email = "generator-one@example.com"
        other.email = "generator-two@example.com"

        def objects():
            yield self.user
            yield other

        updated = User.objects.bulk_update(objects(), ["email"])

        self.assertEqual(updated, 2)
        for user, email in (
            (self.user, "generator-one@example.com"),
            (other, "generator-two@example.com"),
        ):
            user.refresh_from_db()
            self.assertEqual(user.email, email)
            self.assertIsNone(user.email_verified_at)

    def test_admin_email_change_clears_verification(self):
        admin = User.objects.create_superuser(
            email="admin@example.com", password="admin-pass-9384"
        )
        self.client.force_login(admin)

        response = self.client.post(
            reverse("admin:accounts_user_change", args=[self.user.pk]),
            {
                "email": "admin-changed@example.com",
                "full_name": self.user.full_name,
                "is_active": "on",
                "_save": "Save",
            },
        )

        self.assertEqual(response.status_code, 302, response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin-changed@example.com")
        self.assertIsNone(self.user.email_verified_at)

    def test_acceptance_after_a_queryset_email_change_is_rejected(self):
        invitation = Invitation.objects.create(
            organization=self.organization,
            email="queryset-target@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        User.objects.filter(pk=self.user.pk).update(email="queryset-target@example.com")
        self.user.refresh_from_db()

        with self.assertRaises(ValidationError):
            invitation.accept(self.user)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=self.user
            ).exists()
        )

    def test_new_address_cannot_accept_an_invitation_after_a_change(self):
        invitation = Invitation.objects.create(
            organization=self.organization,
            email="victim@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        # A verified account moves its address onto the invitation target; the
        # change must discard the old proof.
        self.user.email = "victim@example.com"
        self.user.save()

        with self.assertRaises(ValidationError):
            invitation.accept(self.user)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=self.user
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)

    def test_stale_verified_instance_cannot_accept_after_a_concurrent_change(self):
        invitation = Invitation.objects.create(
            organization=self.organization,
            email="member@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        stale = User.objects.get(pk=self.user.pk)
        User.objects.filter(pk=self.user.pk).update(
            email="moved@example.com", email_verified_at=None
        )

        with self.assertRaises(ValidationError):
            invitation.accept(stale)

        self.assertFalse(
            Membership.objects.filter(
                organization=self.organization, user=self.user
            ).exists()
        )
        invitation.refresh_from_db()
        self.assertIsNone(invitation.accepted_at)


class OrganizationCreationInvariantTests(TestCase):
    """Owner membership requires a verified address at the service boundary."""

    def test_unverified_owner_cannot_create_an_organization(self):
        user = make_user("unverified@example.com", verified=False)

        with self.assertRaises(ValidationError):
            create_organization(name="Shadow", description="", owner=user)

        self.assertFalse(Organization.objects.filter(name="Shadow").exists())
        self.assertFalse(
            Membership.objects.filter(user=user, legacy_role=Role.OWNER).exists()
        )

    def test_verified_owner_still_creates_an_organization(self):
        user = make_user("verified@example.com")

        organization = create_organization(name="Real", description="", owner=user)

        self.assertTrue(
            Membership.objects.filter(
                organization=organization,
                user=user,
                legacy_role=Role.OWNER,
                is_active=True,
            ).exists()
        )


class CommentServiceIsolationTests(TestCase):
    """The comment service rejects a target from another organization."""

    def test_cross_organization_target_is_rejected(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        other_owner = make_user("other@example.com")
        other_organization = make_org("Globex", other_owner)
        foreign_project = make_project(other_organization, other_owner)
        foreign_task = make_task(other_organization, foreign_project, other_owner)

        with self.assertRaises(ValidationError):
            add_comment(
                author=owner,
                organization=organization,
                body="should not persist",
                task=foreign_task,
            )

        self.assertFalse(Comment.objects.filter(task=foreign_task).exists())
