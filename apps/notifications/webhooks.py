"""Provider webhooks.

Both endpoints are public by necessity and authenticated by the provider:

* Telegram sends the secret configured with `setWebhook` in the
  `X-Telegram-Bot-Api-Secret-Token` header. Only the bot webhook can tell us
  which Telegram chat used a link token, so this is the ownership proof.
* WhatsApp (Meta Cloud API) signs POST bodies with `X-Hub-Signature-256`, an
  HMAC-SHA256 of the raw body keyed by the app secret, and uses a verify token
  for the GET subscription handshake.

Requests are size-bounded, parsed defensively, and never log payloads or
headers. Nothing here trusts a caller-supplied user or organization id: a
Telegram update is bound to the token it carries, and a WhatsApp event is bound
to the message id stored on a delivery.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone as dt_timezone
from typing import Any

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .linking import LinkError, complete_telegram_link, verify_whatsapp_code
from .models import NotificationDelivery
from .providers.http import post_json
from .providers.whatsapp.registry import WhatsAppConfigurationError, get_adapter

logger = logging.getLogger("apps.notifications.webhooks")

TELEGRAM_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
WHATSAPP_SIGNATURE_HEADER = "X-Hub-Signature-256"
MAX_TELEGRAM_BODY = 64 * 1024
MAX_WHATSAPP_BODY = 512 * 1024

# Receipt rank. Only forward transitions are stored, which is what makes a
# duplicated or out-of-order webhook idempotent.
STATUS_RANK = {"sent": 1, "delivered": 2, "read": 3, "failed": 4}


def _json_body(request: HttpRequest, limit: int) -> dict[str, Any] | None:
    if len(request.body) > limit:
        return None
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _telegram_reply(chat_id: str, text: str) -> None:
    """Best-effort confirmation; never allowed to break the webhook."""
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        return
    try:
        post_json(
            f"https://api.telegram.org/bot{token}/sendMessage",
            {"chat_id": chat_id, "text": text[:900]},
            settings.NOTIFICATION_HTTP_TIMEOUT,
        )
    except Exception:  # noqa: BLE001 - a reply failure must not fail the update
        logger.warning("telegram.webhook.reply_failed")


@csrf_exempt
@require_POST
def telegram_webhook(request: HttpRequest) -> HttpResponse:
    secret = settings.TELEGRAM_WEBHOOK_SECRET
    if not secret:
        # Not configured: behave as if the endpoint does not exist.
        return HttpResponse(status=404)

    supplied = request.headers.get(TELEGRAM_SECRET_HEADER, "")
    if not hmac.compare_digest(supplied, secret):
        return HttpResponse(status=403)

    update = _json_body(request, MAX_TELEGRAM_BODY)
    if update is None:
        return HttpResponse(status=200)  # Telegram retries on non-2xx

    message = update.get("message")
    if not isinstance(message, dict):
        return HttpResponse(status=200)
    text = message.get("text")
    chat = message.get("chat")
    if not isinstance(text, str) or not isinstance(chat, dict):
        return HttpResponse(status=200)
    chat_id = chat.get("id")
    if chat_id is None:
        return HttpResponse(status=200)

    parts = text.strip().split(maxsplit=1)
    if not parts or parts[0].split("@", 1)[0] != "/start":
        return HttpResponse(status=200)
    raw_token = parts[1].strip() if len(parts) > 1 else ""
    if not raw_token:
        _telegram_reply(
            str(chat_id), "Open DeskFlow and use Connect Telegram to get a link."
        )
        return HttpResponse(status=200)

    try:
        complete_telegram_link(raw_token=raw_token, chat_id=str(chat_id))
    except LinkError as exc:
        # The message is user-facing and contains no token or account data.
        _telegram_reply(str(chat_id), str(exc))
        return HttpResponse(status=200)

    _telegram_reply(
        str(chat_id),
        "DeskFlow is connected to this Telegram account. You can close this chat.",
    )
    logger.info("telegram.webhook.linked")
    return HttpResponse(status=200)


def _verify_whatsapp_signature(request: HttpRequest) -> bool:
    secret = settings.WHATSAPP_APP_SECRET
    signature = request.headers.get(WHATSAPP_SIGNATURE_HEADER, "")
    if not secret or not signature.startswith("sha256="):
        return False
    expected = hmac.new(
        secret.encode("utf-8"), request.body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, f"sha256={expected}")


def apply_delivery_status(message_id: str, status: str, *, timestamp: str = "") -> bool:
    """Record a WhatsApp receipt under a row lock. Returns whether it changed.

    ``provider_status_at`` has one meaning: a real timestamp reported by the
    provider. It is never filled with a server receive time, so a delayed but
    valid provider event cannot be judged stale against this server's clock.
    ``None`` therefore means "no trusted provider time is known yet".

    Transition rules:

    * rank is ``sent`` < ``delivered`` < ``read``; ``failed`` is terminal;
    * a timestamped receipt older than the stored provider timestamp is stale
      and is ignored, even when its rank is higher, so a delayed event cannot
      rewrite a newer receipt;
    * equal timestamps may move the rank forward, which makes a duplicate event
      a no-op (same rank) and is deterministic when two events share a second;
    * a receipt without a usable provider timestamp is ordered by rank alone
      and does not write ``provider_status_at`` at all; it can never overwrite
      a trusted timestamp, and it cannot block a later valid provider event,
      which is still compared against the last trusted timestamp;
    * once ``failed`` is stored, nothing changes it. A ``failed`` event older
      than an already-recorded timestamped success is stale; a failure at or
      after that time replaces it, because delivery failure must not be
      discarded. A timestamp-less failure is accepted by rank, as above;
    * clock skew between the provider and this server is irrelevant: only
      provider timestamps are compared, never a local clock reading.

    The read and the write happen in one transaction with
    ``select_for_update``: two webhooks for the same message cannot both read
    the old status and then overwrite each other with a stale one.
    """
    if status not in STATUS_RANK or not message_id:
        return False

    event_time = _parse_timestamp(timestamp)
    with transaction.atomic():
        delivery = (
            NotificationDelivery.objects.select_for_update()
            .filter(provider_message_id=message_id[:128])
            .first()
        )
        if delivery is None:
            return False
        if delivery.provider_status == "failed":
            return False
        if (
            event_time is not None
            and delivery.provider_status_at is not None
            and event_time < delivery.provider_status_at
        ):
            return False
        if STATUS_RANK[status] <= STATUS_RANK.get(delivery.provider_status, 0):
            return False

        update_fields = ["provider_status"]
        delivery.provider_status = status
        if event_time is not None:
            # Only a provider-originated time is persisted here. Leaving the
            # field untouched keeps the last trusted timestamp when this event
            # had none, instead of replacing it with a local clock reading.
            delivery.provider_status_at = event_time
            update_fields.append("provider_status_at")
        update_fields.append("updated_at")
        delivery.save(update_fields=update_fields)
        return True


def _parse_timestamp(raw: object) -> datetime | None:
    """Parse a provider epoch-seconds timestamp, or return ``None``.

    Missing, non-numeric, zero, negative, out-of-range and otherwise unusable
    values are explicitly *absent*, not "now": a local receive time would mix
    clock domains and corrupt the ordering guarantee.
    """
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=dt_timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _destination_matches(value: dict[str, Any]) -> bool:
    """Whether this change belongs to the configured business phone number.

    The configured `WHATSAPP_PHONE_NUMBER_ID` is the only authoritative value;
    the id in the payload is untrusted input. A missing or malformed metadata
    block, or a server with no configured id, never matches.
    """
    configured = str(settings.WHATSAPP_PHONE_NUMBER_ID or "").strip()
    if not configured:
        return False
    metadata = value.get("metadata")
    if not isinstance(metadata, dict):
        return False
    phone_number_id = metadata.get("phone_number_id")
    if isinstance(phone_number_id, bool) or not isinstance(phone_number_id, (str, int)):
        return False
    return str(phone_number_id).strip() == configured


def _whatsapp_changes(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if payload.get("object") != "whatsapp_business_account":
        return []
    changes: list[dict[str, Any]] = []
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_changes = entry.get("changes")
        if not isinstance(raw_changes, list):
            continue
        for change in raw_changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if isinstance(value, dict):
                changes.append(value)
    return changes


def _reply_whatsapp(phone_number: str, text: str) -> None:
    try:
        adapter = get_adapter()
        adapter.send_text(phone_number=phone_number, text=text)
    except WhatsAppConfigurationError:
        logger.warning("whatsapp.webhook.reply_unavailable")
    except Exception:  # noqa: BLE001 - a reply failure must not fail the webhook
        logger.warning("whatsapp.webhook.reply_failed")


def _process_whatsapp_payload(payload: dict[str, Any]) -> None:
    for value in _whatsapp_changes(payload):
        if not _destination_matches(value):
            # Another business number, missing metadata, or an unconfigured
            # server: ignore the change without touching any delivery or link.
            logger.info("whatsapp.webhook.destination_ignored")
            continue
        statuses = value.get("statuses")
        if isinstance(statuses, list):
            for status in statuses:
                if not isinstance(status, dict):
                    continue
                apply_delivery_status(
                    str(status.get("id") or ""),
                    str(status.get("status") or ""),
                    timestamp=str(status.get("timestamp") or ""),
                )

        messages = value.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if not isinstance(message, dict):
                continue
            sender = message.get("from")
            text = message.get("text")
            if not isinstance(sender, str) or not isinstance(text, dict):
                continue
            body = text.get("body")
            if not isinstance(body, str):
                continue
            try:
                user = verify_whatsapp_code(phone_number=f"+{sender}", text=body)
            except LinkError:
                user = None
            if user is not None:
                _reply_whatsapp(
                    f"+{sender}",
                    "Your DeskFlow WhatsApp notifications are now connected.",
                )
                logger.info("whatsapp.webhook.linked")


@csrf_exempt
@require_http_methods(["GET", "POST"])
def whatsapp_webhook(request: HttpRequest) -> HttpResponse:
    verify_token = settings.WHATSAPP_VERIFY_TOKEN
    if request.method == "GET":
        mode = request.GET.get("hub.mode", "")
        token = request.GET.get("hub.verify_token", "")
        challenge = request.GET.get("hub.challenge", "")
        if (
            verify_token
            and mode == "subscribe"
            and hmac.compare_digest(token, verify_token)
        ):
            return HttpResponse(challenge[:256], content_type="text/plain")
        return HttpResponse(status=403)

    if not settings.WHATSAPP_APP_SECRET:
        return HttpResponse(status=404)
    if len(request.body) > MAX_WHATSAPP_BODY:
        return HttpResponse(status=413)
    if not _verify_whatsapp_signature(request):
        return HttpResponse(status=403)

    payload = _json_body(request, MAX_WHATSAPP_BODY)
    if payload is not None:
        _process_whatsapp_payload(payload)
    return HttpResponse(status=200)


__all__ = [
    "STATUS_RANK",
    "apply_delivery_status",
    "telegram_webhook",
    "whatsapp_webhook",
]
