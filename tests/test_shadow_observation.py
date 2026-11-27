"""Phase 6 — Shadow Mode classification, coverage and evidence (§8.8).

These tests exercise the read-only half of the observation workflow: the class
attached to a denial (including revoked memberships), the safe coverage line the
gate writes, and the evidence record a reviewer approves. Shadow Mode itself is
covered in ``test_shadow_mode.py``; nothing here enables enforcement or writes
authorization data.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.access.approval import NO_TRUST_SOURCE, verify_approval
from apps.access.build_identity import MISMATCH, SOURCE, UNATTESTED, UNDECLARED
from apps.access.integration import decision
from apps.access.management.commands.report_shadow_evidence import Command
from apps.access.observation import (
    API_ENDPOINTS,
    APPROVED,
    DASHBOARDS,
    DETAIL_ACCESS,
    EXPECTED,
    HTML_VIEWS,
    INVALID_MEMBERSHIP_OR_SESSION,
    LISTS,
    MISSING_INTENDED_MEMBERSHIP,
    POPULATED,
    REQUIRED_EVIDENCE_FIELDS,
    REQUIRED_ROLE_CATEGORIES,
    REQUIRED_WORKFLOWS,
    RESOLVER_OR_INTEGRATION_DEFECT,
    REVIEWED,
    SEARCH,
    TEMPLATE,
    UNCLASSIFIED,
    build_evidence,
    classify_denial,
    evidence_digest,
    evidence_problems,
    is_rollout_ready,
    parse_coverage,
    parse_record,
)
from apps.organizations.models import Membership
from apps.organizations.session import AUTHORIZATION_VERSIONS_KEY
from apps.projects.models import ProjectMembership
from apps.teams.models import TeamMembership

from .factories import (
    add_member,
    add_project_member,
    add_team_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)

ORGANIZATION_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ORGANIZATION_ID = "44444444-4444-4444-4444-444444444444"
COMMIT = "5da5720455125ea52f2519145f8bb1df12e3fca1"
OTHER_COMMIT = "a" * 40
OBSERVED_AT = "2026-11-23T09:00:00+00:00"

WORKFLOW_NAMES = {
    HTML_VIEWS: "organizations:detail",
    API_ENDPOINTS: "api-v1:task-list",
    DETAIL_ACCESS: "tasks:detail",
    LISTS: "tasks:list",
    SEARCH: "tasks:list",
    DASHBOARDS: "dashboard:index",
}


def shadow_line(
    *,
    code: str = "task.view",
    legacy: str = "allow",
    new: str = "deny",
    user_id: str = "22222222-2222-2222-2222-222222222222",
    organization_id: str = ORGANIZATION_ID,
    object_id: str = "33333333-3333-3333-3333-333333333333",
    legacy_rule: str = "member",
    workflow: str = "tasks:detail",
    classification: str = MISSING_INTENDED_MEMBERSHIP,
    deployed_commit: str = COMMIT,
    observed_at: str = OBSERVED_AT,
) -> str:
    return (
        f"authorization_shadow code={code} legacy={legacy} new={new} "
        f"user_id={user_id} organization_id={organization_id} "
        f"object_id={object_id} legacy_rule={legacy_rule} workflow={workflow} "
        f"classification={classification} deployed_commit={deployed_commit} "
        f"observed_at={observed_at}"
    )


def coverage_line(
    *,
    organization_id: str = ORGANIZATION_ID,
    role_category: str = "member",
    workflow_category: str = DETAIL_ACCESS,
    workflow: str = "tasks:detail",
    deployed_commit: str = COMMIT,
    observed_at: str = OBSERVED_AT,
) -> str:
    return (
        f"authorization_shadow_coverage organization_id={organization_id} "
        f"role_category={role_category} workflow_category={workflow_category} "
        f"workflow={workflow} deployed_commit={deployed_commit} "
        f"observed_at={observed_at}"
    )


def full_coverage(organization_id: str = ORGANIZATION_ID) -> list[dict[str, str]]:
    """Every required role and workflow, each observed at least once."""
    events = [
        parse_coverage(
            coverage_line(
                organization_id=organization_id,
                role_category=role,
                workflow_category=HTML_VIEWS,
                workflow=WORKFLOW_NAMES[HTML_VIEWS],
            )
        )
        for role in REQUIRED_ROLE_CATEGORIES
    ]
    events.extend(
        parse_coverage(
            coverage_line(
                organization_id=organization_id,
                role_category="member",
                workflow_category=workflow,
                workflow=WORKFLOW_NAMES[workflow],
            )
        )
        for workflow in REQUIRED_WORKFLOWS
    )
    return events


def evidence_kwargs(**overrides):
    arguments = {
        "organization": "acme",
        "organization_id": ORGANIZATION_ID,
        "environment": "staging",
        "deployed_commit": COMMIT,
        "observation_start": "2026-11-23T08:00:00+00:00",
        "observation_end": "2026-11-24T08:00:00+00:00",
        "coverage": full_coverage(),
        "records": [parse_record(shadow_line())],
        "reviewer": "Release owner",
        "review_date": "2026-11-24",
        "access_control_mode": "shadow",
        "record_status": POPULATED,
    }
    arguments.update(overrides)
    return arguments


def approval_for(record, **overrides):
    approval = {
        "organization_id": ORGANIZATION_ID,
        "deployed_commit": COMMIT,
        "evidence_sha256": evidence_digest(record),
        "reviewer": "Release owner",
        "review_date": "2026-11-24",
    }
    approval.update(overrides)
    return approval


@override_settings(ACCESS_CONTROL_MODE="shadow", EXTERNAL_MEMBERSHIP_ROLLOUT="disabled")
class DenialClassificationTests(TestCase):
    def setUp(self):
        self.owner = make_user("observation-owner@example.com")
        self.member = make_user("observation-member@example.com")
        self.contributor = make_user("observation-contributor@example.com")
        self.external = make_user("observation-external@example.com")
        self.organization = make_org("Observation", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        Membership.objects.create(
            organization=self.organization,
            user=self.external,
            membership_type="external",
            organization_role=None,
            legacy_role=None,
        )
        self.project = make_project(self.organization, self.owner)
        self.other_project = make_project(
            self.organization, self.owner, name="Other project"
        )
        self.team = make_team(
            self.organization, name="Observation team", creator=self.owner
        )
        connect_team(self.project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        self.other_task = make_task(self.organization, self.other_project, self.owner)
        self.assignment = add_project_member(
            self.project, self.contributor, role="project_contributor"
        )

    def request_for(self, user, *, session_version: int = 0):
        membership = Membership.objects.get(organization=self.organization, user=user)
        return SimpleNamespace(
            user=user,
            organization=self.organization,
            membership=membership,
            session={
                AUTHORIZATION_VERSIONS_KEY: {str(self.organization.pk): session_version}
            },
        )

    def test_a_denial_legacy_also_made_is_expected(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "organization.manage_members",
                legacy_allowed=False,
            ),
            EXPECTED,
        )

    def test_missing_project_admission_is_missing_intended_membership(self):
        request = self.request_for(self.member)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            allowed = decision(
                request, "task.view", project=self.project, legacy="member"
            )
        # The legacy answer is still what the user sees.
        self.assertTrue(allowed)
        self.assertIn(f"classification={MISSING_INTENDED_MEMBERSHIP}", logs.output[0])

    def test_an_absent_project_membership_is_missing(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "task.view",
                legacy_allowed=True,
                project=self.project,
            ),
            MISSING_INTENDED_MEMBERSHIP,
        )

    def test_a_revoked_project_membership_is_invalid_state(self):
        self.assignment.is_active = False
        self.assignment.save(update_fields=["is_active"])
        self.assertEqual(
            classify_denial(
                self.request_for(self.contributor),
                "task.view",
                legacy_allowed=True,
                project=self.project,
            ),
            INVALID_MEMBERSHIP_OR_SESSION,
        )

    def test_an_absent_team_membership_is_missing(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "team.view",
                legacy_allowed=True,
                team=self.team,
            ),
            MISSING_INTENDED_MEMBERSHIP,
        )

    def test_a_revoked_team_membership_is_invalid_state(self):
        assignment = add_team_member(self.team, self.member, role="team_member")
        assignment.is_active = False
        assignment.save(update_fields=["is_active"])
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "team.view",
                legacy_allowed=True,
                team=self.team,
            ),
            INVALID_MEMBERSHIP_OR_SESSION,
        )

    def test_a_revoked_organization_membership_is_invalid_state(self):
        membership = Membership.objects.get(
            organization=self.organization, user=self.member
        )
        membership.is_active = False
        membership.save(update_fields=["is_active"])
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "task.view",
                legacy_allowed=True,
                project=self.project,
            ),
            INVALID_MEMBERSHIP_OR_SESSION,
        )

    def test_a_stale_authorization_version_is_invalid_state(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.contributor, session_version=99),
                "task.view",
                legacy_allowed=True,
                project=self.project,
            ),
            INVALID_MEMBERSHIP_OR_SESSION,
        )

    def test_an_external_membership_never_reaches_a_team(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.external),
                "team.view",
                legacy_allowed=True,
                team=self.team,
            ),
            EXPECTED,
        )

    def test_an_internal_only_code_is_expected_for_an_external_membership(self):
        self.assertEqual(
            classify_denial(
                self.request_for(self.external),
                "organization.manage_members",
                legacy_allowed=True,
            ),
            EXPECTED,
        )

    def test_a_foreign_project_is_a_defect(self):
        other_owner = make_user("observation-other-owner@example.com")
        other_organization = make_org("Other tenant", other_owner)
        foreign_project = make_project(other_organization, other_owner)
        self.assertEqual(
            classify_denial(
                self.request_for(self.member),
                "task.view",
                legacy_allowed=True,
                project=foreign_project,
            ),
            RESOLVER_OR_INTEGRATION_DEFECT,
        )

    def test_a_mismatched_scope_argument_is_a_defect(self):
        request = self.request_for(self.contributor)
        self.assertEqual(
            classify_denial(
                request,
                "task.view",
                legacy_allowed=True,
                project=self.project,
                team=self.team,
            ),
            RESOLVER_OR_INTEGRATION_DEFECT,
        )
        self.assertEqual(
            classify_denial(
                request,
                "team.view",
                legacy_allowed=True,
                project=self.project,
                team=self.team,
            ),
            RESOLVER_OR_INTEGRATION_DEFECT,
        )

    def test_a_role_without_the_permission_is_expected(self):
        request = self.request_for(self.contributor)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            allowed = decision(
                request, "task.delete", project=self.project, legacy="admin"
            )
        self.assertFalse(allowed)
        self.assertIn(f"classification={EXPECTED}", logs.output[0])

    def test_a_resolver_inconsistency_is_a_defect(self):
        request = self.request_for(self.contributor)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            decision(
                request,
                "task.view",
                project=self.project,
                obj=self.other_task,
                legacy="member",
            )
        self.assertIn(
            f"classification={RESOLVER_OR_INTEGRATION_DEFECT}", logs.output[0]
        )

    def test_an_unknown_code_is_a_defect(self):
        request = self.request_for(self.contributor)
        self.assertEqual(
            classify_denial(
                request,
                "project.not_a_code",
                legacy_allowed=True,
                project=self.project,
            ),
            RESOLVER_OR_INTEGRATION_DEFECT,
        )

    def test_a_classification_failure_is_unclassified(self):
        with mock.patch(
            "apps.organizations.permissions.permissions_for",
            side_effect=RuntimeError("boom"),
        ):
            self.assertEqual(
                classify_denial(
                    self.request_for(self.contributor),
                    "task.view",
                    legacy_allowed=True,
                    project=self.project,
                ),
                UNCLASSIFIED,
            )

    def test_a_failing_classifier_never_breaks_the_request(self):
        with mock.patch(
            "apps.access.observation.classify_denial",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
                allowed = decision(
                    self.request_for(self.member),
                    "task.view",
                    project=self.project,
                    legacy="member",
                )
        self.assertTrue(allowed)
        self.assertIn(f"classification={UNCLASSIFIED}", logs.output[0])

    def test_the_log_names_the_workflow(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        self.assertIn("workflow=tasks:detail", logs.output[0])

    def test_the_record_contains_no_object_content(self):
        request = self.request_for(self.member)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            decision(request, "task.view", project=self.project, legacy="member")
        joined = "\n".join(logs.output)
        self.assertNotIn(self.task.title, joined)
        self.assertNotIn(self.member.email, joined)


@override_settings(ACCESS_CONTROL_MODE="shadow")
class CoverageObservationTests(TestCase):
    def setUp(self):
        self.owner = make_user("coverage-owner@example.com")
        self.member = make_user("coverage-member@example.com")
        self.contributor = make_user("coverage-contributor@example.com")
        self.organization = make_org("Coverage", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(self.organization, self.owner)
        self.team = make_team(
            self.organization, name="Coverage team", creator=self.owner
        )
        connect_team(self.project, self.team)
        self.task = make_task(
            self.organization, self.project, self.owner, title="Confidential title"
        )
        add_project_member(self.project, self.contributor, role="project_contributor")

    def test_a_list_request_records_workflow_and_organization_role(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("tasks:list"))
        coverage = [
            line for line in logs.output if "authorization_shadow_coverage" in line
        ]
        self.assertTrue(coverage)
        self.assertIn(str(self.organization.pk), coverage[0])
        self.assertIn("role_category=member", coverage[0])
        self.assertIn(f"workflow_category={LISTS}", coverage[0])

    def test_a_project_detail_request_records_the_assignment_role(self):
        self.client.force_login(self.contributor)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        joined = "\n".join(logs.output)
        self.assertIn("role_category=project_contributor", joined)
        self.assertIn(f"workflow_category={DETAIL_ACCESS}", joined)

    def test_a_search_request_is_the_search_workflow(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("tasks:list"), {"q": "design"})
        joined = "\n".join(logs.output)
        self.assertIn(f"workflow_category={SEARCH}", joined)
        # The query text is never recorded.
        self.assertNotIn("design", joined)

    def test_an_api_request_is_the_api_workflow(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("api-v1:task-list", args=[self.organization.slug]))
        joined = "\n".join(logs.output)
        self.assertIn(f"workflow_category={API_ENDPOINTS}", joined)

    def test_coverage_is_not_written_outside_shadow(self):
        self.client.force_login(self.member)
        for mode in ("legacy", "enforce"):
            with self.settings(ACCESS_CONTROL_MODE=mode):
                with self.assertNoLogs("apps.access.shadow", level="INFO"):
                    self.client.get(reverse("tasks:list"))

    def test_coverage_is_deduplicated_per_process(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("tasks:list"))
            self.client.get(reverse("tasks:list"))
        coverage = [
            line for line in logs.output if "authorization_shadow_coverage" in line
        ]
        self.assertEqual(len(coverage), 1)

    def test_coverage_records_no_content(self):
        self.client.force_login(self.member)
        with self.assertLogs("apps.access.shadow", level="INFO") as logs:
            self.client.get(reverse("tasks:detail", args=[self.task.pk]))
        joined = "\n".join(logs.output)
        self.assertNotIn("Confidential title", joined)
        self.assertNotIn(self.member.email, joined)
        self.assertNotIn("coverage-member", joined)


class RecordParsingTests(SimpleTestCase):
    def test_a_shadow_line_parses(self):
        record = parse_record(shadow_line())
        self.assertEqual(record["code"], "task.view")
        self.assertEqual(record["workflow"], "tasks:detail")
        self.assertEqual(record["classification"], MISSING_INTENDED_MEMBERSHIP)

    def test_other_log_lines_are_ignored(self):
        self.assertIsNone(parse_record("INFO request finished in 12ms"))

    def test_a_coverage_line_is_not_a_denial_record(self):
        self.assertIsNone(parse_record(coverage_line()))

    def test_a_denial_line_is_not_a_coverage_record(self):
        self.assertIsNone(parse_coverage(shadow_line()))

    def test_a_coverage_line_parses(self):
        event = parse_coverage(coverage_line())
        self.assertEqual(event["organization_id"], ORGANIZATION_ID)
        self.assertEqual(event["role_category"], "member")
        self.assertEqual(event["workflow_category"], DETAIL_ACCESS)

    def test_a_coverage_line_with_content_is_refused_without_echoing_it(self):
        line = coverage_line() + " title=Confidential"
        with self.assertRaises(ValueError) as caught:
            parse_coverage(line)
        self.assertIn("title", str(caught.exception))
        self.assertNotIn("Confidential", str(caught.exception))

    def test_an_unknown_role_category_is_refused(self):
        with self.assertRaises(ValueError):
            parse_coverage(coverage_line(role_category="superuser"))

    def test_an_unknown_workflow_category_is_refused(self):
        with self.assertRaises(ValueError):
            parse_coverage(coverage_line(workflow_category="everything"))

    def test_a_coverage_line_without_an_organization_is_refused(self):
        with self.assertRaises(ValueError):
            parse_coverage(coverage_line(organization_id="-"))

    def test_an_unknown_field_is_refused_without_echoing_its_value(self):
        line = shadow_line() + " title=Confidential"
        with self.assertRaises(ValueError) as caught:
            parse_record(line)
        self.assertIn("title", str(caught.exception))
        self.assertNotIn("Confidential", str(caught.exception))

    def test_a_missing_classification_is_refused(self):
        line = shadow_line().replace(
            f" classification={MISSING_INTENDED_MEMBERSHIP}", ""
        )
        with self.assertRaises(ValueError):
            parse_record(line)

    def test_an_unknown_classification_is_refused(self):
        with self.assertRaises(ValueError):
            parse_record(shadow_line(classification="looks_fine"))

    def test_a_non_denial_record_is_refused(self):
        with self.assertRaises(ValueError):
            parse_record(shadow_line(new="allow"))

    def test_a_malformed_workflow_is_refused(self):
        with self.assertRaises(ValueError):
            parse_record(shadow_line(workflow="tasks detail"))


@override_settings(DEPLOYED_COMMIT=COMMIT)
class EvidenceRecordTests(SimpleTestCase):
    def test_evidence_carries_every_mandatory_field(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertTrue(set(REQUIRED_EVIDENCE_FIELDS) <= set(evidence))
        self.assertEqual(evidence["organization"], "acme")
        self.assertEqual(evidence["organization_id"], ORGANIZATION_ID)
        self.assertEqual(evidence["denials_observed"], 1)
        self.assertEqual(evidence["unclassified_denials"], 0)
        self.assertEqual(evidence["coverage_observations"], len(full_coverage()))

    def test_coverage_is_derived_from_the_captured_events(self):
        evidence = build_evidence(
            **evidence_kwargs(
                coverage=[parse_coverage(coverage_line())],
            )
        )
        self.assertEqual(evidence["role_categories"], ["member"])
        self.assertEqual(evidence["workflow_categories"], [DETAIL_ACCESS])

    def test_an_empty_coverage_log_cannot_be_ready(self):
        evidence = build_evidence(**evidence_kwargs(coverage=[]))
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(
            "coverage_observations must be a positive integer", evidence["problems"]
        )
        self.assertTrue(
            any("role_categories not observed" in p for p in evidence["problems"])
        )
        self.assertTrue(
            any("workflow_categories not observed" in p for p in evidence["problems"])
        )

    def test_one_observed_workflow_cannot_satisfy_every_workflow(self):
        evidence = build_evidence(
            **evidence_kwargs(
                coverage=[
                    parse_coverage(
                        coverage_line(
                            role_category=role,
                            workflow_category=DETAIL_ACCESS,
                            workflow="tasks:detail",
                        )
                    )
                    for role in REQUIRED_ROLE_CATEGORIES
                ]
            )
        )
        self.assertFalse(evidence["rollout_ready"])
        problem = next(
            p for p in evidence["problems"] if "workflow_categories not observed" in p
        )
        for workflow in (API_ENDPOINTS, DASHBOARDS, HTML_VIEWS, LISTS, SEARCH):
            self.assertIn(workflow, problem)
        self.assertNotIn(DETAIL_ACCESS, problem)

    def test_an_unobserved_role_category_stays_uncovered(self):
        coverage = [
            event for event in full_coverage() if event["role_category"] != "external"
        ]
        evidence = build_evidence(**evidence_kwargs(coverage=coverage))
        self.assertNotIn("external", evidence["role_categories"])
        self.assertFalse(evidence["rollout_ready"])
        self.assertTrue(any("external" in p for p in evidence["problems"]))

    def test_a_populated_record_is_not_ready_until_approved(self):
        evidence = build_evidence(**evidence_kwargs(record_status=POPULATED))
        self.assertEqual(evidence["record_status"], POPULATED)
        self.assertFalse(evidence["rollout_ready"])
        self.assertEqual(
            evidence["problems"],
            ["evidence has not been reviewed and approved", UNATTESTED],
        )

    def test_a_reviewed_record_is_not_approved(self):
        evidence = build_evidence(**evidence_kwargs(record_status=REVIEWED))
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(
            "evidence has not been reviewed and approved", evidence["problems"]
        )

    def test_a_template_is_never_ready(self):
        evidence = build_evidence(
            **evidence_kwargs(
                record_status=TEMPLATE,
                coverage=[],
                records=[],
                environment="",
                deployed_commit="",
                observation_start="",
                observation_end="",
                reviewer="",
                review_date="",
            )
        )
        self.assertEqual(evidence["record_status"], TEMPLATE)
        self.assertFalse(evidence["rollout_ready"])
        self.assertGreater(len(evidence["problems"]), 0)

    def test_the_project_has_no_verifiable_approval_source(self):
        base = build_evidence(**evidence_kwargs())
        approval = approval_for(base)
        evidence = build_evidence(
            **evidence_kwargs(record_status=APPROVED, approval=approval)
        )
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(NO_TRUST_SOURCE, evidence["problems"])

    def test_a_trusted_approval_cannot_clear_the_unattested_build_blocker(self):
        base = build_evidence(**evidence_kwargs())
        approval = approval_for(base)
        evidence = build_evidence(
            **evidence_kwargs(record_status=APPROVED, approval=approval),
            trust_source=lambda reviewer: reviewer == "Release owner",
        )
        # The approval itself verifies; the unattested build is the only reason
        # the record is still not rollout-ready.
        self.assertEqual(
            verify_approval(
                evidence,
                approval,
                trust_source=lambda reviewer: reviewer == "Release owner",
            ),
            [],
        )
        self.assertEqual(evidence["problems"], [UNATTESTED])
        self.assertFalse(evidence["rollout_ready"])

    def test_an_unclassified_denial_blocks_readiness(self):
        evidence = build_evidence(
            **evidence_kwargs(
                records=[parse_record(shadow_line(classification=UNCLASSIFIED))]
            )
        )
        self.assertFalse(evidence["rollout_ready"])
        self.assertEqual(evidence["denial_counts"][UNCLASSIFIED], 1)
        self.assertEqual(evidence["unclassified_denials"], 1)
        self.assertGreaterEqual(evidence["unresolved_denials"], 1)
        self.assertTrue(
            any("unclassified" in problem for problem in evidence["problems"])
        )

    def test_an_unresolved_denial_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(unresolved_denials=1))
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn("unresolved_denials must be zero", evidence["problems"])

    def test_a_malformed_requested_commit_is_refused(self):
        with self.assertRaises(ValueError):
            build_evidence(**evidence_kwargs(deployed_commit="HEAD"))

    def test_a_missing_reviewer_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(reviewer="   "))
        self.assertFalse(evidence["rollout_ready"])

    def test_evidence_from_a_non_shadow_run_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(access_control_mode="enforce"))
        self.assertFalse(evidence["rollout_ready"])
        self.assertTrue(any("shadow" in problem for problem in evidence["problems"]))

    def test_a_missing_organization_identity_is_refused(self):
        for value in ("", "-", "acme", None):
            with self.assertRaises(ValueError):
                build_evidence(**evidence_kwargs(organization_id=value))

    def test_a_record_without_an_organization_is_refused(self):
        record = parse_record(shadow_line(organization_id="-"))
        with self.assertRaises(ValueError) as caught:
            build_evidence(**evidence_kwargs(records=[record]))
        self.assertIn("no organization identifier", str(caught.exception))

    def test_a_single_foreign_record_is_refused(self):
        record = parse_record(shadow_line(organization_id=OTHER_ORGANIZATION_ID))
        with self.assertRaises(ValueError) as caught:
            build_evidence(**evidence_kwargs(records=[record]))
        self.assertIn("different organization", str(caught.exception))

    def test_mixed_organization_records_are_refused(self):
        records = [
            parse_record(shadow_line()),
            parse_record(shadow_line(organization_id=OTHER_ORGANIZATION_ID)),
        ]
        with self.assertRaises(ValueError):
            build_evidence(**evidence_kwargs(records=records))

    def test_a_log_cannot_be_relabelled_as_another_organization(self):
        records = [parse_record(shadow_line(organization_id=OTHER_ORGANIZATION_ID))]
        with self.assertRaises(ValueError):
            build_evidence(
                **evidence_kwargs(
                    organization="acme",
                    organization_id=ORGANIZATION_ID,
                    records=records,
                )
            )

    def test_foreign_coverage_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            build_evidence(
                **evidence_kwargs(
                    coverage=full_coverage(OTHER_ORGANIZATION_ID),
                )
            )
        self.assertIn("different organization", str(caught.exception))

    def test_evidence_carries_identifiers_only(self):
        evidence = build_evidence(**evidence_kwargs())
        payload = json.dumps(evidence)
        self.assertNotIn("Confidential", payload)
        self.assertNotIn("title", evidence)
        self.assertEqual(evidence["safe_denial_codes"], ["task.view"])

    def test_a_saved_record_can_be_rechecked(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertEqual(evidence_problems(evidence), evidence["problems"])


@override_settings(DEPLOYED_COMMIT=COMMIT)
class ApprovalTests(SimpleTestCase):
    def setUp(self):
        self.record = build_evidence(**evidence_kwargs())

    def test_a_verified_approval_is_accepted(self):
        approval = approval_for(self.record)
        problems = verify_approval(
            self.record, approval, trust_source=lambda reviewer: True
        )
        self.assertEqual(problems, [])

    def test_a_reviewer_name_alone_is_not_an_approval(self):
        problems = verify_approval(self.record, None)
        self.assertIn("release-owner approval is not recorded", problems)
        self.assertIn(NO_TRUST_SOURCE, problems)

    def test_a_plain_reviewer_identity_is_not_a_trust_source(self):
        approval = approval_for(self.record)
        problems = verify_approval(self.record, approval)
        self.assertIn(NO_TRUST_SOURCE, problems)

    def test_an_untrusted_reviewer_is_refused(self):
        approval = approval_for(self.record)
        problems = verify_approval(
            self.record, approval, trust_source=lambda reviewer: False
        )
        self.assertIn("reviewer is not an authorized release owner", problems)

    def test_an_approval_does_not_match_another_commit(self):
        approval = approval_for(self.record, deployed_commit="a" * 40)
        record = dict(self.record, deployed_commit="b" * 40)
        problems = verify_approval(record, approval, trust_source=lambda r: True)
        self.assertIn("approval.deployed_commit does not match the evidence", problems)

    def test_an_approval_does_not_match_edited_evidence(self):
        approval = approval_for(self.record)
        edited = dict(self.record, environment="production")
        problems = verify_approval(edited, approval, trust_source=lambda r: True)
        self.assertIn(
            "approval.evidence_sha256 does not match the evidence content", problems
        )

    def test_an_approval_for_another_organization_is_refused(self):
        approval = approval_for(self.record, organization_id=OTHER_ORGANIZATION_ID)
        problems = verify_approval(self.record, approval, trust_source=lambda r: True)
        self.assertIn("approval.organization_id does not match the evidence", problems)


@override_settings(ACCESS_CONTROL_MODE="shadow", DEPLOYED_COMMIT=COMMIT)
class EvidenceCommandTests(TestCase):
    def setUp(self):
        self.owner = make_user("evidence-owner@example.com")
        self.organization = make_org("Acme", self.owner)
        self.organization_id = str(self.organization.pk)
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.records_path = os.path.join(self.directory, "shadow.log")
        self.write_records([shadow_line(organization_id=self.organization_id)])

    def write_records(self, lines):
        with open(self.records_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    def command_args(self, **overrides):
        arguments = {
            "organization_id": self.organization_id,
            "environment": "staging",
            "deployed_commit": COMMIT,
            "observation_start": "2026-11-23T08:00:00+00:00",
            "observation_end": "2026-11-24T08:00:00+00:00",
            "records": self.records_path,
            "reviewer": "Release owner",
            "review_date": "2026-11-24",
        }
        arguments.update(overrides)
        return arguments

    def coverage_lines(self):
        return [
            coverage_line(
                organization_id=self.organization_id,
                role_category=role,
                workflow_category=HTML_VIEWS,
                workflow=WORKFLOW_NAMES[HTML_VIEWS],
            )
            for role in REQUIRED_ROLE_CATEGORIES
        ] + [
            coverage_line(
                organization_id=self.organization_id,
                role_category="member",
                workflow_category=workflow,
                workflow=WORKFLOW_NAMES[workflow],
            )
            for workflow in REQUIRED_WORKFLOWS
        ]

    def test_the_command_resolves_the_organization_identity(self):
        output = io.StringIO()
        call_command("report_shadow_evidence", **self.command_args(), stdout=output)
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["organization_id"], self.organization_id)
        self.assertEqual(evidence["organization"], "acme")
        self.assertEqual(evidence["record_status"], POPULATED)

    def test_an_unknown_organization_id_is_refused(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                **self.command_args(organization_id=OTHER_ORGANIZATION_ID),
                stdout=io.StringIO(),
            )

    def test_a_label_is_not_an_organization_identity(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                **self.command_args(organization_id="acme"),
                stdout=io.StringIO(),
            )

    def test_the_command_has_no_option_to_declare_coverage(self):
        parser = Command().create_parser("manage.py", "report_shadow_evidence")
        options = {
            option for action in parser._actions for option in action.option_strings
        }
        self.assertIn("--organization-id", options)
        self.assertNotIn("--organization", options)
        self.assertNotIn("--roles", options)
        self.assertNotIn("--workflows", options)
        self.assertNotIn("--approve", options)

    def test_coverage_comes_from_the_log(self):
        self.write_records(
            [
                shadow_line(organization_id=self.organization_id),
                coverage_line(organization_id=self.organization_id),
            ]
        )
        output = io.StringIO()
        call_command("report_shadow_evidence", **self.command_args(), stdout=output)
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["role_categories"], ["member"])
        self.assertEqual(evidence["workflow_categories"], [DETAIL_ACCESS])
        self.assertFalse(evidence["rollout_ready"])

    def test_a_foreign_record_cannot_be_relabelled(self):
        self.write_records([shadow_line(organization_id=OTHER_ORGANIZATION_ID)])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("different organization", str(caught.exception))

    def test_a_record_without_an_organization_is_refused(self):
        self.write_records([shadow_line(organization_id="-")])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("no organization identifier", str(caught.exception))

    def test_foreign_coverage_is_refused(self):
        self.write_records([coverage_line(organization_id=OTHER_ORGANIZATION_ID)])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("different organization", str(caught.exception))

    def test_a_reviewer_name_cannot_self_approve(self):
        self.write_records(
            [
                shadow_line(organization_id=self.organization_id),
                *self.coverage_lines(),
            ]
        )
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(review=True),
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], REVIEWED)
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(
            "evidence has not been reviewed and approved", evidence["problems"]
        )

    def test_an_approval_document_still_needs_a_trust_source(self):
        base_path = os.path.join(self.directory, "base.json")
        call_command(
            "report_shadow_evidence",
            **self.command_args(output=base_path),
            stdout=io.StringIO(),
        )
        with open(base_path, encoding="utf-8") as handle:
            base = json.load(handle)
        approval_path = os.path.join(self.directory, "approval.json")
        with open(approval_path, "w", encoding="utf-8") as handle:
            json.dump(approval_for(base), handle)
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(approval=approval_path),
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], APPROVED)
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(NO_TRUST_SOURCE, evidence["problems"])

    def test_a_missing_approval_document_is_refused(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                **self.command_args(
                    approval=os.path.join(self.directory, "absent.json")
                ),
                stdout=io.StringIO(),
            )

    def test_a_malformed_approval_document_is_refused(self):
        approval_path = os.path.join(self.directory, "approval.json")
        with open(approval_path, "w", encoding="utf-8") as handle:
            handle.write("[]")
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                **self.command_args(approval=approval_path),
                stdout=io.StringIO(),
            )

    def test_the_command_refuses_to_run_outside_shadow(self):
        for mode in ("legacy", "enforce"):
            with self.settings(ACCESS_CONTROL_MODE=mode):
                with self.assertRaises(CommandError) as caught:
                    call_command(
                        "report_shadow_evidence",
                        **self.command_args(),
                        stdout=io.StringIO(),
                    )
                self.assertIn("shadow", str(caught.exception))
                # The command reads the mode and never writes it.
                from django.conf import settings

                self.assertEqual(settings.ACCESS_CONTROL_MODE, mode)

    def test_unclassified_evidence_cannot_be_required_ready(self):
        self.write_records(
            [
                shadow_line(
                    organization_id=self.organization_id, classification=UNCLASSIFIED
                ),
                *self.coverage_lines(),
            ]
        )
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence",
                **self.command_args(),
                require_ready=True,
                stdout=io.StringIO(),
            )
        self.assertIn("not rollout-ready", str(caught.exception))

    def test_the_command_refuses_a_template_with_observation_input(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                organization_id=self.organization_id,
                template=True,
                records=self.records_path,
                stdout=io.StringIO(),
            )

    def test_a_template_carries_the_verified_organization(self):
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            organization_id=self.organization_id,
            template=True,
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], TEMPLATE)
        self.assertEqual(evidence["organization_id"], self.organization_id)
        self.assertEqual(evidence["organization"], "acme")
        self.assertFalse(evidence["rollout_ready"])

    def test_the_command_writes_a_reviewable_file(self):
        target = os.path.join(self.directory, "evidence.json")
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(),
            output=target,
            stdout=output,
        )
        self.assertIn("record_status=populated", output.getvalue())
        self.assertIn("rollout_ready=false", output.getvalue())
        with open(target, encoding="utf-8") as handle:
            evidence = json.load(handle)
        self.assertEqual(evidence["reviewer"], "Release owner")
        self.assertEqual(evidence["organization_id"], self.organization_id)

    def test_a_complete_approved_record_is_still_blocked_by_unattested_build(self):
        self.write_records(
            [
                shadow_line(organization_id=self.organization_id),
                *self.coverage_lines(),
            ]
        )
        base_path = os.path.join(self.directory, "base.json")
        call_command(
            "report_shadow_evidence",
            **self.command_args(output=base_path),
            stdout=io.StringIO(),
        )
        with open(base_path, encoding="utf-8") as handle:
            base = json.load(handle)
        approval_path = os.path.join(self.directory, "approval.json")
        with open(approval_path, "w", encoding="utf-8") as handle:
            json.dump(approval_for(base), handle)
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(approval=approval_path),
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], APPROVED)
        self.assertIn(UNATTESTED, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence",
                **self.command_args(approval=approval_path, require_ready=True),
                stdout=io.StringIO(),
            )
        self.assertIn("not attested", str(caught.exception))

    def test_the_command_never_writes_memberships_or_roles(self):
        before = (
            Membership.objects.count(),
            ProjectMembership.objects.count(),
            TeamMembership.objects.count(),
        )
        call_command(
            "report_shadow_evidence",
            **self.command_args(),
            stdout=io.StringIO(),
        )
        self.assertEqual(
            (
                Membership.objects.count(),
                ProjectMembership.objects.count(),
                TeamMembership.objects.count(),
            ),
            before,
        )

    def test_a_log_from_another_commit_cannot_be_labelled(self):
        self.write_records(
            [
                shadow_line(
                    organization_id=self.organization_id,
                    deployed_commit=OTHER_COMMIT,
                )
            ]
        )
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("does not match the commit recorded", str(caught.exception))

    def test_an_old_format_log_line_is_refused(self):
        line = shadow_line(organization_id=self.organization_id).replace(
            f" deployed_commit={COMMIT} observed_at={OBSERVED_AT}", ""
        )
        self.write_records([line])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("deployed_commit", str(caught.exception))
        self.assertIn("observed_at", str(caught.exception))

    def test_an_event_outside_the_window_is_refused(self):
        self.write_records(
            [
                shadow_line(
                    organization_id=self.organization_id,
                    observed_at="2026-11-25T09:00:00+00:00",
                )
            ]
        )
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence", **self.command_args(), stdout=io.StringIO()
            )
        self.assertIn("observation window", str(caught.exception))

    def test_the_record_carries_the_observed_build_and_window(self):
        self.write_records(
            [
                shadow_line(organization_id=self.organization_id),
                coverage_line(organization_id=self.organization_id),
            ]
        )
        output = io.StringIO()
        call_command("report_shadow_evidence", **self.command_args(), stdout=output)
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["deployed_commit"], COMMIT)
        self.assertEqual(evidence["deployed_commit_source"], SOURCE)
        self.assertEqual(evidence["observed_first_event_at"], OBSERVED_AT)
        self.assertEqual(evidence["observed_last_event_at"], OBSERVED_AT)


class ProvenanceParsingTests(SimpleTestCase):
    def test_a_denial_record_carries_build_and_timestamp(self):
        record = parse_record(shadow_line())
        self.assertEqual(record["deployed_commit"], COMMIT)
        self.assertEqual(record["observed_at"], OBSERVED_AT)

    def test_a_coverage_record_carries_build_and_timestamp(self):
        event = parse_coverage(coverage_line())
        self.assertEqual(event["deployed_commit"], COMMIT)
        self.assertEqual(event["observed_at"], OBSERVED_AT)

    def test_a_missing_build_identity_is_refused(self):
        line = shadow_line().replace(f" deployed_commit={COMMIT}", "")
        with self.assertRaises(ValueError) as caught:
            parse_record(line)
        self.assertIn("deployed_commit", str(caught.exception))

    def test_a_missing_timestamp_is_refused(self):
        line = coverage_line().replace(f" observed_at={OBSERVED_AT}", "")
        with self.assertRaises(ValueError) as caught:
            parse_coverage(line)
        self.assertIn("observed_at", str(caught.exception))

    def test_a_malformed_timestamp_is_refused(self):
        for value in ("not-a-time", "2026-11-23", "2026-11-23T09:00:00"):
            with self.assertRaises(ValueError):
                parse_record(shadow_line(observed_at=value))

    def test_a_non_utc_timestamp_is_refused(self):
        with self.assertRaises(ValueError):
            parse_coverage(coverage_line(observed_at="2026-11-23T09:00:00+02:00"))

    def test_an_invalid_commit_identifier_is_refused(self):
        for value in ("HEAD", "-", "latest", "abc"):
            with self.assertRaises(ValueError):
                parse_record(shadow_line(deployed_commit=value))

    def test_an_uppercase_commit_is_normalized(self):
        record = parse_record(shadow_line(deployed_commit=COMMIT.upper()))
        self.assertEqual(record["deployed_commit"], COMMIT)


@override_settings(DEPLOYED_COMMIT=COMMIT)
class EvidenceProvenanceTests(SimpleTestCase):
    def test_valid_events_from_the_requested_build_are_accepted(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertEqual(evidence["deployed_commit"], COMMIT)
        self.assertEqual(evidence["observed_first_event_at"], OBSERVED_AT)
        self.assertEqual(evidence["observed_last_event_at"], OBSERVED_AT)
        self.assertEqual(evidence["deployed_commit_source"], SOURCE)
        self.assertNotIn(UNDECLARED, evidence["problems"])
        self.assertNotIn(MISMATCH, evidence["problems"])

    def test_mixed_commits_in_one_log_are_refused(self):
        records = [
            parse_record(shadow_line()),
            parse_record(shadow_line(deployed_commit=OTHER_COMMIT)),
        ]
        with self.assertRaises(ValueError) as caught:
            build_evidence(**evidence_kwargs(records=records))
        self.assertIn("different deployed commits", str(caught.exception))

    def test_a_coverage_event_from_another_build_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            build_evidence(
                **evidence_kwargs(
                    coverage=[
                        parse_coverage(coverage_line(deployed_commit=OTHER_COMMIT))
                    ]
                )
            )
        self.assertIn("different deployed commits", str(caught.exception))

    def test_a_log_from_another_commit_cannot_take_the_requested_label(self):
        with self.assertRaises(ValueError) as caught:
            build_evidence(**evidence_kwargs(deployed_commit=OTHER_COMMIT))
        self.assertIn("does not match the commit recorded", str(caught.exception))

    def test_a_missing_deployed_commit_assertion_is_refused(self):
        with self.assertRaises(ValueError):
            build_evidence(**evidence_kwargs(deployed_commit=""))

    def test_an_event_before_the_window_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            build_evidence(
                **evidence_kwargs(observation_start="2026-11-23T10:00:00+00:00")
            )
        self.assertIn("observation window", str(caught.exception))

    def test_an_event_after_the_window_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            build_evidence(
                **evidence_kwargs(
                    observation_start="2026-11-22T08:00:00+00:00",
                    observation_end="2026-11-23T08:00:00+00:00",
                )
            )
        self.assertIn("observation window", str(caught.exception))

    def test_an_old_format_record_cannot_produce_evidence(self):
        record = {
            key: value
            for key, value in parse_record(shadow_line()).items()
            if key not in {"deployed_commit", "observed_at"}
        }
        with self.assertRaises(ValueError) as caught:
            build_evidence(**evidence_kwargs(records=[record]))
        self.assertIn("no deployed commit", str(caught.exception))

    def test_a_record_without_an_event_window_is_not_ready(self):
        evidence = build_evidence(**evidence_kwargs())
        stripped = dict(evidence, observed_first_event_at="", observed_last_event_at="")
        self.assertTrue(
            any(
                "observed_first_event_at" in problem
                for problem in evidence_problems(stripped)
            )
        )

    def test_a_process_without_a_declared_build_blocks_readiness(self):
        with self.settings(DEPLOYED_COMMIT=""):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(UNDECLARED, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])

    def test_a_process_deployed_at_another_commit_blocks_readiness(self):
        with self.settings(DEPLOYED_COMMIT=OTHER_COMMIT):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(MISMATCH, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])

    def test_a_malformed_declared_build_reads_as_undeclared(self):
        with self.settings(DEPLOYED_COMMIT="HEAD"):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(UNDECLARED, evidence["problems"])


@override_settings(DEPLOYED_COMMIT=COMMIT)
class UnattestedProvenanceTests(SimpleTestCase):
    def test_matching_runtime_and_event_commits_keep_the_blocker(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertEqual(evidence["deployed_commit"], COMMIT)
        self.assertEqual(evidence["deployed_commit_source"], SOURCE)
        self.assertNotIn(UNDECLARED, evidence["problems"])
        self.assertNotIn(MISMATCH, evidence["problems"])
        self.assertIn(UNATTESTED, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])

    def test_a_saved_record_preserves_the_blocker(self):
        evidence = build_evidence(**evidence_kwargs(record_status=REVIEWED))
        reloaded = json.loads(json.dumps(evidence))
        self.assertIn(UNATTESTED, reloaded["problems"])
        self.assertIn(UNATTESTED, evidence_problems(reloaded))
        self.assertFalse(is_rollout_ready(reloaded))

    def test_a_saved_complete_record_is_never_rollout_ready(self):
        base = build_evidence(**evidence_kwargs())
        approval = approval_for(base)
        evidence = build_evidence(
            **evidence_kwargs(record_status=APPROVED, approval=approval),
            trust_source=lambda reviewer: True,
        )
        self.assertFalse(evidence["rollout_ready"])
        reloaded = json.loads(json.dumps(evidence))
        # Even with a trust callback, the reloaded record keeps the blocker.
        self.assertEqual(
            evidence_problems(reloaded, trust_source=lambda reviewer: True),
            [UNATTESTED],
        )
        self.assertFalse(reloaded["rollout_ready"])
        self.assertFalse(is_rollout_ready(reloaded))

    def test_a_record_cannot_relabel_its_source_as_attested(self):
        evidence = build_evidence(**evidence_kwargs())
        relabelled = dict(evidence, deployed_commit_source="build_attestation_service")
        problems = evidence_problems(relabelled)
        self.assertTrue(
            any("deployed_commit_source" in problem for problem in problems)
        )
        self.assertIn(UNATTESTED, problems)
        self.assertFalse(is_rollout_ready(relabelled))

    def test_a_missing_runtime_commit_still_blocks_evidence(self):
        with self.settings(DEPLOYED_COMMIT=""):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(UNDECLARED, evidence["problems"])
        self.assertIn(UNATTESTED, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])

    def test_a_malformed_runtime_commit_still_blocks_evidence(self):
        with self.settings(DEPLOYED_COMMIT="HEAD"):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(UNDECLARED, evidence["problems"])
        self.assertIn(UNATTESTED, evidence["problems"])

    def test_a_mismatched_runtime_commit_still_blocks_evidence(self):
        with self.settings(DEPLOYED_COMMIT=OTHER_COMMIT):
            evidence = build_evidence(**evidence_kwargs())
        self.assertIn(MISMATCH, evidence["problems"])
        self.assertIn(UNATTESTED, evidence["problems"])
        self.assertFalse(evidence["rollout_ready"])


@override_settings(ACCESS_CONTROL_MODE="shadow", DEPLOYED_COMMIT=COMMIT)
class LoggingFailureTests(TestCase):
    def setUp(self):
        self.owner = make_user("logger-owner@example.com")
        self.member = make_user("logger-member@example.com")
        self.organization = make_org("Logger", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner)
        self.membership = Membership.objects.get(
            organization=self.organization, user=self.member
        )
        self.request = SimpleNamespace(
            user=self.member,
            organization=self.organization,
            membership=self.membership,
            session={AUTHORIZATION_VERSIONS_KEY: {str(self.organization.pk): 0}},
        )

    def test_a_denial_logging_failure_never_changes_the_decision(self):
        with mock.patch(
            "apps.access.integration.logger.warning",
            side_effect=RuntimeError("logging is broken"),
        ):
            allowed = decision(
                self.request, "task.view", project=self.project, legacy="member"
            )
        self.assertTrue(allowed)

    def test_a_coverage_logging_failure_never_changes_the_decision(self):
        with mock.patch(
            "apps.access.observation.logger.info",
            side_effect=RuntimeError("logging is broken"),
        ):
            allowed = decision(
                self.request, "task.view", project=self.project, legacy="member"
            )
        self.assertTrue(allowed)
