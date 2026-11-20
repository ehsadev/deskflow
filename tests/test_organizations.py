from __future__ import annotations

import threading

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.organizations.middleware import SESSION_KEY
from apps.organizations.models import Invitation, Membership
from apps.organizations.roles import Role, role_at_least
from apps.organizations.services import (
    add_or_invite_member,
    create_organization,
    remove_member,
)

from .factories import add_member, make_org, make_user
from .testbase import SerializedRollbackTestCase


class RoleTests(TestCase):
    def test_role_ranking(self):
        self.assertTrue(role_at_least(Role.OWNER, Role.ADMIN))
        self.assertTrue(role_at_least(Role.ADMIN, Role.MEMBER))
        self.assertFalse(role_at_least(Role.MEMBER, Role.ADMIN))
        self.assertFalse(role_at_least("nonsense", Role.MEMBER))


class OrganizationCreationTests(TestCase):
    def test_creator_becomes_owner(self):
        user = make_user("owner@example.com")
        organization = create_organization(name="Acme", description="", owner=user)

        membership = Membership.objects.get(organization=organization, user=user)
        self.assertEqual(membership.role, Role.OWNER)
        self.assertTrue(membership.is_active)

    def test_slug_is_unique_and_generated(self):
        user = make_user("owner@example.com")
        first = create_organization(name="Same Name", description="", owner=user)
        second = create_organization(name="Same Name", description="", owner=user)

        self.assertEqual(first.slug, "same-name")
        self.assertEqual(second.slug, "same-name-2")


class OrganizationAccessTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.outsider = make_user("outsider@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_non_member_cannot_view_organization(self):
        self.client.force_login(self.outsider)
        response = self.client.get(
            reverse("organizations:detail", kwargs={"slug": self.organization.slug})
        )
        self.assertEqual(response.status_code, 403)

    def test_member_can_view_organization(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        self.client.force_login(member)
        response = self.client.get(
            reverse("organizations:detail", kwargs={"slug": self.organization.slug})
        )
        self.assertEqual(response.status_code, 200)

    def test_anonymous_user_is_redirected(self):
        response = self.client.get(reverse("organizations:list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])

    def test_member_cannot_invite(self):
        member = make_user("member@example.com")
        add_member(self.organization, member)
        self.client.force_login(member)

        response = self.client.post(
            reverse(
                "organizations:invite_member",
                kwargs={"slug": self.organization.slug},
            ),
            {"email": "newbie@example.com", "role": Role.MEMBER},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Invitation.objects.exists())

    def test_admin_can_add_existing_user(self):
        admin = make_user("admin@example.com")
        add_member(self.organization, admin, role=Role.ADMIN)
        newcomer = make_user("newbie@example.com")

        self.client.force_login(admin)
        response = self.client.post(
            reverse(
                "organizations:invite_member",
                kwargs={"slug": self.organization.slug},
            ),
            {"email": "newbie@example.com", "role": Role.MEMBER},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Membership.objects.filter(
                organization=self.organization, user=newcomer
            ).exists()
        )


class InvitationTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_unknown_email_creates_invitation(self):
        outcome, invitation = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        self.assertEqual(outcome, "invitation")
        self.assertEqual(invitation.email, "future@example.com")
        self.assertTrue(invitation.is_actionable)

    def test_duplicate_pending_invitation_is_rejected(self):
        add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            add_or_invite_member(
                organization=self.organization,
                email="FUTURE@example.com",
                role=Role.MEMBER,
                invited_by=self.owner,
            )

    def test_accepting_invitation_creates_membership(self):
        # The invitation must exist before the account, otherwise the service
        # would add the existing user directly instead of inviting them.
        outcome, invitation = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.ADMIN,
            invited_by=self.owner,
        )
        self.assertEqual(outcome, "invitation")
        user = make_user("future@example.com")

        membership = invitation.accept(user)
        self.assertEqual(membership.organization, self.organization)
        self.assertEqual(membership.role, Role.ADMIN)

        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertFalse(invitation.is_actionable)

    def test_accepting_invitation_for_wrong_email_is_rejected(self):
        impostor = make_user("impostor@example.com")
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            invitation.accept(impostor)

    def test_expired_invitation_cannot_be_accepted(self):
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        user = make_user("future@example.com")
        invitation.expires_at = timezone.now() - timezone.timedelta(days=1)
        invitation.save(update_fields=["expires_at"])
        with self.assertRaises(ValidationError):
            invitation.accept(user)

    def test_expired_invitation_stops_being_pending(self):
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        invitation.expires_at = timezone.now() - timezone.timedelta(seconds=1)
        invitation.save(update_fields=["expires_at"])

        self.assertFalse(Invitation.objects.pending().filter(pk=invitation.pk).exists())
        # It still occupies the partial unique constraint until the lifecycle
        # moves it to a terminal state.
        self.assertTrue(
            Invitation.objects.unresolved().filter(pk=invitation.pk).exists()
        )

    def test_expired_invitation_is_revoked_and_address_can_be_reinvited(self):
        _, expired = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        expired.expires_at = timezone.now() - timezone.timedelta(days=1)
        expired.save(update_fields=["expires_at"])

        outcome, replacement = add_or_invite_member(
            organization=self.organization,
            email="FUTURE@example.com",
            role=Role.ADMIN,
            invited_by=self.owner,
        )

        self.assertEqual(outcome, "invitation")
        self.assertNotEqual(replacement.pk, expired.pk)
        self.assertEqual(replacement.email, "future@example.com")
        expired.refresh_from_db()
        self.assertIsNotNone(expired.revoked_at)
        self.assertFalse(expired.is_actionable)
        self.assertFalse(Invitation.objects.pending().filter(pk=expired.pk).exists())
        self.assertTrue(Invitation.objects.pending().filter(pk=replacement.pk).exists())

        # The superseded link stays dead even for the right address.
        user = make_user("future@example.com")
        with self.assertRaises(ValidationError):
            expired.accept(user)

    def test_revoked_invitation_frees_the_address(self):
        _, revoked = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        revoked.revoke()

        outcome, replacement = add_or_invite_member(
            organization=self.organization,
            email="future@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        self.assertEqual(outcome, "invitation")
        self.assertNotEqual(replacement.pk, revoked.pk)

    def test_accept_view_requires_matching_email(self):
        owner_of_nothing = make_user("nobody@example.com")
        _, invitation = add_or_invite_member(
            organization=self.organization,
            email="invited@example.com",
            role=Role.MEMBER,
            invited_by=self.owner,
        )
        self.client.force_login(owner_of_nothing)
        response = self.client.get(
            reverse(
                "organizations:accept_invitation", kwargs={"token": invitation.token}
            )
        )
        self.assertEqual(response.status_code, 403)


class InvitationConcurrencyTests(SerializedRollbackTestCase):
    """Two simultaneous invites must not create two live invitations."""

    def test_concurrent_invitations_leave_exactly_one_live_invitation(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        barrier = threading.Barrier(2)
        results: list[str] = []

        def invite() -> None:
            try:
                barrier.wait(timeout=10)
                add_or_invite_member(
                    organization=organization,
                    email="future@example.com",
                    role=Role.MEMBER,
                    invited_by=owner,
                )
                results.append("created")
            except ValidationError:
                results.append("rejected")
            finally:
                connection.close()

        threads = [threading.Thread(target=invite) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(sorted(results), ["created", "rejected"])
        live = Invitation.objects.pending().filter(
            organization=organization, email="future@example.com"
        )
        self.assertEqual(live.count(), 1)
        self.assertEqual(
            Invitation.objects.filter(
                organization=organization, email="future@example.com"
            ).count(),
            1,
        )


class MembershipRemovalTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com")
        self.organization = make_org("Acme", self.owner)

    def test_last_owner_cannot_be_removed(self):
        owner_membership = Membership.objects.get(
            organization=self.organization, user=self.owner
        )
        other_admin = make_user("admin@example.com")
        admin_membership = add_member(self.organization, other_admin, role=Role.ADMIN)

        with self.assertRaises(ValidationError):
            remove_member(
                membership=owner_membership, acting_membership=admin_membership
            )

    def test_member_is_deactivated_not_deleted(self):
        admin = make_user("admin@example.com")
        admin_membership = add_member(self.organization, admin, role=Role.ADMIN)
        target_user = make_user("leaver@example.com")
        target = add_member(self.organization, target_user)

        remove_member(membership=target, acting_membership=admin_membership)

        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertTrue(Membership.objects.filter(pk=target.pk).exists())

    def test_cannot_remove_yourself(self):
        admin = make_user("admin@example.com")
        admin_membership = add_member(self.organization, admin, role=Role.ADMIN)
        with self.assertRaises(ValidationError):
            remove_member(
                membership=admin_membership, acting_membership=admin_membership
            )


class MiddlewareTests(TestCase):
    def test_first_membership_becomes_active_organization(self):
        user = make_user("multi@example.com")
        alpha = make_org("Alpha", user)
        beta = make_org("Beta", user)

        self.client.force_login(user)
        response = self.client.get(reverse("dashboard:index"))

        self.assertEqual(response.status_code, 200)
        # Alphabetical order puts Alpha first.
        self.assertEqual(
            self.client.session[SESSION_KEY],
            str(alpha.pk),
            f"expected alpha, got {beta.pk}",
        )
        self.assertEqual(response.context["current_organization"], alpha)

    def test_switch_changes_active_organization(self):
        user = make_user("multi@example.com")
        make_org("Alpha", user)
        beta = make_org("Beta", user)

        self.client.force_login(user)
        response = self.client.post(
            reverse("organizations:switch", kwargs={"slug": beta.slug}),
            {"next": reverse("dashboard:index")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session[SESSION_KEY], str(beta.pk))

    def test_switching_to_foreign_organization_fails(self):
        user = make_user("multi@example.com")
        make_org("Alpha", user)
        stranger = make_user("stranger@example.com")
        foreign = make_org("Foreign", stranger)

        self.client.force_login(user)
        response = self.client.post(
            reverse("organizations:switch", kwargs={"slug": foreign.slug})
        )
        self.assertEqual(response.status_code, 404)

    def test_user_without_membership_is_sent_to_organization_list(self):
        """A brand-new account must not hit a dead-end 403 on the dashboard."""
        user = make_user("lonely@example.com")
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard:index"))
        self.assertRedirects(response, reverse("organizations:list"))
        self.assertIsNone(self.client.session.get(SESSION_KEY))

        # And the destination is reachable, unlike the dashboard.
        listing = self.client.get(reverse("organizations:list"))
        self.assertEqual(listing.status_code, 200)
