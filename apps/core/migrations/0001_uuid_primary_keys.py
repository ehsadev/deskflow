"""Rewrite every first-party primary key as a UUIDv7 in place.

The per-app ``*_uuid_primary_keys`` migrations declare the new field state but
perform no database work. This migration runs afterwards and does the physical
swap once, so every foreign key can be repointed in a single transaction:

1. Add a temporary ``uuid`` column to every converted primary key and to every
   foreign-key column that references one (including Django's admin log and the
   implicit user/group and user/permission through tables).
2. Fill primary keys from the existing ``public_id`` where it is present, and
   with a fresh UUIDv7 otherwise. Fill foreign keys by joining on the old key.
3. Drop every foreign key, uniqueness, check, and primary-key constraint and
   every plain index on the affected tables, remembering their definitions.
4. Drop the old columns, rename the temporary ones into place, drop
   ``public_id``, and restore NOT NULL where the old column had it.
5. Recreate the captured constraints and indexes verbatim.

Column names are unchanged after the swap, so the captured definitions apply
again as-is. Reversing this migration is deliberately refused: the old integer
values cannot be reconstructed from the UUIDs, so an operator must restore a
backup instead of silently getting a half-converted schema.
"""

from __future__ import annotations

from django.db import migrations
from uuid6 import uuid7

FIRST_PARTY_APPS = frozenset(
    {
        "accounts",
        "organizations",
        "teams",
        "projects",
        "tasks",
        "tickets",
        "activity",
        "notifications",
    }
)

TEMPORARY = "__uuid_"


def _unqualified(identifier: str) -> str:
    """`public.accounts_user` / `"accounts_user"` -> `accounts_user`."""
    return identifier.split(".")[-1].strip('"')


def _columns(cursor, table: str) -> dict[str, bool]:
    """Map every column to whether it is nullable."""
    cursor.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s",
        [table],
    )
    return {name: nullable == "YES" for name, nullable in cursor.fetchall()}


def _convert(apps, schema_editor) -> None:
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        first_party = [
            model
            for model in apps.get_models()
            if model._meta.app_label in FIRST_PARTY_APPS
        ]
        pk_tables = sorted({model._meta.db_table for model in first_party})

        cursor.execute(
            """
            SELECT c.conrelid::regclass::text,
                   a.attname,
                   c.confrelid::regclass::text
            FROM pg_constraint c
            JOIN pg_attribute a
              ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
            WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1
            """
        )
        fk_columns = [
            (_unqualified(child), column, _unqualified(parent))
            for child, column, parent in cursor.fetchall()
            if _unqualified(parent) in pk_tables
        ]

        affected = sorted(
            set(pk_tables) | {child for child, _column, _parent in fk_columns}
        )

        # Capture nullability before anything is dropped.
        nullability = {table: _columns(cursor, table) for table in affected}

        # 1. Temporary columns.
        for table in pk_tables:
            cursor.execute(f'ALTER TABLE "{table}" ADD COLUMN "{TEMPORARY}id" uuid')
        for child, column, _parent in fk_columns:
            cursor.execute(
                f'ALTER TABLE "{child}" ADD COLUMN "{TEMPORARY}{column}" uuid'
            )

        # 2. Primary keys: reuse the existing UUIDv7 where one exists.
        for table in pk_tables:
            if "public_id" in nullability[table]:
                cursor.execute(f'UPDATE "{table}" SET "{TEMPORARY}id" = "public_id"')
            cursor.execute(f'SELECT "id" FROM "{table}" WHERE "{TEMPORARY}id" IS NULL')
            pending = [(str(uuid7()), old) for (old,) in cursor.fetchall()]
            if pending:
                cursor.executemany(
                    f'UPDATE "{table}" SET "{TEMPORARY}id" = %s WHERE "id" = %s',
                    pending,
                )

        # 3. Foreign keys, joined through the primary keys filled above.
        for child, column, parent in fk_columns:
            cursor.execute(
                f'UPDATE "{child}" AS c SET "{TEMPORARY}{column}" = p."{TEMPORARY}id" '
                f'FROM "{parent}" AS p WHERE c."{column}" = p."id"'
            )

        # Deferred foreign-key checks queued by the updates above must fire
        # before the tables can be altered.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

        # 4. Capture and drop every constraint and plain index on the tables.
        constraints: dict[str, list[tuple[str, str, str]]] = {
            table: [] for table in affected
        }
        for table in affected:
            cursor.execute(
                "SELECT conname, contype, pg_get_constraintdef(oid) "
                "FROM pg_constraint WHERE conrelid = %s::regclass",
                [table],
            )
            for name, kind, definition in cursor.fetchall():
                if "public_id" in definition:
                    continue
                constraints[table].append((name, kind, definition))

        indexes: dict[str, list[tuple[str, str]]] = {table: [] for table in affected}
        for table in affected:
            constraint_names = {name for name, _kind, _def in constraints[table]}
            cursor.execute(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE schemaname = current_schema() AND tablename = %s",
                [table],
            )
            for name, definition in cursor.fetchall():
                if name in constraint_names or "public_id" in definition:
                    continue
                indexes[table].append((name, definition))

        # Foreign keys first: they are the only constraints that block the rest.
        for table in affected:
            for name, kind, _definition in constraints[table]:
                if kind == "f":
                    cursor.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"')
        for table in affected:
            for name, kind, _definition in constraints[table]:
                if kind != "f":
                    cursor.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"')
            for name, _definition in indexes[table]:
                cursor.execute(f'DROP INDEX "{name}"')

        # 5. Swap the columns. Names are unchanged afterwards.
        for table in pk_tables:
            cursor.execute(f'ALTER TABLE "{table}" DROP COLUMN "id"')
            cursor.execute(
                f'ALTER TABLE "{table}" RENAME COLUMN "{TEMPORARY}id" TO "id"'
            )
        for child, column, _parent in fk_columns:
            cursor.execute(f'ALTER TABLE "{child}" DROP COLUMN "{column}"')
            cursor.execute(
                f'ALTER TABLE "{child}" RENAME COLUMN "{TEMPORARY}{column}" TO "{column}"'
            )

        # The promoted identifier replaces `public_id` entirely.
        for table in pk_tables:
            if "public_id" in nullability[table]:
                cursor.execute(f'ALTER TABLE "{table}" DROP COLUMN "public_id"')

        for table in pk_tables:
            cursor.execute(f'ALTER TABLE "{table}" ALTER COLUMN "id" SET NOT NULL')
        for child, column, _parent in fk_columns:
            if not nullability[child][column]:
                cursor.execute(
                    f'ALTER TABLE "{child}" ALTER COLUMN "{column}" SET NOT NULL'
                )

        # 6. Restore the captured definitions: keys, uniqueness, checks, then
        #    relationships, then plain indexes.
        for kind in ("p", "u", "c", "f"):
            for table in affected:
                for name, constraint_kind, definition in constraints[table]:
                    if constraint_kind == kind:
                        cursor.execute(
                            f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" {definition}'
                        )
        for table in affected:
            for _name, definition in indexes[table]:
                cursor.execute(definition)


def _refuse_reverse(apps, schema_editor) -> None:
    raise RuntimeError(
        "UUID primary keys cannot be reversed automatically; restore a backup "
        "taken before this migration instead."
    )


class Migration(migrations.Migration):
    dependencies = [
        # `django_admin_log` stores a foreign key to the user model and must be
        # created while the state still declares integer keys, then converted.
        ("admin", "__first__"),
        ("accounts", "0003_email_verification"),
        ("activity", "0001_initial"),
        ("notifications", "0001_initial"),
        ("organizations", "0002_public_id"),
        ("projects", "0002_public_id"),
        ("tasks", "0002_public_id"),
        ("teams", "0002_public_id"),
        ("tickets", "0002_public_id"),
    ]

    operations = [migrations.RunPython(_convert, _refuse_reverse)]
