from __future__ import annotations

from django.contrib import admin

from .models import Activity, Comment


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("created_at", "verb", "summary", "actor", "organization")
    list_filter = ("verb", "organization")
    search_fields = ("summary", "actor__email")
    date_hierarchy = "created_at"
    readonly_fields = (
        "organization",
        "actor",
        "verb",
        "summary",
        "task",
        "ticket",
        "project",
        "metadata",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request, obj=None) -> bool:  # noqa: ARG002
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        # Deleting is editing with fewer steps: an audit row that can be
        # removed proves as little as one that can be rewritten.
        return False


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ("created_at", "author", "organization", "task", "ticket")
    list_filter = ("organization",)
    search_fields = ("body", "author__email")
