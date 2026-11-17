from __future__ import annotations

from django import forms
from django.db.models import Q

from apps.accounts.models import User
from apps.projects.models import OPEN_PROJECT_STATUSES, Project

from .models import Task, TaskPriority, TaskStatus


class TaskForm(forms.ModelForm):
    """Create/edit form.

    Status is intentionally excluded: it changes only through the explicit
    transition actions, which enforce the state machine.
    """

    class Meta:
        model = Task
        fields = ("title", "description", "project", "priority", "assignee", "due_date")
        widgets = {
            "title": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 5}),
            "project": forms.Select(attrs={"class": "input"}),
            "priority": forms.Select(attrs={"class": "input"}),
            "assignee": forms.Select(attrs={"class": "input"}),
            "due_date": forms.DateInput(attrs={"class": "input", "type": "date"}),
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        # New tasks only go into projects that accept them. An existing task's
        # own project stays selectable even after it closes, so editing that task
        # does not fail; any *other* closed project remains unavailable, which
        # keeps the move-into-a-closed-project rule explicit.
        projects = Project.objects.filter(
            organization=organization, status__in=OPEN_PROJECT_STATUSES
        )
        if self.instance.pk and self.instance.project_id:
            projects = Project.objects.filter(organization=organization).filter(
                Q(status__in=OPEN_PROJECT_STATUSES) | Q(pk=self.instance.project_id)
            )
        self.fields["project"].queryset = projects
        self.fields["assignee"].queryset = User.objects.filter(
            memberships__organization=organization, memberships__is_active=True
        ).order_by("email")
        self.fields["assignee"].required = False
        self.fields["assignee"].empty_label = "Unassigned"


class TaskFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search")
    status = forms.ChoiceField(
        required=False,
        choices=[("", "Any status"), *TaskStatus.choices],
    )
    priority = forms.ChoiceField(
        required=False,
        choices=[("", "Any priority"), *TaskPriority.choices],
    )
    assignee = forms.ChoiceField(
        required=False,
        choices=[("", "Anyone"), ("me", "Assigned to me"), ("none", "Unassigned")],
    )
    project = forms.ChoiceField(required=False, choices=[("", "All projects")])

    def __init__(self, *args, organization, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].choices = [
            ("", "All projects"),
            *Project.objects.filter(organization=organization).values_list(
                "pk", "name"
            ),
        ]
        for field in self.fields.values():
            field.widget.attrs["class"] = "input"
