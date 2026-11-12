"""ASGI entrypoint.

Run locally with:
    uvicorn config.asgi:application --reload
"""

from __future__ import annotations

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

application = get_asgi_application()
