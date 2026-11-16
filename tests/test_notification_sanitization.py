"""End-to-end regression tests for notification error sanitization.

These tests exercise the real failure lifecycle — HTTP transport, Telegram and
WhatsApp providers, dispatcher persistence, logs, admin and API surfaces — and
assert that provider credentials and provider-controlled text never reach any
of them. All credentials used here are fake.

Regressions covered:
* A provider JSON field named ``code`` is untrusted text: only short codes from
  a fixed character set are surfaced, everything else is dropped.
* Malformed URLs (invalid IPv6, bad ports, control characters) must make
  ``post_json`` return a safe failure, never raise a secondary exception.
* ``last_error``, retry metadata, terminal-failure logs, the admin delivery
  inline and the REST API stay free of secrets.
"""

from __future__ import annotations

import io
import json
import urllib.error
from typing import ClassVar
from unittest import mock
from urllib.error import URLError

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.notifications.dispatcher import dispatch_due
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
    PushSubscription,
    TelegramLink,
    WhatsAppLink,
)
from apps.notifications.providers.base import DeliveryOutcome
from apps.notifications.providers.http import post_json
from apps.notifications.providers.registry import register_provider, reset_providers
from apps.notifications.providers.sanitize import (
    _error_fields,
    http_error_detail,
    safe_hostname,
    sanitize_outcome_detail,
)
from apps.notifications.providers.telegram import TelegramProvider
from apps.notifications.providers.webpush import WebPushProvider
from apps.notifications.providers.whatsapp import MetaCloudAdapter, WhatsAppProvider

from .factories import make_org, make_user

# Fake credentials with the shape of real ones. Never real secrets.
TELEGRAM_TOKEN = "123456:" + "T" * 34
WHATSAPP_TOKEN = "EAAG" + "W" * 40
CREDENTIAL_URL = "https://ops:hunter2@example.com/push"
SECRETS = [TELEGRAM_TOKEN, WHATSAPP_TOKEN, "hunter2"]


def _assert_no_secrets(testcase, text: str) -> None:
    for secret in SECRETS:
        testcase.assertNotIn(secret, text)


class _FakeResponse:
    """Context-manager stand-in for a successful urlopen response."""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, amount: int = -1) -> bytes:
        return self._body[:amount] if amount > 0 else self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _http_error(code: int, body: bytes) -> urllib.error.HTTPError:
    """A real HTTPError carrying a provider body, raised by a patched urlopen."""
    return urllib.error.HTTPError(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        code,
        "Bad Request",
        None,
        io.BytesIO(body),
    )


class ErrorCodeSanitizationTests(SimpleTestCase):
    """Finding A: a JSON field named ``code`` is provider-controlled text."""

    def test_code_containing_a_telegram_token_is_dropped(self):
        detail = http_error_detail(
            400, json.dumps({"code": f"/bot{TELEGRAM_TOKEN}"}).encode()
        )
        _assert_no_secrets(self, detail)

    def test_code_containing_a_whatsapp_token_is_dropped(self):
        detail = http_error_detail(400, json.dumps({"code": WHATSAPP_TOKEN}).encode())
        _assert_no_secrets(self, detail)

    def test_code_containing_a_credential_url_is_dropped(self):
        detail = http_error_detail(400, json.dumps({"code": CREDENTIAL_URL}).encode())
        _assert_no_secrets(self, detail)
        self.assertNotIn("ops:", detail)

    def test_extremely_long_code_is_dropped(self):
        detail = http_error_detail(400, json.dumps({"code": "X" * 10_000}).encode())
        self.assertLessEqual(len(detail), 400)
        self.assertEqual(detail.count("X"), 0)

    def test_non_string_codes_are_dropped(self):
        for value in [{"deep": True}, [1, 2], None, True, 3.5]:
            with self.subTest(value=value):
                detail = _error_fields(json.dumps({"code": value}))
                self.assertEqual(detail, "body not stored")

    def test_legitimate_codes_stay_useful(self):
        for body, expected in [
            (b'{"code": 131026}', "error_code=131026"),
            (b'{"error_code": 403}', "error_code=403"),
            (b'{"code": "invalid_recipient"}', "error_code=invalid_recipient"),
            (b'{"code": "invalid_grant"}', "error_code=invalid_grant"),
        ]:
            with self.subTest(body=body):
                self.assertIn(expected, _error_fields(body.decode()))

    def test_arbitrary_short_codes_are_dropped(self):
        # Credential-shaped or arbitrary text is not a verified classification,
        # even when short: only numeric codes and the allowlisted symbolic
        # codes may surface.
        for value in [
            "xab-9Z_1",
            "deadbeef",
            "AbC123D4",
            "EAAG-abcd-efgh",
            "bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
            "Bearer mkpAYT8EuaYnp8dEabcXQ_ab_cDEfGh1234567890",
            "0" * 40,
        ]:
            with self.subTest(value=value):
                detail = _error_fields(json.dumps({"code": value}))
                self.assertNotIn("error_code=", detail)
                _assert_no_secrets(self, detail)

    def test_description_secrets_are_redacted_but_text_is_kept(self):
        detail = _error_fields(
            json.dumps(
                {"description": f"failed calling {CREDENTIAL_URL} for you"}
            ).encode()
        )
        self.assertIn("failed calling", detail)
        _assert_no_secrets(self, detail)

    def test_non_json_and_non_dict_bodies_are_never_stored(self):
        self.assertEqual(
            _error_fields("<html>gateway timeout</html>"), "body not stored"
        )
        self.assertEqual(_error_fields(b"[1, 2, 3]"), "body not stored")

    def test_sanitize_outcome_detail_is_the_final_boundary(self):
        raw = f"Bearer {WHATSAPP_TOKEN} at {CREDENTIAL_URL} bot{TELEGRAM_TOKEN}"
        clean = sanitize_outcome_detail(raw)
        _assert_no_secrets(self, clean)
        self.assertIn("[redacted]", clean)


class MalformedUrlTransportTests(SimpleTestCase):
    """Finding B: the transport's own error path must never raise."""

    MALFORMED_URLS: ClassVar[list[str]] = [
        "http://[::1",  # invalid IPv6 authority
        "http://[v9.fe80::a%25eth0",  # malformed IPv6 zone id
        "http://x:99999999",  # out-of-range port
        "https://exa mple.com/",  # space in authority
        "\x00http://example.com",  # control character
        "http://user:pass@[::1",  # credentials with broken authority
    ]

    def test_post_json_returns_a_safe_failure_for_malformed_urls(self):
        for url in self.MALFORMED_URLS:
            with self.subTest(url=url):
                ok, detail = post_json(url, {"chat_id": "1"}, timeout=1)

                self.assertFalse(ok)
                self.assertTrue(detail)
                _assert_no_secrets(self, detail)
                self.assertNotIn(url, detail)

    def test_malformed_urls_never_log_the_url_or_its_credentials(self):
        for url in self.MALFORMED_URLS:
            with self.subTest(url=url):
                with (
                    mock.patch("urllib.request.urlopen"),
                    self.assertLogs("apps.notifications.http", level="WARNING") as logs,
                ):
                    post_json(url, {}, timeout=1)

                output = "\n".join(logs.output)
                self.assertNotIn("user:pass", output)
                self.assertNotIn("hunter2", output)

    def test_safe_hostname_never_raises(self):
        for url in self.MALFORMED_URLS + ["", "notaurl"]:
            with self.subTest(url=url):
                self.assertTrue(isinstance(safe_hostname(url), str))

    def test_token_bearing_exception_urls_never_reach_the_log_or_detail(self):
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

        with (
            mock.patch(
                "urllib.request.urlopen",
                side_effect=URLError(f"cannot open {url}"),
            ),
            self.assertLogs("apps.notifications.http", level="WARNING") as logs,
        ):
            ok, detail = post_json(url, {"chat_id": "1"}, timeout=1)

        self.assertFalse(ok)
        _assert_no_secrets(self, detail)
        _assert_no_secrets(self, "\n".join(logs.output))

    def test_error_body_echoing_secrets_is_reduced_to_structured_fields(self):
        body = json.dumps(
            {
                "ok": False,
                "error_code": 429,
                "description": f"retry later {CREDENTIAL_URL}",
            }
        ).encode()

        with mock.patch("urllib.request.urlopen", side_effect=_http_error(429, body)):
            ok, detail = post_json(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                {"chat_id": "1"},
                timeout=1,
            )

        self.assertFalse(ok)
        self.assertIn("HTTP 429", detail)
        self.assertIn("error_code=429", detail)
        _assert_no_secrets(self, detail)

    def test_success_body_echoing_secrets_is_reduced_to_structured_fields(self):
        body = json.dumps(
            {"ok": True, "result": {"message_id": 7}, "echo": WHATSAPP_TOKEN}
        ).encode()

        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse(200, body),
        ):
            ok, detail = post_json("https://graph.facebook.com/v21.0/x/messages", {})

        self.assertTrue(ok)
        _assert_no_secrets(self, detail)


class TelegramProviderSanitizationTests(TestCase):
    """The real provider, a scripted transport, and a token-bearing response."""

    def setUp(self):
        self.user = make_user("telegram-leak@example.com")
        self.organization = make_org("Acme", self.user)
        TelegramLink.objects.create(user=self.user, chat_id="424242", is_verified=True)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Task assigned",
            body="Fix the thing",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.TELEGRAM
        )

    def _provider(self, body: bytes, *, status: int = 400) -> TelegramProvider:
        transport = lambda *args, **kwargs: (
            False,
            http_error_detail(status, body),
        )
        return TelegramProvider(token=TELEGRAM_TOKEN, transport=transport)

    def test_code_field_attack_never_reaches_the_outcome(self):
        body = json.dumps(
            {"code": f"{TELEGRAM_TOKEN} {CREDENTIAL_URL} {WHATSAPP_TOKEN}"}
        ).encode()
        provider = self._provider(body)

        outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        _assert_no_secrets(self, outcome.detail)

    def test_403_unverifies_the_link_and_sanitizes_the_detail(self):
        body = json.dumps({"code": 403, "description": "blocked"}).encode()
        provider = self._provider(body, status=403)

        outcome = provider.send(self.delivery)

        self.assertFalse(outcome.retryable)
        self.assertIn("403", outcome.detail)
        _assert_no_secrets(self, outcome.detail)
        self.assertFalse(
            TelegramLink.objects.get(user=self.user).is_verified,
            "a 403 must unverify the link exactly as before",
        )


class WhatsAppProviderSanitizationTests(TestCase):
    def setUp(self):
        self.user = make_user("whatsapp-leak@example.com")
        self.organization = make_org("Acme", self.user)
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number="+15550001111",
            is_verified=True,
            opted_in_at=timezone.now(),
        )
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Task assigned",
            body="Fix the thing",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.WHATSAPP
        )

    def test_token_leaving_via_the_bearer_header_is_never_echoed_back(self):
        body = json.dumps(
            {"code": WHATSAPP_TOKEN, "error": {"message": "auth failed"}}
        ).encode()
        seen_headers = {}

        def transport(url, payload, timeout, headers=None):
            seen_headers.update(headers or {})
            return False, http_error_detail(401, body)

        provider = WhatsAppProvider(
            adapter=MetaCloudAdapter(
                phone_number_id="phone-123",
                access_token=WHATSAPP_TOKEN,
                template_name="deskflow_notification",
                transport=transport,
            )
        )

        outcome = provider.send(self.delivery)

        self.assertEqual(seen_headers["Authorization"], f"Bearer {WHATSAPP_TOKEN}")
        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        _assert_no_secrets(self, outcome.detail)

    def test_nested_error_code_classification_survives_sanitization(self):
        # WhatsApp Cloud API nests the code under `error.code`.
        body = json.dumps(
            {"error": {"code": 131026, "message": "recipient not valid"}}
        ).encode()
        provider = WhatsAppProvider(
            adapter=MetaCloudAdapter(
                phone_number_id="phone-123",
                access_token=WHATSAPP_TOKEN,
                template_name="deskflow_notification",
                transport=lambda *args, **kwargs: (
                    False,
                    http_error_detail(400, body),
                ),
            )
        )

        outcome = provider.send(self.delivery)

        self.assertFalse(outcome.retryable)
        self.assertIn("131026", outcome.detail)
        _assert_no_secrets(self, outcome.detail)


class RaisingProvider:
    """A provider double whose own code crashes with credentials inside."""

    channel = Channel.TELEGRAM

    def is_configured(self) -> bool:
        return True

    def send(self, delivery):
        raise RuntimeError(
            f"failed opening {CREDENTIAL_URL} with "
            f"bot{TELEGRAM_TOKEN} Bearer {WHATSAPP_TOKEN}"
        )


class LeakOutcome:
    """A provider double whose failure detail is full of fake credentials."""

    channel = Channel.TELEGRAM

    def __init__(self, outcome: DeliveryOutcome):
        self.outcome = outcome

    def is_configured(self) -> bool:
        return True

    def send(self, delivery) -> DeliveryOutcome:
        return self.outcome


def _leaky_detail() -> str:
    return (
        f"URLError: cannot open {CREDENTIAL_URL} "
        f"bot{TELEGRAM_TOKEN} Bearer {WHATSAPP_TOKEN}"
    )


class DispatcherPersistenceTests(TestCase):
    """Nothing a provider returns may reach the database or the logs raw."""

    def setUp(self):
        self.user = make_user("dispatcher-leak@example.com")
        self.organization = make_org("Acme", self.user)
        TelegramLink.objects.create(user=self.user, chat_id="999", is_verified=True)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Dispatch me",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.TELEGRAM
        )

    def tearDown(self):
        reset_providers()

    def test_retry_persistence_stores_sanitized_last_error(self):
        register_provider(LeakOutcome(DeliveryOutcome.failed(_leaky_detail())))

        with self.assertLogs("apps.notifications.dispatcher", level="INFO"):
            report = dispatch_due()

        self.delivery.refresh_from_db()

        # Retry semantics are unchanged.
        self.assertEqual(self.delivery.status, DeliveryStatus.PENDING)
        self.assertEqual(self.delivery.attempts, 1)
        self.assertGreater(self.delivery.next_attempt_at, timezone.now())
        self.assertEqual(report.retry_scheduled, 1)
        # ...and the persisted error is clean.
        _assert_no_secrets(self, self.delivery.last_error)
        self.assertIn("[redacted]", self.delivery.last_error)

    def test_terminal_failure_log_and_last_error_stay_clean(self):
        self.delivery.max_attempts = 1
        self.delivery.save(update_fields=["max_attempts"])
        register_provider(LeakOutcome(DeliveryOutcome.failed(_leaky_detail())))

        with self.assertLogs("apps.notifications.dispatcher", level="WARNING") as logs:
            report = dispatch_due()

        self.delivery.refresh_from_db()

        self.assertEqual(self.delivery.status, DeliveryStatus.FAILED)
        self.assertEqual(report.failed, 1)
        _assert_no_secrets(self, self.delivery.last_error)
        _assert_no_secrets(self, "\n".join(logs.output))

    def test_skipped_detail_is_sanitized_before_persistence(self):
        register_provider(
            LeakOutcome(
                DeliveryOutcome.skipped(f"upstream said Bearer {WHATSAPP_TOKEN}")
            )
        )

        dispatch_due()

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, DeliveryStatus.SKIPPED)
        _assert_no_secrets(self, self.delivery.last_error)
        self.assertIn("[redacted]", self.delivery.last_error)

    def test_success_path_is_untouched(self):
        register_provider(LeakOutcome(DeliveryOutcome.sent("200 ok")))

        dispatch_due()

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, DeliveryStatus.SENT)
        self.assertEqual(self.delivery.last_error, "")


class DispatcherExceptionSafetyTests(TestCase):
    """Unexpected provider exceptions must never leak into logs or the report."""

    def setUp(self):
        self.user = make_user("dispatcher-exc@example.com")
        self.organization = make_org("Acme", self.user)
        TelegramLink.objects.create(user=self.user, chat_id="101", is_verified=True)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Dispatch me",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.TELEGRAM
        )
        self.delivery_id = self.delivery.pk

    def tearDown(self):
        reset_providers()

    def test_exception_log_and_report_are_secret_free(self):
        register_provider(RaisingProvider())

        with self.assertLogs("apps.notifications.dispatcher", level="ERROR") as logs:
            report = dispatch_due()

        self.assertEqual(report.processed, 1)
        self.assertEqual(len(report.errors), 1)
        error = report.errors[0]
        # Safe operational diagnostics: exception class and delivery id only.
        self.assertIn("RuntimeError", error)
        self.assertIn(str(self.delivery_id), error)
        _assert_no_secrets(self, error)
        _assert_no_secrets(self, "\n".join(logs.output))
        # No raw message text in the report entry.
        self.assertNotIn("failed opening", error)

    def test_crash_rolls_back_and_batch_continues(self):
        # First delivery crashes mid-provider; a second, working provider must
        # still be processed. The crashed attempt rolls back completely.
        register_provider(RaisingProvider())
        second_user = make_user("dispatcher-exc-2@example.com")
        second_org = make_org("Acme Two", second_user)
        TelegramLink.objects.create(user=second_user, chat_id="202", is_verified=True)
        second_notification = Notification.objects.create(
            recipient=second_user,
            organization=second_org,
            event_type=EventType.TASK_ASSIGNED,
            title="Second",
        )
        NotificationDelivery.objects.create(
            notification=second_notification, channel=Channel.TELEGRAM
        )
        # The second delivery is not yet due: push it into the same batch by
        # making the registered provider succeed for the second one.
        register_provider(LeakOutcome(DeliveryOutcome.sent("200 ok")))
        # Both deliveries are due now; the failing one is re-created first.
        due_ids = list(
            NotificationDelivery.objects.order_by("next_attempt_at").values_list(
                "pk", flat=True
            )
        )[:2]
        self.assertEqual(len(due_ids), 2)

        # Re-register the crashing provider only for the first due delivery by
        # making the raise conditional on the delivery id.
        crash_id = self.delivery_id

        class ConditionalRaiser(RaisingProvider):
            def send(self, delivery):
                if delivery.pk == crash_id:
                    return super().send(delivery)
                return DeliveryOutcome.sent("200 ok")

        register_provider(ConditionalRaiser())
        with self.assertLogs("apps.notifications.dispatcher", level="WARNING"):
            report = dispatch_due()

        self.assertEqual(report.processed, 2)
        self.assertEqual(report.sent, 1)
        self.assertEqual(len(report.errors), 1)
        _assert_no_secrets(self, report.as_dict()["errors"][0])

        self.delivery.refresh_from_db()
        # Rollback left the crashed delivery untouched and still due.
        self.assertEqual(self.delivery.status, DeliveryStatus.PENDING)
        self.assertEqual(self.delivery.attempts, 0)


class AdminAndApiExposureTests(TestCase):
    """The staff admin surface and the REST API render sanitized values only."""

    def setUp(self):
        self.user = make_user("surface-leak@example.com")
        self.organization = make_org("Acme", self.user)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Leaky",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.TELEGRAM
        )
        register_provider(LeakOutcome(DeliveryOutcome.failed(_leaky_detail())))
        dispatch_due()
        reset_providers()

        self.staff = make_user("staff@example.com")
        self.staff.is_staff = True
        self.staff.is_superuser = True
        self.staff.save(update_fields=["is_staff", "is_superuser"])

    def test_admin_change_page_renders_without_secrets(self):
        self.client.force_login(self.staff)
        url = reverse(
            "admin:notifications_notification_change", args=[self.notification.pk]
        )

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn("[redacted]", page)
        _assert_no_secrets(self, page)

    def test_api_notification_responses_carry_no_delivery_diagnostics(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("api-v1:notification-list"))

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload)
        for item in payload["results"] if "results" in payload else payload:
            self.assertNotIn("last_error", item)
            self.assertNotIn("deliveries", item)
        _assert_no_secrets(self, response.content.decode())


class WebPushSafetyTests(TestCase):
    """Malformed stored endpoints are contained, never raised."""

    def setUp(self):
        self.user = make_user("webpush-leak@example.com")
        self.organization = make_org("Acme", self.user)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Push me",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.WEB_PUSH
        )

    def test_is_https_never_raises_on_malformed_endpoints(self):
        for endpoint in ["https://[::1", "https://[v9.bad", "", "\x00"]:
            with self.subTest(endpoint=endpoint):
                self.assertFalse(WebPushProvider._is_https(endpoint))

    def test_malformed_endpoint_is_deactivated_not_raised(self):
        PushSubscription.objects.create(
            user=self.user,
            endpoint="https://[::1",
            p256dh="k" * 87,
            auth="a" * 24,
        )
        fake_module = (
            mock.MagicMock(),
            type("WebPushException", (Exception,), {}),
        )
        provider = WebPushProvider(
            public_key="k", private_key="s", subject="mailto:ops@example.com"
        )
        provider._module = fake_module

        outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        subscription = PushSubscription.objects.get(user=self.user)
        self.assertFalse(subscription.is_active)
        _assert_no_secrets(self, outcome.detail)
