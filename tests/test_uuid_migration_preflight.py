"""Preflight and postflight checks of the UUID primary-key migration.

The conversion itself is exercised by the migration rehearsal; these tests pin
the safety boundary that runs before any DDL.
"""

from __future__ import annotations

import importlib

from django.db import connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase

migration = importlib.import_module("apps.core.migrations.0001_uuid_primary_keys")


def _metadata(**overrides) -> dict:
    base = {
        "schema": "public",
        "present": {"accounts_user"},
        "duplicate_tables": [],
        "foreign_keys": [],
        "pk_tables": ["accounts_user"],
        "affected": ["accounts_user"],
        "nullability": {"accounts_user": {"id": True}},
        "constraints": {
            "accounts_user": [("accounts_user_pkey", "p", "PRIMARY KEY (id)")]
        },
        "indexes": {"accounts_user": []},
        "counts": {"accounts_user": 3},
        "promoted": {},
    }
    base.update(overrides)
    return base


def _foreign_key(**overrides) -> dict:
    fk = {
        "constraint": "membership_user_id_fk",
        "child_schema": "public",
        "child_table": "organizations_membership",
        "parent_schema": "public",
        "parent_table": "accounts_user",
        "child_columns": ["user_id"],
        "parent_columns": ["id"],
        "column_count": 1,
    }
    fk.update(overrides)
    return fk


class PreflightRejectionTests(SimpleTestCase):
    def test_supported_schema_produces_a_plan(self):
        plan = migration._preflight(_metadata())

        self.assertEqual(plan["schema"], "public")
        self.assertEqual(plan["fk_columns"], [])
        self.assertEqual(plan["counts"], {"accounts_user": 3})

    def test_single_column_foreign_key_is_planned(self):
        plan = migration._preflight(
            _metadata(
                foreign_keys=[_foreign_key()],
                affected=["accounts_user", "organizations_membership"],
                nullability={
                    "accounts_user": {"id": True},
                    "organizations_membership": {"id": True, "user_id": True},
                },
                constraints={
                    "accounts_user": [],
                    "organizations_membership": [],
                },
                indexes={"accounts_user": [], "organizations_membership": []},
                counts={"accounts_user": 1, "organizations_membership": 2},
            )
        )

        self.assertEqual(
            plan["fk_columns"],
            [("organizations_membership", "user_id", "accounts_user")],
        )

    def test_composite_foreign_key_aborts_with_details(self):
        fk = _foreign_key(
            constraint="membership_composite_fk",
            column_count=2,
            child_columns=["organization_id", "user_id"],
            parent_columns=["id", "id"],
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(_metadata(foreign_keys=[fk]))

        message = str(caught.exception)
        self.assertIn("membership_composite_fk", message)
        self.assertIn("organizations_membership", message)
        self.assertIn("accounts_user", message)
        self.assertIn("composite", message)

    def test_cross_schema_foreign_key_aborts(self):
        fk = _foreign_key(parent_schema="reporting")

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(_metadata(foreign_keys=[fk]))

        self.assertIn("crosses a schema boundary", str(caught.exception))
        self.assertIn("reporting", str(caught.exception))

    def test_identically_named_table_in_another_schema_aborts(self):
        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(
                _metadata(duplicate_tables=[("accounts_user", "archive")])
            )

        self.assertIn("ambiguous", str(caught.exception))
        self.assertIn("archive", str(caught.exception))

    def test_missing_table_aborts(self):
        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(_metadata(present=set()))

        self.assertIn("does not exist", str(caught.exception))

    def test_missing_primary_key_column_aborts(self):
        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(
                _metadata(nullability={"accounts_user": {"email": True}})
            )

        self.assertIn("no `id` column", str(caught.exception))

    def test_exclusion_constraint_aborts(self):
        metadata = _metadata(
            constraints={
                "accounts_user": [
                    ("accounts_user_pkey", "p", "PRIMARY KEY (id)"),
                    (
                        "accounts_user_email_excl",
                        "x",
                        "EXCLUDE USING gist (email WITH =)",
                    ),
                ]
            }
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        message = str(caught.exception)
        self.assertIn("accounts_user_email_excl", message)
        self.assertIn("exclusion", message)

    def test_unsupported_constraint_trigger_aborts(self):
        metadata = _metadata(
            constraints={"accounts_user": [("some_trigger_constraint", "t", "TRIGGER")]}
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        self.assertIn("constraint trigger", str(caught.exception))

    def test_null_promoted_identifier_aborts(self):
        metadata = _metadata(
            promoted={
                "accounts_user": {
                    "nulls": 2,
                    "duplicates": [],
                    "malformed": [],
                }
            }
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        self.assertIn("NULL public_id", str(caught.exception))

    def test_duplicate_promoted_identifier_aborts(self):
        metadata = _metadata(
            promoted={
                "accounts_user": {
                    "nulls": 0,
                    "duplicates": ["01930000-0000-7000-8000-000000000001"],
                    "malformed": [],
                }
            }
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        self.assertIn("duplicate public_id", str(caught.exception))

    def test_non_uuidv7_promoted_identifier_aborts(self):
        metadata = _metadata(
            promoted={
                "accounts_user": {
                    "nulls": 0,
                    "duplicates": [],
                    "malformed": ["9f8b2c1e-0d4a-4e6b-9c2a-1b3d5e7f9a0c"],
                }
            }
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        self.assertIn("not UUIDv7", str(caught.exception))

    def test_temporary_column_collision_aborts(self):
        metadata = _metadata(
            nullability={"accounts_user": {"id": True, "__uuid_id": True}}
        )

        with self.assertRaises(migration.MigrationPreflightError) as caught:
            migration._preflight(metadata)

        self.assertIn("__uuid_", str(caught.exception))


class PreflightIntegrationTests(TestCase):
    """Preflight against the real converted schema is read-only."""

    def _pk_tables(self):
        return ["accounts_user", "projects_project", "organizations_membership"]

    def _schema_fingerprint(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema = current_schema() ORDER BY 1, 2"
            )
            tables = cursor.fetchall()
            cursor.execute(
                "SELECT table_name, column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "ORDER BY table_name, column_name"
            )
            columns = cursor.fetchall()
        return tables, columns

    def test_preflight_is_read_only(self):
        before = self._schema_fingerprint()

        with connection.cursor() as cursor:
            plan = migration._preflight(migration._inspect(cursor, self._pk_tables()))

        after = self._schema_fingerprint()
        self.assertEqual(before, after)
        self.assertIn("projects_project", plan["pk_tables"])

    def test_verify_accepts_the_converted_schema(self):
        with connection.cursor() as cursor:
            plan = migration._preflight(migration._inspect(cursor, self._pk_tables()))
            migration._verify(cursor, plan)


class CompositeForeignKeyRehearsalTests(TransactionTestCase):
    """A real composite FK must abort the migration before any DDL."""

    def test_composite_foreign_key_is_rejected_before_ddl(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "ALTER TABLE accounts_user "
                    "ADD CONSTRAINT tmp_uuid_preflight_unique UNIQUE (email, id)"
                )
                cursor.execute(
                    "CREATE TABLE tmp_composite_child ("
                    "email varchar(254), user_id uuid, "
                    "FOREIGN KEY (email, user_id) "
                    "REFERENCES accounts_user (email, id))"
                )

            with self.assertRaises(migration.MigrationPreflightError) as caught:
                with connection.cursor() as cursor:
                    migration._preflight(migration._inspect(cursor, ["accounts_user"]))

            self.assertIn("composite", str(caught.exception))
            self.assertIn("tmp_composite_child", str(caught.exception))

            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_name = 'accounts_user' AND column_name = 'id'"
                )
                self.assertEqual(cursor.fetchone()[0], "uuid")
                cursor.execute("SELECT to_regclass('tmp_composite_child') IS NOT NULL")
                self.assertTrue(cursor.fetchone()[0])
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS tmp_composite_child CASCADE")
                cursor.execute(
                    "ALTER TABLE accounts_user DROP CONSTRAINT IF EXISTS "
                    "tmp_uuid_preflight_unique"
                )
