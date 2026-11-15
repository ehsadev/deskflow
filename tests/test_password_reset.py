"""Password recovery regression tests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .factories import PASSWORD, make_user

NEW_PASSWORD = "a-brand-new-passphrase-41"


class PasswordResetRequestTests(TestCase):
    def setUp(self):
        self.user = make_user("reset@example.com")
        self.url = reverse("accounts:password_reset")

    def test_existing_account_gets_one_email(self):
        response = self.client.post(self.url, {"email": "RESET@example.com"})

        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reset@example.com"])
        self.assertIn("/accounts/password-reset/", mail.outbox[0].body)

    def test_unknown_account_gets_the_same_response_and_no_email(self):
        existing = self.client.post(self.url, {"email": "reset@example.com"})
        unknown = self.client.post(self.url, {"email": "ghost@example.com"})

        self.assertEqual(existing.status_code, unknown.status_code)
        self.assertEqual(existing["Location"], unknown["Location"])
        self.assertEqual(len(mail.outbox), 1)

    def test_request_page_renders(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Reset your password")


class PasswordResetTokenTests(TestCase):
    def setUp(self):
        self.user = make_user("reset@example.com")

    def reset_url(self, user=None) -> str:
        user = user or self.user
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        return reverse("accounts:password_reset_confirm", args=[uid, token])

    def test_full_reset_flow_changes_the_password(self):
        response = self.client.get(self.reset_url())
        self.assertEqual(response.status_code, 302)

        form_url = response["Location"]
        response = self.client.post(
            form_url,
            {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
        )
        self.assertRedirects(response, reverse("accounts:password_reset_complete"))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_token_cannot_be_reused(self):
        url = self.reset_url()
        response = self.client.get(url)
        self.client.post(
            response["Location"],
            {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
        )

        replay = self.client.get(url)
        self.assertContains(replay, "expired or has already been used")

    @override_settings(PASSWORD_RESET_TIMEOUT=-1)
    def test_expired_token_is_rejected(self):
        response = self.client.get(self.reset_url())
        self.assertContains(response, "expired or has already been used")

    def test_invalid_token_is_rejected(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        response = self.client.get(
            reverse("accounts:password_reset_confirm", args=[uid, "bad-token"])
        )
        self.assertContains(response, "expired or has already been used")

    def test_reset_form_propagates_password_validator_errors(self):
        """The form must surface validator errors instead of saving.

        The installed Django is now byte-identical to the pinned wheel, and
        registration exercises the real validators. This test still patches
        the call so it fails for the form's handling rather than for one
        particular validator message.
        """
        response = self.client.get(self.reset_url())
        form_url = response["Location"]

        with mock.patch(
            "django.contrib.auth.forms.password_validation.validate_password",
            side_effect=ValidationError("This password is too short."),
        ):
            response = self.client.post(
                form_url, {"new_password1": "short", "new_password2": "short"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "too short")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_successful_reset_signs_out_other_sessions(self):
        other = Client()
        other.force_login(self.user)

        response = self.client.get(self.reset_url())
        self.client.post(
            response["Location"],
            {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
        )

        self.assertEqual(other.get(reverse("accounts:profile")).status_code, 302)

    def test_token_is_not_echoed_in_the_form_response(self):
        response = self.client.get(self.reset_url())
        token = default_token_generator.make_token(self.user)

        self.assertNotIn(token, response["Location"])
        self.assertNotIn(token, response.content.decode())


class PasswordResetEmailContentTests(TestCase):
    def test_email_contains_a_single_use_link(self):
        user = make_user("reset@example.com")
        self.client.post(reverse("accounts:password_reset"), {"email": user.email})

        body = mail.outbox[0].body
        match = re.search(
            r"/accounts/password-reset/(?P<uid>[^/]+)/(?P<token>[^/\s]+)/", body
        )
        self.assertIsNotNone(match)
        self.assertIn("used once", body)
        self.assertNotIn(PASSWORD, body)


class PasswordValidatorConfigurationTests(SimpleTestCase):
    def test_project_configures_the_expected_validators(self):
        names = [entry["NAME"] for entry in settings.AUTH_PASSWORD_VALIDATORS]
        self.assertIn(
            "django.contrib.auth.password_validation.MinimumLengthValidator", names
        )
        self.assertIn(
            "django.contrib.auth.password_validation.CommonPasswordValidator", names
        )

    def test_minimum_length_validator_rejects_a_short_password(self):
        from django.contrib.auth.password_validation import MinimumLengthValidator

        with self.assertRaises(ValidationError):
            MinimumLengthValidator(min_length=10).validate("short")


class ProductionEmailSettingsTests(TestCase):
    def test_production_email_configuration_comes_from_the_environment(self):
        environment = os.environ.copy()
        environment.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings.production",
                "DJANGO_SECRET_KEY": "test-key-" + "x" * 50,
                "DJANGO_ALLOWED_HOSTS": "example.com",
                "DJANGO_CSRF_TRUSTED_ORIGINS": "https://deskflow.example.com",
                "DATABASE_URL": "postgres://u:p@127.0.0.1:5433/deskflow",
                "DJANGO_EMAIL_HOST": "smtp.example.com",
                "DJANGO_EMAIL_PORT": "2525",
                "DJANGO_DEFAULT_FROM_EMAIL": "DeskFlow <no-reply@example.com>",
                "SITE_BASE_URL": "https://deskflow.example.com",
            }
        )
        code = (
            "from django.conf import settings;"
            "print(settings.EMAIL_BACKEND);"
            "print(settings.EMAIL_HOST);"
            "print(settings.EMAIL_PORT);"
            "print(settings.DEFAULT_FROM_EMAIL)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines[0], "django.core.mail.backends.smtp.EmailBackend")
        self.assertEqual(lines[1], "smtp.example.com")
        self.assertEqual(lines[2], "2525")
        self.assertEqual(lines[3], "DeskFlow <no-reply@example.com>")
