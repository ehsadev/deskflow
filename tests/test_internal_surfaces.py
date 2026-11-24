"""Phase 6 — internal-only surfaces refuse external memberships (design §9.4).

There is no client entry point in Phase 6 (migration plan §8.4), so the single
defensive gate is ``organization_required`` plus the API's organization
permission class. A member row of type ``external`` is a real membership, which
is exactly why the refusal has to be explicit rather than implied by a missing
permission.
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.organizations.models import Membership, MembershipType

from .factories import (
    add_member,
    add_project_member,
    make_org,
    make_project,
    make_ticket,
    make_user,
)


@override_settings(ACCESS_CONTROL_MODE="enforce")
class ExternalMembershipSurfaceTests(TestCase):
    def setUp(self):
        self.owner = make_user("surface-owner@example.com")
        self.internal = make_user("surface-internal@example.com")
        self.external = make_user("surface-client@example.com")
        self.organization = make_org("Internal surfaces", self.owner)
        add_member(self.organization, self.internal)
        self.project = make_project(self.organization, self.owner, name="Client work")
        self.membership = Membership.objects.create(
            organization=self.organization,
            user=self.external,
            membership_type=MembershipType.EXTERNAL,
            organization_role=None,
            legacy_role=None,
            is_active=True,
        )
        add_project_member(self.project, self.external, role="observer")

    def test_every_internal_html_surface_refuses_an_external_member(self):
        self.client.force_login(self.external)
        for name in (
            "dashboard:index",
            "tasks:list",
            "tickets:list",
            "projects:list",
            "teams:list",
        ):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.assertEqual(
            self.client.get(
                reverse("organizations:detail", args=[self.organization.slug])
            ).status_code,
            403,
        )

    def test_an_internal_member_still_reaches_the_help_desk(self):
        self.client.force_login(self.internal)
        self.assertEqual(self.client.get(reverse("tickets:list")).status_code, 200)

    def test_the_api_refuses_an_external_membership(self):
        self.client.force_login(self.external)
        url = f"/api/v1/organizations/{self.organization.slug}/projects/"
        self.assertEqual(self.client.get(url).status_code, 403)
        url = f"/api/v1/organizations/{self.organization.slug}/tasks/"
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_an_external_member_cannot_open_a_ticket(self):
        ticket = make_ticket(self.organization, self.internal)
        self.client.force_login(self.external)
        self.assertEqual(
            self.client.get(reverse("tickets:detail", args=[ticket.pk])).status_code,
            403,
        )
