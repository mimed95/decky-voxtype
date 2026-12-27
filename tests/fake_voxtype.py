#!/usr/bin/env python3
"""A real child process implementing the state and signal protocol of Voxtype."""

import json
import os
import signal
import sys
import time
from pathlib import Path

import tomllib

assert sys.argv[1] == "--config" and sys.argv[3:] == ["--no-hotkey", "daemon"]
runtime = Path(os.environ["XDG_RUNTIME_DIR"])
state = runtime / "voxtype/state"
config = tomllib.loads(Path(sys.argv[2]).read_text())
output = Path(config["output"]["file_path"])
assert config["state_file"] == "auto"
assert config["whisper"]["mode"] == "local"
assert Path(config["whisper"]["model"]).is_file()
assert output.parent == runtime
assert os.environ["RUST_LOG"] == "warn"


def status(value):
    pending = state.with_suffix(".tmp")
    pending.write_text(value)
    pending.replace(state)


def start(*_):
    status("recording")


def stop(*_):
    if not (runtime / "fast").exists():
        status("transcribing")
        time.sleep(0.2)
    if (runtime / "failure").exists():
        outcome = (runtime / "failure").read_text()
    elif (runtime / "silent").exists():
        outcome = "no_speech"
    else:
        outcome = "ok"
        output.write_text("  hello\nworld!  ", encoding="utf-8")
        (state.parent / "last-transcript").write_text("raw transcript")
    (runtime / "transcription.txt.done").write_text("{}")
    (state.parent / "outcome.json").write_text(json.dumps({"outcome": outcome}))
    status("idle")


signal.signal(signal.SIGUSR1, start)
signal.signal(signal.SIGUSR2, stop)
status("idle")
while True:
    signal.pause()
