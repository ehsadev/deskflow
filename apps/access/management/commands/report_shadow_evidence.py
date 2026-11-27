"""Build one Shadow Mode observation evidence record (migration plan §8.8).

The command reads a captured log file, keeps the ``authorization_shadow`` denial
lines and the ``authorization_shadow_coverage`` lines, and emits the reviewable
record §8.8 requires for one verified organization. It never writes to the
database, never repairs a membership and never touches ``ACCESS_CONTROL_MODE``:
the mode is read, and evidence built in anything other than ``shadow`` is refused
outright.

Identity and coverage are not operator declarations:

* the organization is resolved from ``--organization-id`` against the
  ``Organization`` table, and every denial and coverage line must carry that
  identifier. A missing, foreign or mixed tenant is refused, never re-labelled or
  silently dropped;
* covered role and workflow categories are derived from the coverage lines the
  gate actually wrote. The command has no option to declare them;
* the deployed commit and the observation window are checked against the events.
  Every captured line carries the build that emitted it and a UTC emission time;
  the record's commit is derived from those lines, `--commit` is only an
  assertion that must match, and an event outside `--start`/`--end`, from another
  build, or in the old pre-provenance format is refused rather than skipped. A
  log that cannot show its build is recollected, not re-labelled.

Four stages are explicit, so a skeleton is never mistaken for reviewed evidence:

* ``--template`` emits a blank record with the open problems (``template``);
* a normal run emits a populated record (``populated``) that is not yet ready;
* ``--review`` records the reviewer and date (``reviewed``), still not approved;
* ``--approval`` attaches a release-owner approval document (``approved``). It is
  verified against a trust source; this project has none, so the record reports
  that absence as a blocking problem rather than treating the file as approval.

Even a complete, fully covered, approved record is not rollout-ready: the
deployed commit is declared by the environment, not attested by a build system,
so every record carries that independent blocker. The command collects
diagnostic evidence; it cannot produce enforcement authorization.

An unclassified denial is counted as unresolved, so it stays visible and keeps
``--require-ready`` failing. Nothing is inferred from object content: only the
permission code, the denial class, the role and workflow categories and the
recorded identifiers reach the record.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.access.mode import SHADOW, access_control_mode
from apps.access.observation import (
    APPROVED,
    POPULATED,
    REVIEWED,
    TEMPLATE,
    build_evidence,
    parse_coverage,
    parse_record,
)
from apps.organizations.models import Organization


def _normalize(value: str | None) -> str:
    return (value or "").strip()


class Command(BaseCommand):
    help = (
        "Build one Shadow Mode observation evidence record from captured "
        "authorization_shadow log lines. Read-only: it never changes the mode "
        "or any membership."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--organization-id",
            required=True,
            dest="organization_id",
            help="The organization's UUID, resolved against the Organization "
            "table. A label or a slug is not an identity.",
        )
        parser.add_argument(
            "--environment",
            help="Environment the observation ran in.",
        )
        parser.add_argument(
            "--commit",
            dest="deployed_commit",
            help="The commit the observed environment was deployed at. It is "
            "an assertion: every captured event must carry the same commit, "
            "which is what the record records.",
        )
        parser.add_argument(
            "--start",
            dest="observation_start",
            help="Observation start, ISO 8601 UTC. Every captured event must "
            "fall inside this window.",
        )
        parser.add_argument(
            "--end",
            dest="observation_end",
            help="Observation end, ISO 8601 UTC. Every captured event must "
            "fall inside this window.",
        )
        parser.add_argument(
            "--records",
            help="Path to the captured log file. Required unless --template.",
        )
        parser.add_argument(
            "--reviewer",
            help="The release owner who reviewed the record.",
        )
        parser.add_argument("--review-date", dest="review_date")
        parser.add_argument(
            "--unresolved",
            type=int,
            default=0,
            help="Denials still unresolved. Unclassified denials are always "
            "added to this count.",
        )
        parser.add_argument(
            "--grant",
            action="append",
            default=[],
            dest="membership_grants",
            help="An approved membership grant (repeatable).",
        )
        parser.add_argument(
            "--fix",
            action="append",
            default=[],
            dest="corrective_actions",
            help="A corrective change made during the observation (repeatable).",
        )
        parser.add_argument(
            "--template",
            action="store_true",
            help="Emit a blank evidence skeleton instead of a populated record.",
        )
        parser.add_argument(
            "--review",
            action="store_true",
            help="Record the reviewer's review. A reviewed record is not "
            "approved and is never rollout-ready.",
        )
        parser.add_argument(
            "--approval",
            help="Path to a release-owner approval document. It is verified "
            "against a trust source; this project has none, so the record "
            "reports the missing verification as a blocker.",
        )
        parser.add_argument(
            "--output",
            help="Write the record here instead of stdout.",
        )
        parser.add_argument(
            "--require-ready",
            action="store_true",
            help="Exit non-zero unless the record is complete and rollout-ready.",
        )

    def handle(self, *args, **options) -> None:
        mode = access_control_mode()
        if mode != SHADOW:
            raise CommandError(
                "Shadow Mode evidence requires ACCESS_CONTROL_MODE=shadow "
                f"(current: {mode!r}). This command cannot change the mode."
            )

        template = options["template"]
        review = options["review"]
        approval_path = _normalize(options["approval"])

        if template and (review or approval_path or options["records"]):
            raise CommandError(
                "A template cannot be reviewed, approved or built from records."
            )
        if review and approval_path:
            raise CommandError("Use --review or --approval, not both.")

        organization = self.resolve_organization(options["organization_id"])

        required = (
            "environment",
            "deployed_commit",
            "observation_start",
            "observation_end",
            "reviewer",
            "review_date",
        )
        missing = [name for name in required if not _normalize(options.get(name))]
        if not template and not _normalize(options["records"]):
            missing.append("records")
        if missing and not template:
            raise CommandError(
                "missing required option(s): "
                + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
            )

        records = []
        coverage = []
        if not template:
            path = Path(options["records"])
            if not path.is_file():
                raise CommandError(f"No records file at {path}.")
            with path.open(encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, start=1):
                    try:
                        event = parse_coverage(line)
                        parsed = None if event is not None else parse_record(line)
                    except ValueError as exc:
                        raise CommandError(f"{path}: line {number}: {exc}") from exc
                    if event is not None:
                        coverage.append(event)
                    elif parsed is not None:
                        records.append(parsed)

        approval = None
        if approval_path:
            approval = self.load_approval(Path(approval_path))

        if template:
            record_status = TEMPLATE
        elif approval is not None:
            record_status = APPROVED
        elif review:
            record_status = REVIEWED
        else:
            record_status = POPULATED

        try:
            evidence = build_evidence(
                organization=organization.slug,
                organization_id=str(organization.pk),
                environment=_normalize(options["environment"]),
                deployed_commit=_normalize(options["deployed_commit"]),
                observation_start=_normalize(options["observation_start"]),
                observation_end=_normalize(options["observation_end"]),
                coverage=coverage,
                records=records,
                reviewer=_normalize(options["reviewer"]),
                review_date=_normalize(options["review_date"]),
                access_control_mode=mode,
                record_status=record_status,
                approval=approval,
                unresolved_denials=options["unresolved"],
                corrective_actions=options["corrective_actions"],
                membership_grants=options["membership_grants"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        payload = json.dumps(evidence, indent=2, sort_keys=True)
        if options["output"]:
            Path(options["output"]).write_text(payload + "\n", encoding="utf-8")
            self.stdout.write(
                f"evidence_written={options['output']} "
                f"record_status={evidence['record_status']} "
                f"rollout_ready={str(evidence['rollout_ready']).lower()}"
            )
        else:
            self.stdout.write(payload)

        if options["require_ready"] and not evidence["rollout_ready"]:
            raise CommandError(
                "evidence is not rollout-ready: " + "; ".join(evidence["problems"])
            )

    def resolve_organization(self, value: str | None) -> Organization:
        """The organization whose UUID was given, or a hard error."""
        identifier = _normalize(value)
        if not identifier:
            raise CommandError("--organization-id is required.")
        try:
            organization = Organization.objects.get(pk=identifier)
        except (Organization.DoesNotExist, ValidationError, ValueError):
            raise CommandError(
                "No organization matches --organization-id; give the "
                "organization's UUID."
            ) from None
        if not organization.is_active:
            raise CommandError(
                "The organization is inactive, so it cannot be observed."
            )
        return organization

    def load_approval(self, path: Path) -> dict:
        if not path.is_file():
            raise CommandError(f"No approval document at {path}.")
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                approval = json.load(handle)
        except ValueError as exc:
            raise CommandError(f"{path}: approval document is not valid JSON") from exc
        if not isinstance(approval, dict):
            raise CommandError(f"{path}: approval document must be a JSON object")
        return approval
