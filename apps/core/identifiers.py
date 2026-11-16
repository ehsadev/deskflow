"""UUIDv7 generation for public-facing identifiers.

The supported runtime is Python 3.13, which does not ship ``uuid.uuid7`` (that
arrives in 3.14). ``uuid6`` is the maintained RFC 9562 implementation, so the
import prefers the standard library once the runtime provides it and falls back
to the pinned dependency otherwise.

``uuid7`` is a thin wrapper rather than a re-export on purpose: Django records a
model default in a migration by the callable's own ``__module__`` and
``__qualname__``, and a bare re-export would make every migration import
``uuid6`` directly. The wrapper keeps migrations pointing at this module, so the
generator can be swapped or patched without rewriting migration history.

UUIDv7 is time-ordered and less guessable than a sequential integer, but it is
never an authorization mechanism: every access still checks ownership,
permissions, and tenant isolation.
"""

from __future__ import annotations

from uuid import UUID

try:  # Python 3.14+
    from uuid import uuid7 as _uuid7
except ImportError:
    from uuid6 import uuid7 as _uuid7

__all__ = ["uuid7"]


def uuid7() -> UUID:
    """Return a new UUID version 7."""
    return _uuid7()
