"""HTTP transport used by the messaging integrations.

Kept dependency-free (stdlib only) and injectable so tests can assert on the
outgoing request without opening a socket.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("apps.notifications.http")

HttpPost = Any  # Callable[[str, dict[str, Any], int, dict[str, str] | None], ...]


def post_json(
    url: str,
    payload: dict[str, Any],
    timeout: int = 10,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """POST `payload` as JSON. Returns (ok, detail) and never raises."""
    data = json.dumps(payload).encode("utf-8")
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(2000).decode("utf-8", errors="replace")
            return True, f"{response.status} {body}"
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", errors="replace") if exc.fp else ""
        return False, f"HTTP {exc.code}: {detail}"
    except Exception as exc:  # noqa: BLE001 - transport failures are expected
        # Never log the URL: Telegram embeds the bot token in the path, and
        # provider response bodies can echo it. The exception type is enough to
        # diagnose a transport failure without turning logs into credentials.
        logger.warning(
            "notification.http.error host=%s error=%s",
            urlsplit(url).hostname or "unknown",
            type(exc).__name__,
        )
        return False, f"{type(exc).__name__}: {exc}"
