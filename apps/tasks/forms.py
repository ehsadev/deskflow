from __future__ import annotations

from django import forms

from apps.accounts.models import User
from apps.projects.models import Project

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
        self.fields["project"].queryset = Project.objects.filter(
            organization=organization, status__in=["planned", "active", "on_hold"]
        )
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
