from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.organizations.permissions import organization_required, require_role
from apps.organizations.roles import Role, role_at_least

from .forms import TeamForm, TeamMemberForm, TeamMembershipRoleForm
from .models import Team, TeamMembership, TeamRole


def can_manage_team(request: HttpRequest, team: Team) -> bool:
    """Whether the caller may manage this specific team's membership.

    Organization administrators manage every team in their organization; a
    team manager manages only the team where they hold that role. This is the
    single predicate behind both the rendered controls and the endpoints, so
    the two cannot disagree. It never grants organization-wide powers.
    """
    if role_at_least(request.membership.role, Role.ADMIN):
        return True
    return TeamMembership.objects.filter(
        team=team,
        user=request.user,
        role=TeamRole.MANAGER,
    ).exists()


def require_team_manager(request: HttpRequest, team: Team) -> None:
    """Reject callers who cannot manage this team (403, never a redirect)."""
    if not can_manage_team(request, team):
        raise PermissionDenied("Your role does not allow managing this team.")


@organization_required
def team_list(request: HttpRequest) -> HttpResponse:
    teams = (
        Team.objects.filter(organization=request.organization)
        .annotate(member_count=Count("memberships"))
        .order_by("name")
    )
    return render(request, "teams/team_list.html", {"teams": teams})


@organization_required
def team_create(request: HttpRequest) -> HttpResponse:
    require_role(request.membership, Role.ADMIN)
    if request.method == "POST":
        form = TeamForm(request.POST, organization=request.organization)
        if form.is_valid():
            team = form.save(commit=False)
            team.organization = request.organization
            team.created_by = request.user
            try:
                team.save()
            except IntegrityError:
                form.add_error("name", "A team with this name already exists.")
            else:
                messages.success(request, f"Team “{team.name}” created.")
                return redirect("teams:detail", pk=team.pk)
    else:
        form = TeamForm(organization=request.organization)
    return render(request, "teams/team_form.html", {"form": form})


def _get_team(request: HttpRequest, pk) -> Team:
    team = get_object_or_404(Team, pk=pk, organization=request.organization)
    return team


@organization_required
def team_detail(request: HttpRequest, pk) -> HttpResponse:
    team = _get_team(request, pk)
    memberships = team.memberships.select_related("user").order_by("user__email")
    return render(
        request,
        "teams/team_detail.html",
        {
            "team": team,
            "memberships": memberships,
            "member_form": TeamMemberForm(team=team),
            "can_manage": can_manage_team(request, team),
        },
    )


@organization_required
@require_POST
def team_add_member(request: HttpRequest, pk) -> HttpResponse:
    team = _get_team(request, pk)
    require_team_manager(request, team)
    form = TeamMemberForm(request.POST, team=team)
    if form.is_valid():
        membership = TeamMembership(
            team=team,
            user=form.cleaned_data["user"],
            role=form.cleaned_data["role"],
        )
        try:
            membership.full_clean()
            membership.save()
        except Exception as exc:  # ValidationError from clean()
            messages.error(request, "; ".join(getattr(exc, "messages", [str(exc)])))
        else:
            messages.success(request, "Team member added.")
    else:
        messages.error(request, "Choose a valid organization member and role.")
    return redirect("teams:detail", pk=team.pk)


@organization_required
@require_POST
def team_update_member(request: HttpRequest, pk, membership_id) -> HttpResponse:
    team = _get_team(request, pk)
    require_team_manager(request, team)
    membership = get_object_or_404(TeamMembership, pk=membership_id, team=team)
    form = TeamMembershipRoleForm(request.POST, instance=membership)
    if form.is_valid():
        form.save()
        messages.success(request, "Team role updated.")
    else:
        messages.error(request, "Invalid team role.")
    return redirect("teams:detail", pk=team.pk)


@organization_required
@require_POST
def team_remove_member(request: HttpRequest, pk, membership_id) -> HttpResponse:
    team = _get_team(request, pk)
    require_team_manager(request, team)
    membership = get_object_or_404(TeamMembership, pk=membership_id, team=team)
    membership.delete()
    messages.success(request, "Team member removed.")
    return redirect("teams:detail", pk=team.pk)
