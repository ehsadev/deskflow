"""Signed tokens for account lifecycle links.

Password resets already use Django's `default_token_generator`. Email
verification needs the same properties plus one more: the token must stop
working once the address is verified. Including `email_verified_at` in the hash
does that without a second database table.
"""

from __future__ import annotations

from django.contrib.auth.tokens import PasswordResetTokenGenerator


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "apps.accounts.tokens.EmailVerificationTokenGenerator"

    def _make_hash_value(self, user, timestamp: int) -> str:
        return (
            f"{user.pk}{user.password}{timestamp}{user.email}{user.email_verified_at}"
        )


email_verification_token = EmailVerificationTokenGenerator()
