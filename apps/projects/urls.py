from __future__ import annotations

from django.urls import path

from . import views

app_name = "projects"

urlpatterns = [
    path("", views.project_list, name="list"),
    path("new/", views.project_create, name="create"),
    path("<uuid:pk>/", views.project_detail, name="detail"),
    path("<uuid:pk>/edit/", views.project_update, name="update"),
    path("<uuid:pk>/members/add/", views.project_add_member, name="add_member"),
    path(
        "<uuid:pk>/teams/<uuid:team_id>/disconnect/",
        views.project_disconnect_team,
        name="disconnect_team",
    ),
]
