from __future__ import annotations

from django.core.management.base import BaseCommand, CommandParser

from apps.notifications.dispatcher import dispatch_due


class Command(BaseCommand):
    help = (
        "Attempt delivery of due notifications. Safe to run repeatedly and "
        "concurrently: each delivery is locked and its outcome persisted."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Maximum number of due deliveries to process in this run.",
        )

    def handle(self, *args, **options) -> None:
        report = dispatch_due(limit=options.get("limit"))
        self.stdout.write(
            self.style.SUCCESS(
                "processed={processed} sent={sent} failed={failed} "
                "skipped={skipped} retry_scheduled={retry_scheduled}".format(
                    **report.as_dict()
                )
            )
        )
        for error in report.errors:
            self.stderr.write(self.style.ERROR(error))
