"""Production settings.

Security defaults are deliberately strict. Every value here is expected to be
overridden or confirmed through environment variables at deploy time.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403
from .base import env

DEBUG = False

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
if not ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must be set explicitly in production."
    )

# --- Transport security ------------------------------------------------------
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31_536_000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True

X_FRAME_OPTIONS = "DENY"

# Scripts and connections are limited to this origin. `style-src` permits inline
# styles because the templates use `style` attributes for small layout tweaks;
# removing those attributes is the prerequisite for dropping `'unsafe-inline'`.
# Django's admin is exempt in middleware because it relies on inline script.
CONTENT_SECURITY_POLICY = env.str(
    "DJANGO_CONTENT_SECURITY_POLICY",
    default=(
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
)

# --- Static files ------------------------------------------------------------
# `collectstatic` must have run; a CDN/whitenoise layer serves STATIC_ROOT.
STATICFILES_STORAGE_BACKEND = env.str(
    "DJANGO_STATICFILES_STORAGE",
    default="django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
)
STORAGES["staticfiles"] = {"BACKEND": STATICFILES_STORAGE_BACKEND}  # noqa: F405

# --- Email -------------------------------------------------------------------
EMAIL_BACKEND = env.str(
    "DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = env.str("DJANGO_EMAIL_HOST", default="")
EMAIL_PORT = env.int("DJANGO_EMAIL_PORT", default=587)
EMAIL_HOST_USER = env.str("DJANGO_EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env.str("DJANGO_EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("DJANGO_EMAIL_USE_TLS", default=True)
EMAIL_USE_SSL = env.bool("DJANGO_EMAIL_USE_SSL", default=False)

# --- Logging -----------------------------------------------------------------
LOGGING["handlers"]["file"] = {  # noqa: F405
    "class": "logging.handlers.RotatingFileHandler",
    "filename": env.str("DJANGO_LOG_FILE", default="deskflow.log"),
    "maxBytes": 10 * 1024 * 1024,
    "backupCount": 5,
    "formatter": "verbose",
}
LOGGING["root"]["handlers"] = ["console", "file"]  # noqa: F405
# The base configuration gives these loggers console handlers with
# `propagate = False`, so attaching the file handler to root alone would leave
# application and security diagnostics out of `deskflow.log`.
for _logger_name in ("apps", "django", "django.db.backends"):
    LOGGING["loggers"][_logger_name]["handlers"] = ["console", "file"]  # noqa: F405
