"""Organization creation must validate the persisted, locked owner."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.accounts.models import User
from apps.organizations.models import Membership, Organization
from apps.organizations.roles import Role
from apps.organizations.services import create_organization

from .factories import make_user


class StaleOwnerVerificationTests(TestCase):
    def test_stale_verified_owner_cannot_create_after_an_email_change(self):
        user = make_user("owner@example.com")
        stale = User.objects.get(pk=user.pk)
        user.email = "moved@example.com"
        user.save()

        with self.assertRaises(ValidationError):
            create_organization(name="Stale", description="", owner=stale)

        self.assertFalse(Organization.objects.filter(name="Stale").exists())
        self.assertFalse(
            Membership.objects.filter(user=user, legacy_role=Role.OWNER).exists()
        )

    def test_stale_verified_owner_cannot_create_after_revocation(self):
        user = make_user("owner@example.com")
        stale = User.objects.get(pk=user.pk)
        User.objects.filter(pk=user.pk).update(email_verified_at=None)

        with self.assertRaises(ValidationError):
            create_organization(name="Revoked", description="", owner=stale)

        self.assertFalse(Organization.objects.filter(name="Revoked").exists())
        self.assertFalse(
            Membership.objects.filter(user=user, legacy_role=Role.OWNER).exists()
        )
