from __future__ import annotations

from django.urls import path

from . import views

app_name = "api-v1"

organization_list = views.OrganizationViewSet.as_view({"get": "list"})
organization_detail = views.OrganizationViewSet.as_view({"get": "retrieve"})

membership_list = views.MembershipViewSet.as_view({"get": "list"})
team_list = views.TeamViewSet.as_view({"get": "list", "post": "create"})
team_detail = views.TeamViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)
project_list = views.ProjectViewSet.as_view({"get": "list", "post": "create"})
project_detail = views.ProjectViewSet.as_view(
    {"get": "retrieve", "put": "update", "patch": "partial_update", "delete": "destroy"}
)
task_list = views.TaskViewSet.as_view({"get": "list", "post": "create"})
task_detail = views.TaskViewSet.as_view({"get": "retrieve", "patch": "partial_update"})
task_comments = views.TaskViewSet.as_view({"get": "comments", "post": "comments"})
task_transition = views.TaskViewSet.as_view({"post": "transition"})
task_assign = views.TaskViewSet.as_view({"post": "assign"})
ticket_list = views.TicketViewSet.as_view({"get": "list", "post": "create"})
ticket_detail = views.TicketViewSet.as_view(
    {"get": "retrieve", "patch": "partial_update"}
)
ticket_transition = views.TicketViewSet.as_view({"post": "transition"})
notification_list = views.NotificationViewSet.as_view({"get": "list"})
notification_detail = views.NotificationViewSet.as_view({"get": "retrieve"})
notification_read = views.NotificationViewSet.as_view({"post": "mark_read"})

urlpatterns = [
    path("organizations/", organization_list, name="organization-list"),
    path("organizations/<slug:slug>/", organization_detail, name="organization-detail"),
    path(
        "organizations/<slug:org_slug>/members/",
        membership_list,
        name="membership-list",
    ),
    path("organizations/<slug:org_slug>/teams/", team_list, name="team-list"),
    path(
        "organizations/<slug:org_slug>/teams/<uuid:pk>/",
        team_detail,
        name="team-detail",
    ),
    path("organizations/<slug:org_slug>/projects/", project_list, name="project-list"),
    path(
        "organizations/<slug:org_slug>/projects/<uuid:pk>/",
        project_detail,
        name="project-detail",
    ),
    path("organizations/<slug:org_slug>/tasks/", task_list, name="task-list"),
    path(
        "organizations/<slug:org_slug>/tasks/<uuid:pk>/",
        task_detail,
        name="task-detail",
    ),
    path(
        "organizations/<slug:org_slug>/tasks/<uuid:pk>/comments/",
        task_comments,
        name="task-comments",
    ),
    path(
        "organizations/<slug:org_slug>/tasks/<uuid:pk>/transition/",
        task_transition,
        name="task-transition",
    ),
    path(
        "organizations/<slug:org_slug>/tasks/<uuid:pk>/assign/",
        task_assign,
        name="task-assign",
    ),
    path("organizations/<slug:org_slug>/tickets/", ticket_list, name="ticket-list"),
    path(
        "organizations/<slug:org_slug>/tickets/<uuid:pk>/",
        ticket_detail,
        name="ticket-detail",
    ),
    path(
        "organizations/<slug:org_slug>/tickets/<uuid:pk>/transition/",
        ticket_transition,
        name="ticket-transition",
    ),
    path("notifications/", notification_list, name="notification-list"),
    path("notifications/<uuid:pk>/", notification_detail, name="notification-detail"),
    path("notifications/<uuid:pk>/read/", notification_read, name="notification-read"),
]
