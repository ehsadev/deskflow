"""Access control rollout flags (migration plan §2, design §8.1)."""

from __future__ import annotations

import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

DEVELOPMENT_ENV = {"DJANGO_SETTINGS_MODULE": "config.settings.development"}


def development_setting(expression: str, **overrides: str) -> str:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from django.conf import settings; print({expression})",
        ],
        cwd=settings.BASE_DIR,
        env={**os.environ, **DEVELOPMENT_ENV, **overrides},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:  # pragma: no cover - surfaced with stderr
        raise AssertionError(result.stderr)
    return result.stdout.strip()


class RolloutFlagDefaultTests(SimpleTestCase):
    def test_mode_defaults_to_legacy(self):
        self.assertEqual(settings.ACCESS_CONTROL_MODE, "legacy")

    def test_dual_write_defaults_to_false(self):
        self.assertIs(settings.ACCESS_ROLE_DUAL_WRITE, False)


class RolloutFlagEnvironmentTests(SimpleTestCase):
    def test_mode_is_read_from_the_environment(self):
        self.assertEqual(
            development_setting(
                "settings.ACCESS_CONTROL_MODE", ACCESS_CONTROL_MODE="enforce"
            ),
            "enforce",
        )

    def test_dual_write_accepts_a_boolean_environment_value(self):
        self.assertEqual(
            development_setting(
                "settings.ACCESS_ROLE_DUAL_WRITE", ACCESS_ROLE_DUAL_WRITE="true"
            ),
            "True",
        )
