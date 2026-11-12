from __future__ import annotations

from django.urls import path

from . import views

app_name = "tickets"

urlpatterns = [
    path("", views.ticket_list, name="list"),
    path("new/", views.ticket_create, name="create"),
    path("<int:pk>/", views.ticket_detail, name="detail"),
    path("<int:pk>/edit/", views.ticket_update, name="update"),
    path("<int:pk>/status/", views.ticket_change_status, name="change_status"),
    path("<int:pk>/assign/", views.ticket_assign, name="assign"),
    path("<int:pk>/comment/", views.ticket_comment, name="comment"),
]
