from __future__ import annotations

from django.urls import path

from . import views

app_name = "tickets"

urlpatterns = [
    path("", views.ticket_list, name="list"),
    path("new/", views.ticket_create, name="create"),
    path("<uuid:pk>/", views.ticket_detail, name="detail"),
    path("<uuid:pk>/edit/", views.ticket_update, name="update"),
    path("<uuid:pk>/status/", views.ticket_change_status, name="change_status"),
    path("<uuid:pk>/assign/", views.ticket_assign, name="assign"),
    path("<uuid:pk>/comment/", views.ticket_comment, name="comment"),
]
