"""Release-owner approval for Shadow Mode enforcement evidence (§8.8).

§8.8 requires that "the authorized release owner explicitly approves the
evidence before the mode is changed". That is an identity statement, so the code
must not treat a CLI flag or a typed name as proof of it. Three steps are kept
separate:

* **generation** — ``report_shadow_evidence`` builds a ``populated`` record;
* **review** — the same command records a reviewer and date (``reviewed``);
* **approval** — an approval document naming the reviewer, the organization, the
  deployed commit and the SHA-256 of the evidence content (``approved``).

An approval only counts when :func:`verify_approval` can check the reviewer
against a **trust source**: a deployment-controlled decision about who is an
authorized release owner. This project has none — there is no release-owner
directory, signing key, attestation service or identity provider binding, and
§8.8 explicitly rules out inventing an attestation service for this gate. The
external-membership readiness gate (§9.8) is the project's existing convention
and it is also a written release artefact, not a verified identity.

So :func:`approval_trust_source` returns ``None`` and every record that claims
``approved`` carries :data:`NO_TRUST_SOURCE` as a blocking problem. The command
cannot produce rollout-ready evidence until the project defines a trust anchor
and passes its verifier in; the seam below is the only place that would change.
No credential, key or reviewer name is hardcoded here.

A verified approval is necessary but not sufficient. It authorizes the evidence;
it does not attest the build. The deployed commit remains deployment-declared
(:mod:`apps.access.build_identity`), so even an approval that verifies against a
future trust source cannot clear the independent unattested-provenance blocker.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any, Final

#: The fields an approval document must carry.
APPROVAL_FIELDS: Final[tuple[str, ...]] = (
    "organization_id",
    "deployed_commit",
    "evidence_sha256",
    "reviewer",
    "review_date",
)

#: The explicit blocker this project reports for every claimed approval.
NO_TRUST_SOURCE: Final = (
    "release-owner approval cannot be verified: this project has no configured "
    "trust source for release-owner identity"
)

_DIGEST_RE: Final = re.compile(r"^[0-9a-f]{64}$")


def approval_trust_source() -> Callable[[str], bool] | None:
    """The verifier for an authorized release owner, or ``None``.

    Deliberately returns ``None``: no trust anchor exists in this project, and a
    value invented here (a hardcoded name, a key shipped with the code, or the
    operator's own assertion) would be indistinguishable from self-approval.
    Readiness therefore stays blocked, which is the honest state, rather than
    reading as approved.
    """
    return None


def verify_approval(
    record: dict[str, Any],
    approval: Any,
    *,
    trust_source: Callable[[str], bool] | None = None,
) -> list[str]:
    """Return every reason ``approval`` does not authorize this evidence.

    The approval is tied to the exact content: its digest must equal
    :func:`apps.access.evidence_digest` of the record, and its organization,
    commit, reviewer and review date must match the record. Changing the evidence
    after approval therefore invalidates it — there is no way to reuse an old
    approval for edited evidence.

    ``trust_source`` receives the reviewer identity and returns whether that
    person is an authorized release owner. When it is ``None`` (the project's
    current state) the approval cannot be verified at all, and that is reported as
    an explicit blocker instead of being accepted.
    """
    problems: list[str] = []

    parsed: dict[str, Any] | None = None
    if approval is None:
        problems.append("release-owner approval is not recorded")
    elif not isinstance(approval, dict):
        problems.append("release-owner approval is malformed")
    else:
        parsed = approval
        unexpected = set(parsed) - set(APPROVAL_FIELDS)
        if unexpected:
            problems.append(
                "approval has unexpected field(s): " + ", ".join(sorted(unexpected))
            )
        for field in APPROVAL_FIELDS:
            value = parsed.get(field)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"approval.{field} is required")

        digest = parsed.get("evidence_sha256")
        if isinstance(digest, str) and digest and not _DIGEST_RE.match(digest):
            problems.append("approval.evidence_sha256 must be a SHA-256 hex digest")

        review_date = parsed.get("review_date")
        if isinstance(review_date, str) and review_date:
            try:
                dt.date.fromisoformat(review_date)
            except ValueError:
                problems.append("approval.review_date must be a YYYY-MM-DD date")

        for field in ("organization_id", "deployed_commit", "reviewer", "review_date"):
            if parsed.get(field) != record.get(field):
                problems.append(f"approval.{field} does not match the evidence")

        if isinstance(digest, str) and digest and digest != _evidence_digest(record):
            problems.append(
                "approval.evidence_sha256 does not match the evidence content"
            )

    if trust_source is None:
        problems.append(NO_TRUST_SOURCE)
    else:
        reviewer = ""
        if isinstance(parsed, dict):
            value = parsed.get("reviewer")
            if isinstance(value, str):
                reviewer = value
        try:
            trusted = bool(trust_source(reviewer))
        except Exception:
            trusted = False
        if not trusted:
            problems.append("reviewer is not an authorized release owner")

    return problems


def _evidence_digest(record: dict[str, Any]) -> str:
    # Imported lazily so the approval contract cannot form an import cycle with
    # the evidence module that re-exports this verifier.
    from .observation import evidence_digest

    return evidence_digest(record)


__all__ = [
    "APPROVAL_FIELDS",
    "NO_TRUST_SOURCE",
    "approval_trust_source",
    "verify_approval",
]
