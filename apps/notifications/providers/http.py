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


def post_json(
    url: str,
    payload: dict[str, Any],
    timeout: int = 10,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """POST `payload` as JSON. Returns (ok, safe_detail) and never raises."""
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
            return True, http_success_detail(response.status, body)
    except urllib.error.HTTPError as exc:
        body = (
            exc.read(MAX_BODY_BYTES).decode("utf-8", errors="replace") if exc.fp else ""
        )
        return False, http_error_detail(exc.code, body)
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
        return False, exception_detail(exc)
