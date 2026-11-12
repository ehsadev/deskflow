"""WSGI entrypoint.

Kept for tooling that expects WSGI (for example some management scripts).
ASGI is the primary interface.
"""

from __future__ import annotations

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

application = get_wsgi_application()
