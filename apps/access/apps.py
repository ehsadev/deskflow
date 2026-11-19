from __future__ import annotations

from django.apps import AppConfig


class AccessConfig(AppConfig):
    "Permission catalog and system role substrate."

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.access"
    verbose_name = "Access"
