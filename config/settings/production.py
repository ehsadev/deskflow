"""Production settings.

Security defaults are deliberately strict. Every value here is expected to be
overridden or confirmed through environment variables at deploy time.
"""

from __future__ import annotations

from email.utils import parseaddr
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_email

from .base import *  # noqa: F401,F403
from .base import env

DEBUG = False

# Generate with Django's `get_random_secret_key()`. Mirror Django's deployment
# check here as well: a long but repetitive key, or the generated-insecure
# prefix, is not suitable for signing sessions in production.
if (
    len(SECRET_KEY) < 50
    or len(set(SECRET_KEY)) < 5
    or SECRET_KEY.startswith("django-insecure-")
):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be at least 50 characters, contain at least 5 "
        "distinct characters, and not start with 'django-insecure-'."
    )

ALLOWED_HOSTS = [host.strip() for host in env.list("DJANGO_ALLOWED_HOSTS", default=[])]
if not ALLOWED_HOSTS or any(not host for host in ALLOWED_HOSTS):
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must be set explicitly in production."
    )
if "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must not contain a wildcard in production; "
        "list the hostnames that serve DeskFlow."
    )

CSRF_TRUSTED_ORIGINS = [
    origin.strip().rstrip("/") for origin in CSRF_TRUSTED_ORIGINS if origin.strip()
]
for _origin in CSRF_TRUSTED_ORIGINS:
    _parts = urlsplit(_origin)
    if (
        _parts.scheme != "https"
        or not _parts.netloc
        or _parts.path not in ("", "/")
        or _parts.query
        or _parts.fragment
    ):
        raise ImproperlyConfigured(
            "DJANGO_CSRF_TRUSTED_ORIGINS entries must be HTTPS origins without "
            "a path, query, or fragment."
        )

# Every notification link and the Telegram message body use this public origin.
# A localhost fallback would send production users to an address that cannot
# resolve outside the host, so require an explicit HTTPS origin.
if not SITE_BASE_URL:
    raise ImproperlyConfigured(
        "SITE_BASE_URL must be set explicitly in production, for example "
        "https://app.example.com."
    )
_site_parts = urlsplit(SITE_BASE_URL)
if (
    _site_parts.scheme != "https"
    or not _site_parts.netloc
    or _site_parts.path not in ("", "/")
    or _site_parts.query
    or _site_parts.fragment
):
    raise ImproperlyConfigured(
        "SITE_BASE_URL must be an HTTPS origin without a path, query, or fragment."
    )
SITE_BASE_URL = SITE_BASE_URL.rstrip("/")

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

if "console" in EMAIL_BACKEND or "locmem" in EMAIL_BACKEND:
    raise ImproperlyConfigured(
        "Production must not use the console or locmem email backend."
    )
if EMAIL_BACKEND.endswith("smtp.EmailBackend"):
    if not EMAIL_HOST:
        raise ImproperlyConfigured(
            "DJANGO_EMAIL_HOST must be set when production uses the SMTP backend."
        )
    if EMAIL_USE_TLS and EMAIL_USE_SSL:
        raise ImproperlyConfigured(
            "DJANGO_EMAIL_USE_TLS and DJANGO_EMAIL_USE_SSL cannot both be true."
        )

if DEFAULT_FROM_EMAIL.strip() == "DeskFlow <no-reply@deskflow.local>":
    raise ImproperlyConfigured(
        "DJANGO_DEFAULT_FROM_EMAIL must be set to a real sender in production."
    )

# The sender must be a real mailbox once the optional display name is
# stripped. A display name is allowed, but an empty, display-name-only,
# malformed, or whitespace-broken value would make every outbound
# notification bounce at the receiving MTA instead of failing fast at deploy.
_, _sender_address = parseaddr(DEFAULT_FROM_EMAIL)


# `parseaddr` strips whitespace, so "no-reply@exa mple.com" would be silently
# repaired into a valid address. Check the mailbox as written instead.
if "<" in DEFAULT_FROM_EMAIL and ">" in DEFAULT_FROM_EMAIL:
    _mailbox_text = DEFAULT_FROM_EMAIL[
        DEFAULT_FROM_EMAIL.index("<") + 1 : DEFAULT_FROM_EMAIL.rindex(">")
    ]
else:
    _mailbox_text = DEFAULT_FROM_EMAIL.strip()
_sender_error = (
    "DJANGO_DEFAULT_FROM_EMAIL must be a valid sender address, for example "
    "'DeskFlow <no-reply@example.com>' or 'no-reply@example.com'."
)
if any(character.isspace() for character in _mailbox_text):
    raise ImproperlyConfigured(_sender_error)
try:
    validate_email(_sender_address)
except ValidationError:
    raise ImproperlyConfigured(_sender_error) from None
# Django permits `localhost` for local development, but a production sender
# must be reachable from external MTAs, so require a dotted domain.
if "." not in _sender_address.rsplit("@", 1)[-1]:
    raise ImproperlyConfigured(_sender_error)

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
