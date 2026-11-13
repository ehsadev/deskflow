"""Response hardening that Django core does not provide."""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse


class ContentSecurityPolicyMiddleware:
    """Attach a configured CSP header.

    The policy is opt-in: an empty setting emits nothing, which keeps local
    development unchanged. Paths in ``CONTENT_SECURITY_POLICY_EXEMPT_PREFIXES``
    are skipped because Django's admin uses inline scripts and styles.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)

        policy = getattr(settings, "CONTENT_SECURITY_POLICY", "")
        exempt = tuple(getattr(settings, "CONTENT_SECURITY_POLICY_EXEMPT_PREFIXES", ()))
        if (
            policy
            and not response.has_header("Content-Security-Policy")
            and not request.path.startswith(exempt)
        ):
            response["Content-Security-Policy"] = policy
        return response
