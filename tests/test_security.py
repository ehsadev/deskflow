"""Security regression tests for login abuse protection and redirect handling."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import ThrottleCounter
from apps.notifications.models import EventType
from apps.notifications.services import notify

from .factories import PASSWORD, add_member, make_org, make_user

LOGIN_THRESHOLD = {
    "LOGIN_MAX_FAILURES": 3,
    "LOGIN_IP_MAX_FAILURES": 99,
}


class LoginThrottleTests(TestCase):
    def setUp(self):
        self.user = make_user("member@example.com")
        self.url = reverse("accounts:login")

    def attempt(
        self,
        password: str,
        *,
        email: str = "member@example.com",
        ip: str = "203.0.113.10",
        **extra,
    ):
        return self.client.post(
            self.url,
            {"username": email, "password": password},
            REMOTE_ADDR=ip,
            **extra,
        )

    def assert_signed_in(self) -> None:
        self.assertIn("_auth_user_id", self.client.session)

    def assert_not_signed_in(self) -> None:
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(**LOGIN_THRESHOLD)
    def test_failures_lock_the_email_ip_pair(self):
        for _ in range(3):
            self.attempt("wrong-password")

        response = self.attempt(PASSWORD)

        self.assertEqual(response.status_code, 200)
        self.assert_not_signed_in()
        self.assertTrue(
            ThrottleCounter.objects.filter(
                scope="login_pair", identifier="member@example.com|203.0.113.10"
            ).exists()
        )

    @override_settings(**LOGIN_THRESHOLD, LOGIN_LOCKOUT_DURATION=60)
    def test_lockout_expiry_allows_a_correct_password(self):
        for _ in range(3):
            self.attempt("wrong-password")

        ThrottleCounter.objects.update(
            locked_until=timezone.now() - timedelta(seconds=1)
        )
        response = self.attempt(PASSWORD)

        self.assertEqual(response.status_code, 302)
        self.assert_signed_in()

    @override_settings(**LOGIN_THRESHOLD)
    def test_limit_is_scoped_to_the_email_and_ip_pair(self):
        for _ in range(3):
            self.attempt("wrong-password", ip="198.51.100.1")

        # The same account from another address has its own counter.
        self.attempt(PASSWORD, ip="198.51.100.2")

        self.assert_signed_in()

    @override_settings(LOGIN_MAX_FAILURES=99, LOGIN_IP_MAX_FAILURES=3)
    def test_ip_limit_stops_spraying_many_accounts(self):
        for index in range(3):
            self.attempt(
                "wrong-password",
                email=f"nobody{index}@example.com",
                ip="198.51.100.9",
            )

        self.attempt(PASSWORD, email="member@example.com", ip="198.51.100.9")

        self.assert_not_signed_in()

    @override_settings(**LOGIN_THRESHOLD)
    def test_success_below_the_threshold_clears_failure_state(self):
        self.attempt("wrong-password")
        self.attempt(PASSWORD)

        self.assert_signed_in()
        self.assertFalse(ThrottleCounter.objects.exists())

    @override_settings(LOGIN_MAX_FAILURES=2, LOGIN_IP_MAX_FAILURES=99)
    def test_malformed_address_is_discarded_but_the_pair_still_counts(self):
        self.attempt("wrong-password", ip="not-an-ip")
        self.attempt("wrong-password", ip="not-an-ip")

        self.attempt(PASSWORD, ip="not-an-ip")

        self.assert_not_signed_in()

    @override_settings(
        LOGIN_MAX_FAILURES=2,
        LOGIN_IP_MAX_FAILURES=99,
        LOGIN_TRUST_X_FORWARDED_FOR=False,
    )
    def test_forwarded_header_is_ignored_unless_trusted(self):
        self.attempt("wrong-password", HTTP_X_FORWARDED_FOR="1.1.1.1")
        self.attempt("wrong-password", HTTP_X_FORWARDED_FOR="2.2.2.2")

        # Spoofing the header does not create a new bucket.
        self.attempt(PASSWORD, HTTP_X_FORWARDED_FOR="3.3.3.3")

        self.assert_not_signed_in()

    @override_settings(
        LOGIN_MAX_FAILURES=2,
        LOGIN_IP_MAX_FAILURES=99,
        LOGIN_TRUST_X_FORWARDED_FOR=True,
    )
    def test_trusted_proxy_uses_the_last_forwarded_address(self):
        self.attempt(
            "wrong-password",
            ip="10.0.0.1",
            HTTP_X_FORWARDED_FOR="203.0.113.5, 198.51.100.7",
        )
        self.attempt(
            "wrong-password",
            ip="10.0.0.1",
            HTTP_X_FORWARDED_FOR="203.0.113.5, 198.51.100.7",
        )

        self.attempt(
            PASSWORD,
            ip="10.0.0.1",
            HTTP_X_FORWARDED_FOR="203.0.113.5, 192.0.2.50",
        )

        self.assert_signed_in()

    @override_settings(LOGIN_MAX_FAILURES=1, LOGIN_IP_MAX_FAILURES=99)
    def test_a_lockout_is_indistinguishable_from_an_unknown_account(self):
        self.attempt("wrong-password")
        locked = self.attempt(PASSWORD)
        unknown = self.attempt(PASSWORD, email="ghost@example.com", ip="203.0.113.99")

        self.assertEqual(locked.status_code, unknown.status_code)
        self.assertEqual(
            locked.context["form"].errors["__all__"],
            unknown.context["form"].errors["__all__"],
        )


class SafeRedirectTests(TestCase):
    def setUp(self):
        self.user = make_user("reader@example.com")
        self.actor = make_user("actor@example.com")
        self.organization = make_org("Acme", self.user)
        add_member(self.organization, self.actor)
        self.notification = notify(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Hello",
            actor=self.actor,
        )
        self.client.force_login(self.user)

    def mark_read(self, next_url: str):
        return self.client.post(
            reverse("notifications:mark_read", args=[self.notification.pk]),
            {"next": next_url},
        )

    def test_protocol_relative_target_is_rejected(self):
        response = self.mark_read("//evil.example")
        self.assertEqual(response["Location"], reverse("notifications:list"))

    def test_absolute_foreign_target_is_rejected(self):
        response = self.mark_read("https://evil.example/steal")
        self.assertEqual(response["Location"], reverse("notifications:list"))

    def test_legitimate_local_path_is_honoured(self):
        response = self.mark_read("/tasks/5/")
        self.assertEqual(response["Location"], "/tasks/5/")

    def test_empty_target_falls_back_to_the_list(self):
        response = self.mark_read("")
        self.assertEqual(response["Location"], reverse("notifications:list"))

    def test_organization_switch_rejects_protocol_relative_target(self):
        response = self.client.post(
            reverse("organizations:switch", args=[self.organization.slug]),
            {"next": "//evil.example"},
        )
        self.assertEqual(response["Location"], reverse("dashboard:index"))

    def test_organization_switch_honours_a_local_target(self):
        response = self.client.post(
            reverse("organizations:switch", args=[self.organization.slug]),
            {"next": "/notifications/"},
        )
        self.assertEqual(response["Location"], "/notifications/")


class HealthCheckDisclosureTests(TestCase):
    def test_failure_response_does_not_echo_the_exception(self):
        with mock.patch(
            "apps.core.views.connection.ensure_connection",
            side_effect=RuntimeError("password=super-secret"),
        ):
            response = self.client.get(reverse("core:healthz"))

        body = response.content.decode()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("super-secret", body)
        self.assertEqual(response.json()["database"], "unavailable")


class ProductionRendererTests(TestCase):
    def test_production_settings_render_json_only(self):
        environment = os.environ.copy()
        environment.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings.production",
                "DJANGO_SECRET_KEY": "test-key-" + "x" * 50,
                "DJANGO_ALLOWED_HOSTS": "example.com",
                "DJANGO_CSRF_TRUSTED_ORIGINS": "https://deskflow.example.com",
                "DATABASE_URL": "postgres://u:p@127.0.0.1:5433/deskflow",
                "SITE_BASE_URL": "https://deskflow.example.com",
                "DJANGO_EMAIL_HOST": "smtp.example.com",
                "DJANGO_DEFAULT_FROM_EMAIL": "DeskFlow <no-reply@example.com>",
            }
        )
        code = (
            "from django.conf import settings;"
            "print(','.join(settings.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES']))"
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
        self.assertEqual(result.stdout.strip(), "rest_framework.renderers.JSONRenderer")
