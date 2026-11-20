from __future__ import annotations

from django.contrib import admin

from .models import Invitation, Membership, MembershipTransition, Organization


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    autocomplete_fields = ("user",)
    # A type and an organization role are never admin write fields: they change
    # only through the membership services (design §9.6).
    readonly_fields = (
        "created_at",
        "updated_at",
        "organization_role",
        "membership_type",
        "authorization_version",
        "legacy_role",
    )


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [MembershipInline]
    readonly_fields = ("created_at", "updated_at")


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "organization",
        "legacy_role",
        "organization_role",
        "membership_type",
        "is_active",
        "created_at",
    )
    list_filter = ("membership_type", "legacy_role", "is_active", "organization")
    search_fields = ("user__email", "organization__name")
    autocomplete_fields = ("user", "organization")
    # Staff-only platform tooling; the type and the role are read-only here so a
    # change form can never submit either (AC-13, migration plan §9.7).
    readonly_fields = (
        "created_at",
        "updated_at",
        "membership_type",
        "organization_role",
        "authorization_version",
        # Derived from the role by the services and the dual-write hook, never
        # authored: a hand-typed compatibility value could claim a legacy
        # privilege the assigned role does not have (migration plan §5.4).
        "legacy_role",
    )


@admin.register(MembershipTransition)
class MembershipTransitionAdmin(admin.ModelAdmin):
    """Read-only audit view of membership-type transitions."""

    list_display = (
        "created_at",
        "organization",
        "user",
        "previous_type",
        "new_type",
        "actor",
    )
    list_filter = ("previous_type", "new_type", "organization")
    search_fields = ("user__email", "organization__name")
    readonly_fields = [field.name for field in MembershipTransition._meta.fields]

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("email", "organization", "role", "expires_at", "accepted_at")
    list_filter = ("role", "organization")
    search_fields = ("email", "organization__name")
    readonly_fields = ("token", "created_at", "updated_at", "accepted_at")
    exclude = ("invited_by",)
