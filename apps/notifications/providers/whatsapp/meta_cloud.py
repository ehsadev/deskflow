"""Meta WhatsApp Business Cloud API adapter.

Implemented against the documented Cloud API message endpoint
(`POST https://graph.facebook.com/<version>/<phone-number-id>/messages`).
Business-initiated notifications use a pre-approved template with two body
parameters; free-form text is only sent inside an open customer service window
(for example, the confirmation reply to a user who just messaged the business).

Credentials are read from settings here and nowhere else. The access token is
sent as a bearer header, never in the URL.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

from ..http import post_json_full
from ..sanitize import sanitize_outcome_detail
from .base import WhatsAppResult

# Codes the Cloud API documents for a permanently unusable recipient/number.
PERMANENT_ERROR_CODES = frozenset(
    {"131026", "131047", "131051", "131053", "132000", "132001", "132005"}
)


def _http_status(detail: str) -> int | None:
    prefix = detail.partition(" ")[0]
    if prefix == "HTTP":
        rest = detail.split(maxsplit=2)
        if len(rest) > 1 and rest[1].rstrip(";").isdigit():
            return int(rest[1].rstrip(";"))
    return None


class MetaCloudAdapter:
    name = "meta_cloud"
    supports_webhook = True
    supports_inbound = True

    def __init__(
        self,
        phone_number_id: str | None = None,
        access_token: str | None = None,
        template_name: str | None = None,
        template_language: str | None = None,
        api_version: str | None = None,
        transport: Any = post_json_full,
    ) -> None:
        self._phone_number_id = (
            phone_number_id
            if phone_number_id is not None
            else settings.WHATSAPP_PHONE_NUMBER_ID
        )
        self._access_token = (
            access_token if access_token is not None else settings.WHATSAPP_ACCESS_TOKEN
        )
        self._template_name = template_name or settings.WHATSAPP_TEMPLATE_NAME
        self._template_language = (
            template_language or settings.WHATSAPP_TEMPLATE_LANGUAGE
        )
        self._api_version = api_version or settings.WHATSAPP_API_VERSION
        self._transport = transport

    # -- configuration -----------------------------------------------------

    def delivery_problems(self) -> list[str]:
        problems: list[str] = []
        if not self._phone_number_id:
            problems.append("WHATSAPP_PHONE_NUMBER_ID is not set")
        if not self._access_token:
            problems.append("WHATSAPP_ACCESS_TOKEN is not set")
        if not self._template_name:
            problems.append("WHATSAPP_TEMPLATE_NAME is not set")
        return problems

    def configuration_problems(self) -> list[str]:
        """Every missing setting, without ever echoing a configured value."""
        problems: list[str] = []
        if not self._phone_number_id:
            problems.append("WHATSAPP_PHONE_NUMBER_ID is not set")
        if not self._access_token:
            problems.append("WHATSAPP_ACCESS_TOKEN is not set")
        if not settings.WHATSAPP_APP_SECRET:
            problems.append(
                "WHATSAPP_APP_SECRET is not set (webhooks cannot be verified)"
            )
        if not settings.WHATSAPP_VERIFY_TOKEN:
            problems.append(
                "WHATSAPP_VERIFY_TOKEN is not set (webhook handshake fails)"
            )
        if not settings.WHATSAPP_BUSINESS_NUMBER:
            problems.append(
                "WHATSAPP_BUSINESS_NUMBER is not set (users cannot verify a number)"
            )
        if not self._template_name:
            problems.append("WHATSAPP_TEMPLATE_NAME is not set")
        return problems

    # -- delivery ----------------------------------------------------------

    def _post(self, payload: dict[str, Any]) -> tuple[bool, str, str]:
        url = (
            f"https://graph.facebook.com/{self._api_version}/"
            f"{self._phone_number_id}/messages"
        )
        result = self._transport(
            url,
            payload,
            settings.NOTIFICATION_HTTP_TIMEOUT,
            headers={"Authorization": f"Bearer {self._access_token}"},
        )
        if len(result) == 2:  # transports predating message ids
            ok, detail = result
            return ok, detail, ""
        return result

    def _interpret(self, ok: bool, detail: str, message_id: str) -> WhatsAppResult:
        detail = sanitize_outcome_detail(detail)
        if ok:
            return WhatsAppResult("sent", detail=detail, message_id=message_id)
        status_code = _http_status(detail)
        permanent = status_code in (400, 401, 403, 404)
        if any(f"error_code={code}" in detail for code in PERMANENT_ERROR_CODES):
            permanent = True
        return WhatsAppResult("failed", detail=detail, retryable=not permanent)

    def send_template(
        self, *, phone_number: str, title: str, body: str
    ) -> WhatsAppResult:
        payload = {
            "messaging_product": "whatsapp",
            "to": phone_number,
            "type": "template",
            "template": {
                "name": self._template_name,
                "language": {"code": self._template_language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": title[:100]},
                            {"type": "text", "text": body[:200] or "-"},
                        ],
                    }
                ],
            },
        }
        return self._interpret(*self._post(payload))

    def send_text(self, *, phone_number: str, text: str) -> WhatsAppResult:
        payload = {
            "messaging_product": "whatsapp",
            "to": phone_number,
            "type": "text",
            "text": {"preview_url": False, "body": text[:900]},
        }
        return self._interpret(*self._post(payload))

    def wa_me_url(self) -> str:
        """Deep link a user opens to message the business account."""
        number = settings.WHATSAPP_BUSINESS_NUMBER.lstrip("+")
        return f"https://wa.me/{number}"


__all__ = ["MetaCloudAdapter"]
