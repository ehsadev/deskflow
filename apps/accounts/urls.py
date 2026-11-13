from __future__ import annotations

from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.DeskFlowLoginView.as_view(), name="login"),
    path("logout/", views.DeskFlowLogoutView.as_view(), name="logout"),
    path("register/", views.register, name="register"),
    path("verify/sent/", views.verification_sent, name="verify_sent"),
    path("verify/pending/", views.verification_pending, name="verify_pending"),
    path("verify/resend/", views.resend_verification, name="resend_verification"),
    path("verify/<uidb64>/<token>/", views.verify_email, name="verify_email"),
    path("profile/", views.profile, name="profile"),
    path(
        "password-reset/",
        views.DeskFlowPasswordResetView.as_view(),
        name="password_reset",
    ),
    path(
        "password-reset/sent/",
        views.DeskFlowPasswordResetDoneView.as_view(),
        name="password_reset_done",
    ),
    path(
        "password-reset/<uidb64>/<token>/",
        views.DeskFlowPasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        views.DeskFlowPasswordResetCompleteView.as_view(),
        name="password_reset_complete",
    ),
]
