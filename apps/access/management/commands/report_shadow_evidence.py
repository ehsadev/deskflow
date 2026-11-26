"""Build one Shadow Mode observation evidence record (migration plan §8.8).

The command reads a captured log file, keeps the ``authorization_shadow`` lines
and their denial classes, and emits the reviewable record §8.8 requires for one
organization. It never writes to the database, never repairs a membership and
never touches ``ACCESS_CONTROL_MODE``: the mode is read, and evidence built in
anything other than ``shadow`` is refused outright.

Three stages are explicit, so a skeleton is never mistaken for reviewed
evidence:

* ``--template`` emits a blank record with the open problems (``template``);
* a normal run emits a populated record (``populated``) that is not yet ready;
* ``--approve`` records the named reviewer's approval (``approved``), which is
  the only stage that can become rollout-ready.

An unclassified denial is counted as unresolved, so it stays visible and keeps
``--require-ready`` failing. Nothing is inferred from object content: only the
permission code, the denial class, the workflow name and the recorded identifiers
reach the record.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.access.mode import SHADOW, access_control_mode
from apps.access.observation import (
    APPROVED,
    POPULATED,
    REQUIRED_ROLE_CATEGORIES,
    REQUIRED_WORKFLOWS,
    TEMPLATE,
    build_evidence,
    parse_record,
)


def _split(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


class Command(BaseCommand):
    help = (
        "Build one Shadow Mode observation evidence record from captured "
        "authorization_shadow log lines. Read-only: it never changes the mode "
        "or any membership."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--organization",
            required=True,
            help="Organization identifier written into the record (slug or id).",
        )
        parser.add_argument(
            "--environment",
            help="Environment the observation ran in.",
        )
        parser.add_argument(
            "--commit",
            dest="deployed_commit",
            help="Commit the observed environment was deployed at.",
        )
        parser.add_argument(
            "--start",
            dest="observation_start",
            help="Observation start, ISO 8601.",
        )
        parser.add_argument(
            "--end",
            dest="observation_end",
            help="Observation end, ISO 8601.",
        )
        parser.add_argument(
            "--roles",
            help="Comma-separated covered role categories, e.g. "
            + ",".join(REQUIRED_ROLE_CATEGORIES),
        )
        parser.add_argument(
            "--workflows",
            help="Comma-separated workflow categories exercised, e.g. "
            + ",".join(REQUIRED_WORKFLOWS),
        )
        parser.add_argument(
            "--records",
            help="Path to the captured log file. Required unless --template.",
        )
        parser.add_argument("--reviewer")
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
            "--approve",
            action="store_true",
            help="Record the reviewer's approval. Only an approved, complete "
            "record is rollout-ready.",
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
        if template and options["approve"]:
            raise CommandError("A template cannot be approved.")

        required = (
            "environment",
            "deployed_commit",
            "observation_start",
            "observation_end",
            "roles",
            "workflows",
            "reviewer",
            "review_date",
        )
        missing = [name for name in required if not options.get(name)]
        if not template and not options["records"]:
            missing.append("records")
        if missing and not template:
            raise CommandError(
                "missing required option(s): "
                + ", ".join(f"--{name.replace('_', '-')}" for name in missing)
            )

        records = []
        if not template:
            path = Path(options["records"])
            if not path.is_file():
                raise CommandError(f"No records file at {path}.")
            with path.open(encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, start=1):
                    try:
                        parsed = parse_record(line)
                    except ValueError as exc:
                        raise CommandError(f"{path}: line {number}: {exc}") from exc
                    if parsed is not None:
                        records.append(parsed)

        if template:
            record_status = TEMPLATE
        elif options["approve"]:
            record_status = APPROVED
        else:
            record_status = POPULATED

        try:
            evidence = build_evidence(
                organization=options["organization"],
                environment=options["environment"] or "",
                deployed_commit=options["deployed_commit"] or "",
                observation_start=options["observation_start"] or "",
                observation_end=options["observation_end"] or "",
                role_categories=_split(options["roles"]),
                workflow_categories=_split(options["workflows"]),
                records=records,
                reviewer=options["reviewer"] or "",
                review_date=options["review_date"] or "",
                access_control_mode=mode,
                record_status=record_status,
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
