"""Base settings shared by every environment.

Configuration is loaded from environment variables (12-factor style) with
`.env` as the local development convenience file. Secrets never have
insecure fallbacks: a missing `DJANGO_SECRET_KEY` fails fast instead of
silently booting with a default key.
"""

from __future__ import annotations

from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

# deskflow/config/settings/base.py -> deskflow/
BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DJANGO_ALLOWED_HOSTS=(list, []),
    DJANGO_CSRF_TRUSTED_ORIGINS=(list, []),
    DJANGO_LOG_LEVEL=(str, "INFO"),
    DATABASE_CONN_MAX_AGE=(int, 60),
)

# Read `.env` when present. Real environment variables take precedence.
_env_file = BASE_DIR / ".env"
if _env_file.exists():
    environ.Env.read_env(_env_file)

# --- Core --------------------------------------------------------------------
SECRET_KEY = env.str("DJANGO_SECRET_KEY", default="")
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY is not set. Copy .env.example to .env and generate a "
        'key with: python -c "from django.core.management.utils import '
        'get_random_secret_key as k; print(k())"'
    )

DEBUG = env.bool("DJANGO_DEBUG")

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# --- Applications ------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
]

THIRD_PARTY_APPS = [
    "rest_framework",
]

LOCAL_APPS = [
    "apps.core.apps.CoreConfig",
    "apps.accounts.apps.AccountsConfig",
    "apps.access.apps.AccessConfig",
    "apps.organizations.apps.OrganizationsConfig",
    "apps.teams.apps.TeamsConfig",
    "apps.projects.apps.ProjectsConfig",
    "apps.tasks.apps.TasksConfig",
    "apps.activity.apps.ActivityConfig",
    "apps.tickets.apps.TicketsConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.dashboard.apps.DashboardConfig",
    "apps.api.apps.ApiConfig",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# --- Middleware --------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.core.middleware.ContentSecurityPolicyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.accounts.middleware.AbsoluteSessionTimeoutMiddleware",
    "apps.organizations.middleware.CurrentOrganizationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# --- Templates ---------------------------------------------------------------
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.organizations.context_processors.organization_context",
                "apps.notifications.context_processors.unread_notifications",
            ],
        },
    },
]

# --- Database ----------------------------------------------------------------
DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://deskflow:deskflow@127.0.0.1:5433/deskflow",
    ),
}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DATABASE_CONN_MAX_AGE", default=60)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
DATABASES["default"].setdefault("OPTIONS", {})

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Authentication ----------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "apps.accounts.backends.EmailBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Password reset tokens are single-use and expire after this many seconds.
PASSWORD_RESET_TIMEOUT = env.int("DJANGO_PASSWORD_RESET_TIMEOUT", default=86400)

DEFAULT_FROM_EMAIL = env.str(
    "DJANGO_DEFAULT_FROM_EMAIL", default="DeskFlow <no-reply@deskflow.local>"
)
EMAIL_TIMEOUT = env.int("DJANGO_EMAIL_TIMEOUT", default=10)

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "accounts:login"

# A session lasts 12 hours from sign-in (Django's default is two weeks).
# `SESSION_SAVE_EVERY_REQUEST` is deliberately left off: refreshing the expiry
# on every request would write the session row on every page view without
# changing the policy, and the query-count guards treat it as a regression.
SESSION_COOKIE_AGE = env.int("DJANGO_SESSION_COOKIE_AGE", default=12 * 60 * 60)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# Empty here: local development serves the app without a policy. Production
# sets a restrictive default; see `production.py`.
CONTENT_SECURITY_POLICY = ""
CONTENT_SECURITY_POLICY_EXEMPT_PREFIXES = ("/admin/",)

# --- Login abuse protection --------------------------------------------------
# Failed authentication is counted per (email, IP) pair and per IP address in
# the database, so every application worker shares the same state. There is
# deliberately no email-only lockout: that would let an attacker deny service
# to an account they do not own.
LOGIN_THROTTLE_ENABLED = env.bool("DJANGO_LOGIN_THROTTLE_ENABLED", default=True)
LOGIN_MAX_FAILURES = env.int("DJANGO_LOGIN_MAX_FAILURES", default=5)
LOGIN_IP_MAX_FAILURES = env.int("DJANGO_LOGIN_IP_MAX_FAILURES", default=20)
LOGIN_FAILURE_WINDOW = env.int("DJANGO_LOGIN_FAILURE_WINDOW", default=900)
LOGIN_LOCKOUT_DURATION = env.int("DJANGO_LOGIN_LOCKOUT_DURATION", default=900)
# Only enable this when a trusted reverse proxy overwrites the header. With the
# default, `X-Forwarded-For` from a client is ignored entirely.
LOGIN_TRUST_X_FORWARDED_FOR = env.bool(
    "DJANGO_LOGIN_TRUST_X_FORWARDED_FOR", default=False
)

# Verification emails are throttled per IP and per address so the endpoint
# cannot be used as a mail relay against one inbox.
VERIFICATION_RESEND_MAX = env.int("DJANGO_VERIFICATION_RESEND_MAX", default=5)
VERIFICATION_RESEND_WINDOW = env.int("DJANGO_VERIFICATION_RESEND_WINDOW", default=3600)

# Password reset requests are bounded per IP and per address for the same
# reason: an unauthenticated endpoint must not be an outbound mail amplifier.
PASSWORD_RESET_REQUEST_MAX = env.int("DJANGO_PASSWORD_RESET_REQUEST_MAX", default=5)
PASSWORD_RESET_REQUEST_WINDOW = env.int(
    "DJANGO_PASSWORD_RESET_REQUEST_WINDOW", default=3600
)

# --- Internationalization ----------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Static and media files --------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# --- Logging -----------------------------------------------------------------
LOG_LEVEL = env.str("DJANGO_LOG_LEVEL", default="INFO")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "apps": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}

# --- Django REST Framework ---------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_PAGINATION_CLASS": "apps.api.pagination.StandardResultsSetPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_FILTER_BACKENDS": [],
    # JSON only. The browsable API is added in `development.py`; it is an
    # interactive surface with no place in a production deployment.
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "EXCEPTION_HANDLER": "apps.api.exceptions.api_exception_handler",
}

# --- DeskFlow domain settings ------------------------------------------------
# Base URL used to build absolute links inside notifications and push payloads.
SITE_BASE_URL = env.str("SITE_BASE_URL", default="http://localhost:8000")

# External notification providers (all optional).
# Telegram. `TELEGRAM_ENABLED` is the operator's switch: credentials alone do
# not enable a channel. The bot username is what makes the t.me deep link
# possible, and the webhook secret is the shared token Telegram echoes in the
# `X-Telegram-Bot-Api-Secret-Token` header.
TELEGRAM_BOT_TOKEN = env.str("TELEGRAM_BOT_TOKEN", default="")
TELEGRAM_BOT_USERNAME = env.str("TELEGRAM_BOT_USERNAME", default="")
TELEGRAM_WEBHOOK_SECRET = env.str("TELEGRAM_WEBHOOK_SECRET", default="")
TELEGRAM_ENABLED = env.bool("TELEGRAM_ENABLED", default=False)
# Seconds a `/start <token>` link stays usable. Short by design.
TELEGRAM_LINK_TTL_SECONDS = env.int("TELEGRAM_LINK_TTL_SECONDS", default=900)
# At most this many link tokens may be created per user per hour.
TELEGRAM_LINK_MAX_PER_HOUR = env.int("TELEGRAM_LINK_MAX_PER_HOUR", default=5)

# WhatsApp. The provider name selects an adapter; an unknown name is a hard
# configuration error, never a silent fallback to Meta or anything else.
WHATSAPP_ENABLED = env.bool("WHATSAPP_ENABLED", default=False)
WHATSAPP_PROVIDER = env.str("WHATSAPP_PROVIDER", default="meta_cloud")
WHATSAPP_PHONE_NUMBER_ID = env.str("WHATSAPP_PHONE_NUMBER_ID", default="")
WHATSAPP_ACCESS_TOKEN = env.str("WHATSAPP_ACCESS_TOKEN", default="")
# Public business number users message to prove phone ownership (E.164, no +).
WHATSAPP_BUSINESS_NUMBER = env.str("WHATSAPP_BUSINESS_NUMBER", default="")
# Meta app secret used to verify `X-Hub-Signature-256` on webhook POSTs.
WHATSAPP_APP_SECRET = env.str("WHATSAPP_APP_SECRET", default="")
# Token echoed back during Meta's GET webhook verification handshake.
WHATSAPP_VERIFY_TOKEN = env.str("WHATSAPP_VERIFY_TOKEN", default="")
WHATSAPP_TEMPLATE_NAME = env.str(
    "WHATSAPP_TEMPLATE_NAME", default="deskflow_notification"
)
WHATSAPP_TEMPLATE_LANGUAGE = env.str("WHATSAPP_TEMPLATE_LANGUAGE", default="en")
WHATSAPP_API_VERSION = env.str("WHATSAPP_API_VERSION", default="v21.0")
WHATSAPP_CHALLENGE_TTL_SECONDS = env.int("WHATSAPP_CHALLENGE_TTL_SECONDS", default=600)
WHATSAPP_CHALLENGE_MAX_ATTEMPTS = env.int("WHATSAPP_CHALLENGE_MAX_ATTEMPTS", default=3)
WHATSAPP_CHALLENGE_MAX_PER_HOUR = env.int("WHATSAPP_CHALLENGE_MAX_PER_HOUR", default=5)

# Outbound provider HTTP calls are bounded; a hung provider must not hold a
# dispatcher worker indefinitely.
NOTIFICATION_HTTP_TIMEOUT = env.int("NOTIFICATION_HTTP_TIMEOUT", default=10)

WEBPUSH_VAPID_PUBLIC_KEY = env.str("WEBPUSH_VAPID_PUBLIC_KEY", default="")
WEBPUSH_VAPID_PRIVATE_KEY = env.str("WEBPUSH_VAPID_PRIVATE_KEY", default="")
WEBPUSH_VAPID_SUBJECT = env.str(
    "WEBPUSH_VAPID_SUBJECT", default="mailto:admin@example.com"
)

# Lifetime the push service keeps an undelivered message (seconds).
WEBPUSH_TTL = env.int("WEBPUSH_TTL", default=86400)
# A user may have several browsers/devices; bound the fan-out per delivery.
WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER = env.int(
    "WEBPUSH_MAX_SUBSCRIPTIONS_PER_USER", default=10
)

# Notification delivery policy (bounded retries, no unbounded queues).
NOTIFICATION_MAX_ATTEMPTS = env.int("NOTIFICATION_MAX_ATTEMPTS", default=5)
NOTIFICATION_DISPATCH_BATCH_SIZE = env.int(
    "NOTIFICATION_DISPATCH_BATCH_SIZE", default=50
)

# --- Access control rollout --------------------------------------------------
# Phase 0 prerequisites of the access control migration (migration plan §2).
# Both flags exist from the start so a later phase can be rolled back by
# configuration instead of a code revert. Nothing reads them yet: `legacy` and
# `False` reproduce the current behaviour exactly.
#   legacy  — current code paths only
#   shadow  — resolver runs and logs denials; the legacy decision still applies
#   enforce — resolver decisions are authoritative
ACCESS_CONTROL_MODE = env.str("ACCESS_CONTROL_MODE", default="legacy")
ACCESS_ROLE_DUAL_WRITE = env.bool("ACCESS_ROLE_DUAL_WRITE", default=False)

# External membership rollout gate (design §9.6, migration plan §9.7).
# Phase 3 ships this **disabled**: the only enabling value is the literal
# "enabled", and even then the notification contract version must match. It is
# set only after the External Membership Readiness Gate (migration plan §9.8) is
# satisfied and approved for that environment; no admin screen or API exposes it.
EXTERNAL_MEMBERSHIP_ROLLOUT = env.str("EXTERNAL_MEMBERSHIP_ROLLOUT", default="disabled")

# Deployment build identity (migration plan §8.8).
# The Git commit the running release was installed from, set by the deployment
# process in the environment that starts it. Shadow Mode observation events carry
# it, and evidence refuses events without it, so an undeclared value keeps
# operational evidence blocked instead of guessing. It is deployment-declared
# metadata, not attested build provenance: see `apps/access/build_identity.py`.
DEPLOYED_COMMIT = env.str("DJANGO_DEPLOYED_COMMIT", default="")
