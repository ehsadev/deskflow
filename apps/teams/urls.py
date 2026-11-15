from __future__ import annotations

from django.urls import path

from . import views

app_name = "teams"

urlpatterns = [
    path("", views.team_list, name="list"),
    path("new/", views.team_create, name="create"),
    path("<uuid:pk>/", views.team_detail, name="detail"),
    path("<uuid:pk>/members/add/", views.team_add_member, name="add_member"),
    path(
        "<uuid:pk>/members/<uuid:membership_id>/role/",
        views.team_update_member,
        name="update_member",
    ),
    path(
        "<uuid:pk>/members/<uuid:membership_id>/remove/",
        views.team_remove_member,
        name="remove_member",
    ),
]
