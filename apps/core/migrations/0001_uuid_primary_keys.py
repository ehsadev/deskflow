"""Rewrite every first-party primary key as a UUIDv7 in place.

The per-app ``*_uuid_primary_keys`` migrations declare the new field state but
perform no database work. This migration runs afterwards and does the physical
swap once, so every foreign key can be repointed in a single transaction:

0. Preflight: read-only inspection rejects anything the conversion cannot
   handle safely (composite or cross-schema references, exclusion and other
   unsupported constraint types, ambiguous table names, invalid promoted
   identifiers, colliding temporary columns) before any DDL runs.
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
6. Postflight: verify column types, uniqueness, referential integrity, row
   counts, removed columns, and restored constraints and indexes.

Column names are unchanged after the swap, so the captured definitions apply
again as-is. Only the current schema is converted; a table of the same name
elsewhere, or a foreign key crossing a schema boundary, aborts the migration
before it modifies anything. Reversing this migration is deliberately refused:
the old integer values cannot be reconstructed from the UUIDs, so an operator
must restore a backup instead of silently getting a half-converted schema.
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

# `p` primary key, `u` unique, `c` check, `f` foreign key. Everything else
# (notably `x`, exclusion, and `t`, constraint trigger) is rejected rather than
# silently dropped and not restored.
SUPPORTED_CONSTRAINT_TYPES = frozenset({"p", "u", "c", "f"})

CONSTRAINT_TYPE_NAMES = {
    "c": "check",
    "f": "foreign key",
    "p": "primary key",
    "t": "constraint trigger",
    "u": "unique",
    "x": "exclusion",
}


class MigrationPreflightError(RuntimeError):
    """The schema contains a structure this migration cannot convert safely."""


def _quote(identifier: str) -> str:
    """Quote a PostgreSQL identifier, including embedded double quotes."""
    return '"' + identifier.replace('"', '""') + '"'


def _columns(cursor, schema: str, table: str) -> dict[str, bool]:
    """Map every column of `schema.table` to whether it is nullable."""
    cursor.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s",
        [schema, table],
    )
    return {name: nullable == "YES" for name, nullable in cursor.fetchall()}


def _inspect(cursor, pk_tables: list[str]) -> dict:
    """Collect, read-only, everything preflight and the conversion need."""
    cursor.execute("SELECT current_schema()")
    schema = cursor.fetchone()[0]

    cursor.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = %s AND table_type = 'BASE TABLE'",
        [schema],
    )
    present = {name for (name,) in cursor.fetchall()}

    cursor.execute(
        "SELECT table_name, table_schema FROM information_schema.tables "
        "WHERE table_name = ANY(%s) AND table_schema <> %s "
        "AND table_type = 'BASE TABLE'",
        [pk_tables, schema],
    )
    duplicate_tables = cursor.fetchall()

    cursor.execute(
        """
        SELECT c.conname,
               cn.nspname AS child_schema,
               ct.relname AS child_table,
               pn.nspname AS parent_schema,
               pt.relname AS parent_table,
               ARRAY(
                   SELECT a.attname
                   FROM unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
                   JOIN pg_attribute a
                     ON a.attrelid = c.conrelid AND a.attnum = k.attnum
                   ORDER BY k.ord
               ) AS child_columns,
               ARRAY(
                   SELECT a.attname
                   FROM unnest(c.confkey) WITH ORDINALITY AS k(attnum, ord)
                   JOIN pg_attribute a
                     ON a.attrelid = c.confrelid AND a.attnum = k.attnum
                   ORDER BY k.ord
               ) AS parent_columns,
               array_length(c.conkey, 1) AS column_count
        FROM pg_constraint c
        JOIN pg_class ct ON ct.oid = c.conrelid
        JOIN pg_namespace cn ON cn.oid = ct.relnamespace
        JOIN pg_class pt ON pt.oid = c.confrelid
        JOIN pg_namespace pn ON pn.oid = pt.relnamespace
        WHERE c.contype = 'f'
        ORDER BY c.conname
        """
    )
    foreign_keys = [
        {
            "constraint": name,
            "child_schema": child_schema,
            "child_table": child_table,
            "parent_schema": parent_schema,
            "parent_table": parent_table,
            "child_columns": list(child_columns),
            "parent_columns": list(parent_columns),
            "column_count": column_count,
        }
        for (
            name,
            child_schema,
            child_table,
            parent_schema,
            parent_table,
            child_columns,
            parent_columns,
            column_count,
        ) in cursor.fetchall()
    ]

    foreign_keys = [fk for fk in foreign_keys if fk["parent_table"] in set(pk_tables)]

    affected = sorted(set(pk_tables) | {fk["child_table"] for fk in foreign_keys})

    nullability = {table: _columns(cursor, schema, table) for table in affected}

    constraints: dict[str, list[tuple[str, str, str]]] = {
        table: [] for table in affected
    }
    for table in affected:
        cursor.execute(
            "SELECT conname, contype, pg_get_constraintdef(oid) "
            "FROM pg_constraint WHERE conrelid = %s::regclass "
            "ORDER BY conname",
            [table],
        )
        for name, kind, definition in cursor.fetchall():
            if "public_id" in definition:
                # The column is promoted into the key and then dropped, so a
                # constraint on it disappears with it by design.
                continue
            constraints[table].append((name, kind, definition))

    indexes: dict[str, list[tuple[str, str]]] = {table: [] for table in affected}
    for table in affected:
        constraint_names = {name for name, _kind, _def in constraints[table]}
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = %s AND tablename = %s",
            [schema, table],
        )
        for name, definition in cursor.fetchall():
            if name in constraint_names or "public_id" in definition:
                continue
            indexes[table].append((name, definition))

    counts = {}
    for table in affected:
        cursor.execute(f"SELECT count(*) FROM {_quote(table)}")
        counts[table] = cursor.fetchone()[0]

    promoted = {}
    for table in pk_tables:
        if "public_id" not in nullability.get(table, {}):
            continue
        cursor.execute(f"SELECT count(*) FROM {_quote(table)} WHERE public_id IS NULL")
        nulls = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT public_id::text FROM {_quote(table)} "
            "GROUP BY public_id HAVING count(*) > 1 LIMIT 3"
        )
        duplicates = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            f"SELECT public_id::text FROM {_quote(table)} "
            "WHERE substring(public_id::text, 15, 1) <> '7' "
            "OR lower(substring(public_id::text, 20, 1)) NOT IN "
            "('8', '9', 'a', 'b') LIMIT 3"
        )
        malformed = [row[0] for row in cursor.fetchall()]
        promoted[table] = {
            "nulls": nulls,
            "duplicates": duplicates,
            "malformed": malformed,
        }

    return {
        "schema": schema,
        "present": present,
        "duplicate_tables": duplicate_tables,
        "foreign_keys": foreign_keys,
        "pk_tables": pk_tables,
        "affected": affected,
        "nullability": nullability,
        "constraints": constraints,
        "indexes": indexes,
        "counts": counts,
        "promoted": promoted,
    }


def _preflight(metadata: dict) -> dict:
    """Reject unsupported structures and return the conversion plan.

    Pure validation over the inspected metadata, so it can be exercised without
    touching a database. Raises `MigrationPreflightError` with the offending
    schema object named.
    """
    schema = metadata["schema"]
    pk_tables = metadata["pk_tables"]

    for table, other_schema in metadata["duplicate_tables"]:
        if table in pk_tables:
            raise MigrationPreflightError(
                f"Table {schema}.{table} is ambiguous: an identically named "
                f"table exists in schema {other_schema}. This migration "
                "converts only the current schema and refuses to guess."
            )

    for table in pk_tables:
        if table not in metadata["present"]:
            raise MigrationPreflightError(
                f"Expected table {schema}.{table} does not exist in the current schema."
            )

    fk_columns = []
    for fk in metadata["foreign_keys"]:
        if fk["parent_table"] not in pk_tables:
            continue
        location = (
            f"constraint {fk['constraint']} on {fk['child_schema']}.{fk['child_table']}"
        )
        if fk["child_schema"] != schema or fk["parent_schema"] != schema:
            raise MigrationPreflightError(
                f"Foreign key {location} crosses a schema boundary "
                f"({fk['child_schema']}.{fk['child_table']} -> "
                f"{fk['parent_schema']}.{fk['parent_table']}). This migration "
                "converts only the current schema."
            )
        if fk["column_count"] != 1:
            raise MigrationPreflightError(
                f"Unsupported composite foreign key: {location} "
                f"({', '.join(fk['child_columns'])}) references "
                f"{fk['parent_schema']}.{fk['parent_table']} "
                f"({', '.join(fk['parent_columns'])}). Only single-column "
                "references can be repointed by this migration."
            )
        fk_columns.append(
            (fk["child_table"], fk["child_columns"][0], fk["parent_table"])
        )

    affected = metadata["affected"]
    for table in affected:
        columns = metadata["nullability"].get(table, {})
        if not columns:
            raise MigrationPreflightError(
                f"Table {schema}.{table} has no visible columns; it is missing "
                "or belongs to another schema."
            )
        if any(name.startswith(TEMPORARY) for name in columns):
            raise MigrationPreflightError(
                f"Table {schema}.{table} already contains a column starting "
                f"with {TEMPORARY!r}; the migration cannot stage its temporary "
                "columns."
            )

    for table in pk_tables:
        if "id" not in metadata["nullability"].get(table, {}):
            raise MigrationPreflightError(
                f"Table {schema}.{table} has no `id` column to convert."
            )

    for table in affected:
        for name, kind, _definition in metadata["constraints"][table]:
            if kind not in SUPPORTED_CONSTRAINT_TYPES:
                label = CONSTRAINT_TYPE_NAMES.get(kind, kind)
                raise MigrationPreflightError(
                    f"Unsupported constraint {name} of type {kind!r} "
                    f"({label}) on {schema}.{table}. Supported types are "
                    "primary key, unique, check, and foreign key."
                )

    for table, values in metadata["promoted"].items():
        if values["nulls"]:
            raise MigrationPreflightError(
                f"{schema}.{table} has {values['nulls']} rows with a NULL "
                "public_id; every promoted identifier must be non-null."
            )
        if values["duplicates"]:
            raise MigrationPreflightError(
                f"{schema}.{table} has duplicate public_id values: "
                f"{', '.join(values['duplicates'])}."
            )
        if values["malformed"]:
            raise MigrationPreflightError(
                f"{schema}.{table} has public_id values that are not UUIDv7: "
                f"{', '.join(values['malformed'])}."
            )

    return {
        "schema": schema,
        "pk_tables": pk_tables,
        "affected": affected,
        "fk_columns": fk_columns,
        "nullability": metadata["nullability"],
        "constraints": metadata["constraints"],
        "indexes": metadata["indexes"],
        "counts": metadata["counts"],
    }


def _verify(cursor, plan: dict) -> None:
    """Post-migration assertions; any failure rolls the transaction back."""
    schema = plan["schema"]

    def column_type(table: str, column: str) -> str | None:
        cursor.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s AND column_name = %s",
            [schema, table, column],
        )
        row = cursor.fetchone()
        return row[0] if row else None

    for table in plan["pk_tables"]:
        if column_type(table, "id") != "uuid":
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{table}.id is not uuid."
            )
        cursor.execute(
            f"SELECT count(*), count(DISTINCT id), count(*) FILTER "
            f"(WHERE id IS NULL) FROM {_quote(table)}"
        )
        total, distinct, nulls = cursor.fetchone()
        if nulls:
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{table}.id has "
                f"{nulls} NULL rows."
            )
        if total != distinct:
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{table}.id is not unique."
            )
        if total != plan["counts"][table]:
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{table} has {total} "
                f"rows, expected {plan['counts'][table]}."
            )
        if column_type(table, "public_id") is not None:
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{table}.public_id still exists."
            )

    for child, column, parent in plan["fk_columns"]:
        if column_type(child, column) != "uuid":
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{child}.{column} is not uuid."
            )
        cursor.execute(
            f"SELECT count(*) FROM {_quote(child)} AS c LEFT JOIN "
            f"{_quote(parent)} AS p ON c.{_quote(column)} = p.id "
            f"WHERE c.{_quote(column)} IS NOT NULL AND p.id IS NULL"
        )
        orphans = cursor.fetchone()[0]
        if orphans:
            raise RuntimeError(
                f"Post-migration check failed: {schema}.{child}.{column} has "
                f"{orphans} orphaned references to {schema}.{parent}."
            )

    for table in plan["affected"]:
        if column_type(table, f"{TEMPORARY}id") is not None:
            raise RuntimeError(
                f"Post-migration check failed: temporary column left on "
                f"{schema}.{table}."
            )

    for table in plan["affected"]:
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = %s::regclass",
            [table],
        )
        existing = {name for (name,) in cursor.fetchall()}
        for name, _kind, _definition in plan["constraints"][table]:
            if name not in existing:
                raise RuntimeError(
                    f"Post-migration check failed: constraint {name} on "
                    f"{schema}.{table} was not restored."
                )

        cursor.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = %s AND tablename = %s",
            [schema, table],
        )
        existing_indexes = {name for (name,) in cursor.fetchall()}
        for name, _definition in plan["indexes"][table]:
            if name not in existing_indexes:
                raise RuntimeError(
                    f"Post-migration check failed: index {name} on "
                    f"{schema}.{table} was not restored."
                )


def _convert(apps, schema_editor) -> None:
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        first_party = [
            model
            for model in apps.get_models()
            if model._meta.app_label in FIRST_PARTY_APPS
        ]
        pk_tables = sorted({model._meta.db_table for model in first_party})

        # Preflight is read-only and completes before the first ALTER TABLE.
        plan = _preflight(_inspect(cursor, pk_tables))

        affected = plan["affected"]
        fk_columns = plan["fk_columns"]
        nullability = plan["nullability"]
        constraints = plan["constraints"]
        indexes = plan["indexes"]

        # 1. Temporary columns.
        for table in plan["pk_tables"]:
            cursor.execute(
                f'ALTER TABLE {_quote(table)} ADD COLUMN "{TEMPORARY}id" uuid'
            )
        for child, column, _parent in fk_columns:
            cursor.execute(
                f'ALTER TABLE {_quote(child)} ADD COLUMN "{TEMPORARY}{column}" uuid'
            )

        # 2. Primary keys: reuse the existing UUIDv7 where one exists.
        for table in plan["pk_tables"]:
            if "public_id" in nullability[table]:
                cursor.execute(
                    f'UPDATE {_quote(table)} SET "{TEMPORARY}id" = "public_id"'
                )
            cursor.execute(
                f'SELECT id FROM {_quote(table)} WHERE "{TEMPORARY}id" IS NULL'
            )
            pending = [(str(uuid7()), old) for (old,) in cursor.fetchall()]
            if pending:
                cursor.executemany(
                    f'UPDATE {_quote(table)} SET "{TEMPORARY}id" = %s WHERE id = %s',
                    pending,
                )

        # 3. Foreign keys, joined through the primary keys filled above.
        for child, column, parent in fk_columns:
            cursor.execute(
                f"UPDATE {_quote(child)} AS c "
                f'SET "{TEMPORARY}{column}" = p."{TEMPORARY}id" '
                f"FROM {_quote(parent)} AS p "
                f"WHERE c.{_quote(column)} = p.id"
            )

        # Deferred foreign-key checks queued by the updates above must fire
        # before the tables can be altered.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

        # 4. Drop the captured constraints and plain indexes.
        for table in affected:
            for name, kind, _definition in constraints[table]:
                if kind == "f":
                    cursor.execute(
                        f"ALTER TABLE {_quote(table)} DROP CONSTRAINT {_quote(name)}"
                    )
        for table in affected:
            for name, kind, _definition in constraints[table]:
                if kind != "f":
                    cursor.execute(
                        f"ALTER TABLE {_quote(table)} DROP CONSTRAINT {_quote(name)}"
                    )
            for name, _definition in indexes[table]:
                cursor.execute(f"DROP INDEX {_quote(name)}")

        # 5. Swap the columns. Names are unchanged afterwards.
        for table in plan["pk_tables"]:
            cursor.execute(f"ALTER TABLE {_quote(table)} DROP COLUMN id")
            cursor.execute(
                f'ALTER TABLE {_quote(table)} RENAME COLUMN "{TEMPORARY}id" TO id'
            )
        for child, column, _parent in fk_columns:
            cursor.execute(f"ALTER TABLE {_quote(child)} DROP COLUMN {_quote(column)}")
            cursor.execute(
                f"ALTER TABLE {_quote(child)} "
                f'RENAME COLUMN "{TEMPORARY}{column}" TO {_quote(column)}'
            )

        # The promoted identifier replaces `public_id` entirely.
        for table in plan["pk_tables"]:
            if "public_id" in nullability[table]:
                cursor.execute(f"ALTER TABLE {_quote(table)} DROP COLUMN public_id")

        for table in plan["pk_tables"]:
            cursor.execute(f"ALTER TABLE {_quote(table)} ALTER COLUMN id SET NOT NULL")
        for child, column, _parent in fk_columns:
            if not nullability[child][column]:
                cursor.execute(
                    f"ALTER TABLE {_quote(child)} "
                    f"ALTER COLUMN {_quote(column)} SET NOT NULL"
                )

        # 6. Restore the captured definitions: keys, uniqueness, checks, then
        #    relationships, then plain indexes.
        for kind in ("p", "u", "c", "f"):
            for table in affected:
                for name, constraint_kind, definition in constraints[table]:
                    if constraint_kind == kind:
                        cursor.execute(
                            f"ALTER TABLE {_quote(table)} "
                            f"ADD CONSTRAINT {_quote(name)} {definition}"
                        )
        for table in affected:
            for _name, definition in indexes[table]:
                cursor.execute(definition)

        # 7. Postflight assertions.
        _verify(cursor, plan)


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
