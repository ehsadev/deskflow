"""External membership rollout gate (design §9.6, migration plan §9.7).

Phase 3 ships this gate **closed**. Two questions are deliberately separate:

* may this call produce ``external``? — :func:`require_external_rollout`, code
  on the write path, fail-closed;
* is this deployment allowed to have clients at all? — the External Membership
  Readiness Gate (migration plan §9.8), an evidence-and-approval record. A
  matching contract version is a compatibility prerequisite only and never
  authorizes activation.

The setting is a string with exactly one enabling value, ``"enabled"``. The
accessor is a function rather than an import-time constant so a settings
override takes effect on the next call, and so a test can exercise both states
without a restart.
"""

from __future__ import annotations

import logging
from typing import Final

from django.conf import settings
from django.core.exceptions import ValidationError

logger = logging.getLogger("apps.organizations.rollout")

#: The notification contract this access gate requires. The producer owns
#: ``apps.notifications.audience.NOTIFICATION_CONTRACT_VERSION``; this literal is
#: written here and deliberately **not** imported from the producer, because
#: importing it would make the comparison ``x == x`` and hide deployment skew.
#:
#: Phase 7 owns the producer module. It does not exist at Phase 3, so the
#: comparison fails closed and no configuration can enable the gate yet.
EXPECTED_NOTIFICATION_CONTRACT: Final = 1

ENABLED_VALUE: Final = "enabled"
DISABLED_VALUE: Final = "disabled"


class ExternalMembershipDisabled(ValidationError):
    """Raised when a call would produce an ``external`` membership.

    A ``ValidationError`` so every existing caller that already handles refused
    membership operations reports it, and so the transition service can raise it
    without a new exception hierarchy.
    """

    code = "external_membership_disabled"

    def __init__(self, message: str = "External memberships are not enabled.") -> None:
        super().__init__(message, code=self.code)


def _notification_contract_matches() -> bool:
    """Whether the deployed notification contract equals the required one.

    Every abnormal outcome reads as "not compatible": a missing module, an
    import failure, an absent or non-integer value, and a mismatch. The caller
    never sees an exception, only ``False``.
    """
    try:
        from apps.notifications import audience
    except Exception:
        return False
    version = getattr(audience, "NOTIFICATION_CONTRACT_VERSION", None)
    if isinstance(version, bool) or not isinstance(version, int):
        return False
    return version == EXPECTED_NOTIFICATION_CONTRACT


def external_membership_enabled() -> bool:
    """Return whether this deployment may produce ``external`` memberships.

    Fails closed on a missing, malformed or non-canonical setting, and on a
    missing, malformed or mismatched notification contract. Never raises.
    """
    try:
        configured = getattr(settings, "EXTERNAL_MEMBERSHIP_ROLLOUT", DISABLED_VALUE)
        if configured != ENABLED_VALUE:
            # Logged once per call at error level, never raised: a value copied
            # between environments must not crash a request or enable anything.
            logger.error(
                "external_membership_rollout_invalid value_type=%s",
                type(configured).__name__,
            )
            return False
        if not _notification_contract_matches():
            logger.error("external_membership_rollout_contract_mismatch")
            return False
        return True
    except Exception:
        logger.exception("external_membership_rollout_accessor_failed")
        return False


def require_external_rollout(*, new_type: str) -> None:
    """Refuse a transition that would produce ``external`` while disabled.

    ``external → internal`` is never gated: bringing a client back inside, or
    draining clients during a rollback, must stay available.
    """
    if new_type != "external":
        return
    if not external_membership_enabled():
        raise ExternalMembershipDisabled()
