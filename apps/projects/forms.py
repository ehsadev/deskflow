from __future__ import annotations

from django import forms

from apps.teams.models import Team

from .models import Project


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ("name", "description", "status", "team", "start_date", "due_date")
        widgets = {
            "name": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 4}),
            "status": forms.Select(attrs={"class": "input"}),
            "team": forms.Select(attrs={"class": "input"}),
            "start_date": forms.DateInput(attrs={"class": "input", "type": "date"}),
            "due_date": forms.DateInput(attrs={"class": "input", "type": "date"}),
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        # `ModelForm._post_clean()` runs `Project.clean()` during form
        # validation, before the view can assign the organization. Without
        # this, a selected team is compared against an unset organization and
        # every project created with a team is rejected.
        self.instance.organization = organization
        self.fields["team"].queryset = Team.objects.filter(organization=organization)
        self.fields["team"].required = False

    def clean_name(self) -> str:
        name = self.cleaned_data["name"].strip()
        qs = Project.objects.filter(organization=self.organization, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A project with this name already exists.")
        return name


class ProjectMemberForm(forms.Form):
    """Add one person to a project with one of the tenant's project roles.

    The choices are the project's organization's own role instances, so a global
    template or another tenant's role is not even offerable; the submitted value
    is the role key, which the service re-resolves and validates inside its
    transaction.
    """

    user = forms.ModelChoiceField(queryset=None)
    role = forms.ModelChoiceField(
        queryset=None,
        to_field_name="key",
        initial="project_contributor",
        widget=forms.Select(attrs={"class": "input"}),
    )

    def __init__(self, *args, project, **kwargs):
        from apps.access.models import Role
        from apps.accounts.models import User

        self.project = project
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(
            memberships__organization=project.organization,
            memberships__is_active=True,
        ).exclude(project_memberships__project=project)
        self.fields["user"].widget.attrs["class"] = "input"
        self.fields["role"].queryset = Role.objects.filter(
            organization=project.organization,
            scope_type="project",
            is_active=True,
        ).order_by("name")
