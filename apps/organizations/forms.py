from __future__ import annotations

from django import forms

from .models import Invitation, Membership, Organization
from .roles import Role


class OrganizationForm(forms.ModelForm):
    class Meta:
        model = Organization
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 4}),
        }


class InvitationForm(forms.Form):
    """Invite or directly add a member by email."""

    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"class": "input", "autocomplete": "email"})
    )
    role = forms.ChoiceField(
        choices=[
            (Role.MEMBER, "Member"),
            (Role.ADMIN, "Administrator"),
        ],
        initial=Role.MEMBER,
        widget=forms.Select(attrs={"class": "input"}),
    )

    def clean_email(self) -> str:
        return self.cleaned_data["email"].strip().lower()


class MembershipRoleForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ("role",)
        widgets = {"role": forms.Select(attrs={"class": "input"})}

    def __init__(self, *args, acting_membership: Membership, **kwargs):
        self.acting_membership = acting_membership
        super().__init__(*args, **kwargs)
        # Only an owner may mint another owner.
        if acting_membership.role != Role.OWNER:
            self.fields["role"].choices = [
                (value, label)
                for value, label in self.fields["role"].choices
                if value != Role.OWNER
            ]

    def clean_role(self) -> str:
        role = self.cleaned_data["role"]
        if role == Role.OWNER and self.acting_membership.role != Role.OWNER:
            raise forms.ValidationError("Only an owner can grant the owner role.")
        if (
            self.instance.pk
            and self.instance.role == Role.OWNER
            and role != Role.OWNER
            and self.instance.organization.memberships.filter(
                role=Role.OWNER, is_active=True
            ).count()
            <= 1
        ):
            raise forms.ValidationError("An organization must keep at least one owner.")
        return role


class InvitationRoleForm(forms.ModelForm):
    class Meta:
        model = Invitation
        fields = ("role",)
        widgets = {"role": forms.Select(attrs={"class": "input"})}
        labels = {"role": "Role for when the invitation is accepted"}
