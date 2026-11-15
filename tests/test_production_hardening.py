"""Production hardening regression tests."""

from __future__ import annotations

import os
import subprocess
import sys

from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.core.middleware import ContentSecurityPolicyMiddleware

PRODUCTION_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.production",
    "DJANGO_SECRET_KEY": "test-key-" + "x" * 50,
    "DJANGO_ALLOWED_HOSTS": "example.com",
    "DJANGO_CSRF_TRUSTED_ORIGINS": "https://deskflow.example.com",
    "DATABASE_URL": "postgres://u:p@127.0.0.1:5433/deskflow",
    "SITE_BASE_URL": "https://deskflow.example.com",
    "DJANGO_EMAIL_HOST": "smtp.example.com",
    "DJANGO_DEFAULT_FROM_EMAIL": "DeskFlow <no-reply@example.com>",
}


def production_process(expression: str, **overrides: str):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            f"from django.conf import settings; print({expression})",
        ],
        cwd=settings.BASE_DIR,
        env={**os.environ, **PRODUCTION_ENV, **overrides},
        capture_output=True,
        text=True,
        check=False,
    )


def production_setting(expression: str) -> str:
    result = production_process(expression)
    if result.returncode != 0:  # pragma: no cover - surfaced with stderr
        raise AssertionError(result.stderr)
    return result.stdout.strip()


class ContentSecurityPolicyMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = ContentSecurityPolicyMiddleware(lambda request: _response())

    @override_settings(CONTENT_SECURITY_POLICY="default-src 'self'")
    def test_header_is_added_when_a_policy_is_configured(self):
        response = self.middleware(self.factory.get("/tasks/"))
        self.assertEqual(response["Content-Security-Policy"], "default-src 'self'")

    @override_settings(CONTENT_SECURITY_POLICY="")
    def test_no_header_without_a_policy(self):
        response = self.middleware(self.factory.get("/tasks/"))
        self.assertFalse(response.has_header("Content-Security-Policy"))

    @override_settings(
        CONTENT_SECURITY_POLICY="default-src 'self'",
        CONTENT_SECURITY_POLICY_EXEMPT_PREFIXES=("/admin/",),
    )
    def test_exempt_prefix_is_skipped(self):
        response = self.middleware(self.factory.get("/admin/login/"))
        self.assertFalse(response.has_header("Content-Security-Policy"))


def _response():
    from django.http import HttpResponse

    return HttpResponse("ok")


class SessionPolicyTests(SimpleTestCase):
    def test_session_expires_after_twelve_hours(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 12 * 60 * 60)
        self.assertFalse(settings.SESSION_SAVE_EVERY_REQUEST)

    def test_cookie_flags(self):
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertEqual(settings.CSRF_COOKIE_SAMESITE, "Lax")


class ProductionSettingsTests(SimpleTestCase):
    def test_csp_is_restrictive(self):
        policy = production_setting("settings.CONTENT_SECURITY_POLICY")
        self.assertIn("script-src 'self'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("object-src 'none'", policy)
        self.assertNotIn("unsafe-eval", policy)

    def test_transport_and_cookie_hardening(self):
        checks = {
            "settings.DEBUG": "False",
            "settings.SECURE_SSL_REDIRECT": "True",
            "settings.SESSION_COOKIE_SECURE": "True",
            "settings.CSRF_COOKIE_SECURE": "True",
            "settings.SECURE_CONTENT_TYPE_NOSNIFF": "True",
            "settings.SECURE_HSTS_SECONDS": "31536000",
            "settings.X_FRAME_OPTIONS": "DENY",
            "settings.SECURE_REFERRER_POLICY": "same-origin",
        }
        for expression, expected in checks.items():
            with self.subTest(expression=expression):
                self.assertEqual(production_setting(expression), expected)

    def test_csp_header_is_served_by_the_middleware(self):
        self.assertIn(
            "apps.core.middleware.ContentSecurityPolicyMiddleware",
            production_setting("settings.MIDDLEWARE"),
        )


class ProductionConfigurationValidationTests(SimpleTestCase):
    def assert_rejected(self, **overrides: str) -> None:
        result = production_process("settings.DEBUG", **overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)

    def test_wildcard_allowed_hosts_are_rejected(self):
        self.assert_rejected(DJANGO_ALLOWED_HOSTS="*")

    def test_short_secret_key_is_rejected(self):
        self.assert_rejected(DJANGO_SECRET_KEY="too-short")

    def test_low_entropy_secret_key_is_rejected(self):
        self.assert_rejected(DJANGO_SECRET_KEY="x" * 60)

    def test_insecure_generated_secret_prefix_is_rejected(self):
        self.assert_rejected(
            DJANGO_SECRET_KEY="django-insecure-" + "test-key-" + "x" * 50
        )

    def test_non_https_site_base_url_is_rejected(self):
        self.assert_rejected(SITE_BASE_URL="http://deskflow.example.com")

    def test_missing_smtp_host_is_rejected(self):
        self.assert_rejected(DJANGO_EMAIL_HOST="")

    def test_console_email_backend_is_rejected(self):
        self.assert_rejected(
            DJANGO_EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"
        )

    def test_https_site_base_url_is_required(self):
        self.assert_rejected(SITE_BASE_URL="")


class AdminCspExemptionTests(TestCase):
    def test_admin_login_is_exempt_from_the_policy(self):
        with override_settings(CONTENT_SECURITY_POLICY="default-src 'self'"):
            response = self.client.get("/admin/login/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.has_header("Content-Security-Policy"))

    def test_application_page_carries_the_header(self):
        with override_settings(CONTENT_SECURITY_POLICY="default-src 'self'"):
            response = self.client.get(reverse("accounts:login"))

        self.assertEqual(response["Content-Security-Policy"], "default-src 'self'")
