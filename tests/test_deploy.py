"""Exercise the deployment CLI without making any network connections."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "decky-voxtype-v1.2.3.zip"


class DeployTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "scripts").mkdir()
        (self.root / "dist-pkg").mkdir()
        (self.root / "package.json").write_text('{"version":"1.2.3"}')
        (self.root / "dist-pkg" / ARCHIVE).touch()
        self.script = self.root / "scripts/deploy.sh"
        shutil.copy(ROOT / "scripts/deploy.sh", self.script)
        for command in ("scp", "ssh"):
            stub = self.root / command
            stub.write_text(f'#!/bin/sh\necho "{command} $1 $2"\n')
            stub.chmod(0o755)

    def deploy(self, *args, valid=True):
        result = subprocess.run(
            [self.script, *args],
            env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"},
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0 if valid else 1, result.stderr)
        return result.stdout.splitlines()

    def test_copy_only_skips_ssh_with_default_or_explicit_target(self):
        for args, target in (
            (["--copy-only"], "deck@steamdeck.local"),
            (["player@deck", "--copy-only"], "player@deck"),
            (["--copy-only", "my-deck"], "my-deck"),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args), [f"scp dist-pkg/{ARCHIVE} {target}:{ARCHIVE}"])

    def test_direct_install_copies_first_then_connects_to_the_same_host(self):
        for args, target in (([], "deck@steamdeck.local"), (["my-deck"], "my-deck")):
            with self.subTest(args=args):
                self.assertEqual(
                    self.deploy(*args),
                    [f"scp dist-pkg/{ARCHIVE} {target}:{ARCHIVE}", f"ssh -t {target}"],
                )

    def test_invalid_arguments_never_connect(self):
        for args in (
            ["--copy"],
            ["--copy-only", "--copy-only"],
            ["one", "two"],
            ["one", "--unknown"],
            ["host with spaces"],
            [""],
        ):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args, valid=False), [])
