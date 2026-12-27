import hashlib
import json
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import pack


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "build output"
        self.package = json.loads((pack.ROOT / "package.json").read_text())
        for file in pack.FILES:
            dest = self.root / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            if file == "dist/index.js":
                dest.write_text("export default () => {}")
            else:
                shutil.copyfile(pack.ROOT / file, dest)
        (self.root / "bin").mkdir()
        for entry in self.package["remote_binary"]:
            fixture = entry["name"].encode()
            (self.root / "bin" / entry["name"]).write_bytes(fixture)
            entry["sha256hash"] = hashlib.sha256(fixture).hexdigest()
        (self.root / "package.json").write_text(json.dumps(self.package))
        self.start_patch = patch.object(pack, "ROOT", self.root)
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)

    def test_self_contained_repeatable_zip(self):
        (self.root / "dist/stale.js").touch()
        (self.root / "py_modules/cache.pyc").touch()
        with patch("subprocess.run", side_effect=AssertionError("unexpected download")):
            result = pack.pack(self.out)
            original = result.read_bytes()
            self.assertEqual(original, pack.pack(self.out).read_bytes())
        prefix = self.package["name"] + "/"
        with ZipFile(result) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len([s for s in z.namelist() if s.endswith("/plugin.json")]), 1)
            self.assertTrue(all(f.startswith(prefix) for f in z.namelist()))
            installed = json.loads(z.read(prefix + "package.json"))
            self.assertNotIn("remote_binary", installed)
            self.assertNotIn("remote_binary_bundling", installed)
            self.assertEqual(installed["version"], self.package["version"])
            info = z.getinfo(prefix + "bin/voxtype")
            self.assertEqual(stat.S_IMODE(info.external_attr >> 16), 0o755)
            self.assertNotIn(prefix + "bin/voxtype-vulkan", z.namelist())
            for name in (
                "dist/index.js",
                "py_modules/catalog.json",
                "py_modules/voxtype.toml",
                "LICENSE",
                "assets/licenses/voxtype.txt",
                "assets/licenses/whisper.cpp.txt",
                "assets/licenses/voxasr/LICENSE",
                "assets/licenses/voxasr/NOTICE",
                "assets/licenses/voxasr/third_party/LICENSE-APACHE",
            ):
                self.assertEqual(z.read(prefix + name), (self.root / name).read_bytes())
            for name in (
                "main.py",
                "py_modules/voxtype_config.py",
                "py_modules/voxtype_runtime.py",
            ):
                compile(z.read(prefix + name), name, "exec")
            self.assertNotIn(prefix + "dist/stale.js", z.namelist())
            self.assertNotIn(prefix + "py_modules/cache.pyc", z.namelist())

    def test_refuse_symlink_before_changing_cached_executable_permissions(self):
        executable = self.root / "bin/voxtype"
        target = self.root / "other-file"
        executable.rename(target)
        target.chmod(0o600)
        executable.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "symlink"):
            pack.pack(self.out)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_failed_download_preserves_existing_files(self):
        result = pack.pack(self.out)
        original = result.read_bytes()
        dest = self.root / "bin/voxtype"
        dest.write_text("old version")

        def corrupt(args, **kwargs):
            Path(args[args.index("--output") + 1]).write_text("truncated")

        with (
            patch("subprocess.run", side_effect=corrupt),
            self.assertRaisesRegex(ValueError, "SHA-256"),
        ):
            pack.pack(self.out)
        self.assertEqual(dest.read_text(), "old version")
        self.assertEqual(result.read_bytes(), original)
