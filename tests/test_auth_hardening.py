"""Regression coverage for SV-03, SV-04, SV-05 and SV-06."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts import throttling
from apps.accounts.middleware import SESSION_STARTED_AT_KEY
from apps.accounts.models import ThrottleCounter

from .factories import PASSWORD, make_org, make_user


class ResendAdmissionTests(TestCase):
    """SV-04: resend allowance is consumed atomically."""

    @override_settings(VERIFICATION_RESEND_MAX=2, VERIFICATION_RESEND_WINDOW=3600)
    def test_sequential_resends_stop_at_the_limit(self):
        request = RequestFactory().post(
            "/accounts/verify/resend/", REMOTE_ADDR="198.51.100.10"
        )

        allowed = [
            throttling.verification_resend_allowed(request, "burst@example.com")
            for _ in range(3)
        ]

        self.assertEqual(allowed, [True, True, False])


class ConcurrentResendTests(TransactionTestCase):
    """SV-04: concurrent callers must not all pass the allowance check."""

    @override_settings(VERIFICATION_RESEND_MAX=2, VERIFICATION_RESEND_WINDOW=3600)
    def test_concurrent_resends_never_exceed_the_limit(self):
        barrier = threading.Barrier(8)

        def attempt() -> bool:
            request = RequestFactory().post(
                "/accounts/verify/resend/", REMOTE_ADDR="198.51.100.11"
            )
            try:
                barrier.wait(timeout=20)
                return throttling.verification_resend_allowed(
                    request, "burst@example.com"
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _index: attempt(), range(8)))

        self.assertEqual(sum(results), 2, results)

        # The losing inserts hit `unique_throttle_counter`; `get_or_create`
        # absorbs that inside a savepoint. A pass above only shows the
        # exception did not escape, so also assert what the recovery left: one
        # row per logical counter, both admitted increments recorded, and a
        # connection still usable for the follow-up call.
        counters = {
            (counter.scope, counter.identifier): counter
            for counter in ThrottleCounter.objects.all()
        }
        self.assertEqual(
            set(counters),
            {
                ("verify_resend_email", "burst@example.com"),
                ("verify_resend_ip", "198.51.100.11"),
            },
        )
        for counter in counters.values():
            self.assertEqual(counter.failures, 2)
            self.assertIsNotNone(counter.locked_until)

        self.assertFalse(
            throttling.verification_resend_allowed(
                RequestFactory().post(
                    "/accounts/verify/resend/", REMOTE_ADDR="198.51.100.11"
                ),
                "burst@example.com",
            )
        )


class ConcurrentLoginTests(TransactionTestCase):
    """SV-08: concurrent failures are all counted and latch the lockout."""

    @override_settings(
        LOGIN_MAX_FAILURES=5,
        LOGIN_IP_MAX_FAILURES=99,
        LOGIN_FAILURE_WINDOW=900,
        LOGIN_LOCKOUT_DURATION=900,
    )
    def test_concurrent_failures_are_counted_without_exceeding_the_limit(self):
        make_user("probe@example.com")
        ip = "198.51.100.21"
        barrier = threading.Barrier(8)

        def attempt(_index: int) -> None:
            request = RequestFactory().post("/accounts/login/", REMOTE_ADDR=ip)
            try:
                barrier.wait(timeout=20)
                throttling.record_login_failure(request, "probe@example.com")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(attempt, range(8)))

        # `record_attempt()` starts with an unlocked `select_for_update()`, so
        # first-time callers race on an INSERT that `unique_throttle_counter`
        # rejects. Every loser must recover inside its savepoint and still
        # count its own failure.
        counters = {
            (counter.scope, counter.identifier): counter
            for counter in ThrottleCounter.objects.all()
        }
        pair_identifier = f"probe@example.com|{ip}"
        self.assertEqual(
            set(counters),
            {("login_pair", pair_identifier), ("login_ip", ip)},
            counters,
        )
        pair = counters[("login_pair", pair_identifier)]
        ip_counter = counters[("login_ip", ip)]

        # The pair cap is exact: the fifth failure latches the lockout and the
        # three late probes neither increment past it nor extend it.
        self.assertEqual(pair.failures, 5)
        self.assertIsNotNone(pair.locked_until)

        # The IP scope cannot lock out here, so all eight attempts must count;
        # a lost increment from the insert race shows up as a shortfall.
        self.assertEqual(ip_counter.failures, 8)
        self.assertIsNone(ip_counter.locked_until)

        # And that latched lockout is what the next attempt actually sees.
        response = self.client.post(
            reverse("accounts:login"),
            {"username": "probe@example.com", "password": PASSWORD},
            REMOTE_ADDR=ip,
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


class ThrottleRetentionTests(TestCase):
    """SV-05: expired counters are removable without touching live ones."""

    def test_purge_deletes_only_expired_counters(self):
        now = timezone.now()
        expired = ThrottleCounter.objects.create(
            scope="login_pair",
            identifier="old@example.com|203.0.113.1",
            failures=5,
            locked_until=now - timedelta(days=30),
        )
        ThrottleCounter.objects.filter(pk=expired.pk).update(
            updated_at=now - timedelta(days=30)
        )
        active = ThrottleCounter.objects.create(
            scope="login_pair",
            identifier="live@example.com|203.0.113.2",
            failures=5,
            locked_until=now + timedelta(hours=1),
        )

        output = StringIO()
        call_command("purge_throttle_counters", "--retention-days", "7", stdout=output)

        self.assertFalse(ThrottleCounter.objects.filter(pk=expired.pk).exists())
        self.assertTrue(ThrottleCounter.objects.filter(pk=active.pk).exists())
        self.assertIn("deleted 1", output.getvalue())

    def test_dry_run_keeps_rows(self):
        old = ThrottleCounter.objects.create(scope="login_pair", identifier="dry")
        ThrottleCounter.objects.filter(pk=old.pk).update(
            updated_at=timezone.now() - timedelta(days=30)
        )

        call_command("purge_throttle_counters", "--dry-run", stdout=StringIO())

        self.assertTrue(ThrottleCounter.objects.filter(pk=old.pk).exists())


class PasswordResetThrottleTests(TestCase):
    """SV-06: reset requests are bounded without changing the public response."""

    @override_settings(PASSWORD_RESET_REQUEST_MAX=2, PASSWORD_RESET_REQUEST_WINDOW=3600)
    def test_reset_requests_beyond_the_limit_send_no_more_mail(self):
        make_user("reset@example.com")
        url = reverse("accounts:password_reset")

        for _ in range(3):
            response = self.client.post(
                url, {"email": "reset@example.com"}, REMOTE_ADDR="198.51.100.12"
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(
                response["Location"], reverse("accounts:password_reset_done")
            )

        self.assertEqual(len(mail.outbox), 2)

    @override_settings(PASSWORD_RESET_REQUEST_MAX=2, PASSWORD_RESET_REQUEST_WINDOW=3600)
    def test_unknown_addresses_consume_allowance_and_look_identical(self):
        url = reverse("accounts:password_reset")

        responses = [
            self.client.post(
                url,
                {"email": f"nobody{index}@example.com"},
                REMOTE_ADDR="198.51.100.13",
            )
            for index in range(3)
        ]

        self.assertEqual(
            {response["Location"] for response in responses},
            {reverse("accounts:password_reset_done")},
        )
        self.assertEqual(len(mail.outbox), 0)

    def test_known_and_unknown_addresses_share_the_public_response(self):
        make_user("known@example.com")
        url = reverse("accounts:password_reset")

        known = self.client.post(
            url, {"email": "known@example.com"}, REMOTE_ADDR="198.51.100.14"
        )
        unknown = self.client.post(
            url, {"email": "unknown@example.com"}, REMOTE_ADDR="198.51.100.15"
        )

        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(known["Location"], unknown["Location"])


class AbsoluteSessionTests(TestCase):
    """SV-03: the session ends a fixed time after sign-in, writes or not."""

    def setUp(self):
        self.user = make_user("session@example.com")
        self.organization = make_org("Acme", self.user)
        self.dashboard = reverse("dashboard:index")

    def test_expired_session_is_logged_out(self):
        self.client.force_login(self.user)
        session = self.client.session
        session[SESSION_STARTED_AT_KEY] = (
            timezone.now() - timedelta(seconds=settings.SESSION_COOKIE_AGE + 60)
        ).timestamp()
        session.save()

        response = self.client.get(self.dashboard)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("accounts:login")))
        self.assertIn("next=", response["Location"])
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_session_writes_do_not_move_the_deadline(self):
        self.client.force_login(self.user)
        self.client.get(self.dashboard)
        started = self.client.session[SESSION_STARTED_AT_KEY]

        self.client.post(
            reverse("organizations:switch", args=[self.organization.slug]),
            {"next": self.dashboard},
        )

        self.assertEqual(self.client.session[SESSION_STARTED_AT_KEY], started)

    def test_fresh_session_keeps_working(self):
        self.client.force_login(self.user)

        response = self.client.get(self.dashboard)

        self.assertEqual(response.status_code, 200)
