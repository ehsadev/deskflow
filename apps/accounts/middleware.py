"""Absolute session expiry.

`SESSION_COOKIE_AGE` bounds the session row's expiry, but Django recomputes that
expiry on every session save. A modified session (for example switching
organizations) would therefore move the deadline, which contradicts the policy
that a session ends a fixed number of seconds after sign-in.

This middleware records the sign-in time in the session and ends the session
once that fixed lifetime has elapsed, regardless of later writes.
"""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

SESSION_STARTED_AT_KEY = "_session_started_at"


def record_session_start(sender, request, user, **kwargs) -> None:
    """Signal handler: stamp the session at sign-in."""
    if request is not None:
        request.session[SESSION_STARTED_AT_KEY] = timezone.now().timestamp()


class AbsoluteSessionTimeoutMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            max_age = int(getattr(settings, "SESSION_COOKIE_AGE", 0))
            started = request.session.get(SESSION_STARTED_AT_KEY)
            now = timezone.now().timestamp()
            if started is None:
                # Sessions created before this middleware existed (or by a
                # trusted backend that bypasses the signal) start their clock
                # now instead of being logged out en masse.
                request.session[SESSION_STARTED_AT_KEY] = now
            else:
                try:
                    elapsed = now - float(started)
                except (TypeError, ValueError):
                    elapsed = max_age + 1 if max_age > 0 else 1
                if max_age > 0 and elapsed > max_age:
                    logout(request)
                    return redirect_to_login(request.get_full_path())
        return self.get_response(request)
