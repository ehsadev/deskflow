from __future__ import annotations

from django.urls import path

from . import views

app_name = "tasks"

urlpatterns = [
    path("", views.task_list, name="list"),
    path("new/", views.task_create, name="create"),
    path("<uuid:pk>/", views.task_detail, name="detail"),
    path("<uuid:pk>/edit/", views.task_update, name="update"),
    path("<uuid:pk>/status/", views.task_change_status, name="change_status"),
    path("<uuid:pk>/assign/", views.task_assign, name="assign"),
    path("<uuid:pk>/team/", views.task_set_team, name="set_team"),
    path("<uuid:pk>/comment/", views.task_comment, name="comment"),
]
