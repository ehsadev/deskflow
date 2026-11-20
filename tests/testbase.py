"""Shared bases for tests that need real commits or a migrated database."""

from __future__ import annotations

from django.core.management import call_command
from django.test import TransactionTestCase


class SerializedRollbackTestCase(TransactionTestCase):
    """A ``TransactionTestCase`` that restores the migrated seed state.

    Django restores the serialized migration state as part of ``setUpClass``,
    *before* anything has been flushed for this process. When an earlier class
    already flushed (and so let ``post_migrate`` recreate the content types), the
    restore inserts rows that are already there and fails on
    ``django_content_type``'s unique constraint.

    Flushing first makes that restore idempotent: the class starts empty and
    gets exactly the migration state, and later classes still see the seeded
    content types, permissions and role templates. Without the restore a class
    that reverses schema would delete the seed data for every class after it.
    """

    serialized_rollback = True

    @classmethod
    def setUpClass(cls):
        for alias in cls._databases_names(include_mirrors=False):
            call_command(
                "flush",
                verbosity=0,
                interactive=False,
                database=alias,
                reset_sequences=False,
                inhibit_post_migrate=True,
            )
        super().setUpClass()
