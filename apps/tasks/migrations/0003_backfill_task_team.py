"""Backfill ``Task.team`` from the project's declared team relationship.

The rule is deterministic and deliberately narrow (migration plan §6.2):

* exactly one ``ProjectTeam`` connected to the task's project → that team;
* zero connected teams → stays ``NULL``, reported as ``no_connected_team``;
* more than one connected team → stays ``NULL``, reported as ``ambiguous``.

A project with several teams genuinely has no single correct answer, and the
brief forbids "the first team returned by a query". Nothing is guessed from a
name, a creator, the assignee's memberships or creation order.

The forward pass records every row it touched in ``TaskTeamBackfillLog`` (created
here, dropped with the compatibility window in Phase 8). Without that ownership
record a reverse would either erase a team a human chose afterwards or fail to
undo the backfill at all.
"""

from __future__ import annotations

import logging

from django.db import migrations, models

import apps.core.identifiers

logger = logging.getLogger("deskflow.migrations.tasks")

CHUNK = 500


def forwards(apps, schema_editor):
    Task = apps.get_model("tasks", "Task")
    Team = apps.get_model("teams", "Team")
    ProjectTeam = apps.get_model("projects", "ProjectTeam")
    TaskTeamBackfillLog = apps.get_model("tasks", "TaskTeamBackfillLog")
    alias = schema_editor.connection.alias

    team_organizations = dict(
        Team.objects.using(alias)
        .values_list("id", "organization_id")
        .iterator(chunk_size=CHUNK)
    )

    # Teams are few compared with tasks, so one pass is cheaper than a join and
    # keeps the loop below free of per-row queries.
    links: dict = {}
    for project_id, team_id in (
        ProjectTeam.objects.using(alias)
        .values_list("project_id", "team_id")
        .iterator(chunk_size=CHUNK)
    ):
        links.setdefault(project_id, []).append(team_id)

    # A pre-existing value is never expected (the column was just added), but a
    # database that was populated another way must not keep a cross-tenant pair.
    mismatched = 0
    for task_id, team_id, organization_id in (
        Task.objects.using(alias)
        .filter(team__isnull=False)
        .values_list("id", "team_id", "organization_id")
        .iterator(chunk_size=CHUNK)
    ):
        if team_organizations.get(team_id) != organization_id:
            Task.objects.using(alias).filter(pk=task_id).update(team_id=None)
            mismatched += 1
            logger.warning(
                "task_team_backfill_cross_organization task_id=%s team_id=%s",
                task_id,
                team_id,
            )

    assigned = no_connected_team = ambiguous = cross_organization = 0
    tasks = (
        Task.objects.using(alias)
        .filter(team__isnull=True)
        .values_list("id", "project_id", "organization_id")
        .order_by("id")
    )
    for task_id, project_id, organization_id in tasks.iterator(chunk_size=CHUNK):
        candidates = links.get(project_id, [])
        if not candidates:
            no_connected_team += 1
            continue
        if len(candidates) > 1:
            ambiguous += 1
            logger.warning(
                "task_team_backfill_ambiguous task_id=%s project_id=%s candidates=%s",
                task_id,
                project_id,
                len(candidates),
            )
            continue
        team_id = candidates[0]
        if team_organizations.get(team_id) != organization_id:
            cross_organization += 1
            logger.warning(
                "task_team_backfill_cross_organization task_id=%s team_id=%s",
                task_id,
                team_id,
            )
            continue
        Task.objects.using(alias).filter(pk=task_id).update(team_id=team_id)
        TaskTeamBackfillLog.objects.using(alias).get_or_create(
            task_id=task_id, defaults={"team_id": team_id}
        )
        assigned += 1

    logger.info(
        "task_team_backfill_done assigned=%s no_connected_team=%s ambiguous=%s "
        "cross_organization=%s unassigned_mismatch=%s",
        assigned,
        no_connected_team,
        ambiguous,
        cross_organization,
        mismatched,
    )


def backwards(apps, schema_editor):
    """Undo only the assignments this backfill made.

    A task whose team no longer equals the logged value was changed afterwards —
    by a human through ``set_task_team`` — and is preserved. The log table itself
    is dropped by this migration's reverse, so the ownership record never
    outlives the column it describes.
    """
    Task = apps.get_model("tasks", "Task")
    TaskTeamBackfillLog = apps.get_model("tasks", "TaskTeamBackfillLog")
    alias = schema_editor.connection.alias

    reverted = preserved = 0
    entries = TaskTeamBackfillLog.objects.using(alias).values_list("task_id", "team_id")
    for task_id, team_id in entries.iterator(chunk_size=CHUNK):
        updated = (
            Task.objects.using(alias)
            .filter(pk=task_id, team_id=team_id)
            .update(team_id=None)
        )
        if updated:
            reverted += 1
        else:
            preserved += 1
            logger.warning("task_team_backfill_reverse_preserved task_id=%s", task_id)

    logger.info(
        "task_team_backfill_reverse_done reverted=%s preserved=%s",
        reverted,
        preserved,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0003_backfill_projectteam"),
        ("tasks", "0002_team"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaskTeamBackfillLog",
            fields=[
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, db_index=True),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "id",
                    models.UUIDField(
                        default=apps.core.identifiers.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("task_id", models.UUIDField(db_index=True)),
                ("team_id", models.UUIDField()),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.AddConstraint(
            model_name="taskteambackfilllog",
            constraint=models.UniqueConstraint(
                fields=("task_id",), name="unique_task_team_backfill_entry"
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]
