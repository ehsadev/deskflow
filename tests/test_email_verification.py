"""Email verification regression tests."""

from __future__ import annotations

import re

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.models import User
from apps.accounts.tokens import email_verification_token
from apps.organizations.models import Invitation, Membership, Organization

from .factories import make_org, make_user


def link_path(message) -> str:
    match = re.search(
        r"/accounts/verify/(?P<uid>[^/]+)/(?P<token>[^/\s]+)/", message.body
    )
    if match is None:  # pragma: no cover - assertion aid
        raise AssertionError(f"no verification link in {message.body!r}")
    return reverse(
        "accounts:verify_email",
        args=[match.group("uid"), match.group("token")],
    )


class RegistrationVerificationTests(TestCase):
    def register(self, email: str = "new@example.com"):
        return self.client.post(
            reverse("accounts:register"),
            {
                "email": email,
                "full_name": "New Person",
                "password1": "a-very-long-passphrase",
                "password2": "a-very-long-passphrase",
            },
        )

    def test_registration_sends_a_link_and_does_not_verify_immediately(self):
        response = self.register()

        self.assertRedirects(response, reverse("accounts:verify_sent"))
        user = User.objects.get(email="new@example.com")
        self.assertFalse(user.is_email_verified)
        self.assertEqual(len(mail.outbox), 1)

    def test_opening_the_link_verifies_the_account(self):
        self.register()
        user = User.objects.get(email="new@example.com")

        response = self.client.get(link_path(mail.outbox[0]))

        self.assertRedirects(response, reverse("accounts:login"))
        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertIsNotNone(user.email_verified_at)

    def test_login_is_possible_after_verification(self):
        self.register()
        self.client.get(link_path(mail.outbox[0]))

        response = self.client.post(
            reverse("accounts:login"),
            {"username": "new@example.com", "password": "a-very-long-passphrase"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    @override_settings(PASSWORD_RESET_TIMEOUT=-1)
    def test_expired_link_is_rejected(self):
        self.register()
        user = User.objects.get(email="new@example.com")

        response = self.client.get(link_path(mail.outbox[0]))

        self.assertRedirects(response, reverse("accounts:login"))
        user.refresh_from_db()
        self.assertFalse(user.is_email_verified)

    def test_link_cannot_be_reused(self):
        self.register()
        path = link_path(mail.outbox[0])
        self.client.get(path)

        response = self.client.get(path)

        self.assertRedirects(response, reverse("accounts:login"))
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.is_email_verified)

    def test_invalid_token_is_rejected(self):
        user = make_user("waiting@example.com", verified=False)
        uid = urlsafe_base64_encode(force_bytes(user.pk))

        response = self.client.get(
            reverse("accounts:verify_email", args=[uid, "not-a-token"])
        )

        self.assertRedirects(response, reverse("accounts:login"))
        user.refresh_from_db()
        self.assertFalse(user.is_email_verified)

    def test_a_token_only_verifies_the_account_it_was_issued_for(self):
        first = make_user("first@example.com", verified=False)
        second = make_user("second@example.com", verified=False)
        uid = urlsafe_base64_encode(force_bytes(second.pk))
        token = email_verification_token.make_token(first)

        self.client.get(reverse("accounts:verify_email", args=[uid, token]))

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_email_verified)
        self.assertFalse(second.is_email_verified)

    def test_password_reset_tokens_cannot_verify_an_address(self):
        user = make_user("waiting@example.com", verified=False)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)

        self.client.get(reverse("accounts:verify_email", args=[uid, token]))

        user.refresh_from_db()
        self.assertFalse(user.is_email_verified)


class ResendVerificationTests(TestCase):
    def setUp(self):
        self.user = make_user("waiting@example.com", verified=False)

    def resend(self, email: str = "waiting@example.com"):
        return self.client.post(
            reverse("accounts:resend_verification"), {"email": email}
        )

    def test_unknown_address_gets_no_mail_and_the_same_response(self):
        known = self.resend()
        unknown = self.resend("ghost@example.com")

        self.assertRedirects(known, reverse("accounts:verify_sent"))
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known["Location"], unknown["Location"])
        self.assertEqual(len(mail.outbox), 1)

    def test_verified_address_gets_no_mail(self):
        make_user("done@example.com")
        self.resend("done@example.com")
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(VERIFICATION_RESEND_MAX=2)
    def test_resends_are_rate_limited(self):
        for _ in range(2):
            self.resend()
        self.assertEqual(len(mail.outbox), 2)

        response = self.resend()

        self.assertRedirects(response, reverse("accounts:verify_sent"))
        self.assertEqual(len(mail.outbox), 2)

    def test_resend_page_renders(self):
        response = self.client.get(reverse("accounts:verify_sent"))
        self.assertContains(response, "Didn't get it?")


class OrganizationGateTests(TestCase):
    def test_unverified_user_cannot_reach_the_creation_form(self):
        user = make_user("waiting@example.com", verified=False)
        self.client.force_login(user)

        response = self.client.get(reverse("organizations:create"))

        self.assertRedirects(response, reverse("accounts:verify_pending"))

    def test_unverified_user_cannot_create_an_organization(self):
        user = make_user("waiting@example.com", verified=False)
        self.client.force_login(user)

        self.client.post(
            reverse("organizations:create"),
            {"name": "Sneaky Org", "description": ""},
        )

        self.assertFalse(Organization.objects.filter(name="Sneaky Org").exists())
        self.assertFalse(Membership.objects.filter(user=user).exists())

    def test_verified_user_can_create_an_organization(self):
        user = make_user("ready@example.com")
        self.client.force_login(user)

        response = self.client.post(
            reverse("organizations:create"),
            {"name": "Real Org", "description": ""},
        )

        self.assertEqual(response.status_code, 302)
        organization = Organization.objects.get(name="Real Org")
        self.assertTrue(
            Membership.objects.filter(user=user, organization=organization).exists()
        )

    def test_pending_page_is_available_to_the_unverified_user(self):
        user = make_user("waiting@example.com", verified=False)
        self.client.force_login(user)

        response = self.client.get(reverse("accounts:verify_pending"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not verified")


class InvitationAfterVerificationTests(TransactionTestCase):
    """A real commit is required: the session entry is written on_commit.

    ``captureOnCommitCallbacks(execute=True)`` is the right tool when the test
    calls the service directly and inspects its own ``SessionStore`` (see
    ``tests.test_access_phase3``). It is the wrong tool for a request: it
    captures the callback at the test's outer atomic block, which exits *after*
    ``Client`` has returned and ``SessionMiddleware.process_response`` has
    already persisted the session. Production commits ``Invitation.accept``'s
    transaction when the view returns, so the callback mutates the session
    before it is saved. Only a real commit exercises that order.

    ``TransactionTestCase`` truncates between tests, so the catalog and the
    system role templates — normally created by data migrations — are seeded
    again here through the same idempotent functions.
    """

    def setUp(self):
        import importlib

        from django.apps import apps as django_apps

        importlib.import_module(
            "apps.access.migrations.0003_seed_permissions"
        ).seed_permissions(django_apps, None)
        importlib.import_module(
            "apps.access.migrations.0004_seed_system_roles"
        ).seed_system_roles(django_apps, None)

    def test_a_newly_verified_user_can_accept_an_invitation(self):
        owner = make_user("owner@example.com")
        organization = make_org("Acme", owner)
        Invitation.objects.create(
            organization=organization,
            email="new@example.com",
            role="member",
            # Design §9.7: the persisted inviter is the grant authority, so an
            # invitation without one is not acceptable.
            invited_by=owner,
        )

        self.client.post(
            reverse("accounts:register"),
            {
                "email": "new@example.com",
                "full_name": "",
                "password1": "a-very-long-passphrase",
                "password2": "a-very-long-passphrase",
            },
        )
        self.client.get(link_path(mail.outbox[0]))
        self.client.post(
            reverse("accounts:login"),
            {"username": "new@example.com", "password": "a-very-long-passphrase"},
        )

        # The new organization's session entry is written from
        # `transaction.on_commit` (design §9.5), so this test needs a real commit
        # rather than the rolled-back transaction `TestCase` provides.
        response = self.client.get(
            reverse(
                "organizations:accept_invitation",
                args=[Invitation.objects.get().token],
            )
        )

        self.assertRedirects(response, reverse("dashboard:index"))
        membership = Membership.objects.get(
            organization=organization,
            user__email="new@example.com",
            is_active=True,
        )
        # The entry is in the persisted session, not just the request object:
        # `process_response` saved it after the callback ran. This is the
        # assertion a rolled-back TestCase cannot make, and the reason a real
        # commit is required here.
        self.assertEqual(
            (self.client.session.get("authorization_versions") or {}).get(
                str(organization.pk)
            ),
            membership.authorization_version,
        )
        # The next request lands in the organization without signing in again.
        landed = self.client.get(reverse("dashboard:index"))
        self.assertEqual(landed.status_code, 200)
        self.assertEqual(landed.context["current_organization"], organization)

    def test_verified_membership_stays_tenant_scoped(self):
        owner = make_user("owner@example.com")
        other = make_org("Other", make_user("other@example.com"))
        self.client.force_login(owner)

        response = self.client.get(reverse("organizations:detail", args=[other.slug]))

        self.assertEqual(response.status_code, 403)
