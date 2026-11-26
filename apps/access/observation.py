"""Shadow Mode observation evidence (migration plan §8.8).

This is the read-only half of the Phase 6 observation workflow. It adds no
authorization rule of its own:

* :func:`classify_denial` explains a denial the resolver already produced, using
  the same predicates the gate used (:func:`permissions_for`, ``admitted``,
  ``project_perms``, ``team_perms``). The effective decision stays the gate's;
  nothing here can grant, deny, repair or write.
* :func:`parse_record` and :func:`build_evidence` turn the safe
  ``authorization_shadow`` log lines into one reviewable evidence record per
  organization, and :func:`evidence_problems` says whether that record meets
  §8.8. An incomplete or unreviewed record is never "rollout ready".

The classification is deliberately conservative: a denial is called expected
only when the new model itself explains it. Anything a reviewer would have to
interpret stays visible — either as a named class or as ``unclassified``,
which blocks enforcement.

Evidence has three explicit stages, so a generated skeleton can never be
mistaken for reviewed evidence:

``template``
    A blank skeleton with the mandatory fields and the problems that are still
    open. It proves nothing and is never rollout-ready.
``populated``
    A record built from actual captured observations, not yet reviewed.
``approved``
    The same record, explicitly marked reviewed by the named release owner.
    Only this stage can become rollout-ready, and only when every other §8.8
    condition holds.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Iterable
from typing import Any, Final

from .catalog import INTERNAL_ONLY_PERMISSIONS, PERMISSIONS

logger = logging.getLogger("apps.access.observation")

EXPECTED: Final = "expected"
MISSING_INTENDED_MEMBERSHIP: Final = "missing_intended_membership"
RESOLVER_OR_INTEGRATION_DEFECT: Final = "resolver_or_integration_defect"
INVALID_MEMBERSHIP_OR_SESSION: Final = "invalid_stale_or_revoked_membership_or_session"
UNCLASSIFIED: Final = "unclassified"

#: The five §8.8 classes, in the order the evidence record reports them.
CLASSIFICATIONS: Final[tuple[str, ...]] = (
    EXPECTED,
    MISSING_INTENDED_MEMBERSHIP,
    RESOLVER_OR_INTEGRATION_DEFECT,
    INVALID_MEMBERSHIP_OR_SESSION,
    UNCLASSIFIED,
)

#: The three evidence stages. Only ``approved`` can be rollout-ready.
TEMPLATE: Final = "template"
POPULATED: Final = "populated"
APPROVED: Final = "approved"
RECORD_STATUSES: Final[tuple[str, ...]] = (TEMPLATE, POPULATED, APPROVED)

#: The role categories §8.8 requires the observation to cover.
REQUIRED_ROLE_CATEGORIES: Final[tuple[str, ...]] = (
    "owner",
    "admin",
    "member",
    "project_lead",
    "project_contributor",
    "observer",
    "external",
)

#: The workflow categories §8.8 requires the observation to exercise.
REQUIRED_WORKFLOWS: Final[tuple[str, ...]] = (
    "html_views",
    "api_endpoints",
    "detail_access",
    "lists",
    "search",
    "dashboards",
)

RECORD_PREFIX: Final = "authorization_shadow"

#: Every field a shadow log line may carry. Anything else is refused rather than
#: ignored, so a record that somebody extended with object content cannot reach
#: the evidence file.
RECORD_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "code",
        "legacy",
        "new",
        "user_id",
        "organization_id",
        "object_id",
        "legacy_rule",
        "workflow",
        "classification",
    }
)

#: The operational fields an evidence record must carry (§8.8).
REQUIRED_EVIDENCE_FIELDS: Final[tuple[str, ...]] = (
    "organization",
    "environment",
    "deployed_commit",
    "observation_start",
    "observation_end",
    "role_categories",
    "workflow_categories",
    "workflows_observed",
    "denial_counts",
    "denials_observed",
    "safe_denial_codes",
    "object_identifiers",
    "unclassified_denials",
    "unresolved_denials",
    "corrective_actions",
    "membership_grants",
    "reviewer",
    "review_date",
    "access_control_mode",
    "record_status",
)

#: Everything an evidence record may contain, including the derived fields.
EVIDENCE_FIELDS: Final[frozenset[str]] = frozenset(
    set(REQUIRED_EVIDENCE_FIELDS) | {"organization_id", "rollout_ready", "problems"}
)

_COMMIT_RE: Final = re.compile(r"^[0-9a-fA-F]{7,40}$")
_CODE_RE: Final = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RULE_RE: Final = re.compile(r"^[a-z_]{1,32}$")
_WORKFLOW_RE: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")

_SCOPE_BY_CODE: Final[dict[str, str]] = {
    code: scope_type for code, _description, _category, scope_type in PERMISSIONS
}

#: Fields whose absence makes an evidence record merely a template.
_TEXT_EVIDENCE_FIELDS: Final[tuple[str, ...]] = (
    "organization",
    "environment",
    "deployed_commit",
    "observation_start",
    "observation_end",
    "reviewer",
    "review_date",
    "access_control_mode",
    "record_status",
)


def classify_denial(
    request: Any,
    code: str,
    *,
    legacy_allowed: bool,
    project: Any = None,
    team: Any = None,
    obj: Any = None,
) -> str:
    """Return the §8.8 class for a denial the new policy made.

    Reuses the resolver's own read paths instead of restating the rules:

    * the legacy answer was ``deny`` too → the user's outcome does not change, so
      the denial is ``expected``;
    * no usable context (missing, stale or revoked session/membership) →
      ``invalid_stale_or_revoked_membership_or_session``;
    * a project or team the actor is not admitted to →
      ``missing_intended_membership``, the class an administrator resolves with
      an explicit grant;
    * the code is absent from the actor's effective permission set →
      ``expected`` (the role never held it);
    * the resolver denied something its own inputs grant, or the call site passed
      a scope object/``obj`` that does not belong to it →
      ``resolver_or_integration_defect``.

    Never raises: any unexpected failure is ``unclassified``, which blocks
    enforcement rather than being mistaken for an expected denial. Nothing is
    classified as expected merely because the answer is unclear.
    """
    try:
        return _classify_denial(
            request,
            code,
            legacy_allowed=legacy_allowed,
            project=project,
            team=team,
            obj=obj,
        )
    except Exception:
        logger.warning("authorization_shadow_classification_failed")
        return UNCLASSIFIED


def _classify_denial(
    request: Any,
    code: str,
    *,
    legacy_allowed: bool,
    project: Any,
    team: Any,
    obj: Any,
) -> str:
    if not legacy_allowed:
        return EXPECTED

    from apps.organizations.permissions import (
        admitted,
        permissions_for,
        project_perms,
        team_perms,
    )

    ctx = permissions_for(request)
    if ctx is None:
        return INVALID_MEMBERSHIP_OR_SESSION

    if obj is not None and getattr(obj, "organization_id", None) != ctx.organization.pk:
        return RESOLVER_OR_INTEGRATION_DEFECT

    if (
        ctx.membership.membership_type == "external"
        and code in INTERNAL_ONLY_PERMISSIONS
    ):
        return EXPECTED

    try:
        scope = _SCOPE_BY_CODE.get(code)
    except TypeError:
        # An unhashable code is a call-site defect, not a user outcome.
        return RESOLVER_OR_INTEGRATION_DEFECT
    if scope is None:
        return RESOLVER_OR_INTEGRATION_DEFECT

    if scope == "project":
        if (
            project is None
            or getattr(project, "pk", None) is None
            or project.organization_id != ctx.organization.pk
        ):
            return RESOLVER_OR_INTEGRATION_DEFECT
        if not admitted(ctx, project):
            return MISSING_INTENDED_MEMBERSHIP
        perms = ctx.org_perms | project_perms(ctx, project)
    elif scope == "team":
        if (
            team is None
            or getattr(team, "pk", None) is None
            or team.organization_id != ctx.organization.pk
        ):
            return RESOLVER_OR_INTEGRATION_DEFECT
        if not admitted(ctx, team):
            return MISSING_INTENDED_MEMBERSHIP
        perms = ctx.org_perms | team_perms(ctx, team)
    elif scope == "organization":
        if project is not None or team is not None:
            return RESOLVER_OR_INTEGRATION_DEFECT
        perms = ctx.org_perms
    else:
        return RESOLVER_OR_INTEGRATION_DEFECT

    return RESOLVER_OR_INTEGRATION_DEFECT if code in perms else EXPECTED


def parse_record(line: str) -> dict[str, str] | None:
    """Parse one ``authorization_shadow`` log line, or return ``None``.

    ``None`` means the line is not a shadow record and is skipped. A line that
    carries the marker but is malformed — an unknown or duplicated field, a
    missing field, an unknown class, an invalid identifier shape — raises
    ``ValueError``. The message names the field, never its value, so a tampered
    line cannot echo content into a terminal or the evidence file.
    """
    marker = RECORD_PREFIX + " "
    start = line.find(marker)
    if start < 0:
        return None

    fields: dict[str, str] = {}
    for token in line[start + len(marker) :].split():
        key, separator, value = token.partition("=")
        if not separator or not key:
            raise ValueError("malformed shadow record field")
        if key not in RECORD_FIELDS:
            raise ValueError(f"unexpected shadow record field {key!r}")
        if key in fields:
            raise ValueError(f"duplicate shadow record field {key!r}")
        fields[key] = value

    missing = RECORD_FIELDS - set(fields)
    if missing:
        raise ValueError(
            "missing shadow record field(s): " + ", ".join(sorted(missing))
        )
    if fields["new"] != "deny":
        raise ValueError("shadow record is not a denial")
    if fields["legacy"] not in {"allow", "deny"}:
        raise ValueError("malformed legacy outcome")
    if fields["classification"] not in CLASSIFICATIONS:
        raise ValueError("unknown denial classification")
    if not _CODE_RE.match(fields["code"]):
        raise ValueError("malformed permission code")
    if not _RULE_RE.match(fields["legacy_rule"]):
        raise ValueError("malformed legacy rule")
    if fields["user_id"] != "-" and not _ID_RE.match(fields["user_id"]):
        raise ValueError("malformed user_id")
    for key in ("organization_id", "object_id"):
        if fields[key] != "-" and not _ID_RE.match(fields[key]):
            raise ValueError(f"malformed {key}")
    if fields["workflow"] != "-" and not _WORKFLOW_RE.match(fields["workflow"]):
        raise ValueError("malformed workflow")
    return fields


def _as_list(values: Iterable[str]) -> list[str]:
    return [str(value) for value in values]


def build_evidence(
    *,
    organization: str,
    environment: str,
    deployed_commit: str,
    observation_start: str,
    observation_end: str,
    role_categories: Iterable[str],
    workflow_categories: Iterable[str],
    records: Iterable[dict[str, str]],
    reviewer: str,
    review_date: str,
    access_control_mode: str,
    record_status: str = POPULATED,
    organization_id: str | None = None,
    unresolved_denials: int = 0,
    corrective_actions: Iterable[str] = (),
    membership_grants: Iterable[str] = (),
) -> dict[str, Any]:
    """Assemble one §8.8 evidence record from parsed shadow records.

    Counts are derived from the records alone, so the evidence cannot claim a
    denial distribution its own log does not show. ``unresolved_denials`` is
    never allowed below the unclassified count: an unclassified denial stays
    visible and cannot be rounded away.

    ``record_status`` is explicit rather than inferred: a caller must say
    ``approved`` to produce evidence that could ever be rollout-ready.

    Raises ``ValueError`` when the records are not usable as evidence at all
    (one organization per record, known classes only).
    """
    if record_status not in RECORD_STATUSES:
        raise ValueError("unknown evidence record status")

    parsed = list(records)
    counts = {classification: 0 for classification in CLASSIFICATIONS}
    codes: set[str] = set()
    identifiers: set[str] = set()
    workflows: set[str] = set()
    organization_ids: set[str] = set()

    for record in parsed:
        classification = record.get("classification")
        if classification not in CLASSIFICATIONS:
            raise ValueError("a record carries an unknown denial classification")
        counts[classification] += 1
        codes.add(record["code"])
        if record.get("object_id", "-") != "-":
            identifiers.add(record["object_id"])
        if record.get("workflow", "-") != "-":
            workflows.add(record["workflow"])
        if record.get("organization_id", "-") != "-":
            organization_ids.add(record["organization_id"])

    if len(organization_ids) > 1:
        raise ValueError("records span more than one organization")
    observed_organization_id = next(iter(organization_ids), None)
    if (
        organization_id is not None
        and observed_organization_id is not None
        and organization_id != observed_organization_id
    ):
        raise ValueError("records belong to a different organization")

    denials_observed = len(parsed)
    unclassified = counts[UNCLASSIFIED]
    unresolved = max(int(unresolved_denials or 0), unclassified)

    evidence: dict[str, Any] = {
        "organization": organization,
        "organization_id": organization_id or observed_organization_id,
        "environment": environment,
        "deployed_commit": deployed_commit,
        "observation_start": observation_start,
        "observation_end": observation_end,
        "role_categories": _as_list(role_categories),
        "workflow_categories": _as_list(workflow_categories),
        "workflows_observed": sorted(workflows)[:50],
        "denial_counts": counts,
        "denials_observed": denials_observed,
        "safe_denial_codes": sorted(codes),
        "object_identifiers": sorted(identifiers),
        "unclassified_denials": unclassified,
        "unresolved_denials": unresolved,
        "corrective_actions": _as_list(corrective_actions),
        "membership_grants": _as_list(membership_grants),
        "reviewer": reviewer,
        "review_date": review_date,
        "access_control_mode": access_control_mode,
        "record_status": record_status,
    }
    problems = evidence_problems(evidence)
    evidence["rollout_ready"] = not problems
    evidence["problems"] = problems
    return evidence


def _missing_text(record: dict[str, Any], field: str) -> bool:
    value = record.get(field)
    return not isinstance(value, str) or not value.strip()


def evidence_problems(record: dict[str, Any]) -> list[str]:
    """Return every reason this evidence record is not rollout-ready.

    Empty means complete and approved. Never raises, so a saved record can be
    re-checked. A ``template`` or merely ``populated`` record always has at
    least one problem: only an explicitly ``approved`` record can pass.
    """
    problems: list[str] = []

    unexpected = set(record) - EVIDENCE_FIELDS
    if unexpected:
        problems.append("unexpected field(s): " + ", ".join(sorted(unexpected)))

    for field in REQUIRED_EVIDENCE_FIELDS:
        if field in {
            "role_categories",
            "workflow_categories",
            "workflows_observed",
            "denial_counts",
            "denials_observed",
            "safe_denial_codes",
            "object_identifiers",
            "unclassified_denials",
            "unresolved_denials",
            "corrective_actions",
            "membership_grants",
            "record_status",
        }:
            continue
        if _missing_text(record, field):
            problems.append(f"{field} is required")

    status = record.get("record_status")
    if status not in RECORD_STATUSES:
        problems.append("record_status must be template, populated or approved")
    elif status != APPROVED:
        problems.append("evidence has not been reviewed and approved")

    commit = record.get("deployed_commit")
    if isinstance(commit, str) and commit and not _COMMIT_RE.match(commit):
        problems.append("deployed_commit must be a hexadecimal commit id")

    start = record.get("observation_start")
    end = record.get("observation_end")
    if isinstance(start, str) and isinstance(end, str):
        try:
            started = dt.datetime.fromisoformat(start)
            ended = dt.datetime.fromisoformat(end)
        except (TypeError, ValueError):
            problems.append("observation_start and observation_end must be ISO 8601")
        else:
            try:
                ordered = started < ended
            except TypeError:
                problems.append(
                    "observation_start and observation_end must share a timezone style"
                )
            else:
                if not ordered:
                    problems.append("observation_end must be after observation_start")

    categories = record.get("role_categories")
    if isinstance(categories, list):
        missing = [
            category
            for category in REQUIRED_ROLE_CATEGORIES
            if category not in categories
        ]
        if missing:
            problems.append("role_categories missing: " + ", ".join(sorted(missing)))
    else:
        problems.append("role_categories must be a list")

    declared = record.get("workflow_categories")
    if isinstance(declared, list):
        missing = [
            workflow for workflow in REQUIRED_WORKFLOWS if workflow not in declared
        ]
        if missing:
            problems.append(
                "workflow_categories missing: " + ", ".join(sorted(missing))
            )
    else:
        problems.append("workflow_categories must be a list")

    observed = record.get("workflows_observed")
    if not isinstance(observed, list):
        problems.append("workflows_observed must be a list")
    elif not observed:
        problems.append("workflows_observed must not be empty")
    elif any(
        not isinstance(workflow, str) or not _WORKFLOW_RE.match(workflow)
        for workflow in observed
    ):
        problems.append("workflows_observed contains an invalid entry")

    counts = record.get("denial_counts")
    if isinstance(counts, dict):
        if set(counts) != set(CLASSIFICATIONS):
            problems.append("denial_counts must carry exactly the five classes")
        for classification in CLASSIFICATIONS:
            value = counts.get(classification)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                problems.append(
                    f"denial_counts[{classification}] must be a non-negative integer"
                )
        unclassified = counts.get(UNCLASSIFIED)
        if (
            isinstance(unclassified, int)
            and not isinstance(unclassified, bool)
            and unclassified > 0
        ):
            problems.append(
                "unclassified denials must be classified before enforcement"
            )
    else:
        problems.append("denial_counts must be an object")
        counts = {}

    unclassified_field = record.get("unclassified_denials")
    if (
        isinstance(unclassified_field, bool)
        or not isinstance(unclassified_field, int)
        or unclassified_field < 0
    ):
        problems.append("unclassified_denials must be a non-negative integer")
    elif counts and unclassified_field != counts.get(UNCLASSIFIED):
        problems.append("unclassified_denials must equal denial_counts[unclassified]")

    observed_total = record.get("denials_observed")
    if (
        isinstance(observed_total, bool)
        or not isinstance(observed_total, int)
        or observed_total < 0
    ):
        problems.append("denials_observed must be a non-negative integer")
    elif (
        counts
        and sum(value for value in counts.values() if isinstance(value, int))
        != observed_total
    ):
        problems.append("denials_observed must equal the sum of denial_counts")

    unresolved = record.get("unresolved_denials")
    if (
        isinstance(unresolved, bool)
        or not isinstance(unresolved, int)
        or unresolved < 0
    ):
        problems.append("unresolved_denials must be a non-negative integer")
    else:
        if isinstance(observed_total, int) and unresolved > observed_total:
            problems.append("unresolved_denials cannot exceed denials_observed")
        if isinstance(unclassified_field, int) and unresolved < unclassified_field:
            problems.append("unclassified denials must remain counted as unresolved")

    for field, pattern in (
        ("safe_denial_codes", _CODE_RE),
        ("object_identifiers", _ID_RE),
    ):
        values = record.get(field)
        if not isinstance(values, list):
            problems.append(f"{field} must be a list")
            continue
        if any(
            not isinstance(value, str) or not pattern.match(value) for value in values
        ):
            problems.append(f"{field} contains an invalid entry")

    for field in ("corrective_actions", "membership_grants"):
        values = record.get(field)
        if not isinstance(values, list):
            problems.append(f"{field} must be a list")
        elif any(
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 500
            or "\n" in value
            for value in values
        ):
            # Short single-line notes only: a pasted payload would both bloat the
            # record and defeat the "no object content" rule.
            problems.append(f"{field} must contain short single-line text entries")

    review_date = record.get("review_date")
    if isinstance(review_date, str) and review_date:
        try:
            dt.date.fromisoformat(review_date)
        except ValueError:
            problems.append("review_date must be a YYYY-MM-DD date")

    if record.get("access_control_mode") != "shadow":
        problems.append("access_control_mode must be shadow")

    return problems


def is_rollout_ready(record: dict[str, Any]) -> bool:
    """Whether the record satisfies every §8.8 condition. Never raises."""
    return not evidence_problems(record)


__all__ = [
    "APPROVED",
    "CLASSIFICATIONS",
    "EVIDENCE_FIELDS",
    "EXPECTED",
    "INVALID_MEMBERSHIP_OR_SESSION",
    "MISSING_INTENDED_MEMBERSHIP",
    "POPULATED",
    "RECORD_FIELDS",
    "RECORD_PREFIX",
    "RECORD_STATUSES",
    "REQUIRED_EVIDENCE_FIELDS",
    "REQUIRED_ROLE_CATEGORIES",
    "REQUIRED_WORKFLOWS",
    "RESOLVER_OR_INTEGRATION_DEFECT",
    "TEMPLATE",
    "UNCLASSIFIED",
    "build_evidence",
    "classify_denial",
    "evidence_problems",
    "is_rollout_ready",
    "parse_record",
]
