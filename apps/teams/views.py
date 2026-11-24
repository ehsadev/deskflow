from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.access.integration import (
    ADMIN,
    ADMIN_OR_TEAM_MANAGER,
    decision,
    permission_map,
    permission_required,
    require,
    visible_teams,
)
from apps.organizations.permissions import organization_required, permissions_for

from .forms import TeamForm, TeamMemberForm, TeamMembershipRoleForm
from .models import Team, TeamMembership
from .services import (
    add_team_member,
    create_team,
    remove_team_member,
    set_team_member_role,
)


@organization_required
def team_list(request: HttpRequest) -> HttpResponse:
    teams = (
        visible_teams(request)
        .annotate(member_count=Count("memberships"))
        .order_by("name")
    )
    return render(
        request,
        "teams/team_list.html",
        {
            "teams": teams,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


@organization_required
@permission_required("organization.manage_teams", legacy=ADMIN)
def team_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = TeamForm(request.POST, organization=request.organization)
        if form.is_valid():
            # Creation and the creator's manager row are one transaction in the
            # service; a team must never exist without someone able to admin it.
            try:
                team = create_team(
                    organization=request.organization,
                    name=form.cleaned_data["name"],
                    description=form.cleaned_data["description"],
                    actor=request.user,
                )
            except IntegrityError:
                form.add_error("name", "A team with this name already exists.")
            except ValidationError as exc:
                form.add_error(None, "; ".join(exc.messages))
            else:
                messages.success(request, f"Team “{team.name}” created.")
                return redirect("teams:detail", pk=team.pk)
    else:
        form = TeamForm(organization=request.organization)
    return render(
        request,
        "teams/team_form.html",
        {
            "form": form,
            "permissions": permission_map(permissions_for(request), request=request),
        },
    )


def _get_team(request: HttpRequest, pk) -> Team:
    """A team the caller is admitted to, or 404 (design §8.1, §14.1)."""
    team = get_object_or_404(visible_teams(request), pk=pk)
    require(request, "team.view", team=team)
    return team


@organization_required
def team_detail(request: HttpRequest, pk) -> HttpResponse:
    from apps.access.models import Role

    team = _get_team(request, pk)
    can_manage = decision(
        request, "team.manage_members", team=team, legacy=ADMIN_OR_TEAM_MANAGER
    )
    memberships = (
        team.memberships.select_related("user", "role")
        .filter(is_active=True)
        .order_by("user__email")
    )
    role_options = [
        (role.key, role.name)
        for role in Role.objects.filter(
            organization=request.organization,
            scope_type="team",
            is_active=True,
        ).order_by("name")
    ]
    return render(
        request,
        "teams/team_detail.html",
        {
            "team": team,
            "memberships": memberships,
            "member_form": TeamMemberForm(team=team) if can_manage else None,
            # Kept as the direct answer for callers (and tests) that want one
            # boolean instead of the whole map.
            "can_manage": can_manage,
            "role_options": role_options,
            "permissions": permission_map(
                permissions_for(request), team=team, request=request
            ),
        },
    )


@organization_required
@require_POST
def team_add_member(request: HttpRequest, pk) -> HttpResponse:
    team = _get_team(request, pk)
    require(
        request,
        "team.manage_members",
        team=team,
        legacy=ADMIN_OR_TEAM_MANAGER,
        message="Your role does not allow managing this team.",
    )
    form = TeamMemberForm(request.POST, team=team)
    if form.is_valid():
        try:
            add_team_member(
                team=team,
                user=form.cleaned_data["user"],
                role=form.cleaned_data["role"],
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Team member added.")
    else:
        messages.error(request, "Choose a valid organization member and role.")
    return redirect("teams:detail", pk=team.pk)


@organization_required
@require_POST
def team_update_member(request: HttpRequest, pk, membership_id) -> HttpResponse:
    team = _get_team(request, pk)
    require(
        request,
        "team.manage_members",
        team=team,
        legacy=ADMIN_OR_TEAM_MANAGER,
        message="Your role does not allow managing this team.",
    )
    membership = get_object_or_404(TeamMembership, pk=membership_id, team=team)
    form = TeamMembershipRoleForm(request.POST, team=team)
    if form.is_valid():
        try:
            set_team_member_role(
                membership=membership,
                role=form.cleaned_data["role"],
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Team role updated.")
    else:
        messages.error(request, "Invalid team role.")
    return redirect("teams:detail", pk=team.pk)


@organization_required
@require_POST
def team_remove_member(request: HttpRequest, pk, membership_id) -> HttpResponse:
    team = _get_team(request, pk)
    require(
        request,
        "team.manage_members",
        team=team,
        legacy=ADMIN_OR_TEAM_MANAGER,
        message="Your role does not allow managing this team.",
    )
    membership = get_object_or_404(TeamMembership, pk=membership_id, team=team)
    try:
        remove_team_member(membership=membership, actor=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(request, "Team member removed.")
    return redirect("teams:detail", pk=team.pk)
