"""Custom user model and manager.

Django strongly recommends a custom user model at project start; swapping it
after the first migration is costly. DeskFlow authenticates by email because
organizations invite colleagues by email address.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone

from apps.core.identifiers import uuid7


class UserQuerySet(models.QuerySet["User"]):
    """Keep the email-verification invariant when ``save()`` is bypassed.

    ``update()`` and ``bulk_update()`` never call ``Model.save()``, so an
    address written through either path would otherwise keep the previous
    verification. Both are guarded here, which makes the model the single
    boundary for email changes. The guard is deliberately conservative: any
    queryset write that includes ``email`` clears verification even if the
    value happens to be unchanged.
    """

    def update(self, **kwargs):
        if "email" in kwargs:
            kwargs["email_verified_at"] = None
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        # Materialize once: Django consumes ``objs`` itself, and a generator
        # passed here twice would be exhausted by the guard below before the
        # update ran. A list keeps both passes over the same objects.
        objs = list(objs)
        fields = list(fields)
        if "email" in fields:
            for obj in objs:
                obj.email_verified_at = None
            if "email_verified_at" not in fields:
                fields.append("email_verified_at")
        return super().bulk_update(objs, fields, *args, **kwargs)


class UserManager(BaseUserManager["User"]):
    """Manager using the normalized email as the unique identifier."""

    use_in_migrations = True

    def get_queryset(self):
        return UserQuerySet(self.model, using=self._db)

    @staticmethod
    def normalize_email_value(email: str) -> str:
        return email.strip().lower()

    def create_user(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> "User":
        if not email:
            raise ValueError("An email address is required.")
        email = self.normalize_email_value(email)
        extra_fields.setdefault("is_active", True)
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> "User":
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        # Created by an operator who already controls the account; there is no
        # inbox to verify in this flow.
        extra_fields.setdefault("email_verified_at", timezone.now())
        if extra_fields.get("is_staff") is not True:
            raise ValueError("A superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("A superuser must have is_superuser=True.")
        return self.create_user(email, password, **extra_fields)


class ThrottleCounter(models.Model):
    """A durable failed-attempt counter.

    Stored in the database rather than ``LocMemCache`` so that every
    application worker enforces the same limit. Rows are keyed by an abstract
    scope (for example one login pair or one IP address) and are removed when
    the corresponding operation succeeds.
    """

    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    scope = models.CharField(max_length=32)
    identifier = models.CharField(max_length=320)
    failures = models.PositiveIntegerField(default=0)
    window_started_at = models.DateTimeField(default=timezone.now)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "identifier"],
                name="unique_throttle_counter",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.scope}:{self.identifier}"


class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(default=uuid7, editable=False, primary_key=True)
    email = models.EmailField("email address", unique=True, db_index=True)
    full_name = models.CharField(max_length=150, blank=True)
    is_active = models.BooleanField(
        default=True,
        help_text="Inactive users cannot sign in but retain their history.",
    )
    is_staff = models.BooleanField(
        default=False,
        help_text="Grants access to the Django admin site.",
    )
    date_joined = models.DateTimeField(default=timezone.now)
    email_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set when the address owner opens the verification link.",
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"
        ordering = ["email"]

    def __str__(self) -> str:
        return self.email

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def display_name(self) -> str:
        return self.full_name or self.email.split("@")[0]

    def get_short_name(self) -> str:
        return self.display_name

    def get_full_name(self) -> str:
        return self.full_name or self.email

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.email:
            self.email = UserManager.normalize_email_value(self.email)

        # Verification proves ownership of one specific address. Changing the
        # address discards that proof; otherwise an administrator editing an
        # email would silently mark an unproven address verified.
        update_fields = kwargs.get("update_fields")
        email_written = update_fields is None or "email" in update_fields
        if self.pk and email_written:
            previous_email = (
                type(self)
                .objects.filter(pk=self.pk)
                .values_list("email", flat=True)
                .first()
            )
            if (
                previous_email is not None
                and previous_email.lower() != self.email.lower()
            ):
                self.email_verified_at = None
                if update_fields is not None:
                    kwargs["update_fields"] = set(update_fields) | {"email_verified_at"}

        super().save(*args, **kwargs)
