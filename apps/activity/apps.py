from __future__ import annotations

from django.apps import AppConfig


class ActivityConfig(AppConfig):
    """Comments and the human-readable activity ledger."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.activity"
    verbose_name = "Activity"
