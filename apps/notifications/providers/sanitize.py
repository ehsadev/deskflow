"""Sanitization for provider error details.

The transport, the providers, and the dispatcher all surface failure details
into logs, `NotificationDelivery.last_error`, and admin screens. Those details
are built from inputs that can contain credentials (the Telegram bot token
lives in the request URL, WhatsApp authenticates with a bearer header, and a
provider response body can echo both) or from arbitrary provider-controlled
text. Nothing from those sources may be persisted or logged verbatim.

Two layers are provided here and every boundary that persists or logs uses at
least one of them:

* `redact_secrets(text)` replaces credential-bearing substrings with a marker.
  It is a defense-in-depth net: it runs last, on the way out, over anything
  that was assembled from provider-controlled text.
* `post_json` (the only HTTP transport) builds details from structured fields
  only — exception class name, HTTP status, bounded JSON error fields — and
  never from `str(exception)` or a raw response body.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

# A Telegram bot token: /bot<id>:<secret>, with or without the leading slash.
# A word boundary keeps "robot123456:..." from matching.
TELEGRAM_TOKEN_RE = re.compile(r"(?<!\w)/?bot\d{6,}:[A-Za-z0-9_-]{30,}")

# Basic-auth credentials inside a URL: scheme://user:password@host
URL_CREDENTIALS_RE = re.compile(r"(//)([^/@\s:]+):([^/@\s]+)@")

# Authorization headers and credential-bearing query parameters.
BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
QUERY_CREDENTIAL_RE = re.compile(
    r"(?i)([?&](?:access_token|token|api_key|apikey|key|secret|password|"
    r"client_secret)=)[^&\s]+"
)

_REDACTED = "[redacted]"
# Bounded diagnostics keep database rows and log lines readable; 2000 matches
# the `last_error` truncation in models, 400 keeps a single detail line compact.
MAX_DETAIL_CHARS = 2000
MAX_FRAGMENT_CHARS = 400

# A provider "error code" is provider-controlled text until proven otherwise.
# Real provider codes are short (e.g. 131026, "invalid_grant"); access tokens
# are long alphanumeric bearer-style strings. Length alone does not separate
# one from the other, so a code is surfaced only if it is numeric (Telegram
# HTTP status, WhatsApp Cloud API code) or one of a small set of known safe
# symbolic codes the providers classify on. Anything else — credential
# shapes, arbitrary short text, URLs — is dropped entirely.
_MAX_CODE_LEN = 12
_SAFE_SYMBOLIC_CODES = frozenset({"invalid_grant", "invalid_recipient"})


def _safe_error_code(code: object) -> str | None:
    """Return a bounded code only when it is a known, verified classification.

    Accepted forms:
    * a numeric code (e.g. HTTP 403, WhatsApp 131026),
    * one of the explicitly supported symbolic codes the providers rely on
      ("invalid_grant", "invalid_recipient").

    Rejected: booleans, collections, strings longer than `_MAX_CODE_LEN`, and
    any other alphanumeric or token-like text that could be a leaked
    credential (URLs, bearer tokens, arbitrary short strings).
    """
    if isinstance(code, bool) or not isinstance(code, int | str):
        return None
    text = str(code)
    if isinstance(code, str):
        text = text.strip()
        if text != code:
            # Leading/trailing whitespace is never part of a real code.
            return None
    if text.isascii() and text.isdigit():
        return text if len(text) <= _MAX_CODE_LEN else None
    if text in _SAFE_SYMBOLIC_CODES:
        return text
    return None


def redact_secrets(text: str) -> str:
    """Return `text` with credential-bearing substrings replaced.

    Applied to every detail string before it is persisted or logged. Safe text
    passes through unchanged, so normal error messages stay useful.
    """
    if not text:
        return text
    redacted = TELEGRAM_TOKEN_RE.sub("/bot" + _REDACTED, text)
    redacted = URL_CREDENTIALS_RE.sub(r"\1" + _REDACTED + "@", redacted)
    redacted = BEARER_RE.sub(lambda m: f"{m.group(1)} {_REDACTED}", redacted)
    redacted = QUERY_CREDENTIAL_RE.sub(r"\1" + _REDACTED, redacted)
    return redacted


def bounded(text: str, limit: int = MAX_FRAGMENT_CHARS) -> str:
    """Truncate to `limit` characters, keeping the whole string safe to store."""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _error_fields(body: str) -> str:
    """Extract bounded, credential-free fields from a JSON error body.

    Provider bodies are provider-controlled text and may echo secrets, so raw
    bodies are never used. JSON responses keep only their `error_code` and a
    redacted, truncated description; anything else degrades to a fixed marker.
    """
    try:
        parsed = json.loads(body)
    except ValueError:
        return "body not stored"
    if not isinstance(parsed, dict):
        return "body not stored"
    parts: list[str] = []
    error = parsed.get("error")
    if not isinstance(error, dict):
        error = {}
    # Top-level `error_code`/`code` (Telegram) and nested `error.code`
    # (WhatsApp Cloud API) are the only code fields surfaced.
    code = parsed.get("error_code") or parsed.get("code") or error.get("code")
    safe_code = _safe_error_code(code)
    if safe_code is not None:
        parts.append(f"error_code={safe_code}")
    description = parsed.get("description") or error.get("message")
    if isinstance(description, str) and description:
        parts.append(bounded(redact_secrets(description)))
    elif error or parsed.get("error"):
        parts.append("error present (details not stored)")
    return "; ".join(parts) if parts else "body not stored"


def http_success_detail(status: int, body: str) -> str:
    """Detail for a successful response: status plus redacted JSON fields."""
    fields = _error_fields(body)
    return bounded(f"{status} {fields}".strip())


def http_error_detail(status: int, body: str) -> str:
    """Detail for an HTTP error response: status plus redacted JSON fields."""
    return bounded(f"HTTP {status}; {_error_fields(body)}")


def exception_detail(exc: BaseException) -> str:
    """Detail for an unexpected transport exception.

    `str(exc)` is never used: exception messages can embed the request URL (and
    therefore the Telegram bot token) or transport internals. The exception
    class name plus a bounded reason code is enough to diagnose an outage.
    """
    name = type(exc).__name__
    reason = getattr(exc, "reason", None)
    if reason is not None:
        return bounded(f"{name}: {type(reason).__name__}")
    return name


def sanitize_outcome_detail(detail: str, max_chars: int = MAX_DETAIL_CHARS) -> str:
    """Final boundary for details about to be persisted or logged."""
    return bounded(redact_secrets(detail or ""), max_chars)


def safe_hostname(url: str) -> str:
    """Hostname of `url`, never raising.

    `urlsplit` raises `ValueError` for malformed IPv6 authorities and similar
    adversarial input, so the exception handler cannot parse the URL it failed
    on without a guard of its own.
    """
    try:
        return urlsplit(url).hostname or "unknown"
    except ValueError:
        return "unknown"


__all__ = [
    "bounded",
    "exception_detail",
    "http_error_detail",
    "http_success_detail",
    "redact_secrets",
    "safe_hostname",
    "sanitize_outcome_detail",
]
