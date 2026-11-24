"""Phase 6 — canonical query policies (design §8.3, §12 ``visible_to``).

Each case asserts the queryset itself, not a view, so a view that forgets to
call the policy cannot make these pass. Detail-path behaviour is covered by the
view tests of the conversion stages; here the question is only "which rows exist
for this context".
"""

from __future__ import annotations

from django.db.models import Count
from django.http import HttpRequest
from django.test import TestCase
from django.utils import timezone

from apps.activity.models import Activity, Comment
from apps.activity.services import add_comment
from apps.organizations.models import Membership, MembershipType
from apps.organizations.permissions import permissions_for
from apps.projects.models import Project, ProjectMembership
from apps.tasks.models import Task
from apps.teams.models import Team, TeamMembership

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
    organization_role,
)


def context_for(user, organization):
    request = HttpRequest()
    request.user = user
    request.organization = organization
    request.membership = Membership.objects.filter(
        user=user, organization=organization
    ).first()
    request.session = {}
    if request.membership is not None:
        request.session["authorization_versions"] = {
            str(organization.pk): request.membership.authorization_version
        }
    return permissions_for(request)


def make_external(organization, user):
    return Membership.objects.create(
        organization=organization,
        user=user,
        membership_type=MembershipType.EXTERNAL,
        organization_role=None,
        legacy_role=None,
        is_active=True,
    )


def publish_client(task, *, title="Client title"):
    """Make a task client-published without adding a publishing service."""
    Task.objects.filter(pk=task.pk).update(
        visibility="client",
        published_at=timezone.now(),
        client_title=title,
    )
    task.refresh_from_db()
    return task


class PolicyTestCase(TestCase):
    def setUp(self):
        self.owner = make_user("policy-owner@example.com")
        self.member = make_user("policy-member@example.com")
        self.organization = make_org("Policy org", self.owner)
        add_member(self.organization, self.member)
        self.project = make_project(self.organization, self.owner, name="Visible")
        self.other_project = make_project(
            self.organization, self.owner, name="Not admitted"
        )
        self.team = make_team(self.organization, name="Policy team", creator=self.owner)
        connect_team(self.project, self.team)
        connect_team(self.other_project, self.team)
        self.task = make_task(self.organization, self.project, self.owner)
        self.other_task = make_task(
            self.organization, self.other_project, self.owner, title="Hidden"
        )

    def ctx(self, user):
        return context_for(user, self.organization)


class TaskPolicyTests(PolicyTestCase):
    def test_organization_membership_alone_sees_no_task(self):
        self.assertEqual(Task.objects.visible_to(self.ctx(self.member)).count(), 0)

    def test_project_admission_reveals_the_project_and_its_tasks(self):
        add_project_member(self.project, self.member)
        ctx = self.ctx(self.member)
        self.assertEqual(
            list(Task.objects.visible_to(ctx).values_list("pk", flat=True)),
            [self.task.pk],
        )
        self.assertEqual(
            list(Project.objects.visible_to(ctx).values_list("pk", flat=True)),
            [self.project.pk],
        )

    def test_the_organization_grant_reveals_every_project_and_task(self):
        ctx = self.ctx(self.owner)  # owner preset holds access_all_projects
        self.assertEqual(
            set(Task.objects.visible_to(ctx).values_list("pk", flat=True)),
            {self.task.pk, self.other_task.pk},
        )
        self.assertEqual(
            set(Project.objects.visible_to(ctx).values_list("pk", flat=True)),
            {self.project.pk, self.other_project.pk},
        )

    def test_a_team_membership_admits_no_project_or_task(self):
        add_team_member(self.team, self.member)
        ctx = self.ctx(self.member)
        self.assertEqual(
            set(Team.objects.visible_to(ctx).values_list("pk", flat=True)),
            {self.team.pk},
        )
        self.assertEqual(Task.objects.visible_to(ctx).count(), 0)
        self.assertEqual(Project.objects.visible_to(ctx).count(), 0)

    def test_a_foreign_tenant_is_excluded_even_by_identifier(self):
        other_owner = make_user("policy-foreign@example.com")
        other = make_org("Policy foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign_task = make_task(other, foreign_project, other_owner)
        ctx = self.ctx(self.owner)
        self.assertNotIn(
            foreign_task.pk,
            set(Task.objects.visible_to(ctx).values_list("pk", flat=True)),
        )
        self.assertEqual(
            Task.objects.visible_to(ctx, project=foreign_project).count(), 0
        )
        self.assertEqual(
            Project.objects.visible_to(ctx).filter(pk=foreign_project.pk).count(), 0
        )

    def test_an_inactive_project_membership_admits_nothing(self):
        assignment = add_project_member(self.project, self.member)
        ctx = self.ctx(self.member)
        self.assertEqual(Task.objects.visible_to(ctx).count(), 1)
        ProjectMembership.objects.filter(pk=assignment.pk).update(is_active=False)
        self.assertEqual(Task.objects.visible_to(ctx).count(), 0)

    def test_an_inactive_organization_membership_yields_nothing(self):
        add_project_member(self.project, self.member)
        Membership.objects.filter(
            user=self.member, organization=self.organization
        ).update(is_active=False)
        self.assertIsNone(self.ctx(self.member))
        self.assertEqual(Task.objects.visible_to(self.ctx(self.member)).count(), 0)

    def test_a_project_visibility_task_is_hidden_from_an_outsider(self):
        Task.objects.filter(pk=self.task.pk).update(visibility="project")
        self.assertEqual(Task.objects.visible_to(self.ctx(self.member)).count(), 0)

    def test_a_published_client_task_is_visible_to_an_admitted_member(self):
        add_project_member(self.project, self.member)
        publish_client(self.task)
        self.assertIn(
            self.task.pk,
            set(
                Task.objects.visible_to(self.ctx(self.member)).values_list(
                    "pk", flat=True
                )
            ),
        )

    def test_an_invalid_context_yields_nothing(self):
        for ctx in (None, object(), {}, "ctx", 0):
            self.assertEqual(Task.objects.visible_to(ctx).count(), 0)
            self.assertEqual(Project.objects.visible_to(ctx).count(), 0)
            self.assertEqual(Team.objects.visible_to(ctx).count(), 0)


class ExternalPolicyTests(PolicyTestCase):
    def setUp(self):
        super().setUp()
        self.external = make_user("policy-client@example.com")
        make_external(self.organization, self.external)

    def test_an_external_member_with_no_row_sees_nothing(self):
        ctx = self.ctx(self.external)
        self.assertEqual(Task.objects.visible_to(ctx).count(), 0)
        self.assertEqual(Project.objects.visible_to(ctx).count(), 0)
        self.assertEqual(Team.objects.visible_to(ctx).count(), 0)

    def test_an_external_member_sees_only_published_client_tasks(self):
        add_project_member(self.project, self.external, role="observer")
        ctx = self.ctx(self.external)
        self.assertEqual(Task.objects.visible_to(ctx).count(), 0)
        publish_client(self.task)
        self.assertEqual(
            list(Task.objects.visible_to(ctx).values_list("pk", flat=True)),
            [self.task.pk],
        )
        # The project is admitted; the other project is not.
        self.assertEqual(
            list(Project.objects.visible_to(ctx).values_list("pk", flat=True)),
            [self.project.pk],
        )

    def test_an_external_member_never_sees_a_team(self):
        add_project_member(self.project, self.external, role="observer")
        # No service creates this row; a direct write must still grant nothing.
        TeamMembership.objects.create(
            team=self.team,
            user=self.external,
            role=organization_role(self.organization, "team_member"),
            is_active=True,
        )
        self.assertEqual(Team.objects.visible_to(self.ctx(self.external)).count(), 0)


class CommentAndActivityPolicyTests(PolicyTestCase):
    def setUp(self):
        super().setUp()
        self.comment = add_comment(
            author=self.owner,
            organization=self.organization,
            body="Internal note",
            task=self.task,
        )
        self.activity = Activity.objects.create(
            organization=self.organization,
            actor=self.owner,
            verb="created",
            summary="Task created",
            task=self.task,
        )

    def test_an_admitted_member_sees_the_task_comments_and_activity(self):
        add_project_member(self.project, self.member)
        ctx = self.ctx(self.member)
        self.assertEqual(
            list(
                Comment.objects.visible_to(ctx, task=self.task).values_list(
                    "pk", flat=True
                )
            ),
            [self.comment.pk],
        )
        # Every activity recorded on the task is internal and now visible; the
        # exact count matters less than that nothing is filtered out.
        visible = Activity.objects.visible_to(ctx, task=self.task)
        self.assertIn(self.activity.pk, visible.values_list("pk", flat=True))
        self.assertEqual(
            visible.count(), Activity.objects.filter(task=self.task).count()
        )

    def test_an_unadmitted_member_sees_neither(self):
        ctx = self.ctx(self.member)
        self.assertEqual(Comment.objects.visible_to(ctx).count(), 0)
        self.assertEqual(Activity.objects.visible_to(ctx).count(), 0)
        self.assertEqual(Comment.objects.visible_to(ctx, task=self.task).count(), 0)

    def test_an_external_member_sees_no_internal_comment_or_activity(self):
        self.external = make_user("policy-comment-client@example.com")
        make_external(self.organization, self.external)
        add_project_member(self.project, self.external, role="observer")
        publish_client(self.task)
        ctx = self.ctx(self.external)
        # The task is now visible, but the comment and activity are internal.
        self.assertEqual(Task.objects.visible_to(ctx).count(), 1)
        self.assertEqual(Comment.objects.visible_to(ctx, task=self.task).count(), 0)
        self.assertEqual(Activity.objects.visible_to(ctx, task=self.task).count(), 0)

    def test_a_foreign_comment_scope_object_yields_nothing(self):
        other_owner = make_user("policy-comment-foreign@example.com")
        other = make_org("Policy comment foreign", other_owner)
        foreign_project = make_project(other, other_owner, name="Foreign")
        foreign_task = make_task(other, foreign_project, other_owner)
        ctx = self.ctx(self.owner)
        self.assertEqual(Comment.objects.visible_to(ctx, task=foreign_task).count(), 0)
        self.assertEqual(Activity.objects.visible_to(ctx, task=foreign_task).count(), 0)


class QuerysetOrderingAndAggregationTests(PolicyTestCase):
    def test_the_policy_preserves_the_model_ordering(self):
        add_project_member(self.other_project, self.member)
        second = make_task(
            self.organization, self.other_project, self.owner, title="Second visible"
        )
        add_project_member(self.project, self.member)
        ctx = self.ctx(self.member)
        ids = list(Task.objects.visible_to(ctx).values_list("pk", flat=True))
        # Both projects are admitted, so all three tasks are in scope; the list
        # must still be the model's own ordering, not an arbitrary policy order.
        expected = list(
            Task.objects.filter(
                pk__in=[self.task.pk, self.other_task.pk, second.pk]
            ).values_list("pk", flat=True)
        )
        self.assertEqual(ids, expected)

    def test_exclusion_happens_before_counting(self):
        add_project_member(self.project, self.member)
        ctx = self.ctx(self.member)
        self.assertEqual(Task.objects.visible_to(ctx).count(), 1)
        grouped = (
            Task.objects.visible_to(ctx).values("status").annotate(total=Count("id"))
        )
        self.assertEqual(sum(row["total"] for row in grouped), 1)
        self.assertEqual(Task.objects.count(), 2)
