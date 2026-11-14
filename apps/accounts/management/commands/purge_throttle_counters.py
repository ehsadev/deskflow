"""Delete throttle counters that can no longer block anyone."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import ThrottleCounter


class Command(BaseCommand):
    help = (
        "Delete throttle counters whose lockout has expired and whose last "
        "update is older than the retention period."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--retention-days",
            type=int,
            default=7,
            help="Keep updated counters for this many days (default: 7).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many rows would be deleted without deleting.",
        )

    def handle(self, *args, **options) -> None:
        retention_days = options["retention_days"]
        if retention_days < 1:
            raise CommandError("--retention-days must be at least 1")

        now = timezone.now()
        cutoff = now - timedelta(days=retention_days)
        obsolete = ThrottleCounter.objects.filter(updated_at__lt=cutoff).filter(
            Q(locked_until__isnull=True) | Q(locked_until__lte=now)
        )
        count = obsolete.count()
        if options["dry_run"]:
            self.stdout.write(
                f"{count} expired counter(s) older than {retention_days} day(s) "
                "would be deleted (dry run)"
            )
            return
        deleted, _ = obsolete.delete()
        self.stdout.write(
            f"deleted {deleted} expired counter(s) older than {retention_days} day(s)"
        )
