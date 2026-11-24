"""``ACCESS_CONTROL_MODE`` — the Phase 6 rollout switch (migration plan §8.1).

Three modes, read **per request** so changing one needs no restart, no cache
invalidation and no schema change:

``legacy``
    The pre-Phase-6 decision. The resolver is not consulted, so the application
    behaves exactly as it did before the conversion. This is the default and the
    immediate rollback (§8.7).

``shadow``
    Both decisions are computed; the legacy decision is still the one that is
    returned, so no user sees a change. Phase 12 records the comparison.

``enforce``
    The resolver is authoritative.

An unknown, missing or non-string value resolves to ``legacy``: a typo must not
switch a deployment into enforcement, and it must not switch one out of the
rollback either. The accessor is a function, never an import-time constant, so a
``settings`` override takes effect on the next call — the same shape as the
external-membership rollout gate and for the same reason.

No permission is cached in any mode, so switching modes invalidates nothing.
"""

from __future__ import annotations

import logging
from typing import Final

from django.conf import settings

logger = logging.getLogger("apps.access.mode")

LEGACY: Final = "legacy"
SHADOW: Final = "shadow"
ENFORCE: Final = "enforce"

MODES: Final[frozenset[str]] = frozenset({LEGACY, SHADOW, ENFORCE})


def access_control_mode() -> str:
    """The current mode; every abnormal value reads as ``legacy``.

    Never raises. A malformed value is logged once per call at error level and
    treated as the documented safe default rather than guessed at.
    """
    try:
        configured = getattr(settings, "ACCESS_CONTROL_MODE", LEGACY)
    except Exception:  # pragma: no cover - settings module unavailable
        return LEGACY
    if not isinstance(configured, str):
        logger.error(
            "access_control_mode_invalid value_type=%s", type(configured).__name__
        )
        return LEGACY
    mode = configured.strip().lower()
    if mode not in MODES:
        logger.error("access_control_mode_invalid value=%r", configured)
        return LEGACY
    return mode


__all__ = ["ENFORCE", "LEGACY", "MODES", "SHADOW", "access_control_mode"]
