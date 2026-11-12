from __future__ import annotations

from django.contrib import admin

from .models import Ticket, TicketCategory


@admin.register(TicketCategory)
class TicketCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "organization")
    list_filter = ("organization",)
    search_fields = ("name",)


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = (
        "number",
        "subject",
        "organization",
        "status",
        "priority",
        "requester",
        "assignee",
        "created_at",
    )
    list_filter = ("status", "priority", "organization")
    search_fields = ("subject", "description", "requester__email")
    autocomplete_fields = ("organization", "category", "requester", "assignee")
    readonly_fields = ("number", "resolved_at", "closed_at", "created_at", "updated_at")
    date_hierarchy = "created_at"
    list_select_related = ("organization", "requester", "assignee")
