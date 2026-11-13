"""GET filter forms for the operational administration reports.

Plain `forms.Form` subclasses rather than a filter library: three reports with a
handful of choices do not justify a dependency, and a form already gives
validation, the select markup, and re-population from the query string.

These are read-only filters. Nothing here writes, so no CSRF token is involved.
"""

from __future__ import annotations

from django import forms

from apps.notifications.models import Channel, DeliveryStatus
from apps.organizations.models import Organization
from apps.tasks.models import TaskStatus


def _with_empty_choice(label: str, choices) -> list[tuple[str, str]]:
    return [("", label), *choices]


class TaskReportFilterForm(forms.Form):
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.order_by("name"),
        required=False,
        empty_label="All organizations",
        label="Organization",
    )
    status = forms.ChoiceField(
        choices=_with_empty_choice("Any status", TaskStatus.choices),
        required=False,
        label="Status",
    )


class TicketReportFilterForm(forms.Form):
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.order_by("name"),
        required=False,
        empty_label="All organizations",
        label="Organization",
    )


class DeliveryReportFilterForm(forms.Form):
    channel = forms.ChoiceField(
        choices=_with_empty_choice("All channels", Channel.choices),
        required=False,
        label="Channel",
    )
    status = forms.ChoiceField(
        choices=_with_empty_choice("Any status", DeliveryStatus.choices),
        required=False,
        label="Status",
    )


__all__ = [
    "DeliveryReportFilterForm",
    "TaskReportFilterForm",
    "TicketReportFilterForm",
]
