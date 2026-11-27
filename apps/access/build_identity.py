"""Runtime build identity for Shadow Mode observation evidence (plan §8.8).

Evidence is only meaningful if it can be tied to the code that produced it. Two
facts are recorded with every observation event:

* **which build** emitted it, and
* **when** the application emitted it.

This project deploys by installing a release checkout on the host (see
``docs/DEPLOYMENT.md``); there is no image build, no build server and no
CI-injected artefact metadata that the process could read back. The only
deployment-controlled identity the application has is therefore a configuration
value, read here from the settings module:

``DJANGO_DEPLOYED_COMMIT`` → ``settings.DEPLOYED_COMMIT``
    The Git commit the release was installed from, set by the deployment process
    in the same environment that starts the process.

Its provenance is **declared, not attested**: the deployment sets it, and the
application can prove only that every event it writes carries the value the
process was started with — not that the code on disk matches that commit. A
missing or malformed value is never guessed: :func:`deployed_commit` returns an
empty string, events record ``-``, the parser refuses them and evidence stays
unbuilt. That is the fail-closed state required when no trustworthy runtime
build identity exists.

Because declared metadata is not provenance, :data:`UNATTESTED` is an
independent readiness blocker: it is derived from the record alone, so it
survives re-reading a saved record and cannot be cleared by a matching runtime
commit, by an approval document or by an approval trust callback. Only a real
build-attestation mechanism — a separate, reviewed project decision — could
remove it, and none exists here.

Timestamps are generated here, at emission time, in UTC, and are never taken
from a request, a header or an operator's input.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Final

from django.conf import settings

#: The setting (and the environment variable behind it) that carries the commit.
SETTING: Final = "DEPLOYED_COMMIT"
ENVIRONMENT_VARIABLE: Final = "DJANGO_DEPLOYED_COMMIT"

#: How the evidence record describes where its commit came from.
SOURCE: Final = "deployment_declared_environment"

#: The limitation every evidence record carries, verbatim.
LIMITATION: Final = (
    "the deployed commit is declared by the deployment environment "
    "(DJANGO_DEPLOYED_COMMIT) and is not attested by a build system; the "
    "deployment process must set it from the released revision"
)

#: Blocking problem that no record can clear today: the commit is declared, and
#: nothing ties the running code to it. Reported for every evidence record.
UNATTESTED: Final = (
    "the deployed build is not attested: the deployed commit is declared by the "
    "deployment environment (DJANGO_DEPLOYED_COMMIT) and no build system "
    "independently ties the running code to that commit, so rollout readiness "
    "stays blocked until an attested build identity exists"
)

#: Blocking problem when the running process declares no build identity.
UNDECLARED: Final = (
    "the running process declares no deployed commit: set "
    "DJANGO_DEPLOYED_COMMIT to the release commit before collecting evidence "
    "(deployment metadata prerequisite)"
)

#: Blocking problem when the process and the captured events disagree.
MISMATCH: Final = (
    "the running process was not deployed at the commit recorded in the "
    "captured events; evidence must come from the build that is being reviewed"
)

_COMMIT_RE: Final = re.compile(r"^[0-9a-f]{7,40}$")


def normalize_commit(value: object) -> str:
    """The lowercase commit id in ``value``, or ``""`` when it is not one.

    Accepts only 7–40 hexadecimal characters: a tag, ``HEAD``, ``latest`` or an
    empty value is not a build identity and never becomes one here.
    """
    if not isinstance(value, str):
        return ""
    commit = value.strip().lower()
    return commit if _COMMIT_RE.match(commit) else ""


def deployed_commit() -> str:
    """The commit this process was deployed at, or ``""`` when undeclared.

    Never raises: a settings module that cannot be read, or a malformed value,
    reads as "no build identity", which keeps evidence blocked instead of
    inventing one.
    """
    try:
        configured = getattr(settings, SETTING, "")
    except Exception:  # pragma: no cover - settings module unavailable
        return ""
    return normalize_commit(configured)


def observed_at() -> str:
    """The current UTC time as an ISO 8601 string, for one observation event."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


__all__ = [
    "ENVIRONMENT_VARIABLE",
    "LIMITATION",
    "MISMATCH",
    "SETTING",
    "SOURCE",
    "UNATTESTED",
    "UNDECLARED",
    "deployed_commit",
    "normalize_commit",
    "observed_at",
]
