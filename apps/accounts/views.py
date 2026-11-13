from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import (
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse_lazy

from .forms import (
    EmailAuthenticationForm,
    PasswordChangeForm,
    ProfileForm,
    RegistrationForm,
)


class DeskFlowLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True


class DeskFlowLogoutView(LogoutView):
    next_page = reverse_lazy("accounts:login")


class DeskFlowPasswordResetView(PasswordResetView):
    """Request a reset link.

    The response is the same redirect whether or not the address exists; the
    stock form only sends mail for an active account with a usable password.
    """

    template_name = "accounts/password_reset_form.html"
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")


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
            login(request, user, backend="apps.accounts.backends.EmailBackend")
            messages.success(
                request,
                "Your account has been created. Create an organization to get "
                "started, or ask a colleague to invite you to theirs.",
            )
            # A new account has no organization yet; send it where that can be
            # resolved instead of to the dashboard, which needs one.
            return redirect("organizations:list")
    else:
        form = RegistrationForm()

    return render(request, "accounts/register.html", {"form": form})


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
