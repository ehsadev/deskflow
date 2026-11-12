from __future__ import annotations

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """Identity: users, authentication, and account lifecycle."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    verbose_name = "Accounts"
