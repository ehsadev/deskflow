"""Phase 6 — the per-organization ``authorization_version`` session gate.

Design §9.5 and §12 step 2: a membership is usable only while the session entry
recorded at sign-in still equals ``Membership.authorization_version``. A missing,
malformed, stale or non-integer entry denies that tenant — and only that tenant —
and is never repaired by copying the database value back into the session.

The tests drive real requests (HTML and API) because the gate lives in the
middleware, the resolver and the API permission class, and a unit test of one of
them cannot prove the other two agree.
"""

from __future__ import annotations

from unittest import mock

from django.http import HttpRequest
from django.test import TestCase
from django.urls import reverse

from apps.organizations.models import Membership
from apps.organizations.permissions import permissions_for
from apps.organizations.rollout import external_membership_enabled
from apps.organizations.services import convert_membership_type, remove_member
from apps.organizations.session import AUTHORIZATION_VERSIONS_KEY

from .factories import add_member, make_org, make_project, make_user

DASHBOARD_URL = reverse("dashboard:index")
ORGANIZATION_LIST_URL = reverse("organizations:list")


def api_projects_url(organization) -> str:
    return f"/api/v1/organizations/{organization.slug}/projects/"


def stored_version(client, organization):
    return (client.session.get(AUTHORIZATION_VERSIONS_KEY) or {}).get(
        str(organization.pk)
    )


def write_stored_version(client, organization, value) -> None:
    session = client.session
    mapping = dict(session.get(AUTHORIZATION_VERSIONS_KEY) or {})
    mapping[str(organization.pk)] = value
    session[AUTHORIZATION_VERSIONS_KEY] = mapping
    session.save()


def drop_stored_version(client, organization) -> None:
    session = client.session
    mapping = dict(session.get(AUTHORIZATION_VERSIONS_KEY) or {})
    mapping.pop(str(organization.pk), None)
    session[AUTHORIZATION_VERSIONS_KEY] = mapping
    session.save()


class AuthorizationVersionGateTests(TestCase):
    def setUp(self):
        self.owner = make_user("version-owner@example.com")
        self.member = make_user("version-member@example.com")
        self.organization = make_org("Version gate", self.owner)
        self.membership = add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner)

    def test_a_current_entry_is_authorized(self):
        self.client.force_login(self.member)
        self.assertEqual(stored_version(self.client, self.organization), 0)
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current_membership"], self.membership)

    def test_a_stale_entry_denies_the_tenant(self):
        self.client.force_login(self.member)
        write_stored_version(self.client, self.organization, 99)
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], ORGANIZATION_LIST_URL)

    def test_a_missing_entry_denies_the_tenant(self):
        self.client.force_login(self.member)
        drop_stored_version(self.client, self.organization)
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], ORGANIZATION_LIST_URL)

    def test_a_malformed_mapping_denies_the_tenant(self):
        self.client.force_login(self.member)
        session = self.client.session
        session[AUTHORIZATION_VERSIONS_KEY] = ["not", "a", "dict"]
        session.save()
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)

    def test_a_non_integer_entry_denies_the_tenant(self):
        self.client.force_login(self.member)
        write_stored_version(self.client, self.organization, "0")
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)

    def test_a_boolean_entry_denies_the_tenant(self):
        # ``True == 1`` in Python, so the type check is what makes this a denial.
        self.client.force_login(self.member)
        write_stored_version(self.client, self.organization, True)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)

    def test_an_inactive_membership_is_denied(self):
        self.client.force_login(self.member)
        Membership.objects.filter(pk=self.membership.pk).update(is_active=False)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)

    def test_a_stale_request_never_repairs_the_session(self):
        self.client.force_login(self.member)
        write_stored_version(self.client, self.organization, 0)
        Membership.objects.filter(pk=self.membership.pk).update(authorization_version=4)
        self.client.get(DASHBOARD_URL)
        # The session keeps the value it had; the database keeps its own.
        self.assertEqual(stored_version(self.client, self.organization), 0)
        self.assertEqual(
            Membership.objects.get(pk=self.membership.pk).authorization_version, 4
        )

    def test_a_missing_entry_is_not_created_by_a_request(self):
        self.client.force_login(self.member)
        drop_stored_version(self.client, self.organization)
        self.client.get(DASHBOARD_URL)
        self.assertIsNone(stored_version(self.client, self.organization))

    def test_anonymous_requests_are_redirected_to_sign_in(self):
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])

    def test_a_user_without_a_membership_is_sent_to_the_organization_list(self):
        stranger = make_user("version-stranger@example.com")
        self.client.force_login(stranger)
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], ORGANIZATION_LIST_URL)

    def test_the_resolver_itself_denies_a_stale_session(self):
        request = HttpRequest()
        request.user = self.member
        request.organization = self.organization
        request.membership = self.membership
        request.session = {AUTHORIZATION_VERSIONS_KEY: {str(self.organization.pk): 7}}
        self.assertIsNone(permissions_for(request))


class MultipleOrganizationSessionTests(TestCase):
    def setUp(self):
        self.owner = make_user("multi-owner@example.com")
        self.first = make_org("Alpha tenant", self.owner)
        self.second = make_org("Beta tenant", self.owner)
        self.owner_membership = Membership.objects.get(
            user=self.owner, organization=self.first
        )

    def test_a_stale_tenant_does_not_deny_a_current_one(self):
        self.client.force_login(self.owner)
        write_stored_version(self.client, self.first, 99)
        response = self.client.get(DASHBOARD_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["current_organization"], self.second)
        self.assertEqual(
            [m.organization_id for m in response.wsgi_request.memberships],
            [self.second.pk],
        )

    def test_switching_to_a_stale_tenant_is_refused(self):
        self.client.force_login(self.owner)
        write_stored_version(self.client, self.second, 99)
        response = self.client.post(
            reverse("organizations:switch", args=[self.second.slug])
        )
        self.assertEqual(response.status_code, 403)

    def test_switching_to_a_current_tenant_works(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("organizations:switch", args=[self.second.slug])
        )
        self.assertEqual(response.status_code, 302)

    def test_the_organization_detail_view_applies_the_same_gate(self):
        self.client.force_login(self.owner)
        write_stored_version(self.client, self.first, 99)
        response = self.client.get(
            reverse("organizations:detail", args=[self.first.slug])
        )
        self.assertEqual(response.status_code, 403)
        # The other tenant is still reachable with its current entry.
        self.assertEqual(
            self.client.get(
                reverse("organizations:detail", args=[self.second.slug])
            ).status_code,
            200,
        )


class ApiSessionGateTests(TestCase):
    def setUp(self):
        self.owner = make_user("api-version-owner@example.com")
        self.organization = make_org("API version gate", self.owner)
        make_project(self.organization, self.owner)
        self.url = api_projects_url(self.organization)

    def test_a_current_entry_is_authorized(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_a_stale_entry_is_denied(self):
        self.client.force_login(self.owner)
        write_stored_version(self.client, self.organization, 42)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_a_missing_entry_is_denied(self):
        self.client.force_login(self.owner)
        drop_stored_version(self.client, self.organization)
        self.assertEqual(self.client.get(self.url).status_code, 403)


class RevocationAndConversionTests(TestCase):
    def setUp(self):
        self.owner = make_user("revoke-owner@example.com")
        self.member = make_user("revoke-member@example.com")
        self.organization = make_org("Revocation", self.owner)
        self.membership = add_member(self.organization, self.member)
        self.owner_membership = Membership.objects.get(
            user=self.owner, organization=self.organization
        )

    def test_revocation_increments_the_version_and_ends_the_session(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 200)

        remove_member(
            membership=self.membership, acting_membership=self.owner_membership
        )

        refreshed = Membership.objects.get(pk=self.membership.pk)
        self.assertFalse(refreshed.is_active)
        self.assertEqual(refreshed.authorization_version, 1)
        # The stored entry is untouched; the mismatch is what denies.
        self.assertEqual(stored_version(self.client, self.organization), 0)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)

    def test_conversion_increments_the_version_and_ends_the_session(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 200)
        # The rollout gate ships closed (and stays closed: Phase 7 owns the
        # notification contract it requires), so the service is exercised with
        # that one prerequisite patched. The version bump and the session
        # staleness it causes are the real code paths.
        self.assertFalse(external_membership_enabled())
        with mock.patch(
            "apps.organizations.services.require_external_rollout"
        ) as rollout:
            convert_membership_type(
                membership=self.membership,
                new_type="external",
                actor=self.owner,
                reason="client engagement",
            )
        rollout.assert_called_once_with(new_type="external")

        refreshed = Membership.objects.get(pk=self.membership.pk)
        self.assertEqual(refreshed.membership_type, "external")
        self.assertIsNone(refreshed.organization_role)
        self.assertEqual(refreshed.authorization_version, 1)
        self.assertEqual(stored_version(self.client, self.organization), 0)
        self.assertEqual(self.client.get(DASHBOARD_URL).status_code, 302)
