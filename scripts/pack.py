"""Build the same installable ZIP on Linux and macOS with Python and curl."""

import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "LICENSE",
    "README.md",
    "assets/licenses/voxtype.txt",
    "assets/licenses/whisper.cpp.txt",
    "assets/licenses/voxasr/LICENSE",
    "assets/licenses/voxasr/NOTICE",
    "assets/licenses/voxasr/third_party/LICENSE-APACHE",
    "assets/logo.png",
    "py_modules/catalog.json",
    "py_modules/voxtype.toml",
    "dist/index.js",
    "main.py",
    "plugin.json",
    "py_modules/voxtype_config.py",
    "py_modules/voxtype_runtime.py",
)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def binary(entry):
    name = entry["name"]
    if name != "voxtype":
        raise ValueError(f"Unknown binary {name!r}")
    dest = ROOT / "bin" / name
    expected = entry["sha256hash"]
    if dest.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink {dest}")
    if not dest.is_file() or sha256(dest) != expected:
        print(f"Downloading {name}", flush=True)
        dest.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            download = Path(tmp) / name
            subprocess.run(
                [
                    "curl",
                    "--disable",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--location",
                    "--proto",
                    "=https",
                    "--retry",
                    "3",
                    "--connect-timeout",
                    "20",
                    "--max-time",
                    "300",
                    "--output",
                    str(download),
                    entry["url"],
                ],
                check=True,
            )
            if sha256(download) != expected:
                raise ValueError(f"SHA-256 mismatch for {name}")
            download.replace(dest)
    dest.chmod(0o755)
    return dest.relative_to(ROOT).as_posix()


def pack(out):
    package = json.loads((ROOT / "package.json").read_text())
    name = json.loads((ROOT / "plugin.json").read_text())["name"]
    version = package["version"]
    if name != package["name"] or not all(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", v) for v in (name, version)
    ):
        raise ValueError("Invalid plugin name or version")
    if not (ROOT / "dist/index.js").is_file():
        raise FileNotFoundError("Run 'pnpm run build' before packaging")

    # The loader downloads every remote_binary even when bin/ is populated.
    # Retain the declarations in source for Decky CLI builds only.
    (entry,) = package.pop("remote_binary")
    executable = binary(entry)
    package.pop("remote_binary_bundling", None)

    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{name}-v{version}.zip"
    with TemporaryDirectory(dir=out) as tmp:
        staged = Path(tmp) / target.name
        with ZipFile(staged, "w") as archive:
            for file in sorted([*FILES, executable, "package.json"]):
                # Fixed timestamps, order and modes keep builds reproducible.
                info = ZipInfo(f"{name}/{file}")
                info.create_system = 3
                info.compress_type = ZIP_DEFLATED
                mode = 0o755 if file == executable else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                if file == "package.json":
                    archive.writestr(info, json.dumps(package, indent=2) + "\n")
                else:
                    with (ROOT / file).open("rb") as src, archive.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
        staged.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, nargs="?", default=Path("dist-pkg"))
    try:
        path = pack(parser.parse_args().out)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Packaging failed: {exc}\n")
    print(f"Built {path} (SHA-256 {sha256(path)})")
