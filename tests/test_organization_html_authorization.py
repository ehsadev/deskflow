"""Phase 6 — organization HTML surfaces under enforcement (design §6.1, §10)."""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access.models import Role, RolePermission
from apps.organizations.models import Membership

from .factories import add_member, make_org, make_user, organization_role


def restrict_to_view_only(organization, user):
    """Give ``user`` an organization role holding only ``organization.view``."""
    role = Role.objects.create(
        organization=organization,
        key="view_only",
        name="View only",
        scope_type="organization",
        is_system=False,
    )
    RolePermission.objects.create(role=role, permission_id="organization.view")
    Membership.objects.filter(organization=organization, user=user).update(
        organization_role=role, legacy_role=None
    )
    return role


@override_settings(ACCESS_CONTROL_MODE="enforce")
class OrganizationHtmlAuthorizationTests(TestCase):
    def setUp(self):
        self.owner = make_user("org-owner@example.com")
        self.admin = make_user("org-admin@example.com")
        self.member = make_user("org-member@example.com")
        self.organization = make_org("Org auth", self.owner)
        add_member(self.organization, self.admin, role="admin")
        add_member(self.organization, self.member)

    def test_a_member_with_view_only_cannot_see_the_directory(self):
        restrict_to_view_only(self.organization, self.member)
        self.client.force_login(self.member)
        response = self.client.get(
            reverse("organizations:detail", args=[self.organization.slug])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["memberships"]), [])
        self.assertFalse(response.context["permissions"]["organization_view_members"])
        self.assertNotContains(response, "Add or invite a member")

    def test_a_member_with_view_only_cannot_manage_members(self):
        restrict_to_view_only(self.organization, self.member)
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("organizations:invite_member", args=[self.organization.slug]),
            {"email": "new@example.com", "role": "member"},
        )
        self.assertEqual(response.status_code, 403)
        target = Membership.objects.get(user=self.admin, organization=self.organization)
        response = self.client.post(
            reverse(
                "organizations:update_member_role",
                args=[self.organization.slug, target.pk],
            ),
            {"organization_role": "member"},
        )
        self.assertEqual(response.status_code, 403)

    def test_the_member_preset_sees_the_directory(self):
        self.client.force_login(self.member)
        response = self.client.get(
            reverse("organizations:detail", args=[self.organization.slug])
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(list(response.context["memberships"]))
        self.assertTrue(response.context["permissions"]["organization_view_members"])
        self.assertFalse(response.context["permissions"]["organization_manage_members"])

    def test_an_administrator_can_invite(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("organizations:invite_member", args=[self.organization.slug]),
            {"email": "invited@example.com", "role": "member"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            self.organization.invitations.filter(email="invited@example.com").exists()
        )

    def test_an_administrator_cannot_change_an_owners_role(self):
        owner_membership = Membership.objects.get(
            user=self.owner, organization=self.organization
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse(
                "organizations:update_member_role",
                args=[self.organization.slug, owner_membership.pk],
            ),
            {"organization_role": "member"},
        )
        self.assertEqual(response.status_code, 403)
        owner_membership.refresh_from_db()
        self.assertEqual(
            owner_membership.organization_role_id,
            organization_role(self.organization, "owner").pk,
        )

    def test_the_owner_can_change_an_administrators_role(self):
        admin_membership = Membership.objects.get(
            user=self.admin, organization=self.organization
        )
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse(
                "organizations:update_member_role",
                args=[self.organization.slug, admin_membership.pk],
            ),
            {"organization_role": "member"},
        )
        self.assertEqual(response.status_code, 302)
        admin_membership.refresh_from_db()
        self.assertEqual(admin_membership.organization_role.key, "member")

    def test_ownership_is_a_permission_not_a_role_string(self):
        # An administrator role that does hold transfer_ownership may act on an
        # owner's role; a custom role without it may not. This is the coupling
        # the design specifies (§7.1, §8.1), not a rank comparison.
        custom = Role.objects.create(
            organization=self.organization,
            key="admin_with_ownership",
            name="Administrator with ownership",
            scope_type="organization",
            is_system=False,
        )
        for code in (
            "organization.manage_members",
            "organization.transfer_ownership",
            "organization.view",
        ):
            RolePermission.objects.create(role=custom, permission_id=code)
        Membership.objects.filter(
            user=self.admin, organization=self.organization
        ).update(organization_role=custom, legacy_role=None)
        owner_membership = Membership.objects.get(
            user=self.owner, organization=self.organization
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse(
                "organizations:update_member_role",
                args=[self.organization.slug, owner_membership.pk],
            ),
            {"organization_role": "admin"},
        )
        # Whether the *grant* is later refused by the form/service is a separate
        # question; what this asserts is that the ownership guard itself did not
        # deny, because the actor holds the capability rather than a role name.
        self.assertNotEqual(response.status_code, 403)
