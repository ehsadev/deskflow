"""Phase 6 — the missing-project-access worklist is read-only (migration §8.2a).

The command replaces the ``RunPython`` that would otherwise create
``ProjectMembership`` rows. Every test ends by checking that nothing was
created, changed or deactivated.
"""

from __future__ import annotations

import io
import json

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.access.models import Role, RolePermission
from apps.activity.models import Comment
from apps.organizations.models import Membership, Organization
from apps.projects.models import ProjectMembership
from apps.tasks.models import Task
from apps.teams.models import TeamMembership

from .factories import (
    add_member,
    add_project_member,
    connect_team,
    make_org,
    make_project,
    make_task,
    make_team,
    make_user,
)


def run(organization, *extra):
    out = io.StringIO()
    call_command(
        "report_missing_project_access",
        "--organization",
        organization.slug,
        *extra,
        stdout=out,
    )
    return out.getvalue()


def counts():
    return (
        Membership.objects.count(),
        ProjectMembership.objects.count(),
        TeamMembership.objects.count(),
        Task.objects.count(),
        Comment.objects.count(),
    )


class ReportMissingProjectAccessTests(TestCase):
    def setUp(self):
        self.owner = make_user("diag-owner@example.com")
        self.member = make_user("diag-member@example.com")
        self.organization = make_org("Diagnostics", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Legacy work")
        self.team = make_team(self.organization, name="Legacy team", creator=self.owner)
        connect_team(self.project, self.team)
        self.task = make_task(
            self.organization,
            self.project,
            self.owner,
            title="Assigned before enforcement",
        )
        self.task.assignee = self.member
        self.task.save(update_fields=["assignee"])

    def test_a_member_with_history_and_no_admission_is_reported(self):
        output = run(self.organization)
        self.assertIn(f"user_id={self.member.pk}", output)
        self.assertIn(f"project_id={self.project.pk}", output)
        self.assertIn("assigned_tasks=1", output)

    def test_an_explicit_project_membership_is_respected(self):
        add_project_member(self.project, self.member)
        self.assertNotIn(f"user_id={self.member.pk}", run(self.organization))

    def test_an_organization_wide_grant_is_respected(self):
        role = Role.objects.create(
            organization=self.organization,
            key="all_projects",
            name="All projects",
            scope_type="organization",
            is_system=False,
        )
        RolePermission.objects.create(
            role=role, permission_id="organization.access_all_projects"
        )
        Membership.objects.filter(
            organization=self.organization, user=self.member
        ).update(organization_role=role, legacy_role=None)
        self.assertNotIn(f"user_id={self.member.pk}", run(self.organization))

    def test_an_inactive_membership_is_not_reported(self):
        Membership.objects.filter(
            organization=self.organization, user=self.member
        ).update(is_active=False)
        self.assertNotIn(f"user_id={self.member.pk}", run(self.organization))

    def test_comment_history_also_counts(self):
        second = make_project(self.organization, self.owner, name="Commented")
        second_team = make_team(
            self.organization, name="Commented team", creator=self.owner
        )
        connect_team(second, second_team)
        task = make_task(self.organization, second, self.owner, title="Commented work")
        Comment.objects.create(
            organization=self.organization,
            author=self.member,
            task=task,
            body="A private comment body",
        )
        output = run(self.organization)
        self.assertIn(f"project_id={second.pk}", output)
        self.assertIn("comments=1", output)
        self.assertNotIn("private comment body", output)

    def test_the_command_changes_nothing_and_is_idempotent(self):
        before = counts()
        first = run(self.organization)
        second = run(self.organization)
        self.assertEqual(first, second)
        self.assertEqual(counts(), before)

    def test_json_output_is_structured(self):
        lines = run(self.organization, "--json").strip().splitlines()
        self.assertEqual(len(lines), 1)
        row = json.loads(lines[0])
        self.assertEqual(
            row,
            {
                "organization": self.organization.slug,
                "user_id": str(self.member.pk),
                "project_id": str(self.project.pk),
                "assigned_tasks": 1,
                "comments": 0,
            },
        )

    def test_an_inactive_or_unknown_organization_is_refused(self):
        with self.assertRaises(CommandError):
            call_command(
                "report_missing_project_access",
                "--organization",
                "does-not-exist",
                stdout=io.StringIO(),
            )
        Organization.objects.filter(pk=self.organization.pk).update(is_active=False)
        with self.assertRaises(CommandError):
            call_command(
                "report_missing_project_access",
                "--organization",
                self.organization.slug,
                stdout=io.StringIO(),
            )


class ReportMissingProjectAccessRoleValidityTests(TestCase):
    """A ``RolePermission`` link alone never suppresses a finding.

    The worklist answers the same question as the resolver's
    ``organization.access_all_projects`` arm, so it delegates to
    ``usable_role()``: the role must also be tenant-owned, organization-scoped,
    active and a real instance rather than a global template.
    """

    def setUp(self):
        self.owner = make_user("diag-role-owner@example.com")
        self.member = make_user("diag-role-member@example.com")
        self.organization = make_org("Diagnostic roles", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Role work")
        self.team = make_team(self.organization, name="Role team", creator=self.owner)
        connect_team(self.project, self.team)
        task = make_task(
            self.organization, self.project, self.owner, title="Assigned work"
        )
        task.assignee = self.member
        task.save(update_fields=["assignee"])

    def assign(self, role):
        Membership.objects.filter(
            organization=self.organization, user=self.member
        ).update(organization_role=role, legacy_role=None)

    def granting_role(self, **overrides):
        values = {
            "organization": self.organization,
            "key": "all_projects_custom",
            "name": "All projects",
            "scope_type": "organization",
            "is_system": False,
        }
        values.update(overrides)
        role = Role.objects.create(**values)
        RolePermission.objects.create(
            role=role, permission_id="organization.access_all_projects"
        )
        return role

    def assert_reported(self):
        self.assertIn(f"user_id={self.member.pk}", run(self.organization))

    def test_an_active_tenant_owned_role_is_respected(self):
        self.assign(self.granting_role())
        self.assertNotIn(f"user_id={self.member.pk}", run(self.organization))

    def test_an_inactive_role_does_not_suppress_the_finding(self):
        role = self.granting_role()
        self.assign(role)
        Role.objects.filter(pk=role.pk).update(is_active=False)
        self.assert_reported()

    def test_a_role_from_another_organization_is_not_accepted(self):
        other_owner = make_user("diag-role-other@example.com")
        other = make_org("Diagnostic other", other_owner)
        self.assign(self.granting_role(organization=other))
        self.assert_reported()

    def test_a_global_role_template_is_not_accepted(self):
        self.assign(
            self.granting_role(
                organization=None,
                is_system=True,
                key="global_all_projects",
            )
        )
        self.assert_reported()

    def test_a_wrong_scope_role_is_not_accepted(self):
        role = Role.objects.create(
            organization=self.organization,
            key="project_all_projects",
            name="Project all projects",
            scope_type="project",
            is_system=False,
        )
        # ``RolePermission.clean()`` refuses this reach (an organization-scoped
        # permission on a project-scoped role); ``bulk_create`` is how such an
        # invalid row could exist, and the diagnostic must survive it read-only.
        RolePermission.objects.bulk_create(
            [
                RolePermission(
                    role=role, permission_id="organization.access_all_projects"
                )
            ]
        )
        self.assign(role)
        self.assert_reported()

    def test_invalid_role_assignments_are_not_repaired(self):
        role = self.granting_role()
        self.assign(role)
        Role.objects.filter(pk=role.pk).update(is_active=False)
        before = (
            counts(),
            Role.objects.count(),
            RolePermission.objects.count(),
            Membership.objects.get(
                organization=self.organization, user=self.member
            ).organization_role_id,
        )

        run(self.organization)

        membership = Membership.objects.get(
            organization=self.organization, user=self.member
        )
        self.assertEqual(
            (
                counts(),
                Role.objects.count(),
                RolePermission.objects.count(),
                membership.organization_role_id,
            ),
            before,
        )
        self.assertTrue(membership.is_active)
        role.refresh_from_db()
        self.assertFalse(role.is_active)
