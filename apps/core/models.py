"""Genuinely shared helpers.

Only functionality used by at least two domain apps belongs here.
"""

from __future__ import annotations

from django.db import models

from .identifiers import uuid7


class TimeStampedModel(models.Model):
    """Abstract base adding immutable creation and mutable update timestamps."""

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PublicIdentifiedModel(TimeStampedModel):
    """Adds an immutable UUIDv7 public identifier to a domain entity.

    The integer primary key stays in place so existing foreign keys, joins,
    admin URLs, and route converters keep working; both values identify the
    same row, so no data is re-keyed. New public surfaces (the API today, URL
    routes in a later step) can reference the UUID instead of the sequence.
    """

    public_id = models.UUIDField(default=uuid7, unique=True, editable=False)

    class Meta:
        abstract = True
