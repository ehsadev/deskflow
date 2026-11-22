from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.accounts.models import User
from apps.organizations.models import Membership
from apps.projects.models import OPEN_PROJECT_STATUSES, Project, ProjectTeam
from apps.teams.models import Team, TeamMembership

from .models import Task, TaskPriority, TaskStatus


class TaskForm(forms.ModelForm):
    """Create/edit form.

    Status is intentionally excluded: it changes only through the explicit
    transition actions, which enforce the state machine.

    The responsible team is chosen explicitly. It is required for a new task and
    optional only for a row that pre-dates Phase 4, so editing an unreconciled
    task does not silently invent a team. The project/team pair is validated
    server-side in ``clean()``; the browser cannot be the authority.

    Assignee eligibility is checked the same way the services check it: only
    when the edit introduces the assignee or changes the responsible team, and
    then against both the organization and the team. The form always re-submits
    the current assignee, so a person who has since left the team must not freeze
    an unrelated edit (migration plan §6.10).
    """

    class Meta:
        model = Task
        fields = (
            "title",
            "description",
            "project",
            "team",
            "priority",
            "assignee",
            "due_date",
        )
        widgets = {
            "title": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 5}),
            "project": forms.Select(attrs={"class": "input"}),
            "team": forms.Select(attrs={"class": "input"}),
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
        # ``pk`` is populated by the UUIDv7 default before the first save, so
        # "new" must come from ``_state.adding``, never from ``pk``.
        self.fields["team"].required = self.instance._state.adding
        self.fields["team"].empty_label = "Choose a team"

        project = self._selected_project(organization)
        teams = Team.objects.filter(organization=organization)
        if project is not None:
            connected = ProjectTeam.objects.filter(project=project).values_list(
                "team_id", flat=True
            )
            teams = teams.filter(
                Q(pk__in=connected) | Q(pk=getattr(self.instance, "team_id", None))
            )
        self.fields["team"].queryset = teams.order_by("name")

        team = self._selected_team(organization)
        assignees = User.objects.filter(
            memberships__organization=organization, memberships__is_active=True
        )
        if team is not None:
            assignees = assignees.filter(
                team_memberships__team=team, team_memberships__is_active=True
            )
        if not self.instance._state.adding and self.instance.assignee_id:
            # Keep an existing (possibly ineligible) assignee selectable so
            # `clean()` can refuse the state explicitly instead of the form
            # silently clearing it.
            assignees = User.objects.filter(
                Q(pk__in=assignees.values("pk")) | Q(pk=self.instance.assignee_id)
            )
        self.fields["assignee"].queryset = assignees.distinct().order_by("email")
        self.fields["assignee"].required = False
        self.fields["assignee"].empty_label = "Unassigned"

    def _selected_project(self, organization):
        if self.is_bound:
            project_id = self.data.get("project") or None
            if not project_id:
                return None
            try:
                return Project.objects.filter(
                    organization=organization, pk=project_id
                ).first()
            except (ValidationError, ValueError, TypeError):
                return None
        if self.instance._state.adding or not self.instance.project_id:
            return None
        return self.instance.project

    def _selected_team(self, organization):
        if self.is_bound:
            team_id = self.data.get("team") or None
            if not team_id:
                return None
            try:
                return Team.objects.filter(
                    organization=organization, pk=team_id
                ).first()
            except (ValidationError, ValueError, TypeError):
                return None
        if self.instance._state.adding or not self.instance.team_id:
            return None
        return self.instance.team

    def clean(self):
        cleaned = super().clean()
        project = cleaned.get("project")
        team = cleaned.get("team")
        assignee = cleaned.get("assignee")

        if team is None:
            if self.instance._state.adding:
                self.add_error("team", "A responsible team is required.")
        else:
            if project is not None and team.organization_id != project.organization_id:
                self.add_error(
                    "team",
                    "The team must belong to the same organization as the project.",
                )
            elif (
                project is not None
                and not ProjectTeam.objects.filter(project=project, team=team).exists()
            ):
                self.add_error(
                    "team", "The team is not connected to the selected project."
                )
            # Eligibility is time-dependent, so it is enforced on the operation
            # that would introduce or re-validate the assignee, not on every
            # save (plan §6.10). A team change re-validates both conditions: an
            # active team assignment alone is not eligibility.
            team_changed = (
                self.instance._state.adding or team.pk != self.instance.team_id
            )
            assignee_changed = (
                self.instance._state.adding
                or (assignee.pk if assignee is not None else None)
                != self.instance.assignee_id
            )
            if assignee is not None and (assignee_changed or team_changed):
                if (
                    not Membership.objects.active()
                    .filter(organization=self.organization, user=assignee)
                    .exists()
                ):
                    self.add_error(
                        "assignee",
                        "The assignee must be an active organization member.",
                    )
                elif (
                    not TeamMembership.objects.active()
                    .filter(team=team, user=assignee)
                    .exists()
                ):
                    self.add_error(
                        "assignee",
                        "The assignee must be an active member of the responsible team.",
                    )
        return cleaned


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
