from __future__ import annotations

from django.apps import AppConfig


class CoreConfig(AppConfig):
    """Shared, genuinely cross-cutting infrastructure."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = "Core"
