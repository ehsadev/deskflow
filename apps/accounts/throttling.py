"""Failed-attempt throttling.

Counters live in the database (see ``ThrottleCounter``) rather than a local
cache, so several application workers enforce the same limit. The login rules
are deliberately scoped to an (email, IP) pair and to the IP address:

* A pair lockout stops one client from guessing one account's password.
* An IP lockout stops one client from spraying many accounts.
* There is no email-only lockout, so an attacker cannot lock a victim out.

Every helper is fail-open on database errors: if the counter cannot be read or
written, authentication proceeds and the failure is logged. Losing a throttle
counter is a lesser incident than refusing every login.
"""

from __future__ import annotations

import ipaddress
import logging
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from .models import ThrottleCounter

logger = logging.getLogger(__name__)

SCOPE_LOGIN_PAIR = "login_pair"
SCOPE_LOGIN_IP = "login_ip"
SCOPE_VERIFY_RESEND_IP = "verify_resend_ip"
SCOPE_VERIFY_RESEND_EMAIL = "verify_resend_email"
SCOPE_PASSWORD_RESET_IP = "password_reset_ip"
SCOPE_PASSWORD_RESET_EMAIL = "password_reset_email"


def client_ip(request: HttpRequest | None) -> str | None:
    """Return a validated client address, or None when it cannot be trusted.

    ``X-Forwarded-For`` is ignored unless ``LOGIN_TRUST_X_FORWARDED_FOR`` is
    enabled for a deployment whose proxy overwrites the header. Only the last
    entry is considered: with a trusted proxy that is the address the proxy
    itself observed. Anything that is not a bare IP literal is discarded.
    """
    if request is None:
        return None

    meta = getattr(request, "META", None) or {}
    raw = ""
    if getattr(settings, "LOGIN_TRUST_X_FORWARDED_FOR", False):
        forwarded = meta.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            raw = forwarded.split(",")[-1].strip()
    if not raw:
        raw = (meta.get("REMOTE_ADDR") or "").strip()
    if not raw:
        return None

    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def normalize_email(email: str) -> str:
    return email.strip().lower()


def pair_identifier(email: str, ip: str | None) -> str:
    return f"{normalize_email(email)}|{ip or ''}"


# --- Generic counters --------------------------------------------------------


def seconds_remaining(scope: str, identifier: str) -> int:
    try:
        locked_until = (
            ThrottleCounter.objects.filter(scope=scope, identifier=identifier)
            .values_list("locked_until", flat=True)
            .first()
        )
    except DatabaseError:
        logger.exception("throttle.read_failed scope=%s", scope)
        return 0
    if locked_until is None:
        return 0
    remaining = (locked_until - timezone.now()).total_seconds()
    return max(0, int(remaining))


def record_attempt(
    scope: str,
    identifier: str,
    *,
    limit: int,
    window_seconds: int,
    lockout_seconds: int,
) -> None:
    """Count one attempt, starting a lockout once ``limit`` is reached."""
    if limit <= 0:
        return
    now = timezone.now()
    try:
        with transaction.atomic():
            counter = (
                ThrottleCounter.objects.select_for_update()
                .filter(scope=scope, identifier=identifier)
                .first()
            )
            if counter is None:
                try:
                    with transaction.atomic():
                        ThrottleCounter.objects.create(
                            scope=scope,
                            identifier=identifier,
                            failures=1,
                            window_started_at=now,
                            locked_until=(
                                now + timedelta(seconds=lockout_seconds)
                                if limit <= 1
                                else None
                            ),
                        )
                    return
                except IntegrityError:
                    # Another worker inserted the row first; fall through and
                    # update it under a lock.
                    counter = (
                        ThrottleCounter.objects.select_for_update()
                        .filter(scope=scope, identifier=identifier)
                        .first()
                    )
                    if counter is None:  # pragma: no cover - defensive
                        return

            if counter.locked_until is not None and counter.locked_until > now:
                # Already locked: do not extend the penalty on every probe.
                return

            if counter.window_started_at < now - timedelta(seconds=window_seconds):
                counter.failures = 0
                counter.window_started_at = now

            counter.failures += 1
            if counter.failures >= limit:
                counter.locked_until = now + timedelta(seconds=lockout_seconds)
            counter.save(
                update_fields=[
                    "failures",
                    "window_started_at",
                    "locked_until",
                    "updated_at",
                ]
            )
    except DatabaseError:  # pragma: no cover - infrastructure failure
        logger.exception("throttle.write_failed scope=%s", scope)


def _ensure_locked_counter(scope: str, identifier: str, now) -> ThrottleCounter:
    """Return the counter row locked for update, creating it if necessary."""
    ThrottleCounter.objects.get_or_create(
        scope=scope,
        identifier=identifier,
        defaults={"window_started_at": now},
    )
    return ThrottleCounter.objects.select_for_update().get(
        scope=scope, identifier=identifier
    )


def consume_attempts(
    keys: list[tuple[str, str]],
    *,
    limit: int,
    window_seconds: int,
    lockout_seconds: int,
) -> bool:
    """Atomically decide and record one bounded action across ``keys``.

    The admission check and the increment happen under the same row locks, so
    concurrent callers cannot all pass the check before any increment lands.
    Rows are locked in sorted order to keep a consistent lock order.

    Returns True when the action is allowed (and has now been counted), False
    when any scope is locked out.
    """
    if limit <= 0:
        return True
    now = timezone.now()
    ordered = sorted(set(keys))
    try:
        with transaction.atomic():
            counters = [
                _ensure_locked_counter(scope, identifier, now)
                for scope, identifier in ordered
            ]
            if any(
                counter.locked_until is not None and counter.locked_until > now
                for counter in counters
            ):
                return False
            for counter in counters:
                if counter.window_started_at < now - timedelta(seconds=window_seconds):
                    counter.failures = 0
                    counter.window_started_at = now
                counter.failures += 1
                if counter.failures >= limit:
                    counter.locked_until = now + timedelta(seconds=lockout_seconds)
                counter.save(
                    update_fields=[
                        "failures",
                        "window_started_at",
                        "locked_until",
                        "updated_at",
                    ]
                )
            return True
    except DatabaseError:  # pragma: no cover - infrastructure failure
        logger.exception("throttle.consume_failed scopes=%s", ordered)
        # Fail open like the login path: a counter outage must not deny the
        # whole action. External edge limits remain required.
        return True


def clear(scope: str, identifier: str) -> None:
    try:
        ThrottleCounter.objects.filter(scope=scope, identifier=identifier).delete()
    except DatabaseError:  # pragma: no cover - infrastructure failure
        logger.exception("throttle.clear_failed scope=%s", scope)


# --- Login -------------------------------------------------------------------


def _enabled() -> bool:
    return bool(getattr(settings, "LOGIN_THROTTLE_ENABLED", True))


def login_lockout_remaining(request: HttpRequest | None, email: str) -> int:
    if not _enabled():
        return 0
    ip = client_ip(request)
    remaining = seconds_remaining(SCOPE_LOGIN_PAIR, pair_identifier(email, ip))
    if ip:
        remaining = max(remaining, seconds_remaining(SCOPE_LOGIN_IP, ip))
    return remaining


def record_login_failure(request: HttpRequest | None, email: str) -> None:
    if not _enabled():
        return
    ip = client_ip(request)
    record_attempt(
        SCOPE_LOGIN_PAIR,
        pair_identifier(email, ip),
        limit=int(settings.LOGIN_MAX_FAILURES),
        window_seconds=int(settings.LOGIN_FAILURE_WINDOW),
        lockout_seconds=int(settings.LOGIN_LOCKOUT_DURATION),
    )
    if ip:
        record_attempt(
            SCOPE_LOGIN_IP,
            ip,
            limit=int(settings.LOGIN_IP_MAX_FAILURES),
            window_seconds=int(settings.LOGIN_FAILURE_WINDOW),
            lockout_seconds=int(settings.LOGIN_LOCKOUT_DURATION),
        )


def clear_login_failures(request: HttpRequest | None, email: str) -> None:
    if not _enabled():
        return
    ip = client_ip(request)
    clear(SCOPE_LOGIN_PAIR, pair_identifier(email, ip))
    if ip:
        clear(SCOPE_LOGIN_IP, ip)


# --- Verification email resends ---------------------------------------------


def verification_resend_allowed(request: HttpRequest | None, email: str) -> bool:
    """Consume one resend allowance for this address and client.

    The same counter table is reused; a resend is a bounded action rather than
    a failure, but the mechanics (window, limit, temporary lockout) are the
    same. The caller sends the same response whether or not this returns True.
    """
    if not _enabled():
        return True

    ip = client_ip(request) or "unknown"
    limit = int(getattr(settings, "VERIFICATION_RESEND_MAX", 5))
    window = int(getattr(settings, "VERIFICATION_RESEND_WINDOW", 3600))

    return consume_attempts(
        [
            (SCOPE_VERIFY_RESEND_IP, ip),
            (SCOPE_VERIFY_RESEND_EMAIL, normalize_email(email)),
        ],
        limit=limit,
        window_seconds=window,
        lockout_seconds=window,
    )


# --- Password reset requests -------------------------------------------------


def password_reset_allowed(request: HttpRequest | None, email: str) -> bool:
    """Consume one reset-request allowance for this address and client.

    The public response is identical whether or not the address exists or the
    request was allowed, so this only bounds outbound mail and abuse.
    """
    if not _enabled():
        return True
    ip = client_ip(request) or "unknown"
    limit = int(getattr(settings, "PASSWORD_RESET_REQUEST_MAX", 5))
    window = int(getattr(settings, "PASSWORD_RESET_REQUEST_WINDOW", 3600))
    return consume_attempts(
        [
            (SCOPE_PASSWORD_RESET_IP, ip),
            (SCOPE_PASSWORD_RESET_EMAIL, normalize_email(email)),
        ],
        limit=limit,
        window_seconds=window,
        lockout_seconds=window,
    )
