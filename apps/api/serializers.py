from __future__ import annotations

from rest_framework import serializers

from apps.access.models import Role as AccessRole
from apps.accounts.models import User
from apps.activity.models import Comment
from apps.notifications.models import Notification
from apps.organizations.models import Membership, Organization
from apps.projects.models import CLOSED_PROJECT_STATUSES, Project
from apps.tasks.models import Task
from apps.teams.models import Team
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
    assignee = UserBriefSerializer(read_only=True)
    assignee_id = serializers.PrimaryKeyRelatedField(
        source="assignee",
        queryset=User.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )
    is_overdue = serializers.BooleanField(read_only=True)

    class Meta:
        model = Task
        fields = (
            "id",
            "title",
            "description",
            "project",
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
        if (
            not Membership.objects.active()
            .filter(organization=organization, user=user)
            .exists()
        ):
            raise serializers.ValidationError(
                "Assignee must be an active member of the organization."
            )
        return user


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
