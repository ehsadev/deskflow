from __future__ import annotations

from django.apps import AppConfig


class ApiConfig(AppConfig):
    """REST API surface. No models live here by design."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.api"
    verbose_name = "API"
