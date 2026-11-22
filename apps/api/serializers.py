from __future__ import annotations

from rest_framework import serializers

from apps.access.models import Role as AccessRole
from apps.accounts.models import User
from apps.activity.models import Comment
from apps.notifications.models import Notification
from apps.organizations.models import Membership, Organization
from apps.projects.models import CLOSED_PROJECT_STATUSES, Project, ProjectTeam
from apps.tasks.models import Task
from apps.teams.models import Team, TeamMembership
from apps.tickets.models import Ticket


class UserBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id", "email", "full_name")
        read_only_fields = fields


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ("id", "name", "slug", "description", "is_active", "created_at")
        read_only_fields = ("id", "slug", "created_at")


class RoleBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccessRole
        fields = ("id", "key", "name", "scope_type")
        read_only_fields = fields


class MembershipSerializer(serializers.ModelSerializer):
    """Membership as the API exposes it.

    ``role`` stays the deprecated string alias for compatibility (migration plan
    §11); ``organization_role`` is the additive read-only brief. Both
    ``membership_type`` and ``organization_role`` are read-only: a type is not a
    writable field on any surface and changes only through
    ``convert_membership_type``.
    """

    user = UserBriefSerializer(read_only=True)
    role = serializers.CharField(source="legacy_role", read_only=True)
    organization_role = RoleBriefSerializer(read_only=True)

    class Meta:
        model = Membership
        fields = (
            "id",
            "user",
            "role",
            "organization_role",
            "membership_type",
            "is_active",
            "created_at",
        )
        read_only_fields = fields


class TeamSerializer(serializers.ModelSerializer):
    member_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Team
        fields = ("id", "name", "description", "member_count", "created_at")
        read_only_fields = ("id", "created_at")


class TeamBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Team
        fields = ("id", "name")
        read_only_fields = fields


class ProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = (
            "id",
            "name",
            "description",
            "status",
            "team",
            "start_date",
            "due_date",
            "created_at",
        )
        read_only_fields = ("id", "created_at")

    def validate_team(self, team):
        """Reject a team from another organization on create and update.

        `Project.clean()` enforces the same invariant, but serializer saves do
        not call `full_clean()`, so the relationship must be scoped here too.
        """
        if team is None:
            return team
        organization = self.context.get("organization")
        if organization is None or team.organization_id != organization.pk:
            raise serializers.ValidationError("Team belongs to another organization.")
        return team


class TaskSerializer(serializers.ModelSerializer):
    """Task as the API exposes it.

    ``team`` is the read-only nested responsible team; ``team_id`` is the only
    writable form. Creation requires it (migration plan §6.5) and there is no
    derivation: a client that omits it is told so rather than guessed at.
    """

    assignee = UserBriefSerializer(read_only=True)
    assignee_id = serializers.PrimaryKeyRelatedField(
        source="assignee",
        queryset=User.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )
    team = TeamBriefSerializer(read_only=True)
    team_id = serializers.PrimaryKeyRelatedField(
        source="team",
        queryset=Team.objects.all(),
        write_only=True,
        required=True,
        allow_null=False,
        error_messages={
            "required": "A responsible team is required.",
            "null": "A responsible team is required.",
        },
    )
    is_overdue = serializers.BooleanField(read_only=True)

    class Meta:
        model = Task
        fields = (
            "id",
            "title",
            "description",
            "project",
            "team",
            "team_id",
            "status",
            "priority",
            "assignee",
            "assignee_id",
            "due_date",
            "is_overdue",
            "completed_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "status", "completed_at", "created_at", "updated_at")

    def get_fields(self):
        """Scope the writable team to the caller's organization.

        A team id from another tenant then fails as an unknown object instead of
        confirming that it exists (the established 404 shape).
        """
        fields = super().get_fields()
        organization = self.context.get("organization")
        if organization is not None:
            fields["team_id"].queryset = Team.objects.filter(organization=organization)
        return fields

    def validate_project(self, project):
        organization = self.context["organization"]
        if project.organization_id != organization.pk:
            raise serializers.ValidationError(
                "Project belongs to another organization."
            )
        # A closed project keeps its tasks editable, but only in place: creating
        # there, or moving a task in, is rejected.
        if project.status in CLOSED_PROJECT_STATUSES and (
            self.instance is None or project.pk != self.instance.project_id
        ):
            raise serializers.ValidationError(
                "Tasks cannot be added to a completed or archived project."
            )
        return project

    def validate_assignee_id(self, user):
        organization = self.context["organization"]
        if user is None:
            return user
        if self.instance is not None and user.pk == self.instance.assignee_id:
            # Re-submitting the current assignee is not a new assignment: it
            # grants no eligibility, and a historical assignee who has since
            # left must not block an unrelated PATCH (migration plan §6.10).
            # `validate()` still checks the organization condition when the
            # team changes under that assignee.
            return user
        if (
            not Membership.objects.active()
            .filter(organization=organization, user=user)
            .exists()
        ):
            raise serializers.ValidationError(
                "Assignee must be an active member of the organization."
            )
        return user

    def validate(self, attrs):
        """Validate the project/team/assignee triple as a final state.

        ``Task.clean()`` repeats the structural rules inside the service, which
        is authoritative; this is the API's field-shaped answer. On a PATCH the
        instance supplies whatever the request omits, so an edit of an
        unreconciled (team-less) task is still possible, while providing a team
        is validated in full.

        Assignee eligibility is a time-dependent rule, so it is enforced only
        when the request introduces an assignee or changes the responsible
        team; an assignee who has since left does not block an unrelated edit
        (migration plan §6.10).
        """
        organization = self.context["organization"]
        project = attrs.get("project", getattr(self.instance, "project", None))
        team = attrs.get("team", getattr(self.instance, "team", None))
        assignee = attrs.get("assignee", getattr(self.instance, "assignee", None))

        if self.instance is None and team is None:
            raise serializers.ValidationError(
                {"team_id": ["A responsible team is required."]}
            )
        if "team" in attrs and team is None:
            raise serializers.ValidationError(
                {"team_id": ["A responsible team is required."]}
            )
        if team is not None:
            if team.organization_id != organization.pk:
                raise serializers.ValidationError(
                    {"team_id": ["Team belongs to another organization."]}
                )
            if (
                project is not None
                and not ProjectTeam.objects.filter(project=project, team=team).exists()
            ):
                raise serializers.ValidationError(
                    {"team_id": ["The team is not connected to the selected project."]}
                )

        assignee_changed = "assignee" in attrs and (
            self.instance is None
            or (attrs["assignee"].pk if attrs["assignee"] else None)
            != self.instance.assignee_id
        )
        team_changed = "team" in attrs and (
            self.instance is None or attrs["team"].pk != self.instance.team_id
        )
        if assignee is not None and (assignee_changed or team_changed):
            if team is None:
                raise serializers.ValidationError(
                    {
                        "team_id": [
                            "Assign a responsible team before assigning the task."
                        ]
                    }
                )
            if (
                not Membership.objects.active()
                .filter(organization=organization, user=assignee)
                .exists()
            ):
                # A team change that retains the assignee re-decides
                # eligibility, so an active team assignment alone is not
                # enough (migration plan §6.10).
                raise serializers.ValidationError(
                    {
                        "assignee_id": [
                            "Assignee must be an active member of the organization."
                        ]
                    }
                )
            if (
                not TeamMembership.objects.active()
                .filter(team=team, user=assignee)
                .exists()
            ):
                raise serializers.ValidationError(
                    {
                        "assignee_id": [
                            "Assignee must be an active member of the responsible team."
                        ]
                    }
                )
        return attrs


class TicketSerializer(serializers.ModelSerializer):
    requester = UserBriefSerializer(read_only=True)
    assignee = UserBriefSerializer(read_only=True)

    class Meta:
        model = Ticket
        fields = (
            "id",
            "number",
            "subject",
            "description",
            "category",
            "status",
            "priority",
            "requester",
            "assignee",
            "resolved_at",
            "closed_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "number",
            "status",
            "requester",
            "resolved_at",
            "closed_at",
            "created_at",
            "updated_at",
        )

    def validate_category(self, category):
        if category is None:
            return category
        if category.organization_id != self.context["organization"].pk:
            raise serializers.ValidationError(
                "Category belongs to another organization."
            )
        return category


class CommentSerializer(serializers.ModelSerializer):
    author = UserBriefSerializer(read_only=True)

    class Meta:
        model = Comment
        fields = ("id", "author", "body", "created_at")
        read_only_fields = ("id", "author", "created_at")


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = (
            "id",
            "event_type",
            "title",
            "body",
            "url",
            "is_read",
            "read_at",
            "created_at",
        )
        read_only_fields = fields
