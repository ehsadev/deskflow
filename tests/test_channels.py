"""End-to-end tests for the Telegram and WhatsApp channels.

No test contacts a provider: HTTP is replaced at the adapter's transport seam,
and webhook replies are patched. Live delivery requires real credentials and is
reported separately, never asserted here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from datetime import timedelta
from unittest import mock

from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.notifications.availability import (
    all_availability,
    channel_availability,
    channel_available,
)
from apps.notifications.channels import ChannelError, send_test_message
from apps.notifications.dispatcher import dispatch_delivery
from apps.notifications.linking import (
    LinkError,
    complete_telegram_link,
    create_telegram_link_token,
    disconnect_telegram,
    disconnect_whatsapp,
    normalize_phone_number,
    start_whatsapp_verification,
    verify_whatsapp_code,
)
from apps.notifications.models import (
    Channel,
    DeliveryStatus,
    EventType,
    Notification,
    NotificationDelivery,
    TelegramLink,
    TelegramLinkToken,
    WhatsAppLink,
    WhatsAppVerification,
)
from apps.notifications.preferences import user_has_channel
from apps.notifications.providers.base import DeliveryOutcome
from apps.notifications.providers.registry import (
    get_provider,
    register_provider,
    reset_providers,
)
from apps.notifications.providers.whatsapp import (
    WhatsAppConfigurationError,
    WhatsAppProvider,
    WhatsAppResult,
)
from apps.notifications.providers.whatsapp.meta_cloud import MetaCloudAdapter
from apps.notifications.providers.whatsapp.registry import (
    ADAPTER_FACTORIES,
    get_adapter,
)
from apps.notifications.services import notify
from apps.notifications.webhooks import apply_delivery_status

from .factories import make_org, make_user
from .testbase import SerializedRollbackTestCase

TELEGRAM_SETTINGS = {
    "TELEGRAM_ENABLED": True,
    "TELEGRAM_BOT_TOKEN": "123456:TEST-BOT-TOKEN",
    "TELEGRAM_BOT_USERNAME": "deskflow_test_bot",
    "TELEGRAM_WEBHOOK_SECRET": "telegram-webhook-secret",
    "TELEGRAM_LINK_TTL_SECONDS": 600,
    "TELEGRAM_LINK_MAX_PER_HOUR": 5,
}

WHATSAPP_SETTINGS = {
    "WHATSAPP_ENABLED": True,
    "WHATSAPP_PROVIDER": "meta_cloud",
    "WHATSAPP_PHONE_NUMBER_ID": "phone-number-id",
    "WHATSAPP_ACCESS_TOKEN": "whatsapp-access-token",
    "WHATSAPP_BUSINESS_NUMBER": "15550002222",
    "WHATSAPP_APP_SECRET": "whatsapp-app-secret",
    "WHATSAPP_VERIFY_TOKEN": "whatsapp-verify-token",
    "WHATSAPP_TEMPLATE_NAME": "deskflow_notification",
    "WHATSAPP_TEMPLATE_LANGUAGE": "en",
    "WHATSAPP_CHALLENGE_TTL_SECONDS": 600,
    "WHATSAPP_CHALLENGE_MAX_ATTEMPTS": 3,
    "WHATSAPP_CHALLENGE_MAX_PER_HOUR": 5,
}


class FakeChannelProvider:
    channel = Channel.TELEGRAM

    def __init__(self, outcome: DeliveryOutcome | None = None):
        self.outcome = outcome or DeliveryOutcome.sent("ok", message_id="m-1")
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    def send(self, delivery):
        self.calls += 1
        return self.outcome


class FakeWhatsAppAdapter:
    name = "fake"
    supports_webhook = True
    supports_inbound = True

    def __init__(self, result: WhatsAppResult | None = None):
        self.result = result or WhatsAppResult("sent", "ok", message_id="wamid.test")
        self.template_calls = []
        self.text_calls = []

    def delivery_problems(self):
        return []

    def configuration_problems(self):
        return []

    def send_template(self, *, phone_number, title, body):
        self.template_calls.append((phone_number, title, body))
        return self.result

    def send_text(self, *, phone_number, text):
        self.text_calls.append((phone_number, text))
        return self.result


# --- Telegram linking ---------------------------------------------------------


@override_settings(**TELEGRAM_SETTINGS)
class TelegramLinkingTests(TestCase):
    def setUp(self):
        self.user = make_user("telegram@example.com")
        self.other = make_user("other-telegram@example.com")

    def test_link_token_is_short_lived_and_stored_only_as_a_hash(self):
        url, token = create_telegram_link_token(self.user)

        self.assertIn("https://t.me/deskflow_test_bot?start=", url)
        raw = url.rsplit("=", 1)[1]
        self.assertNotEqual(token.token_hash, raw)
        self.assertEqual(len(token.token_hash), 64)
        self.assertGreater(token.expires_at, timezone.now())

    def test_new_token_invalidates_the_previous_one(self):
        _url, first = create_telegram_link_token(self.user)
        create_telegram_link_token(self.user)

        first.refresh_from_db()
        self.assertIsNotNone(first.consumed_at)

    def test_token_creation_is_rate_limited(self):
        for _ in range(settings_limit()):
            create_telegram_link_token(self.user)
        with self.assertRaises(LinkError):
            create_telegram_link_token(self.user)

    def test_expired_token_cannot_link(self):
        url, token = create_telegram_link_token(self.user)
        token.expires_at = timezone.now() - timedelta(seconds=1)
        token.save(update_fields=["expires_at"])

        with self.assertRaises(LinkError):
            complete_telegram_link(raw_token=url.rsplit("=", 1)[1], chat_id="777")
        self.assertFalse(TelegramLink.objects.filter(user=self.user).exists())

    def test_duplicate_chat_cannot_be_linked_to_a_second_account(self):
        TelegramLink.objects.create(user=self.other, chat_id="777", is_verified=True)
        url, _token = create_telegram_link_token(self.user)

        with self.assertRaises(LinkError):
            complete_telegram_link(raw_token=url.rsplit("=", 1)[1], chat_id="777")
        self.assertEqual(TelegramLink.objects.filter(chat_id="777").count(), 1)

    def test_link_creation_requires_configuration(self):
        with override_settings(TELEGRAM_BOT_USERNAME=""):
            with self.assertRaises(LinkError):
                create_telegram_link_token(self.user)

    def test_disconnect_removes_the_link_and_spends_pending_tokens(self):
        TelegramLink.objects.create(user=self.user, chat_id="1", is_verified=True)
        _url, token = create_telegram_link_token(self.user)

        self.assertTrue(disconnect_telegram(self.user))
        token.refresh_from_db()
        self.assertIsNotNone(token.consumed_at)
        self.assertFalse(TelegramLink.objects.filter(user=self.user).exists())


def settings_limit() -> int:
    from django.conf import settings

    return settings.TELEGRAM_LINK_MAX_PER_HOUR


@override_settings(**TELEGRAM_SETTINGS)
class TelegramWebhookTests(TestCase):
    def setUp(self):
        self.user = make_user("webhook-telegram@example.com")
        self.url = reverse("notifications:telegram_webhook")

    def post(self, payload, *, secret="telegram-webhook-secret"):
        return self.client.post(
            self.url,
            data=json.dumps(payload),
            content_type="application/json",
            headers={}
            if secret is None
            else {"X-Telegram-Bot-Api-Secret-Token": secret},
        )

    def start_update(self, text, chat_id=987654):
        return {
            "update_id": 1,
            "message": {
                "message_id": 5,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": chat_id},
                "text": text,
            },
        }

    def test_secret_is_required(self):
        response = self.post(self.start_update("/start whatever"), secret="wrong")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TelegramLink.objects.exists())

    def test_missing_configuration_behaves_like_no_endpoint(self):
        with override_settings(TELEGRAM_WEBHOOK_SECRET=""):
            response = self.post(self.start_update("/start x"))
        self.assertEqual(response.status_code, 404)

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_start_with_a_valid_token_verifies_the_chat(self, reply):
        url, token = create_telegram_link_token(self.user)

        response = self.post(self.start_update(f"/start {url.rsplit('=', 1)[1]}"))

        self.assertEqual(response.status_code, 200)
        link = TelegramLink.objects.get(user=self.user)
        self.assertTrue(link.is_verified)
        self.assertEqual(link.chat_id, "987654")
        token.refresh_from_db()
        self.assertIsNotNone(token.consumed_at)
        reply.assert_called_once()
        self.assertNotIn(url.rsplit("=", 1)[1], str(reply.call_args))

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_replaying_the_same_token_does_not_create_a_second_link(self, _reply):
        url, _token = create_telegram_link_token(self.user)
        raw = url.rsplit("=", 1)[1]

        self.post(self.start_update(f"/start {raw}", chat_id=1))
        self.post(self.start_update(f"/start {raw}", chat_id=2))

        self.assertEqual(TelegramLink.objects.count(), 1)
        self.assertEqual(TelegramLink.objects.get().chat_id, "1")

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_unrelated_messages_are_ignored(self, reply):
        response = self.post(self.start_update("hello"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TelegramLink.objects.exists())
        reply.assert_not_called()

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_malformed_json_is_accepted_and_ignored(self, _reply):
        response = self.client.post(
            self.url,
            data=b"{not json",
            content_type="application/json",
            headers={"X-Telegram-Bot-Api-Secret-Token": "telegram-webhook-secret"},
        )
        self.assertEqual(response.status_code, 200)

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_oversized_body_is_ignored_without_processing(self, _reply):
        response = self.post(self.start_update("/start " + "x" * 70000))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TelegramLink.objects.exists())


@override_settings(**TELEGRAM_SETTINGS)
class TelegramConnectionViewTests(TestCase):
    def setUp(self):
        self.user = make_user("connect-telegram@example.com")
        self.client.force_login(self.user)

    def test_connect_requires_a_post(self):
        response = self.client.get(reverse("notifications:telegram_connect"))
        self.assertEqual(response.status_code, 405)

    @mock.patch("apps.notifications.webhooks.post_json")
    def test_connect_creates_a_token_and_shows_the_deep_link(self, _reply):
        response = self.client.post(
            reverse("notifications:telegram_connect"), follow=True
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(TelegramLinkToken.objects.filter(user=self.user).exists())
        self.assertContains(response, "https://t.me/deskflow_test_bot?start=")
        # The link is rendered exactly once, then removed from the session.
        again = self.client.get(reverse("notifications:preferences"))
        self.assertNotContains(again, "https://t.me/deskflow_test_bot?start=")

    def test_disconnect_removes_the_link(self):
        TelegramLink.objects.create(user=self.user, chat_id="5", is_verified=True)

        response = self.client.post(reverse("notifications:telegram_disconnect"))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(TelegramLink.objects.filter(user=self.user).exists())

    def test_anonymous_cannot_connect(self):
        self.client.logout()
        response = self.client.post(reverse("notifications:telegram_connect"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])


# --- WhatsApp -----------------------------------------------------------------


class PhoneNormalizationTests(TestCase):
    def test_common_separators_are_removed(self):
        self.assertEqual(normalize_phone_number("+1 (415) 555-0123"), "+14155550123")

    def test_local_numbers_are_rejected(self):
        for value in ["4155550123", "+0123456789", "+1234567", "+1" * 10]:
            with self.subTest(value=value), self.assertRaises(LinkError):
                normalize_phone_number(value)


@override_settings(**WHATSAPP_SETTINGS)
class WhatsAppVerificationTests(TestCase):
    def setUp(self):
        self.user = make_user("whatsapp-user@example.com")
        self.phone = "+14155550123"

    def test_challenge_stores_a_hash_and_returns_a_six_digit_code(self):
        number, code = start_whatsapp_verification(self.user, " +1 415 555 0123 ")

        self.assertEqual(number, self.phone)
        self.assertRegex(code, r"^\d{6}$")
        challenge = WhatsAppVerification.objects.get(user=self.user)
        self.assertNotIn(code, challenge.code_hash)
        self.assertEqual(len(challenge.code_hash), 64)

    def test_challenge_creation_is_rate_limited(self):
        for _ in range(5):
            start_whatsapp_verification(self.user, self.phone)
        with self.assertRaises(LinkError):
            start_whatsapp_verification(self.user, self.phone)

    def test_number_belonging_to_another_user_is_rejected(self):
        other = make_user("other-whatsapp@example.com")
        WhatsAppLink.objects.create(
            user=other, phone_number=self.phone, is_verified=True
        )
        with self.assertRaises(LinkError):
            start_whatsapp_verification(self.user, self.phone)

    def test_correct_code_verifies_the_number_and_records_opt_in(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)

        user = verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")

        self.assertEqual(user, self.user)
        link = WhatsAppLink.objects.get(user=self.user)
        self.assertTrue(link.is_verified)
        self.assertIsNotNone(link.opted_in_at)
        self.assertIsNone(link.opted_out_at)
        self.assertTrue(user_has_channel(self.user, Channel.WHATSAPP))

    def test_wrong_code_burns_an_attempt_and_can_then_succeed(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)
        wrong = "000000" if code != "000000" else "111111"

        self.assertIsNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {wrong}")
        )
        challenge = WhatsAppVerification.objects.get(user=self.user)
        self.assertEqual(challenge.attempts, 1)
        self.assertFalse(WhatsAppLink.objects.exists())

        self.assertIsNotNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        )

    def test_attempt_limit_consumes_the_challenge(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(3):
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {wrong}")

        self.assertIsNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        )
        self.assertFalse(WhatsAppLink.objects.exists())
        challenge = WhatsAppVerification.objects.get(user=self.user)
        self.assertIsNotNone(challenge.consumed_at)

    def test_expired_challenge_is_rejected(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)
        WhatsAppVerification.objects.filter(user=self.user).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        self.assertIsNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        )
        self.assertFalse(WhatsAppLink.objects.exists())

    def test_replayed_code_is_single_use(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)
        self.assertIsNotNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        )
        self.assertIsNone(
            verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        )

    def test_opt_out_is_recorded_and_stops_delivery_eligibility(self):
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number=self.phone,
            is_verified=True,
            opted_in_at=timezone.now(),
        )

        self.assertTrue(disconnect_whatsapp(self.user))

        link = WhatsAppLink.objects.get(user=self.user)
        self.assertFalse(link.is_verified)
        self.assertIsNotNone(link.opted_out_at)
        self.assertFalse(user_has_channel(self.user, Channel.WHATSAPP))

    def test_reconnect_after_opt_out_clears_the_opt_out(self):
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number=self.phone,
            is_verified=True,
            opted_in_at=timezone.now(),
            opted_out_at=timezone.now(),
        )
        _number, code = start_whatsapp_verification(self.user, self.phone)

        verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")

        link = WhatsAppLink.objects.get(user=self.user)
        self.assertTrue(link.is_verified)
        self.assertIsNone(link.opted_out_at)


def whatsapp_signature(body: bytes, secret: str = "whatsapp-app-secret") -> str:
    return (
        "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    )


_UNSET = object()


def whatsapp_payload(
    *, messages=None, statuses=None, metadata=_UNSET, changes=None
) -> dict:
    """Build a Meta-shaped webhook body with the configured destination."""
    if changes is None:
        value = {}
        if metadata is _UNSET:
            metadata = {"phone_number_id": "phone-number-id"}
        if metadata is not None:
            value["metadata"] = metadata
        if messages is not None:
            value["messages"] = messages
        if statuses is not None:
            value["statuses"] = statuses
        changes = [{"value": value}]
    return {"object": "whatsapp_business_account", "entry": [{"changes": changes}]}


@override_settings(**WHATSAPP_SETTINGS)
class WhatsAppWebhookTests(TestCase):
    def setUp(self):
        self.user = make_user("wa-webhook@example.com")
        self.phone = "+14155550123"
        self.url = reverse("notifications:whatsapp_webhook")

    def post(self, payload, *, signature=None, secret="whatsapp-app-secret"):
        body = json.dumps(payload).encode("utf-8")
        headers = {}
        if signature is None:
            signature = whatsapp_signature(body, secret)
        if signature:
            headers["X-Hub-Signature-256"] = signature
        return self.client.post(
            self.url, data=body, content_type="application/json", headers=headers
        )

    def test_get_handshake_returns_the_challenge(self):
        response = self.client.get(
            self.url,
            {
                "hub.mode": "subscribe",
                "hub.verify_token": "whatsapp-verify-token",
                "hub.challenge": "12345",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"12345")

    def test_get_handshake_rejects_a_wrong_token(self):
        response = self.client.get(
            self.url,
            {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"},
        )
        self.assertEqual(response.status_code, 403)

    def test_invalid_signature_is_rejected(self):
        response = self.post(
            {"object": "whatsapp_business_account"}, signature="sha256=bad"
        )
        self.assertEqual(response.status_code, 403)

    @mock.patch("apps.notifications.webhooks.get_adapter")
    def test_inbound_code_verifies_the_number(self, adapter_factory):
        adapter = FakeWhatsAppAdapter()
        adapter_factory.return_value = adapter
        _number, code = start_whatsapp_verification(self.user, self.phone)

        response = self.post(
            whatsapp_payload(
                messages=[
                    {
                        "from": self.phone.lstrip("+"),
                        "id": "wamid.inbound",
                        "type": "text",
                        "text": {"body": f"CONNECT {code}"},
                    }
                ]
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(WhatsAppLink.objects.get(user=self.user).is_verified)
        self.assertEqual(
            adapter.text_calls,
            [
                (
                    self.phone,
                    "Your DeskFlow WhatsApp notifications are now connected.",
                )
            ],
        )

    def test_duplicate_verification_event_is_idempotent(self):
        _number, code = start_whatsapp_verification(self.user, self.phone)
        verify_whatsapp_code(phone_number=self.phone, text=f"CONNECT {code}")
        with mock.patch("apps.notifications.webhooks.get_adapter") as factory:
            factory.return_value = FakeWhatsAppAdapter()
            self.post(
                whatsapp_payload(
                    messages=[
                        {
                            "from": self.phone.lstrip("+"),
                            "id": "wamid.inbound",
                            "text": {"body": f"CONNECT {code}"},
                        }
                    ]
                )
            )
        self.assertEqual(WhatsAppLink.objects.filter(user=self.user).count(), 1)

    def test_unknown_object_and_malformed_bodies_are_ignored(self):
        self.assertEqual(self.post({"object": "page"}).status_code, 200)
        body = b"[]"
        response = self.client.post(
            self.url,
            data=body,
            content_type="application/json",
            headers={"X-Hub-Signature-256": whatsapp_signature(body)},
        )
        self.assertEqual(response.status_code, 200)

    def test_oversized_body_is_rejected(self):
        body = b"{" + b" " * (600 * 1024) + b"}"
        response = self.client.post(
            self.url,
            data=body,
            content_type="application/json",
            headers={"X-Hub-Signature-256": whatsapp_signature(body)},
        )
        self.assertEqual(response.status_code, 413)

    def make_delivery(self, message_id="wamid.dest"):
        user = make_user(f"wa-dest-{message_id}@example.com")
        organization = make_org(f"Acme {message_id}", user)
        notification = Notification.objects.create(
            recipient=user,
            organization=organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Destination check",
        )
        return NotificationDelivery.objects.create(
            notification=notification,
            channel=Channel.WHATSAPP,
            provider_message_id=message_id,
        )

    def test_status_for_the_configured_destination_is_recorded(self):
        delivery = self.make_delivery()

        response = self.post(
            whatsapp_payload(
                statuses=[
                    {
                        "id": "wamid.dest",
                        "status": "delivered",
                        "timestamp": "1700000000",
                    }
                ]
            )
        )

        self.assertEqual(response.status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.provider_status, "delivered")

    def test_status_for_another_destination_is_ignored(self):
        delivery = self.make_delivery("wamid.other-dest")

        response = self.post(
            whatsapp_payload(
                statuses=[
                    {
                        "id": "wamid.other-dest",
                        "status": "read",
                        "timestamp": "1700000000",
                    }
                ],
                metadata={"phone_number_id": "another-business-number"},
            )
        )

        self.assertEqual(response.status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.provider_status, "")

    @mock.patch("apps.notifications.webhooks.get_adapter")
    def test_missing_or_malformed_metadata_is_ignored(self, adapter_factory):
        adapter = FakeWhatsAppAdapter()
        adapter_factory.return_value = adapter

        for metadata in (
            None,
            "not-an-object",
            {},
            {"phone_number_id": None},
            {"phone_number_id": True},
            {"phone_number_id": ""},
        ):
            with self.subTest(metadata=metadata):
                # Each subtest needs its own challenge budget.
                WhatsAppVerification.objects.all().delete()
                _number, code = start_whatsapp_verification(self.user, self.phone)
                response = self.post(
                    whatsapp_payload(
                        messages=[
                            {
                                "from": self.phone.lstrip("+"),
                                "id": "wamid.inbound",
                                "text": {"body": f"CONNECT {code}"},
                            }
                        ],
                        metadata=metadata,
                    )
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(WhatsAppLink.objects.exists())

    def test_no_configured_destination_ignores_events(self):
        delivery = self.make_delivery("wamid.no-config")

        with override_settings(WHATSAPP_PHONE_NUMBER_ID=""):
            response = self.post(
                whatsapp_payload(
                    statuses=[
                        {
                            "id": "wamid.no-config",
                            "status": "delivered",
                            "timestamp": "1700000000",
                        }
                    ]
                )
            )

        self.assertEqual(response.status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.provider_status, "")

    @mock.patch("apps.notifications.webhooks.get_adapter")
    def test_multiple_changes_only_the_matching_destination_is_processed(
        self, adapter_factory
    ):
        adapter_factory.return_value = FakeWhatsAppAdapter()
        _number, code = start_whatsapp_verification(self.user, self.phone)

        response = self.post(
            whatsapp_payload(
                changes=[
                    {
                        "value": {
                            "metadata": {"phone_number_id": "wrong-number-id"},
                            "messages": [
                                {
                                    "from": self.phone.lstrip("+"),
                                    "id": "wamid.inbound",
                                    "text": {"body": f"CONNECT {code}"},
                                }
                            ],
                        }
                    },
                    {
                        "value": {
                            "metadata": {"phone_number_id": "phone-number-id"},
                            "messages": [
                                {
                                    "from": self.phone.lstrip("+"),
                                    "id": "wamid.inbound",
                                    "text": {"body": f"CONNECT {code}"},
                                }
                            ],
                        }
                    },
                ]
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(WhatsAppLink.objects.get(user=self.user).is_verified)


@override_settings(**WHATSAPP_SETTINGS)
class DeliveryReceiptTests(TestCase):
    def setUp(self):
        self.user = make_user("receipt@example.com")
        organization = make_org("Acme", self.user)
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Receipt",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification,
            channel=Channel.WHATSAPP,
            provider_message_id="wamid.abc",
        )

    def test_forward_transitions_are_recorded(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000000")
        )
        # Timestamp-less receipts still advance the state machine, but they
        # never replace the last trusted provider timestamp.
        self.assertTrue(apply_delivery_status("wamid.abc", "delivered"))
        self.assertTrue(apply_delivery_status("wamid.abc", "read"))

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000000)

    def test_duplicate_and_out_of_order_events_are_ignored(self):
        apply_delivery_status("wamid.abc", "delivered", timestamp="1700000200")
        self.assertFalse(apply_delivery_status("wamid.abc", "delivered"))
        self.assertFalse(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000100")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000200)

    def test_failed_is_terminal(self):
        self.assertTrue(apply_delivery_status("wamid.abc", "failed"))
        self.assertFalse(apply_delivery_status("wamid.abc", "read"))

    def test_unknown_message_id_is_ignored(self):
        self.assertFalse(apply_delivery_status("wamid.unknown", "delivered"))

    def test_provider_timestamps_order_receipts(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000100")
        )
        # Older than the stored receipt: stale, even though the rank is higher.
        self.assertFalse(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000050")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000200")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000200)

    def test_higher_rank_with_an_older_timestamp_is_stale(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000300")
        )
        self.assertFalse(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000200")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")

    def test_stale_failure_does_not_overwrite_a_newer_receipt(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000200")
        )
        self.assertFalse(
            apply_delivery_status("wamid.abc", "failed", timestamp="1700000100")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")

    def test_failure_at_or_after_the_latest_receipt_is_recorded_and_terminal(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000200")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "failed", timestamp="1700000300")
        )
        # A later success cannot clear a recorded failure.
        self.assertFalse(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000400")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "failed")

    def test_equal_timestamps_move_rank_forward_but_are_idempotent(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000300")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000300")
        )
        self.assertFalse(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000300")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000300)

    def test_timestamp_less_event_does_not_poison_provider_status_at(self):
        # valid → timestamp-less → older valid
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000100")
        )
        self.assertTrue(apply_delivery_status("wamid.abc", "delivered"))

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000100)

        # An older valid event is stale against the trusted provider time, not
        # against a server clock reading stored by the timestamp-less event.
        self.assertFalse(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000050")
        )
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000100)

    def test_timestamp_less_first_event_leaves_provenance_empty(self):
        # timestamp-less → valid
        self.assertTrue(apply_delivery_status("wamid.abc", "delivered"))

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertIsNone(self.delivery.provider_status_at)

        self.assertTrue(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000200")
        )
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000200)

    def test_invalid_timestamp_is_absent_then_a_valid_event_sets_provenance(self):
        # invalid → valid
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="not-a-number")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "sent")
        self.assertIsNone(self.delivery.provider_status_at)

        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1700000100")
        )
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000100)

    def test_valid_invalid_newer_valid_keeps_only_provider_times(self):
        # valid → invalid → newer valid
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1700000100")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="broken")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "delivered")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000100)

        self.assertTrue(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000300")
        )
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000300)

    def test_unusable_timestamps_are_never_persisted(self):
        for timestamp in ("", "not-a-number", "0", "-5", "9" * 40, "1.5", "   "):
            with self.subTest(timestamp=timestamp):
                self.delivery.provider_status = ""
                self.delivery.provider_status_at = None
                self.delivery.save(
                    update_fields=["provider_status", "provider_status_at"]
                )

                self.assertTrue(
                    apply_delivery_status("wamid.abc", "delivered", timestamp=timestamp)
                )
                self.delivery.refresh_from_db()
                self.assertEqual(self.delivery.provider_status, "delivered")
                self.assertIsNone(
                    self.delivery.provider_status_at,
                    "a synthesized receive time must never be persisted",
                )

    def test_timestamp_less_event_cannot_regress_a_recorded_status(self):
        self.assertTrue(
            apply_delivery_status("wamid.abc", "read", timestamp="1700000300")
        )

        self.assertFalse(apply_delivery_status("wamid.abc", "delivered"))

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1700000300)

    def test_provider_time_domain_is_used_not_the_server_clock(self):
        # Clock skew: provider times far in the server's past still order, and
        # a provider time later than the stored one is accepted.
        self.assertTrue(
            apply_delivery_status("wamid.abc", "sent", timestamp="1600000000")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "delivered", timestamp="1600000100")
        )
        self.assertTrue(
            apply_delivery_status("wamid.abc", "read", timestamp="1600000200")
        )

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.provider_status, "read")
        self.assertEqual(int(self.delivery.provider_status_at.timestamp()), 1600000200)


# --- Provider and adapter -----------------------------------------------------


class WhatsAppAdapterSelectionTests(TestCase):
    def test_default_provider_is_meta_cloud(self):
        self.assertIsInstance(get_adapter(), MetaCloudAdapter)

    def test_unknown_provider_is_a_configuration_error(self):
        with override_settings(WHATSAPP_PROVIDER="not_a_provider"):
            with self.assertRaises(WhatsAppConfigurationError):
                get_adapter()

    @override_settings(WHATSAPP_PROVIDER="not_a_provider", WHATSAPP_ENABLED=True)
    def test_availability_reports_an_unknown_provider_without_fallback(self):
        availability = channel_availability(Channel.WHATSAPP)
        self.assertFalse(availability.available)
        self.assertIn("Unknown WhatsApp provider", availability.reason)


@override_settings(**WHATSAPP_SETTINGS)
class MetaCloudAdapterTests(TestCase):
    def test_template_payload_and_bearer_header(self):
        calls = []

        def transport(url, payload, timeout, headers=None):
            calls.append((url, payload, timeout, headers))
            return True, "200 ok", "wamid.123"

        adapter = MetaCloudAdapter(transport=transport)
        result = adapter.send_template(
            phone_number="+14155550123", title="Title", body="Body"
        )

        self.assertEqual(result.status, "sent")
        self.assertEqual(result.message_id, "wamid.123")
        url, payload, timeout, headers = calls[0]
        self.assertIn("/phone-number-id/messages", url)
        self.assertNotIn("whatsapp-access-token", url)
        self.assertEqual(headers["Authorization"], "Bearer whatsapp-access-token")
        self.assertLessEqual(timeout, 30)
        self.assertEqual(payload["type"], "template")
        self.assertEqual(payload["to"], "+14155550123")
        self.assertEqual(payload["template"]["name"], "deskflow_notification")

    def test_free_form_text_payload(self):
        calls = []
        adapter = MetaCloudAdapter(
            transport=lambda url, payload, timeout, headers=None: (
                calls.append(payload) or True,
                "200 ok",
                "wamid.9",
            )
        )

        adapter.send_text(phone_number="+14155550123", text="hello")

        self.assertEqual(calls[0]["type"], "text")
        self.assertEqual(calls[0]["text"]["body"], "hello")

    def test_rate_limit_is_retryable_and_bad_request_is_permanent(self):
        from apps.notifications.providers.sanitize import http_error_detail

        def failing(status):
            return MetaCloudAdapter(
                transport=lambda url, payload, timeout, headers=None: (
                    False,
                    http_error_detail(status, b"{}"),
                    "",
                )
            )

        self.assertTrue(
            failing(429).send_template(phone_number="+1", title="t", body="b").retryable
        )
        self.assertFalse(
            failing(400).send_template(phone_number="+1", title="t", body="b").retryable
        )


@override_settings(**WHATSAPP_SETTINGS)
class WhatsAppDispatcherProviderTests(TestCase):
    def setUp(self):
        self.user = make_user("wa-provider@example.com")
        self.organization = make_org("Acme", self.user)
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number="+14155550123",
            is_verified=True,
            opted_in_at=timezone.now(),
        )
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Hello",
            body="World",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.WHATSAPP
        )

    def test_provider_delegates_to_the_adapter_and_returns_the_message_id(self):
        adapter = FakeWhatsAppAdapter()
        outcome = WhatsAppProvider(adapter=adapter).send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        self.assertEqual(outcome.message_id, "wamid.test")
        self.assertEqual(adapter.template_calls[0][0], "+14155550123")

    def test_provider_skips_without_a_verified_opted_in_link(self):
        WhatsAppLink.objects.filter(user=self.user).update(opted_out_at=timezone.now())
        adapter = FakeWhatsAppAdapter()
        outcome = WhatsAppProvider(adapter=adapter).send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertEqual(adapter.template_calls, [])

    def test_permanent_adapter_failure_is_not_retryable(self):
        adapter = FakeWhatsAppAdapter(
            WhatsAppResult("failed", "recipient invalid", retryable=False)
        )
        outcome = WhatsAppProvider(adapter=adapter).send(self.delivery)
        self.assertEqual(outcome.status, DeliveryStatus.FAILED)
        self.assertFalse(outcome.retryable)


@override_settings(**WHATSAPP_SETTINGS)
class WhatsAppOutboundRegistryTests(TestCase):
    """Outbound delivery must select its adapter from the same registry as
    availability and webhooks; a configured non-default adapter must be used."""

    def setUp(self):
        self.user = make_user("wa-registry@example.com")
        self.organization = make_org("Registry Org", self.user)
        WhatsAppLink.objects.create(
            user=self.user,
            phone_number="+14155550123",
            is_verified=True,
            opted_in_at=timezone.now(),
        )
        self.notification = Notification.objects.create(
            recipient=self.user,
            organization=self.organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Registry",
            body="Delivery",
        )
        self.delivery = NotificationDelivery.objects.create(
            notification=self.notification, channel=Channel.WHATSAPP
        )

    def tearDown(self):
        reset_providers()

    def test_dispatcher_delivers_through_the_configured_registry_adapter(self):
        adapter = FakeWhatsAppAdapter(
            WhatsAppResult("sent", "ok", message_id="wamid.registry")
        )

        with (
            mock.patch.dict(ADAPTER_FACTORIES, {"fake": lambda: adapter}),
            override_settings(WHATSAPP_PROVIDER="fake"),
        ):
            reset_providers()
            dispatch_delivery(self.delivery.pk)

        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, DeliveryStatus.SENT)
        self.assertEqual(self.delivery.provider_message_id, "wamid.registry")
        self.assertEqual(adapter.template_calls[0][0], "+14155550123")

    def test_provider_resolves_the_configured_adapter_from_the_registry(self):
        adapter = FakeWhatsAppAdapter()

        with (
            mock.patch.dict(ADAPTER_FACTORIES, {"fake": lambda: adapter}),
            override_settings(WHATSAPP_PROVIDER="fake"),
        ):
            provider = WhatsAppProvider()
            self.assertIs(provider.adapter, adapter)
            outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        self.assertTrue(adapter.template_calls)

    def test_injected_adapter_still_overrides_selection(self):
        injected = FakeWhatsAppAdapter()
        provider = WhatsAppProvider(adapter=injected)

        with override_settings(WHATSAPP_PROVIDER="not_a_provider"):
            outcome = provider.send(self.delivery)

        self.assertEqual(outcome.status, DeliveryStatus.SENT)
        self.assertEqual(provider.adapter, injected)

    def test_unsupported_provider_is_skipped_without_breaking_other_channels(self):
        with override_settings(WHATSAPP_PROVIDER="not_a_provider"):
            reset_providers()
            whatsapp = get_provider(Channel.WHATSAPP)
            # Building every provider must not raise for the broken selection.
            telegram = get_provider(Channel.TELEGRAM)
            outcome = whatsapp.send(self.delivery)
            configured = whatsapp.is_configured()
            availability = channel_availability(Channel.WHATSAPP)

        self.assertEqual(outcome.status, DeliveryStatus.SKIPPED)
        self.assertIn("provider is not configured", outcome.detail)
        self.assertFalse(configured)
        self.assertIsNotNone(telegram)
        self.assertFalse(availability.available)
        self.assertIn("Unknown WhatsApp provider", availability.reason)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, DeliveryStatus.PENDING)

    def test_meta_cloud_remains_the_default_adapter(self):
        self.assertIsInstance(WhatsAppProvider().adapter, MetaCloudAdapter)


def _sessions_waiting_for_locks() -> int:
    """Sessions blocked on a lock right now, as reported by PostgreSQL."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks "
            "WHERE locktype = 'transactionid' AND NOT granted"
        )
        return cursor.fetchone()[0]


def _activity_snapshot() -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid, state, wait_event_type, wait_event, left(query, 80) "
            "FROM pg_stat_activity WHERE datname = current_database()"
        )
        return cursor.fetchall()


class DeliveryStatusLockingTests(SerializedRollbackTestCase):
    """The receipt read and write must hold a row lock.

    A concurrent webhook runs on a second connection. Instead of assuming a
    short sleep means "blocked", the test waits for PostgreSQL itself to report
    a session waiting on a lock. That proves the worker actually reached the
    locked read. Without `select_for_update` it would finish immediately and no
    waiting session would ever appear, so the test fails.

    The worker sends a timestamp-less `read`; after release it must advance the
    status by rank while leaving the trusted provider timestamp untouched.
    """

    def test_concurrent_receipt_update_blocks_on_the_row_lock(self):
        user = make_user("wa-lock@example.com")
        organization = make_org("Lock Org", user)
        notification = Notification.objects.create(
            recipient=user,
            organization=organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Locked",
        )
        trusted_provider_time = timezone.now()
        delivery = NotificationDelivery.objects.create(
            notification=notification,
            channel=Channel.WHATSAPP,
            provider_message_id="wamid.lock",
            provider_status="delivered",
            provider_status_at=trusted_provider_time,
        )

        outcome: dict[str, object] = {}
        finished = threading.Event()

        def worker() -> None:
            try:
                outcome["changed"] = apply_delivery_status(
                    "wamid.lock", "read", timestamp=""
                )
            except Exception as exc:  # pragma: no cover - surfaced as a failure
                outcome["error"] = type(exc).__name__
            finally:
                connection.close()
                finished.set()

        thread = threading.Thread(target=worker, daemon=True)
        try:
            with transaction.atomic():
                list(
                    NotificationDelivery.objects.select_for_update().filter(
                        pk=delivery.pk
                    )
                )
                thread.start()

                deadline = time.monotonic() + 10
                blocked = 0
                while time.monotonic() < deadline:
                    blocked = _sessions_waiting_for_locks()
                    if blocked or finished.is_set():
                        break
                    time.sleep(0.01)

                self.assertFalse(
                    finished.is_set(),
                    "the receipt update completed while the row was locked: "
                    "either it took no lock or it did not reach the database",
                )
                self.assertGreater(
                    blocked,
                    0,
                    "no session was ever reported waiting for a lock, so the "
                    f"worker did not block on the delivery row: {_activity_snapshot()}",
                )
        finally:
            thread.join(10)

        self.assertTrue(finished.wait(10))
        self.assertNotIn("error", outcome)
        self.assertTrue(outcome["changed"])
        delivery.refresh_from_db()
        self.assertEqual(delivery.provider_status, "read")
        self.assertEqual(delivery.provider_status_at, trusted_provider_time)


# --- Availability, preferences, test messages ---------------------------------


class AvailabilityTests(TestCase):
    def test_unconfigured_channels_are_unavailable(self):
        with override_settings(
            TELEGRAM_ENABLED=False,
            TELEGRAM_BOT_TOKEN="",
            TELEGRAM_BOT_USERNAME="",
            TELEGRAM_WEBHOOK_SECRET="",
            WHATSAPP_ENABLED=False,
            WHATSAPP_PHONE_NUMBER_ID="",
            WHATSAPP_ACCESS_TOKEN="",
            WEBPUSH_VAPID_PUBLIC_KEY="",
            WEBPUSH_VAPID_PRIVATE_KEY="",
        ):
            availability = all_availability()

        self.assertTrue(availability[Channel.IN_APP].available)
        self.assertFalse(availability[Channel.TELEGRAM].available)
        self.assertFalse(availability[Channel.WHATSAPP].available)
        self.assertFalse(availability[Channel.WEB_PUSH].available)

    @override_settings(**TELEGRAM_SETTINGS)
    def test_configured_telegram_is_available(self):
        self.assertTrue(channel_available(Channel.TELEGRAM))

    @override_settings(
        TELEGRAM_ENABLED=True,
        TELEGRAM_BOT_TOKEN="",
        TELEGRAM_BOT_USERNAME="",
        TELEGRAM_WEBHOOK_SECRET="",
    )
    def test_missing_telegram_settings_are_named_without_values(self):
        availability = channel_availability(Channel.TELEGRAM)
        self.assertFalse(availability.available)
        self.assertIn("TELEGRAM_BOT_TOKEN", availability.reason)


@override_settings(**TELEGRAM_SETTINGS)
class PreferenceGatingTests(TestCase):
    def setUp(self):
        self.user = make_user("prefs@example.com")
        TelegramLink.objects.create(user=self.user, chat_id="9", is_verified=True)
        self.client.force_login(self.user)

    def test_unavailable_channel_does_not_create_deliveries(self):
        with override_settings(TELEGRAM_ENABLED=False):
            organization = make_org("Acme", self.user)
            notification = notify(
                recipient=self.user,
                organization=organization,
                event_type=EventType.TASK_ASSIGNED,
                title="Nope",
                actor=make_user("actor-prefs@example.com"),
            )
        self.assertFalse(
            notification.deliveries.filter(channel=Channel.TELEGRAM).exists()
        )

    def test_unavailable_channel_is_rendered_disabled(self):
        with override_settings(TELEGRAM_ENABLED=False):
            response = self.client.get(reverse("notifications:preferences"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "unavailable")
        self.assertContains(response, "Telegram is disabled by the operator")

    def test_saving_preferences_cannot_enable_an_unavailable_channel(self):
        with override_settings(TELEGRAM_ENABLED=False):
            response = self.client.post(
                reverse("notifications:preferences"),
                {f"pref:{Channel.TELEGRAM}:{EventType.TASK_ASSIGNED}": "on"},
            )
            self.assertEqual(response.status_code, 302)
            # The checkbox cannot override the server's availability decision.
            self.assertFalse(user_has_channel(self.user, Channel.TELEGRAM))

    def test_disabled_preference_stops_delivery_for_an_available_channel(self):
        self.client.post(
            reverse("notifications:preferences"),
            {f"pref:{Channel.IN_APP}:{EventType.TASK_ASSIGNED}": "on"},
        )
        organization = make_org("Acme Prefs", self.user)
        notification = notify(
            recipient=self.user,
            organization=organization,
            event_type=EventType.TASK_ASSIGNED,
            title="Muted telegram",
            actor=make_user("prefs-actor@example.com"),
        )
        self.assertFalse(
            notification.deliveries.filter(channel=Channel.TELEGRAM).exists()
        )

    def test_connected_telegram_renders_test_and_disconnect_actions(self):
        response = self.client.get(reverse("notifications:preferences"))
        self.assertContains(response, "Send test message")
        self.assertContains(response, "Disconnect")


@override_settings(**TELEGRAM_SETTINGS)
class TestMessageTests(TestCase):
    def setUp(self):
        self.user = make_user("test-message@example.com")
        TelegramLink.objects.create(user=self.user, chat_id="11", is_verified=True)
        self.client.force_login(self.user)

    def tearDown(self):
        reset_providers()

    def test_test_message_uses_the_outbox_and_reports_success(self):
        provider = FakeChannelProvider()
        register_provider(provider)

        delivery, summary = send_test_message(self.user, Channel.TELEGRAM)

        self.assertEqual(delivery.status, DeliveryStatus.SENT)
        self.assertIn("sent", summary.lower())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(delivery.notification.event_type, EventType.CHANNEL_TEST)

    def test_test_message_requires_a_connection(self):
        TelegramLink.objects.all().delete()
        with self.assertRaises(ChannelError):
            send_test_message(self.user, Channel.TELEGRAM)

    def test_test_message_requires_availability(self):
        with override_settings(TELEGRAM_ENABLED=False):
            with self.assertRaises(ChannelError):
                send_test_message(self.user, Channel.TELEGRAM)

    def test_test_message_rejects_in_app(self):
        with self.assertRaises(ChannelError):
            send_test_message(self.user, Channel.IN_APP)

    def test_view_rejects_anonymous_callers(self):
        self.client.logout()
        response = self.client.post(
            reverse("notifications:channel_test", kwargs={"channel": "telegram"})
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Notification.objects.filter(event_type=EventType.CHANNEL_TEST).exists()
        )


# --- Operations surfaces ------------------------------------------------------


class ChannelOperationsPageTests(TestCase):
    def setUp(self):
        self.staff = make_user("channel-staff@example.com")
        self.staff.is_staff = True
        self.staff.save(update_fields=["is_staff"])
        self.url = reverse("admin_ops:channel_health")

    @override_settings(**TELEGRAM_SETTINGS)
    def test_staff_sees_status_without_credentials(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn("Channel health", page)
        self.assertIn("Telegram", page)
        self.assertNotIn("TEST-BOT-TOKEN", page)
        self.assertNotIn("telegram-webhook-secret", page)

    def test_non_staff_is_redirected(self):
        user = make_user("plain@example.com")
        self.client.force_login(user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_whatsapp_provider_name_is_reported(self):
        self.client.force_login(self.staff)
        with override_settings(**WHATSAPP_SETTINGS):
            response = self.client.get(self.url)
        self.assertContains(response, "meta_cloud")


class DeliveryRequeueTests(TestCase):
    def test_requeue_resets_a_failed_delivery(self):
        from django.contrib.admin.sites import site

        staff = make_user("requeue-staff@example.com")
        staff.is_staff = True
        staff.is_superuser = True
        staff.save(update_fields=["is_staff", "is_superuser"])
        self.client.force_login(staff)

        user = make_user("requeue@example.com")
        notification = Notification.objects.create(
            recipient=user, event_type=EventType.TASK_ASSIGNED, title="Retry"
        )
        delivery = NotificationDelivery.objects.create(
            notification=notification,
            channel=Channel.TELEGRAM,
            status=DeliveryStatus.FAILED,
            attempts=5,
            provider_message_id="abc",
            provider_status="failed",
        )

        model_admin = site._registry[NotificationDelivery]
        request = mock.Mock()
        with mock.patch.object(model_admin, "message_user") as message_user:
            model_admin.requeue_failed(
                request, NotificationDelivery.objects.filter(pk=delivery.pk)
            )
        message_user.assert_called_once()

        delivery.refresh_from_db()
        self.assertEqual(delivery.status, DeliveryStatus.PENDING)
        self.assertEqual(delivery.attempts, 0)
        self.assertEqual(delivery.provider_message_id, "")
        self.assertIsNotNone(delivery.next_attempt_at)
