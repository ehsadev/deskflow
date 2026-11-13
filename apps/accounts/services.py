"""Account lifecycle use-cases."""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .models import User
from .tokens import email_verification_token

logger = logging.getLogger(__name__)


def verification_url(request: HttpRequest, user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = email_verification_token.make_token(user)
    return request.build_absolute_uri(
        reverse("accounts:verify_email", args=[uid, token])
    )


def send_verification_email(request: HttpRequest, user: User) -> None:
    """Send the verification link, logging (not raising) delivery failures.

    A mail outage must not turn registration into a 500, and the response must
    not disclose whether delivery worked.
    """
    url = verification_url(request, user)
    subject = render_to_string("accounts/verification_subject.txt").strip()
    body = render_to_string(
        "accounts/verification_email.txt",
        {"user": user, "url": url},
    )
    try:
        send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
        )
    except Exception:  # pragma: no cover - depends on the mail provider
        logger.exception("verification_email.send_failed user=%s", user.pk)
