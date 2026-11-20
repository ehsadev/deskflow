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


class MembershipRoleForm(forms.Form):
    """Choose one of the organization's role instances.

    ``membership_type`` is deliberately absent: a type is not a form field and
    changes only through ``convert_membership_type``. The submitted value is the
    role key, resolved against this organization inside the transaction that
    writes the change, so a template cannot offer a template or a foreign role.
    """

    organization_role = forms.ModelChoiceField(
        queryset=None,  # set in __init__
        to_field_name="key",
        label="Role",
        widget=forms.Select(attrs={"class": "input"}),
    )

    def __init__(self, *args, organization, acting_membership: Membership, **kwargs):
        from apps.access.models import Role as AccessRole

        self.organization = organization
        self.acting_membership = acting_membership
        super().__init__(*args, **kwargs)
        self.fields["organization_role"].queryset = AccessRole.objects.filter(
            organization=organization,
            scope_type="organization",
            is_active=True,
        ).order_by("name")


class InvitationRoleForm(forms.ModelForm):
    class Meta:
        model = Invitation
        fields = ("role",)
        widgets = {"role": forms.Select(attrs={"class": "input"})}
        labels = {"role": "Role for when the invitation is accepted"}
