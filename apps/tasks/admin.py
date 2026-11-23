from __future__ import annotations

from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError

from apps.organizations.models import Membership
from apps.teams.models import TeamMembership

from .models import Task


class TaskAdminForm(forms.ModelForm):
    """The admin is a write path, so it checks a *new* assignment.

    ``Task.clean()`` no longer enforces assignee eligibility — it is
    time-dependent (migration plan §6.10) — so the admin form applies the same
    rule as the services: an assignee or team change must leave the person an
    active member of the organization and of the responsible team, while an
    unrelated edit of an existing ineligible assignment is allowed.
    """

    class Meta:
        model = Task
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        team = cleaned.get("team")
        assignee = cleaned.get("assignee")
        if team is None or assignee is None:
            return cleaned

        adding = self.instance._state.adding
        team_changed = adding or team.pk != self.instance.team_id
        assignee_changed = adding or assignee.pk != self.instance.assignee_id
        if not (team_changed or assignee_changed):
            return cleaned

        organization = cleaned.get("organization")
        if organization is None:
            # The missing field is already a form error; nothing to check yet.
            return cleaned
        if not (
            Membership.objects.active()
            .filter(organization=organization, user=assignee)
            .exists()
        ):
            raise ValidationError(
                {"assignee": "The assignee must be an active organization member."}
            )
        if (
            not TeamMembership.objects.active()
            .filter(team=team, user=assignee)
            .exists()
        ):
            raise ValidationError(
                {
                    "assignee": (
                        "The assignee must be an active member of the responsible team."
                    )
                }
            )
        return cleaned


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    form = TaskAdminForm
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
    # Publication state is a service operation (design §5.10, plan §10.2). The
    # admin must not offer a second way to publish a task, so the fields that
    # decide it are read-only here; `client_title`/`client_summary` stay
    # editable as content, and the paired CHECK refuses a half-published row.
    readonly_fields = (
        "visibility",
        "published_at",
        "published_by",
        "completed_at",
        "created_at",
        "updated_at",
    )
