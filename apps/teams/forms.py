from __future__ import annotations

from django import forms

from .models import Team, TeamMembership, TeamRole


class TeamForm(forms.ModelForm):
    class Meta:
        model = Team
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 3}),
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)

    def clean_name(self) -> str:
        name = self.cleaned_data["name"].strip()
        qs = Team.objects.filter(organization=self.organization, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A team with this name already exists.")
        return name


class TeamMemberForm(forms.Form):
    user = forms.ModelChoiceField(
        queryset=None,  # set in __init__
        widget=forms.Select(attrs={"class": "input"}),
    )
    role = forms.ChoiceField(
        choices=TeamRole.choices,
        initial=TeamRole.MEMBER,
        widget=forms.Select(attrs={"class": "input"}),
    )

    def __init__(self, *args, team: Team, **kwargs):
        from apps.accounts.models import User

        self.team = team
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(
            memberships__organization=team.organization,
            memberships__is_active=True,
        ).exclude(team_memberships__team=team)
        self.fields["user"].label_from_instance = lambda user: user.email


class TeamMembershipRoleForm(forms.ModelForm):
    class Meta:
        model = TeamMembership
        fields = ("role",)
        widgets = {"role": forms.Select(attrs={"class": "input"})}
