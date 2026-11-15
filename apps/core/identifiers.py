"""UUIDv7 generation for public-facing identifiers.

The supported runtime is Python 3.13, which does not ship ``uuid.uuid7`` (that
arrives in 3.14). ``uuid6`` is the maintained RFC 9562 implementation, so the
import prefers the standard library once the runtime provides it and falls back
to the pinned dependency otherwise.

UUIDv7 is time-ordered and less guessable than a sequential integer, but it is
never an authorization mechanism: every access still checks ownership,
permissions, and tenant isolation.
"""

from __future__ import annotations

try:  # Python 3.14+
    from uuid import uuid7
except ImportError:
    from uuid6 import uuid7

__all__ = ["uuid7"]
