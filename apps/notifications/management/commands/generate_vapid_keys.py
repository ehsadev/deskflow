"""Generate a VAPID key pair for Web Push.

The private key is a credential. This command prints it only when asked to
(stdout), and never writes it into a template, a log, or an API response.

Usage:

    python manage.py generate_vapid_keys
    python manage.py generate_vapid_keys --write-env .env
"""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.notifications.providers.webpush import normalize_subject

ENV_KEYS = (
    "WEBPUSH_VAPID_PUBLIC_KEY",
    "WEBPUSH_VAPID_PRIVATE_KEY",
    "WEBPUSH_VAPID_SUBJECT",
)


class Command(BaseCommand):
    help = "Generate a VAPID key pair for browser push notifications."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--write-env",
            metavar="PATH",
            default=None,
            help=(
                "Write the keys into this env file (creating it if needed) "
                "instead of printing the private key."
            ),
        )
        parser.add_argument(
            "--subject",
            default="mailto:admin@example.com",
            help="VAPID contact URI (mailto: or https:). Default: mailto:admin@example.com",
        )

    def handle(self, *args, **options) -> None:
        try:
            from py_vapid import Vapid02, b64urlencode
        except ImportError as exc:  # pragma: no cover - depends on install state
            raise CommandError(
                "pywebpush is not installed. Run: pip install -r requirements/base.txt"
            ) from exc

        from cryptography.hazmat.primitives import serialization

        subject = options["subject"].strip()
        if not normalize_subject(subject):
            raise CommandError(
                "--subject must be a mailto: or https: URI (http: is not allowed)"
            )

        vapid = Vapid02()
        vapid.generate_keys()

        private_key = b64urlencode(
            vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
        )
        public_key = b64urlencode(
            vapid.public_key.public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )

        target = options["write_env"]
        if target:
            path = Path(target)
            self._write_env_file(path, public_key, private_key, subject)
            self.stdout.write(self.style.SUCCESS(f"Wrote WEBPUSH_VAPID_* to {path}"))
            self.stdout.write(f"Public key:  {public_key}")
            self.stdout.write(
                "Private key: written to the file only, not printed here."
            )
            self.stdout.write(
                "Keep that file out of version control; rotate the pair if it leaks."
            )
            return

        self.stdout.write(self.style.WARNING("Treat the private key as a secret."))
        self.stdout.write(f"WEBPUSH_VAPID_PUBLIC_KEY={public_key}")
        self.stdout.write(f"WEBPUSH_VAPID_PRIVATE_KEY={private_key}")
        self.stdout.write(f"WEBPUSH_VAPID_SUBJECT={subject}")

    @staticmethod
    def _write_env_file(
        path: Path, public_key: str, private_key: str, subject: str
    ) -> None:
        values = {
            "WEBPUSH_VAPID_PUBLIC_KEY": public_key,
            "WEBPUSH_VAPID_PRIVATE_KEY": private_key,
            "WEBPUSH_VAPID_SUBJECT": subject,
        }
        existing = ""
        if path.exists():
            existing = path.read_text(encoding="utf-8")

        lines = existing.splitlines()
        seen: set[str] = set()
        result: list[str] = []
        for line in lines:
            stripped = line.strip()
            matched = next(
                (key for key in ENV_KEYS if stripped.startswith(f"{key}=")),
                None,
            )
            if matched is not None:
                result.append(f"{matched}={values[matched]}")
                seen.add(matched)
            else:
                result.append(line)

        missing = [key for key in ENV_KEYS if key not in seen]
        if missing and result and result[-1].strip():
            result.append("")
        for key in missing:
            result.append(f"{key}={values[key]}")

        path.write_text("\n".join(result) + "\n", encoding="utf-8")
