"""Authentication backend.

Django's ModelBackend is almost sufficient; the only difference is that email
lookups must be case-insensitive so `Ehsan@Example.com` and
`ehsan@example.com` identify the same account.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.http import HttpRequest

from . import throttling


class EmailBackend(ModelBackend):
    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: object,
    ):
        email = kwargs.get("email") or username
        if not email or password is None:
            return None

        email = throttling.normalize_email(str(email))

        # A lockout returns the same ``None`` as a wrong password, so the
        # response cannot be used to tell the two apart.
        if request is not None and throttling.login_lockout_remaining(request, email):
            return None

        UserModel = get_user_model()
        try:
            user = UserModel.objects.get(email__iexact=email)
        except UserModel.DoesNotExist:
            # Run the default hasher to reduce timing differences between
            # "unknown email" and "wrong password".
            UserModel().set_password(password)
            if request is not None:
                throttling.record_login_failure(request, email)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            if request is not None:
                throttling.clear_login_failures(request, email)
            return user

        if request is not None:
            throttling.record_login_failure(request, email)
        return None
