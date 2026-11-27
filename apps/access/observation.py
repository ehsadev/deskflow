"""Shadow Mode observation evidence (migration plan §8.8).

This is the read-only half of the Phase 6 observation workflow. It adds no
authorization rule of its own:

* :func:`classify_denial` explains a denial the resolver already produced, using
  the same predicates the gate used (:func:`permissions_for`, ``admitted``,
  ``project_perms``, ``team_perms``). The effective decision stays the gate's;
  nothing here can grant, deny, repair or write.
* :func:`record_shadow_coverage` writes one safe categorical line when a request
  in ``shadow`` mode exercises a workflow, so role and workflow coverage is
  *observed* rather than declared by an operator.
* :func:`parse_record`, :func:`parse_coverage` and :func:`build_evidence` turn
  the safe ``authorization_shadow`` log lines into one reviewable evidence record
  for one verified organization, and :func:`evidence_problems` says whether that
  record meets §8.8. An incomplete, unattributed or unapproved record is never
  "rollout ready".

The classification is deliberately conservative: a denial is called expected
only when the new model itself explains it. Anything a reviewer would have to
interpret stays visible — either as a named class or as ``unclassified``, which
blocks enforcement. An absent admission is separated from a membership row that
exists but was revoked or deactivated, because only the first is an unintended
access gap.

Evidence has four explicit stages, so a generated skeleton cannot be mistaken for
reviewed evidence:

``template``
    A blank skeleton with the mandatory fields and the problems that are still
    open. It proves nothing and is never rollout-ready.
``populated``
    A record built from actual captured observations, not yet reviewed.
``reviewed``
    The same record with a reviewer and review date. Still not approved.
``approved``
    A record carrying a release-owner approval that verifies against an explicit
    trust source. Only this stage could become rollout-ready, and only when every
    other §8.8 condition holds — including an attested build, which this project
    does not have, so readiness stays false.

Every event also carries the build that emitted it and the moment it was
emitted. The commit comes from the deployment-declared runtime identity
(:mod:`apps.access.build_identity`) and the timestamp is generated at emission
time in UTC by the application, never supplied by a request or an operator. A
captured log is therefore usable as evidence only when every line names one
deployed commit, carries a valid UTC timestamp inside the declared observation
window, and that commit is the one the operator asserted. A log from another
build, another tenant, another window or an older format is refused whole; it is
never silently dropped, re-labelled or merged with a different build's lines.

Two further limits are blockers in their own right, and neither is a stage:

* the deployed commit is **declared, not attested** (see
  :mod:`apps.access.build_identity`). :data:`apps.access.build_identity.UNATTESTED`
  is appended by :func:`evidence_problems` from the record alone, so a matching
  runtime commit, an approval document or an approval trust callback cannot clear
  it, and a saved record keeps it when it is read back;
* this project has no configured release-owner identity or signing trust anchor
  (see :mod:`apps.access.approval`). Approval is therefore unverifiable here and
  :func:`evidence_problems` reports that as an explicit blocker instead of
  accepting a self-declared reviewer string.

Operational observation with declared metadata is still possible — that is what
collecting a cycle needs — but `rollout_ready` stays false while build provenance
is unattested.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any, Final

from . import build_identity
from .approval import NO_TRUST_SOURCE, verify_approval
from .catalog import INTERNAL_ONLY_PERMISSIONS, PERMISSIONS

logger = logging.getLogger("apps.access.shadow")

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

#: The four evidence stages. Only ``approved`` can be rollout-ready.
TEMPLATE: Final = "template"
POPULATED: Final = "populated"
REVIEWED: Final = "reviewed"
APPROVED: Final = "approved"
RECORD_STATUSES: Final[tuple[str, ...]] = (TEMPLATE, POPULATED, REVIEWED, APPROVED)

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

#: A role that is observed but is outside the required set. It never satisfies a
#: required category; it is recorded so the reviewer can see what was exercised.
OTHER_ROLE_CATEGORY: Final = "other"

#: Every role category a coverage record may carry.
ROLE_CATEGORIES: Final[frozenset[str]] = frozenset(REQUIRED_ROLE_CATEGORIES) | {
    OTHER_ROLE_CATEGORY
}

#: The workflow categories §8.8 requires the observation to exercise.
HTML_VIEWS: Final = "html_views"
API_ENDPOINTS: Final = "api_endpoints"
DETAIL_ACCESS: Final = "detail_access"
LISTS: Final = "lists"
SEARCH: Final = "search"
DASHBOARDS: Final = "dashboards"

REQUIRED_WORKFLOWS: Final[tuple[str, ...]] = (
    HTML_VIEWS,
    API_ENDPOINTS,
    DETAIL_ACCESS,
    LISTS,
    SEARCH,
    DASHBOARDS,
)

RECORD_PREFIX: Final = "authorization_shadow"
COVERAGE_PREFIX: Final = "authorization_shadow_coverage"

#: Every field a shadow denial line may carry. Anything else is refused rather
#: than ignored, so a record that somebody extended with object content cannot
#: reach the evidence file.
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
        "deployed_commit",
        "observed_at",
    }
)

#: Every field a coverage line may carry: categorical metadata only, plus the
#: build and emission time that make it attributable to a release and a window.
COVERAGE_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "organization_id",
        "role_category",
        "workflow_category",
        "workflow",
        "deployed_commit",
        "observed_at",
    }
)

#: The operational fields an evidence record must carry (§8.8).
REQUIRED_EVIDENCE_FIELDS: Final[tuple[str, ...]] = (
    "organization",
    "organization_id",
    "environment",
    "deployed_commit",
    "deployed_commit_source",
    "observation_start",
    "observation_end",
    "observed_first_event_at",
    "observed_last_event_at",
    "role_categories",
    "workflow_categories",
    "workflows_observed",
    "coverage_observations",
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
    set(REQUIRED_EVIDENCE_FIELDS) | {"approval", "rollout_ready", "problems"}
)

#: The fields excluded from an approval digest: the stage and the derived
#: verdict, which change when a record is approved, are not content.
DIGEST_EXCLUDED: Final[frozenset[str]] = frozenset(
    {"approval", "rollout_ready", "problems", "record_status"}
)

_COMMIT_RE: Final = re.compile(r"^[0-9a-fA-F]{7,40}$")
_CODE_RE: Final = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UUID_RE: Final = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_RULE_RE: Final = re.compile(r"^[a-z_]{1,32}$")
_WORKFLOW_RE: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")

_SCOPE_BY_CODE: Final[dict[str, str]] = {
    code: scope_type for code, _description, _category, scope_type in PERMISSIONS
}

#: The seeded role keys that satisfy a §8.8 role category.
_ROLE_CATEGORY_BY_KEY: Final[dict[str, str]] = {
    "owner": "owner",
    "admin": "admin",
    "member": "member",
    "project_lead": "project_lead",
    "project_contributor": "project_contributor",
    "observer": "observer",
}

#: View-name suffixes that open or change an existing object.
_OBJECT_SUFFIXES: Final[tuple[str, ...]] = (
    ":detail",
    ":update",
    ":change_status",
    ":assign",
    ":comment",
    ":set_team",
    ":disconnect_team",
    ":add_member",
    ":remove_member",
    ":update_member",
    ":open",
    ":read",
    ":test",
)

# Volume control only: coverage is written once per distinct tuple per process.
# Nothing here is a permission cache; the set never decides an authorization.
_COVERAGE_LIMIT: Final = 1024
_COVERAGE_SEEN: set[tuple[str, str, str, str]] = set()
_SCOPE_SEEN: set[tuple[str, str, str, str]] = set()

# --- Classification -----------------------------------------------------------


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
      ``missing_intended_membership`` when no assignment row exists at all, and
      ``invalid_stale_or_revoked_membership_or_session`` when the row exists but
      is inactive (a revocation, not an access gap an administrator should
      "fix" by adding a second row);
    * an external membership asking for a team or an internal-only code →
      ``expected``, because the model intends that denial;
    * the code is absent from the actor's effective permission set →
      ``expected`` (the role never held it);
    * the resolver denied something its own inputs grant, a scope object from
      another tenant, or a mismatched scope argument →
      ``resolver_or_integration_defect``.

    Never raises: any unexpected failure is ``unclassified``, which blocks
    enforcement rather than being mistaken for an expected denial. Nothing is
    classified as expected merely because the answer is unclear, and nothing is
    repaired or created.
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

    external = ctx.membership.membership_type == "external"

    if obj is not None and getattr(obj, "organization_id", None) != ctx.organization.pk:
        return RESOLVER_OR_INTEGRATION_DEFECT

    if external and code in INTERNAL_ONLY_PERMISSIONS:
        return EXPECTED

    try:
        scope = _SCOPE_BY_CODE.get(code)
    except TypeError:
        # An unhashable code is a call-site defect, not a user outcome.
        return RESOLVER_OR_INTEGRATION_DEFECT
    if scope is None:
        return RESOLVER_OR_INTEGRATION_DEFECT

    if scope == "project":
        if team is not None:
            return RESOLVER_OR_INTEGRATION_DEFECT
        if (
            project is None
            or getattr(project, "pk", None) is None
            or project.organization_id != ctx.organization.pk
        ):
            return RESOLVER_OR_INTEGRATION_DEFECT
        if obj is not None and getattr(obj, "project_id", None) != project.pk:
            return RESOLVER_OR_INTEGRATION_DEFECT
        if not admitted(ctx, project):
            return _admission_class(ctx, project=project)
        perms = ctx.org_perms | project_perms(ctx, project)
    elif scope == "team":
        if project is not None:
            return RESOLVER_OR_INTEGRATION_DEFECT
        if (
            team is None
            or getattr(team, "pk", None) is None
            or team.organization_id != ctx.organization.pk
        ):
            return RESOLVER_OR_INTEGRATION_DEFECT
        if obj is not None and getattr(obj, "team_id", None) != team.pk:
            return RESOLVER_OR_INTEGRATION_DEFECT
        if external:
            # The model intends that an external membership never reaches a
            # team, so this is not an access gap or a revoked assignment.
            return EXPECTED
        if not admitted(ctx, team):
            return _admission_class(ctx, team=team)
        perms = ctx.org_perms | team_perms(ctx, team)
    elif scope == "organization":
        if project is not None or team is not None:
            return RESOLVER_OR_INTEGRATION_DEFECT
        perms = ctx.org_perms
    else:
        return RESOLVER_OR_INTEGRATION_DEFECT

    return RESOLVER_OR_INTEGRATION_DEFECT if code in perms else EXPECTED


def _admission_class(ctx: Any, *, project: Any = None, team: Any = None) -> str:
    """Explain a failed admission from the assignment rows, read-only.

    ``absent`` is the class an administrator resolves with a deliberate grant;
    ``revoked`` means the row exists and is inactive, so the state is the problem,
    not a missing grant. An active row that still fails admission is a resolver
    inconsistency, never a user outcome.
    """
    state = _admission_state(ctx, project=project, team=team)
    if state == "active":
        return RESOLVER_OR_INTEGRATION_DEFECT
    if state == "revoked":
        return INVALID_MEMBERSHIP_OR_SESSION
    return MISSING_INTENDED_MEMBERSHIP


def _admission_state(ctx: Any, *, project: Any = None, team: Any = None) -> str:
    """``absent``, ``revoked`` or ``active`` for the actor's assignment rows."""
    if project is not None:
        from apps.projects.models import ProjectMembership

        rows = ProjectMembership.objects.filter(
            project_id=project.pk, user_id=ctx.user.pk
        ).values_list("is_active", flat=True)
    elif team is not None:
        from apps.teams.models import TeamMembership

        rows = TeamMembership.objects.filter(
            team_id=team.pk, user_id=ctx.user.pk
        ).values_list("is_active", flat=True)
    else:
        return "absent"

    states = list(rows)
    if not states:
        return "absent"
    return "active" if any(states) else "revoked"


# --- Workflow and role categories (observed coverage) -------------------------


def workflow_name(request: Any) -> str:
    """The matched view name, or ``-`` when the request has no router match."""
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "view_name", None)
    if not isinstance(name, str) or not _WORKFLOW_RE.fullmatch(name):
        return "-"
    return name


def workflow_category(view_name: str, *, searching: bool = False) -> str | None:
    """The §8.8 workflow category for a resolved view name, or ``None``.

    The view name is application-controlled. Search is a filter on the list
    surface rather than a route of its own, so a list request that carries a
    non-empty ``q`` is the ``search`` workflow; the query text is never read.
    """
    if not isinstance(view_name, str) or view_name == "-":
        return None
    if not _WORKFLOW_RE.fullmatch(view_name):
        return None
    namespace = view_name.split(":", 1)[0]
    if namespace in {"api", "api-v1"}:
        return API_ENDPOINTS
    if "search" in view_name:
        return SEARCH
    if namespace == "dashboard" or "dashboard" in view_name:
        return DASHBOARDS
    if view_name.endswith(":list") or view_name.endswith("-list"):
        return SEARCH if searching else LISTS
    if view_name.endswith(_OBJECT_SUFFIXES):
        return DETAIL_ACCESS
    return HTML_VIEWS


def organization_role_category(membership: Any) -> str:
    """The actor's organization-level category, from its role key only."""
    if membership is None:
        return OTHER_ROLE_CATEGORY
    if getattr(membership, "membership_type", None) == "external":
        return "external"
    role = getattr(membership, "organization_role", None)
    key = getattr(role, "key", None)
    if not isinstance(key, str):
        return OTHER_ROLE_CATEGORY
    return _ROLE_CATEGORY_BY_KEY.get(key, OTHER_ROLE_CATEGORY)


def role_category_for_scope(user: Any, *, project: Any = None, team: Any = None) -> str:
    """The category of the actor's active assignment on this project or team."""
    if project is not None:
        from apps.projects.models import ProjectMembership

        assignment = (
            ProjectMembership.objects.filter(
                project_id=project.pk, user_id=user.pk, is_active=True
            )
            .select_related("role")
            .first()
        )
    elif team is not None:
        from apps.teams.models import TeamMembership

        assignment = (
            TeamMembership.objects.filter(
                team_id=team.pk, user_id=user.pk, is_active=True
            )
            .select_related("role")
            .first()
        )
    else:
        return OTHER_ROLE_CATEGORY

    if assignment is None:
        return OTHER_ROLE_CATEGORY
    key = getattr(assignment.role, "key", None)
    if not isinstance(key, str):
        return OTHER_ROLE_CATEGORY
    return _ROLE_CATEGORY_BY_KEY.get(key, OTHER_ROLE_CATEGORY)


def _is_searching(request: Any) -> bool:
    params = getattr(request, "GET", None)
    try:
        value = params.get("q") if params is not None else None
    except Exception:
        return False
    return isinstance(value, str) and bool(value.strip())


def record_shadow_coverage(
    request: Any, *, project: Any = None, team: Any = None
) -> None:
    """Log one safe coverage line for an observed workflow and role category.

    Called by the tenant middleware (organization role) and by the gate when it
    is asked a project- or team-scoped question (scope role). The line carries
    the organization id, a role category, a workflow category and the view name:
    categorical, application-controlled metadata only. It never contains a task
    title, comment body, email address, token, query text or object content, and
    it writes nothing to the database.

    Never raises: coverage must not change a response. A failure here can only
    leave coverage missing, which keeps evidence incomplete rather than making
    it look complete.
    """
    try:
        _record_shadow_coverage(request, project=project, team=team)
    except Exception:
        return


def _record_shadow_coverage(request: Any, *, project: Any, team: Any) -> None:
    from .mode import SHADOW, access_control_mode

    if access_control_mode() != SHADOW:
        return

    user = getattr(request, "user", None)
    membership = getattr(request, "membership", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return
    if membership is None or not getattr(membership, "is_active", False):
        return

    organization_id = getattr(membership, "organization_id", None)
    if organization_id is None:
        return
    request_organization = getattr(request, "organization", None)
    if (
        request_organization is not None
        and getattr(request_organization, "pk", None) != organization_id
    ):
        # The membership and the routed tenant disagree; attributing the event to
        # either would be a guess. Leave it unobserved.
        return

    view_name = workflow_name(request)
    category = workflow_category(view_name, searching=_is_searching(request))
    if category is None:
        return

    if project is not None or team is not None:
        scope = project if project is not None else team
        scope_kind = "project" if project is not None else "team"
        scope_key = (
            str(organization_id),
            scope_kind,
            str(getattr(scope, "pk", "-")),
            str(getattr(user, "pk", "-")),
        )
        if _remember(_SCOPE_SEEN, scope_key):
            return
        role_category = role_category_for_scope(user, project=project, team=team)
    else:
        role_category = organization_role_category(membership)

    key = (str(organization_id), role_category, category, view_name)
    if _remember(_COVERAGE_SEEN, key):
        return

    logger.info(
        "authorization_shadow_coverage organization_id=%s role_category=%s "
        "workflow_category=%s workflow=%s deployed_commit=%s observed_at=%s",
        organization_id,
        role_category,
        category,
        view_name,
        build_identity.deployed_commit() or "-",
        build_identity.observed_at(),
    )


def _remember(
    store: set[tuple[str, str, str, str]], key: tuple[str, str, str, str]
) -> bool:
    """Whether this tuple was already logged (or the volume cap is reached)."""
    if key in store:
        return True
    if len(store) >= _COVERAGE_LIMIT:
        return True
    store.add(key)
    return False


# --- Provenance ---------------------------------------------------------------


def _iso_utc(value: str, field: str) -> dt.datetime:
    """Parse an ISO 8601 timestamp that must be timezone-aware UTC.

    A naive value or a local offset is refused: an observation window can only be
    compared across processes if every timestamp is in the same zone.
    """
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be an ISO 8601 timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() != dt.timedelta(0):
        raise ValueError(f"{field} must be timezone-aware UTC")
    return parsed


def _require_event_commit(event: dict[str, Any], kind: str) -> str:
    """The lowercase commit an event carries, or ``ValueError`` naming the gap."""
    commit = build_identity.normalize_commit(event.get("deployed_commit"))
    if not commit:
        raise ValueError(
            f"a {kind} carries no deployed commit; collect the cycle with a build "
            "that records it (a log from before build identity existed must be "
            "recollected)"
        )
    return commit


def _require_event_timestamp(event: dict[str, Any], kind: str) -> dt.datetime:
    """The UTC emission time an event carries, or ``ValueError`` naming the gap."""
    value = event.get("observed_at")
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"a {kind} carries no observation timestamp; old-format log lines "
            "cannot be used as evidence and must be recollected"
        )
    try:
        return _iso_utc(value, "observed_at")
    except ValueError:
        raise ValueError(
            f"a {kind} carries an invalid observation timestamp; expected a UTC "
            "ISO 8601 value"
        ) from None


# --- Parsing ------------------------------------------------------------------


def parse_record(line: str) -> dict[str, str] | None:
    """Parse one ``authorization_shadow`` denial line, or return ``None``.

    ``None`` means the line is not a denial record and is skipped. A line that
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
    fields["deployed_commit"] = _require_event_commit(fields, "shadow record")
    _require_event_timestamp(fields, "shadow record")
    return fields


def parse_coverage(line: str) -> dict[str, str] | None:
    """Parse one ``authorization_shadow_coverage`` line, or return ``None``.

    Coverage is categorical metadata produced by the gate, not by an operator. A
    marker line with an unexpected, duplicated or missing field, an unknown
    category or a malformed workflow raises ``ValueError`` naming the field only.
    """
    marker = COVERAGE_PREFIX + " "
    start = line.find(marker)
    if start < 0:
        return None

    fields: dict[str, str] = {}
    for token in line[start + len(marker) :].split():
        key, separator, value = token.partition("=")
        if not separator or not key:
            raise ValueError("malformed coverage field")
        if key not in COVERAGE_FIELDS:
            raise ValueError(f"unexpected coverage field {key!r}")
        if key in fields:
            raise ValueError(f"duplicate coverage field {key!r}")
        fields[key] = value

    missing = COVERAGE_FIELDS - set(fields)
    if missing:
        raise ValueError("missing coverage field(s): " + ", ".join(sorted(missing)))
    if not _UUID_RE.match(fields["organization_id"]):
        raise ValueError("malformed coverage organization_id")
    if fields["role_category"] not in ROLE_CATEGORIES:
        raise ValueError("unknown coverage role category")
    if fields["workflow_category"] not in REQUIRED_WORKFLOWS:
        raise ValueError("unknown coverage workflow category")
    if not _WORKFLOW_RE.match(fields["workflow"]):
        raise ValueError("malformed coverage workflow")
    fields["deployed_commit"] = _require_event_commit(fields, "coverage record")
    _require_event_timestamp(fields, "coverage record")
    return fields


# --- Evidence -----------------------------------------------------------------


def _as_list(values: Iterable[str]) -> list[str]:
    return [str(value) for value in values]


def _collect_provenance(
    records: list[dict[str, Any]],
    coverage: list[dict[str, Any]],
    *,
    requested_commit: str,
    requested_start: str,
    requested_end: str,
) -> dict[str, Any] | None:
    """Derive the build and the observed interval from the captured events.

    ``None`` means there is nothing captured yet (a template). Otherwise every
    event must carry one deployed commit, a valid UTC timestamp inside the
    declared window, and that commit must be the one the operator asserted with
    ``--commit``. The assertion is checked against the events; it is never their
    source. Anything else raises ``ValueError`` — a foreign, mixed-build,
    out-of-window or old-format line is refused, never dropped or re-labelled.
    """
    events = [("denial record", record) for record in records]
    events.extend(("coverage record", event) for event in coverage)
    if not events:
        return None

    window_start = _iso_utc(requested_start, "observation_start")
    window_end = _iso_utc(requested_end, "observation_end")
    if not window_start < window_end:
        raise ValueError("observation_start must be before observation_end")

    asserted = build_identity.normalize_commit(requested_commit)
    if not asserted:
        raise ValueError(
            "the requested commit is missing or malformed; give the release's "
            "commit id (7-40 hexadecimal characters)"
        )

    commit: str | None = None
    stamps: list[dt.datetime] = []
    for kind, event in events:
        event_commit = _require_event_commit(event, kind)
        if commit is None:
            commit = event_commit
        elif event_commit != commit:
            raise ValueError(
                "the captured events belong to different deployed commits; "
                "collect one build's log"
            )
        at = _require_event_timestamp(event, kind)
        if at < window_start or at > window_end:
            raise ValueError(
                f"a {kind} was observed outside the declared observation window"
            )
        stamps.append(at)

    if commit != asserted:
        raise ValueError(
            "the requested commit does not match the commit recorded in the "
            "captured events"
        )
    return {"commit": commit, "first": min(stamps), "last": max(stamps)}


def build_evidence(
    *,
    organization: str,
    organization_id: str,
    environment: str,
    deployed_commit: str,
    observation_start: str,
    observation_end: str,
    coverage: Iterable[dict[str, str]],
    records: Iterable[dict[str, str]],
    reviewer: str,
    review_date: str,
    access_control_mode: str,
    record_status: str = POPULATED,
    approval: dict[str, Any] | None = None,
    trust_source: Callable[[str], bool] | None = None,
    unresolved_denials: int = 0,
    corrective_actions: Iterable[str] = (),
    membership_grants: Iterable[str] = (),
    runtime_commit: str | None = None,
) -> dict[str, Any]:
    """Assemble one §8.8 evidence record for one verified organization.

    Every denial and coverage record must carry the requested ``organization_id``;
    a record with no identifier, a foreign identifier or a mix of tenants is
    refused rather than re-labelled or silently dropped. Counts and the observed
    role/workflow coverage are derived from the captured records alone, so the
    record cannot claim a distribution or a coverage its own log does not show.
    ``unresolved_denials`` is never allowed below the unclassified count.

    ``deployed_commit`` is the operator's assertion, not the source of the
    record: the recorded commit, and the observed first/last event timestamps,
    are derived from the captured events, and the assertion must equal that
    commit. ``runtime_commit`` is the build the process itself declares; when it
    is omitted the deployment-declared setting is read, and a process that
    declares no commit (or a different one) leaves the record blocked rather
    than claiming provenance it cannot show. Agreement between the process and
    the events is consistency, not attestation: the record is still not
    rollout-ready, because :func:`evidence_problems` always reports
    :data:`apps.access.build_identity.UNATTESTED`.

    ``record_status`` is explicit: a caller must say ``reviewed`` or ``approved``
    to produce evidence past the populated stage, and readiness additionally
    needs an approval that :func:`apps.access.approval.verify_approval` accepts.

    Raises ``ValueError`` when the records are not usable as evidence at all.
    """
    if record_status not in RECORD_STATUSES:
        raise ValueError("unknown evidence record status")
    if not isinstance(organization_id, str) or not _UUID_RE.match(organization_id):
        raise ValueError(
            "organization_id must be the organization's UUID; a resolved tenant "
            "identity is required"
        )

    parsed_records = list(records)
    parsed_coverage = list(coverage)

    for record in parsed_records:
        _require_same_organization(record, organization_id, "denial record")
    for event in parsed_coverage:
        _require_same_organization(event, organization_id, "coverage record")

    provenance = _collect_provenance(
        parsed_records,
        parsed_coverage,
        requested_commit=deployed_commit,
        requested_start=observation_start,
        requested_end=observation_end,
    )

    counts = {classification: 0 for classification in CLASSIFICATIONS}
    codes: set[str] = set()
    identifiers: set[str] = set()
    workflows: set[str] = set()
    role_categories: set[str] = set()
    workflow_categories: set[str] = set()

    for record in parsed_records:
        classification = record.get("classification")
        if classification not in CLASSIFICATIONS:
            raise ValueError("a record carries an unknown denial classification")
        counts[classification] += 1
        codes.add(record["code"])
        if record.get("object_id", "-") != "-":
            identifiers.add(record["object_id"])
        if record.get("workflow", "-") != "-":
            workflows.add(record["workflow"])

    for event in parsed_coverage:
        role_category = event.get("role_category")
        workflow_category_value = event.get("workflow_category")
        if role_category not in ROLE_CATEGORIES:
            raise ValueError("a coverage record carries an unknown role category")
        if workflow_category_value not in REQUIRED_WORKFLOWS:
            raise ValueError("a coverage record carries an unknown workflow category")
        role_categories.add(role_category)
        workflow_categories.add(workflow_category_value)
        if event.get("workflow", "-") != "-":
            workflows.add(event["workflow"])

    denials_observed = len(parsed_records)
    unclassified = counts[UNCLASSIFIED]
    unresolved = max(int(unresolved_denials or 0), unclassified)

    evidence: dict[str, Any] = {
        "organization": organization,
        "organization_id": organization_id,
        "environment": environment,
        "deployed_commit": (
            provenance["commit"]
            if provenance is not None
            else build_identity.normalize_commit(deployed_commit)
        ),
        "deployed_commit_source": build_identity.SOURCE,
        "observation_start": observation_start,
        "observation_end": observation_end,
        "observed_first_event_at": (
            provenance["first"].isoformat() if provenance is not None else ""
        ),
        "observed_last_event_at": (
            provenance["last"].isoformat() if provenance is not None else ""
        ),
        "role_categories": sorted(role_categories),
        "workflow_categories": sorted(workflow_categories),
        "workflows_observed": sorted(workflows)[:50],
        "coverage_observations": len(parsed_coverage),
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
        "approval": approval,
    }
    problems = evidence_problems(evidence, trust_source=trust_source)
    runtime = (
        build_identity.deployed_commit()
        if runtime_commit is None
        else build_identity.normalize_commit(runtime_commit)
    )
    if not runtime:
        problems.insert(0, build_identity.UNDECLARED)
    elif provenance is not None and runtime != provenance["commit"]:
        problems.insert(0, build_identity.MISMATCH)
    evidence["rollout_ready"] = not problems
    evidence["problems"] = problems
    return evidence


def _require_same_organization(
    event: dict[str, Any], organization_id: str, kind: str
) -> None:
    """Refuse an unattributed or foreign record; never re-label or drop it."""
    value = event.get("organization_id")
    if not isinstance(value, str) or not _UUID_RE.match(value):
        raise ValueError(
            f"a {kind} carries no organization identifier; "
            "capture the observation per organization"
        )
    if value != organization_id:
        raise ValueError(f"a {kind} belongs to a different organization")


def evidence_digest(record: dict[str, Any]) -> str:
    """The SHA-256 of an evidence record's content, excluding stage and verdict."""
    body = {key: value for key, value in record.items() if key not in DIGEST_EXCLUDED}
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _missing_text(record: dict[str, Any], field: str) -> bool:
    value = record.get(field)
    return not isinstance(value, str) or not value.strip()


def evidence_problems(
    record: dict[str, Any], *, trust_source: Callable[[str], bool] | None = None
) -> list[str]:
    """Return every reason this evidence record is not rollout-ready.

    Never raises, so a saved record can be re-checked, and never empty: besides
    the stage rules (only an ``approved`` record whose approval verifies against
    a trust source can pass), the deployed build is unattested, and that blocker
    is derived from the record alone so neither a matching commit, an approval
    nor a trust callback can remove it.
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
            "observed_first_event_at",
            "observed_last_event_at",
            "coverage_observations",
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

    organization_id = record.get("organization_id")
    if isinstance(organization_id, str) and organization_id:
        if not _UUID_RE.match(organization_id):
            problems.append("organization_id must be the organization's UUID")

    status = record.get("record_status")
    if status not in RECORD_STATUSES:
        problems.append(
            "record_status must be template, populated, reviewed or approved"
        )
    elif status != APPROVED:
        problems.append("evidence has not been reviewed and approved")
    else:
        problems.extend(
            verify_approval(record, record.get("approval"), trust_source=trust_source)
        )

    commit = record.get("deployed_commit")
    if isinstance(commit, str) and commit and not _COMMIT_RE.match(commit):
        problems.append("deployed_commit must be a hexadecimal commit id")

    # The only source this code can produce is the deployment-declared one. A
    # record that claims a different source would be re-labelling declared
    # metadata as something stronger, which no attestation mechanism here can
    # support, so the claim is refused rather than trusted.
    source = record.get("deployed_commit_source")
    if isinstance(source, str) and source and source != build_identity.SOURCE:
        problems.append(
            "deployed_commit_source must be "
            f"{build_identity.SOURCE}; this project has no attested build "
            "identity to name"
        )

    # Independent of the runtime check, the stage and any approval: declared
    # metadata is not attestation, so no record is rollout-ready until a build
    # identity can be verified. Read from the record alone, so re-checking a
    # saved record reports it again.
    problems.append(build_identity.UNATTESTED)

    start = record.get("observation_start")
    end = record.get("observation_end")
    window: tuple[dt.datetime, dt.datetime] | None = None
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
                else:
                    window = (started, ended)

    # The observed event span is derived from the captured timestamps, so a
    # record can be checked against the window it claims without re-reading the
    # log. A record built from events must carry it, and it must lie inside the
    # declared window.
    first_event = record.get("observed_first_event_at")
    last_event = record.get("observed_last_event_at")
    if first_event or last_event:
        try:
            first_at = _iso_utc(first_event, "observed_first_event_at")
            last_at = _iso_utc(last_event, "observed_last_event_at")
        except ValueError as exc:
            problems.append(str(exc))
        else:
            if last_at < first_at:
                problems.append(
                    "observed_first_event_at must not be after observed_last_event_at"
                )
            if window is not None:
                try:
                    inside = first_at >= window[0] and last_at <= window[1]
                except TypeError:
                    problems.append(
                        "observed event timestamps must share a timezone style "
                        "with the observation window"
                    )
                else:
                    if not inside:
                        problems.append(
                            "the observed events must lie inside the declared "
                            "observation window"
                        )
    else:
        denials = record.get("denials_observed")
        observations = record.get("coverage_observations")
        captured = any(
            isinstance(value, int) and not isinstance(value, bool) and value > 0
            for value in (denials, observations)
        )
        if captured:
            problems.append(
                "observed_first_event_at and observed_last_event_at are required "
                "for a record built from captured events"
            )

    categories = record.get("role_categories")
    if isinstance(categories, list):
        missing = [
            category
            for category in REQUIRED_ROLE_CATEGORIES
            if category not in categories
        ]
        if missing:
            problems.append(
                "role_categories not observed: " + ", ".join(sorted(missing))
            )
    else:
        problems.append("role_categories must be a list")

    declared = record.get("workflow_categories")
    if isinstance(declared, list):
        missing = [
            workflow for workflow in REQUIRED_WORKFLOWS if workflow not in declared
        ]
        if missing:
            problems.append(
                "workflow_categories not observed: " + ", ".join(sorted(missing))
            )
    else:
        problems.append("workflow_categories must be a list")

    observations = record.get("coverage_observations")
    if (
        isinstance(observations, bool)
        or not isinstance(observations, int)
        or observations < 1
    ):
        problems.append("coverage_observations must be a positive integer")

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
        if unresolved > 0:
            problems.append("unresolved_denials must be zero")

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
    """Whether the record satisfies every §8.8 condition. Never raises.

    Always ``False`` in this project: attested build provenance does not exist
    yet, so :func:`evidence_problems` reports that blocker for every record.
    """
    return not evidence_problems(record)


__all__ = [
    "API_ENDPOINTS",
    "APPROVED",
    "CLASSIFICATIONS",
    "COVERAGE_FIELDS",
    "COVERAGE_PREFIX",
    "DASHBOARDS",
    "DETAIL_ACCESS",
    "EVIDENCE_FIELDS",
    "EXPECTED",
    "HTML_VIEWS",
    "INVALID_MEMBERSHIP_OR_SESSION",
    "LISTS",
    "MISSING_INTENDED_MEMBERSHIP",
    "NO_TRUST_SOURCE",
    "OTHER_ROLE_CATEGORY",
    "POPULATED",
    "RECORD_FIELDS",
    "RECORD_PREFIX",
    "RECORD_STATUSES",
    "REQUIRED_EVIDENCE_FIELDS",
    "REQUIRED_ROLE_CATEGORIES",
    "REQUIRED_WORKFLOWS",
    "RESOLVER_OR_INTEGRATION_DEFECT",
    "REVIEWED",
    "ROLE_CATEGORIES",
    "SEARCH",
    "TEMPLATE",
    "UNCLASSIFIED",
    "build_evidence",
    "classify_denial",
    "evidence_digest",
    "evidence_problems",
    "is_rollout_ready",
    "organization_role_category",
    "parse_coverage",
    "parse_record",
    "record_shadow_coverage",
    "role_category_for_scope",
    "workflow_category",
    "workflow_name",
]
