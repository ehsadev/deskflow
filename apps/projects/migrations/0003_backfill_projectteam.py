"""Backfill ``ProjectTeam`` rows from the legacy ``Project.team`` column.

Phase 2 is additive: ``Project.team`` stays untouched and remains the only
ownership evidence the schema records. That is also the limit of the reverse
migration below - a manually created link that duplicates the legacy pair is
identical to a backfilled one, so it cannot be told apart.

Only historical models are used, and every query runs on the migration's own
database alias so a multi-database deployment backfills the database it is
actually migrating.
"""

from __future__ import annotations

import logging

from django.db import migrations

logger = logging.getLogger("deskflow.migrations.projects")

CHUNK = 500


def forwards(apps, schema_editor):
    """Create one link per project whose legacy team shares its organization."""
    Team = apps.get_model("teams", "Team")
    Project = apps.get_model("projects", "Project")
    ProjectTeam = apps.get_model("projects", "ProjectTeam")
    alias = schema_editor.connection.alias

    # Teams are few compared with projects, so one pass is cheaper than a join
    # and keeps the loop below free of per-row queries.
    team_organizations = {}
    for team_id, organization_id in (
        Team.objects.using(alias)
        .values_list("id", "organization_id")
        .iterator(chunk_size=CHUNK)
    ):
        team_organizations[team_id] = organization_id

    projects = (
        Project.objects.using(alias)
        .filter(team__isnull=False)
        .values_list("id", "team_id", "organization_id")
        .order_by("id")
    )

    created = 0
    skipped = 0
    for project_id, team_id, organization_id in projects.iterator(chunk_size=CHUNK):
        # A form and ``Project.clean()`` prevent this pair, but a historical
        # admin write can predate both. Skip and report; never repair, because
        # the safe resolution is a human decision.
        if team_organizations.get(team_id) != organization_id:
            skipped += 1
            logger.warning(
                "projectteam_backfill_cross_organization "
                "project_id=%s team_id=%s project_organization_id=%s",
                project_id,
                team_id,
                organization_id,
            )
            continue
        _, was_created = ProjectTeam.objects.using(alias).get_or_create(
            project_id=project_id, team_id=team_id
        )
        created += int(was_created)

    logger.info("projectteam_backfill_done created=%s skipped=%s", created, skipped)


def backwards(apps, schema_editor):
    """Remove the links the forward run could have created.

    ``Project.team`` is the only ownership evidence this phase records, so a
    link counts as backfill-created while it still equals the project's legacy
    pair; anything else is preserved as a manual relationship.

    Documented limitations, both intrinsic to owning nothing but content:

    * A manual link with exactly the legacy pair is indistinguishable from a
      backfilled one and is removed. Nothing is lost that the pre-phase schema
      could not express: ``Project.team`` still holds the pair, and re-running
      the forward migration recreates the link.
    * A backfilled link whose project's team changed after the backfill no
      longer matches the legacy pair and is preserved, because there is no
      ledger proving it was created here.
    """
    Project = apps.get_model("projects", "Project")
    ProjectTeam = apps.get_model("projects", "ProjectTeam")
    alias = schema_editor.connection.alias

    projects = (
        Project.objects.using(alias)
        .filter(team__isnull=False)
        .values_list("id", "team_id")
        .order_by("id")
    )

    legacy_team = {}
    project_ids = []
    for project_id, team_id in projects.iterator(chunk_size=CHUNK):
        legacy_team[project_id] = team_id
        project_ids.append(project_id)
        if len(project_ids) == CHUNK:
            _delete_matching_links(ProjectTeam, alias, project_ids, legacy_team)
            legacy_team.clear()
            project_ids = []
    if project_ids:
        _delete_matching_links(ProjectTeam, alias, project_ids, legacy_team)


def _delete_matching_links(ProjectTeam, alias, project_ids, legacy_team):
    """Delete the links in one project chunk that still equal the legacy pair."""
    doomed = [
        link_id
        for link_id, project_id, team_id in (
            ProjectTeam.objects.using(alias)
            .filter(project_id__in=project_ids)
            .values_list("id", "project_id", "team_id")
        )
        if legacy_team.get(project_id) == team_id
    ]
    if doomed:
        ProjectTeam.objects.using(alias).filter(id__in=doomed).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0002_projectteam"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
