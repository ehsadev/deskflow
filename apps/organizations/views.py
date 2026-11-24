from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.access.integration import (
    ADMIN,
    MEMBER,
    OWNER,
    decision_for_membership,
    permission_map,
)
from apps.access.models import Role as AccessRole
from apps.access.services import permission_codes_for_role
from apps.core.http import safe_redirect_target

from .forms import InvitationForm, MembershipRoleForm, OrganizationForm
from .middleware import SESSION_KEY
from .models import Invitation, Membership, MembershipType, Organization
from .services import (
    add_or_invite_member,
    create_organization,
    remove_member,
    set_membership_role,
)
from .session import session_authorization_version_matches


@login_required
def organization_list(request: HttpRequest) -> HttpResponse:
    organizations = [
        membership.organization for membership in getattr(request, "memberships", [])
    ]
    return render(
        request,
        "organizations/organization_list.html",
        {"organizations": organizations},
    )


@login_required
def organization_create(request: HttpRequest) -> HttpResponse:
    if not request.user.is_email_verified:
        messages.error(
            request,
            "Verify your email address before creating an organization.",
        )
        return redirect("accounts:verify_pending")

    if request.method == "POST":
        form = OrganizationForm(request.POST)
        if form.is_valid():
            organization = create_organization(
                name=form.cleaned_data["name"],
                description=form.cleaned_data["description"],
                owner=request.user,
                session=request.session,
            )
            request.session[SESSION_KEY] = str(organization.pk)
            messages.success(request, f"Organization “{organization.name}” created.")
            return redirect("organizations:detail", slug=organization.slug)
    else:
        form = OrganizationForm()
    return render(request, "organizations/organization_form.html", {"form": form})


def _session_membership(request: HttpRequest, organization: Organization):
    """The caller's active membership, or ``None`` when the session is stale.

    These views resolve the organization from the URL rather than from
    ``request.organization``, so they must repeat the Phase 6 session gate
    (design §12 step 2): an entry that is missing, malformed or behind the
    membership's ``authorization_version`` is not a usable membership here
    either. Nothing is repaired.
    """
    membership = (
        Membership.objects.active()
        .filter(organization=organization, user=request.user)
        .first()
    )
    if membership is None or not session_authorization_version_matches(
        request.session, membership
    ):
        return None
    if membership.membership_type == MembershipType.EXTERNAL:
        # Organization pages are internal surfaces (design §9.4); the client
        # entry point that would replace them is Phase 7.
        return None
    return membership


@login_required
def organization_detail(request: HttpRequest, slug: str) -> HttpResponse:
    organization = get_object_or_404(Organization, slug=slug, is_active=True)
    membership = _session_membership(request, organization)
    if membership is None:
        raise PermissionDenied("You do not have access to this organization.")
    if not decision_for_membership(membership, "organization.view", legacy=MEMBER):
        raise PermissionDenied("You do not have access to this organization.")

    permissions = permission_map(membership=membership)
    # The member directory is its own permission (design §10): a plain member
    # holds organization.view, not organization.view_members for every role.
    memberships = (
        Membership.objects.filter(organization=organization)
        .select_related("user")
        .order_by("user__email")
        if permissions["organization_view_members"]
        else Membership.objects.none()
    )
    context = {
        "organization": organization,
        "memberships": memberships,
        "invitation_form": InvitationForm(),
        # Rendered by the member role selector: the same set `MembershipRoleForm`
        # accepts (key as the value), so a custom role is visible and selected
        # correctly instead of silently reading as a legacy value it is not.
        "organization_roles": AccessRole.objects.filter(
            organization=organization,
            scope_type="organization",
            is_active=True,
        ).order_by("name"),
        "can_manage": permissions["organization_manage_members"],
        "permissions": permissions,
        "pending_invitations": organization.invitations.pending().filter(
            expires_at__gt=timezone.now()
        ),
        "membership": membership,
    }
    return render(request, "organizations/organization_detail.html", context)


@login_required
@require_POST
def organization_switch(request: HttpRequest, slug: str) -> HttpResponse:
    membership = get_object_or_404(
        Membership.objects.active().select_related("organization"),
        organization__slug=slug,
        user=request.user,
    )
    if not session_authorization_version_matches(request.session, membership):
        # Selecting a tenant whose session entry is stale would only be undone
        # by the next request's middleware; refusing here says so once.
        raise PermissionDenied("Sign in again to use this organization.")
    request.session[SESSION_KEY] = str(membership.organization_id)
    return redirect(
        safe_redirect_target(
            request,
            request.POST.get("next"),
            fallback="dashboard:index",
        )
    )


@login_required
@require_POST
def invite_member(request: HttpRequest, slug: str) -> HttpResponse:
    organization = get_object_or_404(Organization, slug=slug, is_active=True)
    membership = _session_membership(request, organization)
    if not decision_for_membership(
        membership, "organization.manage_members", legacy=ADMIN
    ):
        raise PermissionDenied("Your role does not allow this action.")

    form = InvitationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid email address and role.")
        return redirect("organizations:detail", slug=organization.slug)

    try:
        outcome, obj = add_or_invite_member(
            organization=organization,
            email=form.cleaned_data["email"],
            role=form.cleaned_data["role"],
            invited_by=request.user,
        )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("organizations:detail", slug=organization.slug)

    if outcome == "membership":
        messages.success(request, f"{obj.user.email} was added to the organization.")
    else:
        messages.success(
            request,
            f"Invitation created for {obj.email}. Share this link: "
            f"/invitations/{obj.token}/",
        )
    return redirect("organizations:detail", slug=organization.slug)


@login_required
@require_POST
def update_member_role(request: HttpRequest, slug: str, membership_id) -> HttpResponse:
    organization = get_object_or_404(Organization, slug=slug, is_active=True)
    acting = _session_membership(request, organization)
    if not decision_for_membership(acting, "organization.manage_members", legacy=ADMIN):
        raise PermissionDenied("Your role does not allow this action.")
    target = get_object_or_404(Membership, pk=membership_id, organization=organization)
    # Ownership is the organization.transfer_ownership capability, never a role
    # string: a member holding it may not be demoted by somebody who does not.
    target_is_owner = "organization.transfer_ownership" in permission_codes_for_role(
        target.organization_role
    )
    if target_is_owner and not decision_for_membership(
        acting, "organization.transfer_ownership", legacy=OWNER
    ):
        raise PermissionDenied("Only an owner can change an owner's role.")

    form = MembershipRoleForm(
        request.POST, organization=organization, acting_membership=acting
    )
    if form.is_valid():
        try:
            set_membership_role(
                membership=target,
                role=form.cleaned_data["organization_role"],
                actor=request.user,
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Role updated.")
    else:
        messages.error(
            request,
            "; ".join(form.errors.get("organization_role", ["Invalid role."])),
        )
    return redirect("organizations:detail", slug=organization.slug)


@login_required
@require_POST
def remove_member_view(request: HttpRequest, slug: str, membership_id) -> HttpResponse:
    organization = get_object_or_404(Organization, slug=slug, is_active=True)
    acting = _session_membership(request, organization)
    if not decision_for_membership(acting, "organization.manage_members", legacy=ADMIN):
        raise PermissionDenied("Your role does not allow this action.")
    target = get_object_or_404(Membership, pk=membership_id, organization=organization)
    try:
        affected = remove_member(membership=target, acting_membership=acting)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        announced = []
        if affected["projects"]:
            announced.append(f"{len(affected['projects'])} project")
        if affected["teams"]:
            announced.append(f"{len(affected['teams'])} team")
        suffix = (
            " Access to " + " and ".join(announced) + " assignment(s) was revoked."
            if announced
            else ""
        )
        messages.success(request, f"Member removed.{suffix}")
    return redirect("organizations:detail", slug=organization.slug)


@login_required
def accept_invitation(request: HttpRequest, token) -> HttpResponse:
    invitation = get_object_or_404(Invitation, token=token)
    if not invitation.is_actionable:
        messages.error(request, "This invitation is no longer valid.")
        return redirect("core:home")
    if request.user.email.lower() != invitation.email.lower():
        raise PermissionDenied(
            "This invitation was issued to a different email address."
        )
    if not request.user.is_email_verified:
        messages.error(
            request, "Verify your email address before accepting this invitation."
        )
        return redirect("accounts:verify_pending")

    try:
        membership = invitation.accept(request.user, session=request.session)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("core:home")

    request.session[SESSION_KEY] = str(membership.organization_id)
    messages.success(
        request,
        f"You joined “{membership.organization.name}” as {membership.get_role_display()}.",
    )
    return redirect("dashboard:index")
