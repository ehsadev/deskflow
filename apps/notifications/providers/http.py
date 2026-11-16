"""HTTP transport used by the messaging integrations.

Kept dependency-free (stdlib only) and injectable so tests can assert on the
outgoing request without opening a socket.

Returned details are safe by construction: they contain the hostname-class
information needed to diagnose an outage, but never `str(exception)` (which can
embed the request URL and its bot token) or a raw response body (which a
provider can echo). `sanitize.py` owns the exact rules.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any

from .sanitize import (
    exception_detail,
    http_error_detail,
    http_success_detail,
    safe_hostname,
)

logger = logging.getLogger("apps.notifications.http")

HttpPost = Any  # Callable[[str, dict[str, Any], int, dict[str, str] | None], ...]

# Provider bodies are read only to extract structured error fields; never
# returned or stored in full.
MAX_BODY_BYTES = 2000


# Provider message ids are stored (never logged verbatim beyond this shape)
# and shown in operations pages, so only a bounded safe alphabet is accepted.
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def extract_message_id(body: str) -> str:
    """Return the provider message id from a successful body, or "".

    Telegram nests it under `result.message_id`; the WhatsApp Cloud API returns
    `messages[0].id`. Anything that does not match that exact shape, or the safe
    alphabet, is dropped rather than persisted.
    """
    try:
        parsed = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    candidate: object = None
    result = parsed.get("result")
    if isinstance(result, dict):
        candidate = result.get("message_id")
    messages = parsed.get("messages")
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        candidate = messages[0].get("id")
    if isinstance(candidate, bool):
        return ""
    if isinstance(candidate, int):
        return str(candidate)
    if isinstance(candidate, str) and MESSAGE_ID_RE.match(candidate):
        return candidate
    return ""


def post_json(
    url: str,
    payload: dict[str, Any],
    timeout: int = 10,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """POST `payload` as JSON. Returns (ok, safe_detail) and never raises."""
    ok, detail, _message_id = post_json_full(url, payload, timeout, headers)
    return ok, detail


def post_json_full(
    url: str,
    payload: dict[str, Any],
    timeout: int = 10,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str, str]:
    """As `post_json`, plus the provider message id when the body carries one."""
    data = json.dumps(payload).encode("utf-8")
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    try:
        # Building the request parses the URL and can raise ValueError for
        # malformed authorities (e.g. invalid IPv6), so it runs inside the
        # guarded block: `post_json` reports failures, it never raises.
        request = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_BODY_BYTES).decode("utf-8", errors="replace")
            return (
                True,
                http_success_detail(response.status, body),
                extract_message_id(body),
            )
    except urllib.error.HTTPError as exc:
        body = (
            exc.read(MAX_BODY_BYTES).decode("utf-8", errors="replace") if exc.fp else ""
        )
        return False, http_error_detail(exc.code, body), ""
    except Exception as exc:  # noqa: BLE001 - transport failures are expected
        # Never include str(exc): exception messages can embed the request URL,
        # and the Telegram URL embeds the bot token. The hostname and exception
        # class are enough to diagnose a transport failure.
        hostname = safe_hostname(url)
        logger.warning(
            "notification.http.error host=%s error=%s",
            hostname,
            type(exc).__name__,
        )
        return False, exception_detail(exc), ""
