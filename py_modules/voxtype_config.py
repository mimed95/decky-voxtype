"""Settings, model metadata and private configuration for the Decky daemon."""

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from string import Template
from tempfile import NamedTemporaryFile

import decky

PLUGIN_DIR = Path(decky.DECKY_PLUGIN_DIR)
DATA_DIR = Path(decky.DECKY_PLUGIN_RUNTIME_DIR)
SETTINGS_PATH = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "settings.json"
VOXTYPE_BIN = PLUGIN_DIR / "bin" / "voxtype"
DAEMON_LOG = Path(decky.DECKY_PLUGIN_LOG_DIR) / "voxtype-daemon.log"

# File lengths and LFS SHA-256s from https://huggingface.co/ggerganov/whisper.cpp/tree/main
# Only a named model from this table can be downloaded or passed to Voxtype.
CATALOG = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8"))
MODELS = {m["data"]: (m["bytes"], m["sha256"]) for m in CATALOG["models"]}
MODEL_URL = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1"
)
MODEL_DIR = DATA_DIR / "models"

# ControllerInputGamepadButton indexes. Old releases labelled both grip pairs
# backwards. Migrate by the user's selected label, once, on the next save.
BUTTONS = {b["data"] for b in CATALOG["buttons"]}
LEGACY_GRIPS = {32: 44, 33: 45, 44: 32, 45: 33}
DEFAULT_SETTINGS = {
    "auto_start": True,
    "model": "base.en",
    "gpu_enabled": False,
    "controller_primary": 45,  # R4 (upper right)
    "controller_secondary": -1,
}


def _valid(key: str, value) -> bool:
    if key not in DEFAULT_SETTINGS or type(value) is not type(DEFAULT_SETTINGS[key]):
        return False
    if key == "model":
        return value in MODELS
    if key == "controller_primary":
        return value in BUTTONS
    if key == "controller_secondary":
        return value == -1 or value in BUTTONS
    return True


def read_settings() -> dict:
    try:
        stored = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        stored = {}
    except (OSError, ValueError) as exc:
        decky.logger.warning("Cannot read Voxtype settings: %s", exc)
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    settings = DEFAULT_SETTINGS.copy()
    for key, value in stored.items():
        if _valid(key, value):
            if key.startswith("controller_") and "binding_version" not in stored:
                value = LEGACY_GRIPS.get(value, value)
            settings[key] = value
    if settings["controller_primary"] == settings["controller_secondary"]:
        settings["controller_secondary"] = -1
    return settings


def update_settings(current: dict, patch: dict) -> dict:
    if not isinstance(patch, dict) or not all(_valid(k, v) for k, v in patch.items()):
        raise ValueError("Invalid Voxtype setting")
    updated = {**current, **patch}
    if updated["controller_primary"] == updated["controller_secondary"]:
        raise ValueError("Choose two different buttons for a shortcut")
    return updated


def write_settings(settings: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=SETTINGS_PATH.parent, mode="w", delete=False) as tmp:
        path = Path(tmp.name)
        try:
            json.dump({**settings, "binding_version": 2}, tmp, indent=2)
            tmp.close()
            path.replace(SETTINGS_PATH)
        finally:
            path.unlink(missing_ok=True)


@contextmanager
def model_staging() -> Iterator[Path | None]:
    """Reserve one partial file, or yield None while another backend owns it."""
    # A directory lock survives cancellation but is released by the OS on
    # process exit. Never scan or recursively delete arbitrary temp folders.
    directory = os.open(MODEL_DIR, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        path = MODEL_DIR / ".decky-voxtype-download.part"
        path.unlink(missing_ok=True)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)
    finally:
        os.close(directory)


def find_model(name: str) -> Path | None:
    """Reuse old installs without moving or modifying desktop Voxtype data."""
    filename = f"ggml-{name}.bin"
    home = Path(decky.DECKY_USER_HOME) / ".local" / "share"
    data = Path(os.environ.get("XDG_DATA_HOME") or home)
    folders = (MODEL_DIR, data / "voxtype/models", home / "voxtype/models")
    for folder in dict.fromkeys(folders):
        path = folder / filename
        try:
            if path.is_absolute() and path.stat().st_size == MODELS[name][0]:
                with path.open("rb") as f:
                    if f.read(4) == b"lmgg":
                        return path
        except OSError:
            continue
    return None


def verify_model(path: Path, name: str) -> None:
    size, expected = MODELS[name]
    if path.stat().st_size != size:
        raise ValueError("Incomplete model download. Check free space and try again.")
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("Model checksum mismatch. Please download again.")


def write_config(runtime: Path, model: Path, name: str) -> Path:
    """Never use or overwrite the user's desktop ~/.config/voxtype/config.toml."""

    # Substitute into TOML basic strings with escaped paths, including quotes.
    def escaped(path: Path) -> str:
        return json.dumps(str(path), ensure_ascii=False)[1:-1]

    template = Template(Path(__file__).with_name("voxtype.toml").read_text(encoding="utf-8"))
    config = template.substitute(
        language="en" if name.endswith(".en") else "auto",
        model=escaped(model),
        transcript=escaped(runtime / "transcription.txt"),
    )
    path = runtime / "config.toml"
    path.write_text(config, encoding="utf-8")
    return path
