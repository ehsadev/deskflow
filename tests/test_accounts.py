from __future__ import annotations

from unittest import mock

from django.contrib.auth import authenticate
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User

from .factories import PASSWORD, make_user


class UserModelTests(TestCase):
    def test_email_is_normalized_on_create(self):
        user = User.objects.create_user(email="  Ehsan@Example.COM ", password=PASSWORD)
        self.assertEqual(user.email, "ehsan@example.com")

    def test_create_user_requires_email(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(email="", password=PASSWORD)

    def test_display_name_falls_back_to_email_local_part(self):
        user = make_user("someone@example.com")
        self.assertEqual(user.display_name, "someone")

    def test_superuser_has_staff_and_superuser_flags(self):
        user = User.objects.create_superuser(
            email="root@example.com", password=PASSWORD
        )
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)


class AuthenticationTests(TestCase):
    def setUp(self):
        self.user = make_user("member@example.com")

    def test_authenticate_is_case_insensitive(self):
        result = authenticate(username="MEMBER@example.com", password=PASSWORD)
        self.assertIsNotNone(result)
        self.assertEqual(result.pk, self.user.pk)

    def test_wrong_password_is_rejected(self):
        self.assertIsNone(authenticate(username="member@example.com", password="nope"))

    def test_unknown_email_is_rejected(self):
        self.assertIsNone(authenticate(username="ghost@example.com", password=PASSWORD))

    def test_inactive_user_cannot_authenticate(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertIsNone(
            authenticate(username="member@example.com", password=PASSWORD)
        )

    def test_login_view_authenticates_and_redirects(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"username": "member@example.com", "password": PASSWORD},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)


class RegistrationTests(TestCase):
    def test_registration_creates_an_unverified_account_without_a_session(self):
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "new@example.com",
                "full_name": "New Person",
                "password1": "a-very-long-passphrase",
                "password2": "a-very-long-passphrase",
            },
        )
        self.assertRedirects(response, reverse("accounts:verify_sent"))
        user = User.objects.get(email="new@example.com")
        self.assertFalse(user.is_email_verified)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new@example.com"])

    def test_weak_password_is_rejected_by_the_application(self):
        """Exercise the configured validators through registration, not a mock."""
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "weak@example.com",
                "full_name": "",
                "password1": "short",
                "password2": "short",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "too short")
        self.assertFalse(User.objects.filter(email="weak@example.com").exists())

    def test_duplicate_email_is_rejected(self):
        make_user("taken@example.com")
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "TAKEN@example.com",
                "full_name": "",
                "password1": "a-very-long-passphrase",
                "password2": "a-very-long-passphrase",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")


class ProfileTests(TestCase):
    def setUp(self):
        self.user = make_user("profile@example.com")
        self.client.force_login(self.user)

    def test_profile_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("accounts:profile"))
        self.assertEqual(response.status_code, 302)

    def test_profile_update(self):
        response = self.client.post(
            reverse("accounts:profile"),
            {"action": "profile", "full_name": "Updated Name"},
        )
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.full_name, "Updated Name")

    def test_password_change_requires_current_password(self):
        response = self.client.post(
            reverse("accounts:profile"),
            {
                "action": "password",
                "current_password": "wrong-password",
                "new_password": "another-long-passphrase",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_password_change_succeeds_and_keeps_session(self):
        response = self.client.post(
            reverse("accounts:profile"),
            {
                "action": "password",
                "current_password": PASSWORD,
                "new_password": "another-long-passphrase",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("another-long-passphrase"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)


class HealthCheckTests(TestCase):
    def test_healthz_reports_database_ok(self):
        response = self.client.get(reverse("core:healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertIn("no-store", response["Cache-Control"])

    def test_livez_does_not_require_the_database(self):
        with mock.patch(
            "apps.core.views.connection.ensure_connection",
            side_effect=AssertionError("liveness must not touch the database"),
        ):
            response = self.client.get(reverse("core:livez"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertIn("no-store", response["Cache-Control"])
