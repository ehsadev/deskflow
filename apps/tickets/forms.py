from __future__ import annotations

from django import forms

from apps.accounts.models import User

from .models import Ticket, TicketCategory, TicketPriority, TicketStatus


class TicketForm(forms.ModelForm):
    class Meta:
        model = Ticket
        fields = ("subject", "description", "category", "priority", "assignee")
        widgets = {
            "subject": forms.TextInput(attrs={"class": "input"}),
            "description": forms.Textarea(attrs={"class": "input", "rows": 6}),
            "category": forms.Select(attrs={"class": "input"}),
            "priority": forms.Select(attrs={"class": "input"}),
            "assignee": forms.Select(attrs={"class": "input"}),
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = TicketCategory.objects.filter(
            organization=organization
        )
        self.fields["category"].required = False
        self.fields["category"].empty_label = "No category"
        self.fields["assignee"].queryset = User.objects.filter(
            memberships__organization=organization, memberships__is_active=True
        ).order_by("email")
        self.fields["assignee"].required = False
        self.fields["assignee"].empty_label = "Unassigned"


class TicketFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search")
    status = forms.ChoiceField(
        required=False, choices=[("", "Any status"), *TicketStatus.choices]
    )
    priority = forms.ChoiceField(
        required=False, choices=[("", "Any priority"), *TicketPriority.choices]
    )
    scope = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All tickets"),
            ("mine", "Assigned to me"),
            ("requested", "Requested by me"),
            ("unassigned", "Unassigned"),
        ],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "input"
