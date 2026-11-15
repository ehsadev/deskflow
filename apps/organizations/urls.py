from __future__ import annotations

from django.urls import path

from . import views

app_name = "organizations"

urlpatterns = [
    path("organizations/", views.organization_list, name="list"),
    path("organizations/new/", views.organization_create, name="create"),
    path(
        "organizations/<slug:slug>/switch/",
        views.organization_switch,
        name="switch",
    ),
    path(
        "organizations/<slug:slug>/members/invite/",
        views.invite_member,
        name="invite_member",
    ),
    path(
        "organizations/<slug:slug>/members/<uuid:membership_id>/role/",
        views.update_member_role,
        name="update_member_role",
    ),
    path(
        "organizations/<slug:slug>/members/<uuid:membership_id>/remove/",
        views.remove_member_view,
        name="remove_member",
    ),
    path("organizations/<slug:slug>/", views.organization_detail, name="detail"),
    path(
        "invitations/<uuid:token>/", views.accept_invitation, name="accept_invitation"
    ),
]
