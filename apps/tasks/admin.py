from __future__ import annotations

from django.contrib import admin

from .models import Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "organization",
        "project",
        "team",
        "status",
        "priority",
        "assignee",
        "due_date",
    )
    list_filter = ("status", "priority", "organization", "team")
    search_fields = ("title", "description", "assignee__email", "team__name")
    autocomplete_fields = (
        "organization",
        "project",
        "team",
        "assignee",
        "created_by",
    )
    date_hierarchy = "created_at"
    list_select_related = ("organization", "project", "team", "assignee")
    readonly_fields = ("completed_at", "created_at", "updated_at")
