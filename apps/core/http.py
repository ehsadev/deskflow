"""Small HTTP helpers shared by more than one domain app."""

from __future__ import annotations

from django.http import HttpRequest
from django.utils.http import url_has_allowed_host_and_scheme


def safe_redirect_target(
    request: HttpRequest, candidate: str | None, *, fallback: str
) -> str:
    """Return ``candidate`` only when it is a same-origin path.

    Delegates the decision to Django's ``url_has_allowed_host_and_scheme``,
    which rejects absolute URLs for another host, protocol-relative URLs such as
    ``//evil.example`` and backslash tricks, while accepting ordinary local
    paths like ``/tasks/5/``.
    """
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback
