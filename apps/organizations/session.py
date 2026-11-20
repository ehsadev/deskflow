"""Session ``authorization_version`` operations (design §9.5).

A user can hold several organizations, and each carries an independent version,
so the session holds one mapping::

    request.session["authorization_versions"] = {
        "<organization uuid>": <int membership.authorization_version>,
    }

Two operations exist and they are **not** interchangeable:

``establish_authorization_versions(session, user)``
    Fresh authentication only. Rebuilds the whole mapping from the user's active
    memberships. Never called because a membership was gained.

``add_authorization_version(session, membership)``
    One newly gained organization for an already authenticated user. Validates
    the absent key **inside** the membership transaction, proves that the
    connection writing the membership is in an atomic block, registers the
    in-memory assignment with ``transaction.on_commit`` on that same alias, and
    mutates the session only after the outermost commit. Every other entry is
    preserved byte for byte.

No operation repairs a missing or stale entry: that is a mismatch by design and
only a fresh authentication rebuilds the mapping. ``convert_membership_type``
writes nothing here — it increments the database value, which is what makes a
stored entry stale.

Phase 3 ships the write side. The comparison that turns a mismatch into a denial
is the Phase 6 enforcement switch (migration plan §8.1); the middleware therefore
does not read this mapping yet.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Final

from django.core.exceptions import ValidationError
from django.db import connections, router, transaction

from .models import Membership

AUTHORIZATION_VERSIONS_KEY: Final = "authorization_versions"


class AuthorizationVersionConflict(ValidationError):
    """A session already holds an entry for the organization being added.

    A present key means the session was established while that tenant was
    usable, so the entry can only be stale or the session corrupt. Fails closed;
    recovery is reauthentication, never a repaired entry.
    """

    code = "authorization_version_conflict"

    def __init__(self) -> None:
        super().__init__(
            "This session already tracks that organization. Sign in again.",
            code=self.code,
        )


class AuthorizationVersionTransactionRequired(RuntimeError):
    """The helper was called outside the transaction that writes the membership.

    Django's ``transaction.on_commit`` runs the callback immediately instead of
    raising when autocommit is on outside an atomic block, so a helper relying on
    it would write the entry early — and, under a view-level ``atomic``, an
    in-memory assignment would survive a rollback and be persisted by
    ``SessionMiddleware.process_response``. This is a caller defect and is never
    caught to skip the entry.
    """


def _connection_alias_for_membership() -> str:
    return router.db_for_write(Membership)


def establish_authorization_versions(session: Any, user: Any) -> None:
    """Rebuild the whole mapping at an authentication boundary.

    One entry per **active** membership read now. This is the only operation that
    may replace the mapping, and it must run after ``login()`` has rotated the
    session key.
    """
    mapping = {
        str(membership.organization_id): int(membership.authorization_version)
        for membership in Membership.objects.filter(
            user=user,
            is_active=True,
            organization__is_active=True,
        ).only("organization_id", "authorization_version")
    }
    session[AUTHORIZATION_VERSIONS_KEY] = mapping


def _write_authorization_version(session: Any, key: str, version: int) -> None:
    """Assign one key, after the outermost commit, in memory only.

    Repeats the two cheap checks that need no database read: a duplicate schedule
    or a session replaced underneath us is a defect, not a second entry. Writes
    nothing before the assignment, so a failure leaves the mapping untouched.
    """
    mapping = session.get(AUTHORIZATION_VERSIONS_KEY)
    if mapping is None:
        mapping = {}
    elif not isinstance(mapping, dict):
        raise AuthorizationVersionConflict()
    if key in mapping:
        raise AuthorizationVersionConflict()
    mapping[key] = version
    # `process_response` persists this dict as its own write; assigning the same
    # object back marks the session modified without copying or sorting it.
    session[AUTHORIZATION_VERSIONS_KEY] = mapping


def add_authorization_version(session: Any, membership: Membership) -> None:
    """Add exactly one organization's version once the membership commits.

    Order is part of the contract and no step may be reordered: prove the
    transaction, validate the absent key now (so a conflict still aborts the
    membership and ``accepted_at``), schedule the mutation, and let the callback
    write the single key.
    """
    alias = _connection_alias_for_membership()
    # The guard runs first and on the alias that writes the membership: a lock or
    # callback on another connection would either never fire or fire immediately.
    if not connections[alias].in_atomic_block:
        raise AuthorizationVersionTransactionRequired(
            "add_authorization_version requires the caller's membership "
            "transaction: it is validated now and written after commit."
        )

    key = str(membership.organization_id)
    mapping = session.get(AUTHORIZATION_VERSIONS_KEY)
    if mapping is not None and not isinstance(mapping, dict):
        # A malformed container is an existing-key conflict in effect: nothing
        # may be written into it.
        raise AuthorizationVersionConflict()
    if isinstance(mapping, dict) and key in mapping:
        raise AuthorizationVersionConflict()

    version = membership.authorization_version
    if isinstance(version, bool) or not isinstance(version, int):
        raise AuthorizationVersionConflict()

    transaction.on_commit(
        partial(_write_authorization_version, session, key, version),
        using=alias,
    )
