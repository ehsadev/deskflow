"""Phase 6 — Shadow Mode denial classification and observation evidence (§8.8).

These tests exercise the read-only half of the observation workflow: the class
attached to a denial, the safe log line including its workflow, and the evidence
record that a reviewer approves. Shadow Mode itself is covered in
``test_shadow_mode.py``; nothing here enables enforcement or writes data.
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

from apps.access.integration import decision
from apps.access.observation import (
    APPROVED,
    EXPECTED,
    INVALID_MEMBERSHIP_OR_SESSION,
    MISSING_INTENDED_MEMBERSHIP,
    POPULATED,
    REQUIRED_EVIDENCE_FIELDS,
    REQUIRED_ROLE_CATEGORIES,
    REQUIRED_WORKFLOWS,
    RESOLVER_OR_INTEGRATION_DEFECT,
    TEMPLATE,
    UNCLASSIFIED,
    build_evidence,
    classify_denial,
    evidence_problems,
    parse_record,
)
from apps.organizations.models import Membership
from apps.organizations.session import AUTHORIZATION_VERSIONS_KEY
from apps.projects.models import ProjectMembership
from apps.teams.models import TeamMembership

from .factories import (
    add_member,
    add_project_member,
    make_org,
    make_project,
    make_task,
    make_user,
)

ORGANIZATION_ID = "11111111-1111-1111-1111-111111111111"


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
) -> str:
    return (
        f"authorization_shadow code={code} legacy={legacy} new={new} "
        f"user_id={user_id} organization_id={organization_id} "
        f"object_id={object_id} legacy_rule={legacy_rule} workflow={workflow} "
        f"classification={classification}"
    )


def evidence_kwargs(**overrides):
    arguments = {
        "organization": "acme",
        "environment": "staging",
        "deployed_commit": "5da5720455125ea52f2519145f8bb1df12e3fca1",
        "observation_start": "2026-11-23T08:00:00+00:00",
        "observation_end": "2026-11-24T08:00:00+00:00",
        "role_categories": list(REQUIRED_ROLE_CATEGORIES),
        "workflow_categories": list(REQUIRED_WORKFLOWS),
        "records": [parse_record(shadow_line())],
        "reviewer": "Release owner",
        "review_date": "2026-11-24",
        "access_control_mode": "shadow",
        "record_status": APPROVED,
    }
    arguments.update(overrides)
    return arguments


@override_settings(ACCESS_CONTROL_MODE="shadow", EXTERNAL_MEMBERSHIP_ROLLOUT="disabled")
class DenialClassificationTests(TestCase):
    def setUp(self):
        self.owner = make_user("observation-owner@example.com")
        self.member = make_user("observation-member@example.com")
        self.contributor = make_user("observation-contributor@example.com")
        self.organization = make_org("Observation", self.owner)
        add_member(self.organization, self.member)
        add_member(self.organization, self.contributor)
        self.project = make_project(self.organization, self.owner)
        self.other_project = make_project(
            self.organization, self.owner, name="Other project"
        )
        self.task = make_task(self.organization, self.project, self.owner)
        self.other_task = make_task(self.organization, self.other_project, self.owner)
        add_project_member(self.project, self.contributor, role="project_contributor")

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

    def test_a_stale_session_is_invalid_state_and_keeps_the_legacy_answer(self):
        request = self.request_for(self.contributor, session_version=99)
        with self.assertLogs("apps.access.shadow", level="WARNING") as logs:
            allowed = decision(
                request, "task.view", project=self.project, legacy="member"
            )
        self.assertTrue(allowed)
        self.assertIn(f"classification={INVALID_MEMBERSHIP_OR_SESSION}", logs.output[0])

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


class RecordParsingTests(SimpleTestCase):
    def test_a_shadow_line_parses(self):
        record = parse_record(shadow_line())
        self.assertEqual(record["code"], "task.view")
        self.assertEqual(record["workflow"], "tasks:detail")
        self.assertEqual(record["classification"], MISSING_INTENDED_MEMBERSHIP)

    def test_other_log_lines_are_ignored(self):
        self.assertIsNone(parse_record("INFO request finished in 12ms"))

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


class EvidenceRecordTests(SimpleTestCase):
    def test_approved_complete_evidence_is_rollout_ready(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertTrue(evidence["rollout_ready"])
        self.assertEqual(evidence["problems"], [])

    def test_evidence_carries_every_mandatory_field(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertTrue(set(REQUIRED_EVIDENCE_FIELDS) <= set(evidence))
        self.assertEqual(evidence["organization"], "acme")
        self.assertEqual(evidence["organization_id"], ORGANIZATION_ID)
        self.assertEqual(evidence["denials_observed"], 1)
        self.assertEqual(evidence["unclassified_denials"], 0)
        self.assertEqual(evidence["workflows_observed"], ["tasks:detail"])

    def test_a_populated_record_is_not_ready_until_approved(self):
        evidence = build_evidence(**evidence_kwargs(record_status=POPULATED))
        self.assertEqual(evidence["record_status"], POPULATED)
        self.assertFalse(evidence["rollout_ready"])
        self.assertIn(
            "evidence has not been reviewed and approved", evidence["problems"]
        )

    def test_a_template_is_never_ready(self):
        evidence = build_evidence(
            **evidence_kwargs(
                record_status=TEMPLATE,
                records=[],
                environment="",
                deployed_commit="",
                observation_start="",
                observation_end="",
                role_categories=[],
                workflow_categories=[],
                reviewer="",
                review_date="",
            )
        )
        self.assertEqual(evidence["record_status"], TEMPLATE)
        self.assertFalse(evidence["rollout_ready"])
        self.assertGreater(len(evidence["problems"]), 0)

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

    def test_a_missing_role_category_blocks_readiness(self):
        roles = [role for role in REQUIRED_ROLE_CATEGORIES if role != "external"]
        evidence = build_evidence(**evidence_kwargs(role_categories=roles))
        self.assertFalse(evidence["rollout_ready"])
        self.assertTrue(any("external" in problem for problem in evidence["problems"]))

    def test_a_missing_workflow_category_blocks_readiness(self):
        workflows = [
            workflow for workflow in REQUIRED_WORKFLOWS if workflow != "search"
        ]
        evidence = build_evidence(**evidence_kwargs(workflow_categories=workflows))
        self.assertFalse(evidence["rollout_ready"])

    def test_no_observed_workflow_blocks_readiness(self):
        evidence = build_evidence(
            **evidence_kwargs(records=[parse_record(shadow_line(workflow="-"))])
        )
        self.assertFalse(evidence["rollout_ready"])

    def test_a_malformed_commit_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(deployed_commit="HEAD"))
        self.assertFalse(evidence["rollout_ready"])

    def test_a_missing_reviewer_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(reviewer="   "))
        self.assertFalse(evidence["rollout_ready"])

    def test_evidence_from_a_non_shadow_run_blocks_readiness(self):
        evidence = build_evidence(**evidence_kwargs(access_control_mode="enforce"))
        self.assertFalse(evidence["rollout_ready"])
        self.assertTrue(any("shadow" in problem for problem in evidence["problems"]))

    def test_records_from_two_organizations_are_refused(self):
        records = [
            parse_record(shadow_line()),
            parse_record(
                shadow_line(organization_id="44444444-4444-4444-4444-444444444444")
            ),
        ]
        with self.assertRaises(ValueError):
            build_evidence(**evidence_kwargs(records=records))

    def test_evidence_carries_identifiers_only(self):
        evidence = build_evidence(**evidence_kwargs())
        payload = json.dumps(evidence)
        self.assertNotIn("Confidential", payload)
        self.assertNotIn("title", evidence)
        self.assertEqual(evidence["safe_denial_codes"], ["task.view"])

    def test_a_saved_record_can_be_rechecked(self):
        evidence = build_evidence(**evidence_kwargs())
        self.assertEqual(evidence_problems(evidence), [])


@override_settings(ACCESS_CONTROL_MODE="shadow")
class EvidenceCommandTests(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.records_path = os.path.join(self.directory, "shadow.log")
        self.write_records([shadow_line()])

    def write_records(self, lines):
        with open(self.records_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    def command_args(self, **overrides):
        arguments = {
            "organization": "acme",
            "environment": "staging",
            "deployed_commit": "5da5720455125ea52f2519145f8bb1df12e3fca1",
            "observation_start": "2026-11-23T08:00:00+00:00",
            "observation_end": "2026-11-24T08:00:00+00:00",
            "roles": ",".join(REQUIRED_ROLE_CATEGORIES),
            "workflows": ",".join(REQUIRED_WORKFLOWS),
            "records": self.records_path,
            "reviewer": "Release owner",
            "review_date": "2026-11-24",
            "approve": True,
        }
        arguments.update(overrides)
        return arguments

    def test_the_command_emits_a_ready_record_when_approved(self):
        output = io.StringIO()
        call_command("report_shadow_evidence", **self.command_args(), stdout=output)
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], APPROVED)
        self.assertTrue(evidence["rollout_ready"])
        self.assertEqual(evidence["denial_counts"][MISSING_INTENDED_MEMBERSHIP], 1)

    def test_a_populated_record_requires_approval_for_readiness(self):
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(approve=False),
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], POPULATED)
        self.assertFalse(evidence["rollout_ready"])
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                **self.command_args(approve=False),
                require_ready=True,
                stdout=io.StringIO(),
            )

    def test_a_template_is_emitted_without_observation_data(self):
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            organization="acme",
            template=True,
            stdout=output,
        )
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["record_status"], TEMPLATE)
        self.assertFalse(evidence["rollout_ready"])
        self.assertGreater(len(evidence["problems"]), 0)
        self.assertEqual(evidence["denials_observed"], 0)

    def test_a_template_cannot_be_approved(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_shadow_evidence",
                organization="acme",
                template=True,
                approve=True,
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
        self.write_records([shadow_line(classification=UNCLASSIFIED)])
        with self.assertRaises(CommandError) as caught:
            call_command(
                "report_shadow_evidence",
                **self.command_args(),
                require_ready=True,
                stdout=io.StringIO(),
            )
        self.assertIn("not rollout-ready", str(caught.exception))

    def test_the_command_writes_a_reviewable_file(self):
        target = os.path.join(self.directory, "evidence.json")
        output = io.StringIO()
        call_command(
            "report_shadow_evidence",
            **self.command_args(),
            output=target,
            stdout=output,
        )
        self.assertIn("record_status=approved", output.getvalue())
        self.assertIn("rollout_ready=true", output.getvalue())
        with open(target, encoding="utf-8") as handle:
            evidence = json.load(handle)
        self.assertTrue(evidence["rollout_ready"])
        self.assertEqual(evidence["reviewer"], "Release owner")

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
