from __future__ import annotations

from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("healthz/live/", views.livez, name="livez"),
    path("healthz/", views.healthz, name="healthz"),
]
