from __future__ import annotations

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Identity: users, authentication, and account lifecycle."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Accounts"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        from .middleware import record_session_start

        user_logged_in.connect(
            record_session_start, dispatch_uid="accounts.record_session_start"
        )
