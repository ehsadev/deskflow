"""API viewsets.

All organization-scoped endpoints live under
`/api/v1/organizations/{org_slug}/...`; the slug in the path is resolved to an
organization the caller must belong to. Nothing is filtered by a client-supplied
organization id, which removes the usual cross-tenant bypass.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.access.integration import (
    ADMIN,
    MEMBER,
    require,
    visible_comments,
    visible_projects,
    visible_tasks,
    visible_teams,
)
from apps.access.mode import ENFORCE, access_control_mode
from apps.access.policies import users_admitted_to_project
from apps.access.services import role_instance_for_key
from apps.accounts.models import User
from apps.activity.services import add_comment
from apps.notifications.models import Notification
from apps.organizations.models import Membership, Organization
from apps.projects.services import add_project_member
from apps.tasks.services import (
    assign_task,
    change_task_status,
    create_task,
    update_task,
)
from apps.tasks.transitions import allowed_targets as task_allowed_targets
from apps.tickets.models import Ticket
from apps.tickets.services import (
    change_ticket_status,
    create_ticket,
    update_ticket,
)
from apps.tickets.transitions import allowed_targets as ticket_allowed_targets

from .permissions import HasPermission, IsOrganizationMember, IsRecipient
from .serializers import (
    CommentSerializer,
    MembershipSerializer,
    NotificationSerializer,
    OrganizationSerializer,
    ProjectSerializer,
    TaskSerializer,
    TeamSerializer,
    TicketSerializer,
)


class OrganizationScopedViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsOrganizationMember]

    def django_request(self):
        """The underlying Django request the one gate reads."""
        return getattr(self.request, "_request", self.request)

    def get_organization(self) -> Organization:
        if not hasattr(self, "_organization"):
            self._organization = get_object_or_404(
                Organization, slug=self.kwargs["org_slug"], is_active=True
            )
        return self._organization

    def get_serializer_context(self) -> dict:
        context = super().get_serializer_context()
        if "org_slug" in self.kwargs:
            context["organization"] = self.get_organization()
        return context


class OrganizationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = OrganizationSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = "slug"

    def get_queryset(self):
        return (
            Organization.objects.filter(
                memberships__user=self.request.user,
                memberships__is_active=True,
                is_active=True,
            )
            .distinct()
            .order_by("name")
        )


class MembershipViewSet(OrganizationScopedViewSet):
    serializer_class = MembershipSerializer
    http_method_names = ["get", "head", "options"]

    def get_permissions(self):
        # The roster is its own permission code (design \u00a710), not a
        # consequence of being an organization member.
        return [
            IsAuthenticated(),
            IsOrganizationMember(),
            HasPermission("organization.view_members", legacy=MEMBER),
        ]

    def get_queryset(self):
        return (
            Membership.objects.filter(organization=self.get_organization())
            .select_related("user")
            .order_by("user__email")
        )


class TeamViewSet(OrganizationScopedViewSet):
    serializer_class = TeamSerializer

    def get_queryset(self):
        return (
            visible_teams(self.django_request())
            .annotate(member_count=Count("memberships"))
            .order_by("name")
        )

    def get_permissions(self):
        if self.request.method == "POST":
            return [
                IsAuthenticated(),
                IsOrganizationMember(),
                HasPermission("organization.manage_teams", legacy=ADMIN),
            ]
        return [IsAuthenticated(), IsOrganizationMember()]

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        require(
            self.django_request(),
            "team.update",
            team=instance,
            legacy=ADMIN,
        )
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        require(
            self.django_request(),
            "team.delete",
            team=instance,
            legacy=ADMIN,
        )
        return super().destroy(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(
            organization=self.get_organization(), created_by=self.request.user
        )


class ProjectViewSet(OrganizationScopedViewSet):
    serializer_class = ProjectSerializer

    def get_queryset(self):
        qs = visible_projects(self.django_request()).select_related("team")
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs.order_by("name")

    def get_permissions(self):
        if self.request.method == "POST":
            return [
                IsAuthenticated(),
                IsOrganizationMember(),
                HasPermission("organization.manage_projects", legacy=ADMIN),
            ]
        if self.request.method == "DELETE":
            # There is no project.delete code in the catalog: removing a project
            # stays an organization-management capability.
            return [
                IsAuthenticated(),
                IsOrganizationMember(),
                HasPermission("organization.manage_projects", legacy=ADMIN),
            ]
        return [IsAuthenticated(), IsOrganizationMember()]

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        require(self.django_request(), "project.update", project=instance, legacy=ADMIN)
        return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        # The project and its lead membership are one unit: a failure while
        # recording the membership must not leave a project without its lead.
        with transaction.atomic():
            project = serializer.save(
                organization=self.get_organization(), created_by=self.request.user
            )
            add_project_member(
                project=project,
                user=self.request.user,
                # A tenant-owned instance; a key is not assignable.
                role=role_instance_for_key(
                    organization=self.get_organization(), key="project_lead"
                ),
                actor=self.request.user,
            )


class TaskViewSet(OrganizationScopedViewSet):
    serializer_class = TaskSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = (
            visible_tasks(self.django_request())
            .select_related("project", "team", "assignee")
            .order_by("-created_at")
        )
        params = self.request.query_params
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("priority"):
            qs = qs.filter(priority=params["priority"])
        if params.get("project"):
            qs = qs.filter(project_id=params["project"])
        if params.get("assignee") == "me":
            qs = qs.filter(assignee=self.request.user)
        return qs

    def create(self, request, org_slug: str):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        require(self.django_request(), "task.create", project=data["project"])
        task = create_task(
            organization=self.get_organization(),
            project=data["project"],
            team=data["team"],
            title=data["title"],
            description=data.get("description", ""),
            priority=data.get("priority", "medium"),
            assignee=data.get("assignee"),
            due_date=data.get("due_date"),
            actor=request.user,
        )
        return Response(self.get_serializer(task).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        """Route PATCH through the same service the HTML edit form uses."""
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        require(
            self.django_request(),
            "task.update",
            project=instance.project,
            obj=instance,
        )
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        try:
            task = update_task(
                task=instance,
                actor=request.user,
                changes=dict(serializer.validated_data),
            )
        except ValidationError as exc:
            detail = getattr(exc, "message_dict", None) or {"detail": exc.messages}
            return Response(detail, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(task).data)

    @action(detail=True, methods=["get", "post"], url_path="comments")
    def comments(self, request, org_slug: str, pk: str | None = None):
        task = self.get_object()
        if request.method == "POST":
            require(
                self.django_request(),
                "comment.create",
                project=task.project,
                obj=task,
            )
            serializer = CommentSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                comment = add_comment(
                    author=request.user,
                    organization=self.get_organization(),
                    body=serializer.validated_data["body"],
                    task=task,
                )
            except ValidationError as exc:
                detail = getattr(exc, "message_dict", None) or {"detail": exc.messages}
                return Response(detail, status=status.HTTP_400_BAD_REQUEST)
            return Response(
                CommentSerializer(comment).data, status=status.HTTP_201_CREATED
            )
        queryset = visible_comments(self.django_request(), task=task).select_related(
            "author"
        )
        return Response(CommentSerializer(queryset, many=True).data)

    @action(detail=True, methods=["post"], url_path="transition")
    def transition(self, request, org_slug: str, pk: str | None = None):
        task = self.get_object()
        require(
            self.django_request(),
            "task.change_status",
            project=task.project,
            obj=task,
        )
        new_status = request.data.get("status")
        if new_status not in task_allowed_targets(task.status) + [task.status]:
            return Response(
                {
                    "status": [
                        f"Invalid transition. Allowed: {', '.join(task_allowed_targets(task.status))}"
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        task = change_task_status(task=task, new_status=new_status, actor=request.user)
        return Response(self.get_serializer(task).data)

    @action(detail=True, methods=["post"], url_path="assign")
    def assign(self, request, org_slug: str, pk: str | None = None):
        task = self.get_object()
        require(
            self.django_request(),
            "task.assign",
            project=task.project,
            obj=task,
        )
        assignee_id = request.data.get("assignee_id")
        assignee = None
        if assignee_id is not None:
            # Mirrors the HTML assignment rule: inactive memberships, people
            # outside the responsible team and other organizations are
            # indistinguishable from an unknown user (404).
            people = User.objects.filter(
                memberships__organization=self.get_organization(),
                memberships__is_active=True,
            )
            if task.team_id:
                people = people.filter(
                    team_memberships__team_id=task.team_id,
                    team_memberships__is_active=True,
                )
            if access_control_mode() == ENFORCE:
                # The assignee must be able to open the task they are given.
                people = people.filter(
                    pk__in=users_admitted_to_project(task.project).values("pk")
                )
            assignee = get_object_or_404(people.distinct(), pk=assignee_id)
        task = assign_task(task=task, assignee=assignee, actor=request.user)
        return Response(self.get_serializer(task).data)


class TicketViewSet(OrganizationScopedViewSet):
    serializer_class = TicketSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = (
            Ticket.objects.filter(organization=self.get_organization())
            .select_related("requester", "assignee", "category")
            .order_by("-created_at")
        )
        params = self.request.query_params
        if params.get("status"):
            qs = qs.filter(status=params["status"])
        if params.get("priority"):
            qs = qs.filter(priority=params["priority"])
        if params.get("scope") == "mine":
            qs = qs.filter(assignee=self.request.user)
        return qs

    def create(self, request, org_slug: str):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        ticket = create_ticket(
            organization=self.get_organization(),
            requester=request.user,
            subject=data["subject"],
            description=data.get("description", ""),
            category=data.get("category"),
            priority=data.get("priority", "medium"),
        )
        return Response(
            self.get_serializer(ticket).data, status=status.HTTP_201_CREATED
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        try:
            ticket = update_ticket(
                ticket=instance,
                actor=request.user,
                changes=dict(serializer.validated_data),
            )
        except ValidationError as exc:
            detail = getattr(exc, "message_dict", None) or {"detail": exc.messages}
            return Response(detail, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(ticket).data)

    @action(detail=True, methods=["post"], url_path="transition")
    def transition(self, request, org_slug: str, pk: str | None = None):
        ticket = self.get_object()
        new_status = request.data.get("status")
        valid = [value for value, _label in ticket_allowed_targets(ticket.status)]
        if new_status not in valid and new_status != ticket.status:
            return Response(
                {"status": [f"Invalid transition. Allowed: {', '.join(valid)}"]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ticket = change_ticket_status(
            ticket=ticket, new_status=new_status, actor=request.user
        )
        return Response(self.get_serializer(ticket).data)


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated, IsRecipient]

    def get_queryset(self):
        return Notification.objects.filter(recipient=self.request.user)

    @action(detail=True, methods=["post"], url_path="read")
    def mark_read(self, request, pk: str | None = None):
        notification = self.get_object()
        notification.mark_read()
        return Response(self.get_serializer(notification).data)
