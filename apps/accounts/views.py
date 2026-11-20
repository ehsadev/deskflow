from __future__ import annotations

import logging

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.http import require_GET, require_POST

from . import throttling
from .forms import (
    EmailAuthenticationForm,
    PasswordChangeForm,
    ProfileForm,
    RegistrationForm,
    ResendVerificationForm,
)
from .models import User
from .services import send_verification_email
from .tokens import email_verification_token

logger = logging.getLogger(__name__)


class DeskFlowLoginView(LoginView):
    """Sign-in, and the only place the authorization-version map is rebuilt.

    ``login()`` has already rotated the session key when ``form_valid`` runs, so
    the map is written into the re-established session rather than merged into
    one that was never re-authenticated (design §9.5).
    """

    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        from apps.organizations.session import (
            establish_authorization_versions,
        )

        response = super().form_valid(form)
        establish_authorization_versions(self.request.session, form.get_user())
        return response


class DeskFlowLogoutView(LogoutView):
    next_page = reverse_lazy("accounts:login")


class DeskFlowPasswordResetView(PasswordResetView):
    """Request a reset link.

    The response is the same redirect whether or not the address exists or the
    request is over the allowance; the stock form only sends mail for an active
    account with a usable password.
    """

    template_name = "accounts/password_reset_form.html"
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")

    def form_valid(self, form):
        if not throttling.password_reset_allowed(
            self.request, form.cleaned_data["email"]
        ):
            return HttpResponseRedirect(self.get_success_url())
        return super().form_valid(form)


class DeskFlowPasswordResetDoneView(PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


class DeskFlowPasswordResetConfirmView(PasswordResetConfirmView):
    """Set a new password from a single-use, expiring token.

    Completing the reset changes the password hash, which invalidates every
    other session through Django's session auth hash check.
    """

    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")


class DeskFlowPasswordResetCompleteView(PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"


def register(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("core:home")

    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            # No session yet: the address is unproven until the link is opened.
            send_verification_email(request, user)
            messages.success(
                request,
                "Your account has been created. Check your inbox for a "
                "verification link.",
            )
            return redirect("accounts:verify_sent")
    else:
        form = RegistrationForm()

    return render(request, "accounts/register.html", {"form": form})


@require_GET
def verification_sent(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "accounts/verification_sent.html",
        {"form": ResendVerificationForm()},
    )


@login_required
def verification_pending(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "accounts/verification_pending.html",
        {"form": ResendVerificationForm(initial={"email": request.user.email})},
    )


@require_GET
def verify_email(request: HttpRequest, uidb64: str, token: str) -> HttpResponse:
    user = None
    try:
        pk = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=pk)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if (
        user is not None
        and not user.is_email_verified
        and email_verification_token.check_token(user, token)
    ):
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at"])
        messages.success(request, "Your email address is verified. You can sign in.")
        return redirect("accounts:login")

    messages.error(request, "This verification link is invalid or has expired.")
    return redirect("accounts:login")


@require_POST
def resend_verification(request: HttpRequest) -> HttpResponse:
    form = ResendVerificationForm(request.POST)
    if form.is_valid():
        email = form.cleaned_data["email"]
        if throttling.verification_resend_allowed(request, email):
            user = User.objects.filter(
                email__iexact=email,
                is_active=True,
                email_verified_at__isnull=True,
            ).first()
            if user is not None:
                send_verification_email(request, user)
        messages.info(
            request,
            "If that address still needs verification, a new link is on its way.",
        )
    return redirect("accounts:verify_sent")


@login_required
def profile(request: HttpRequest) -> HttpResponse:
    profile_form = ProfileForm(instance=request.user)
    password_form = PasswordChangeForm(user=request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "profile":
            profile_form = ProfileForm(request.POST, instance=request.user)
            if profile_form.is_valid():
                profile_form.save()
                messages.success(request, "Profile updated.")
                return redirect("accounts:profile")
        elif action == "password":
            password_form = PasswordChangeForm(user=request.user, data=request.POST)
            if password_form.is_valid():
                password_form.save()
                update_session_auth_hash(request, request.user)
                messages.success(request, "Password changed.")
                return redirect("accounts:profile")
        else:
            messages.error(request, "Unknown action.")

    return render(
        request,
        "accounts/profile.html",
        {"profile_form": profile_form, "password_form": password_form},
    )
