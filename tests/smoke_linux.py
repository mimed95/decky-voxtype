"""Exercise an installable ZIP on x86-64 Linux with a synthetic ALSA input."""

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile


def audio_fixture(home: Path, fifo: Path) -> bytes:
    # Restrict ALSA to a file input, even on a workstation with a real mic.
    conf = home / "alsa.conf"
    conf.write_text(f"""
pcm.null {{ type null }}
pcm.!default {{
    type plug
    slave {{
        format S16_LE
        rate 16000
        channels 1
        pcm {{
            type file
            slave.pcm "null"
            file "/dev/null"
            infile {json.dumps(str(fifo))}
            format "raw"
        }}
    }}
}}
""")
    os.environ["ALSA_CONFIG_PATH"] = str(conf)
    wav = home / "speech.wav"
    subprocess.run(
        ["espeak-ng", "-s", "135", "-w", wav, "The blue bicycle is next to the garden gate."],
        check=True,
    )
    return subprocess.check_output(["sox", wav, "-r", "16000", "-c", "1", "-t", "s16", "-L", "-"])


async def feed(fd: int, pcm: bytes, ready: asyncio.Event) -> None:
    # Pace the input at 16 kHz, 16-bit mono. Give the device silence during
    # startup, then speak after the daemon has acknowledged the start signal.
    offset = 0
    while True:
        chunk = pcm[offset : offset + 1600] if ready.is_set() else b""
        try:
            written = os.write(fd, chunk or bytes(1600))
            if chunk:
                offset += written
        except BlockingIOError:
            pass
        await asyncio.sleep(0.05)


async def smoke(home: Path, args: argparse.Namespace) -> None:
    with ZipFile(args.zip) as package:
        package.extractall(home)
    plugin_dir = home / "decky-voxtype"
    os.environ.update(HOME=str(home), XDG_RUNTIME_DIR=str(home), XDG_DATA_HOME=str(home))
    fifo = home / "input"
    os.mkfifo(fifo)
    pcm = audio_fixture(home, fifo)

    events = asyncio.Queue()

    async def emit(name, value):
        if name == "voxtype_gpu_active":
            print("Selected engine device", "Vulkan" if value else "CPU", flush=True)
            return
        if name == "voxtype_error":
            print(value, file=sys.stderr)
        await events.put((name, value))

    async def expect(name):
        event, value = await asyncio.wait_for(events.get(), 240)
        assert event == name, (event, value)
        return value

    sys.modules["decky"] = SimpleNamespace(
        DECKY_USER_HOME=str(home),
        DECKY_PLUGIN_DIR=str(plugin_dir),
        DECKY_PLUGIN_RUNTIME_DIR=str(home),
        DECKY_PLUGIN_LOG_DIR=str(home),
        DECKY_PLUGIN_SETTINGS_DIR=str(home),
        emit=emit,
        logger=logging.getLogger("smoke"),
    )
    sys.path[:0] = [str(plugin_dir), str(plugin_dir / "py_modules")]
    import voxtype_config as config

    import main

    plugin = main.Plugin()
    model = plugin.settings["model"]
    if args.model:
        # Keep existing offline Tiny fixtures usable without making them the
        # only model tested. Identify the candidate by size, then verify its hash.
        size = args.model.stat().st_size
        matches = [name for name, (expected, _) in config.MODELS.items() if expected == size]
        if len(matches) != 1:
            raise ValueError("Expected a complete Whisper model from the plugin catalog.")
        model = matches[0]
        config.verify_model(args.model, model)
        config.MODEL_DIR.mkdir()
        (config.MODEL_DIR / f"ggml-{model}.bin").symlink_to(args.model.resolve())
    else:
        assert await plugin.download_model(model)
        while not events.empty():
            events.get_nowait()
    print("Testing speech model", model, flush=True)
    await plugin.set_settings({"model": model, "gpu_enabled": args.vulkan})

    ready = asyncio.Event()
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    audio = asyncio.create_task(feed(fd, pcm, ready))
    try:
        await plugin._main()
        assert await expect("voxtype_status") == "starting"
        assert await expect("voxtype_status") == "idle"
        for speech in (True, False):
            assert await plugin.record_start()
            assert await expect("voxtype_status") == "recording"
            ready.set()
            await asyncio.sleep(len(pcm) / 32000 + 0.8 if speech else 0.6)
            assert await plugin.record_stop()
            status = await expect("voxtype_status")
            if status == "transcribing":
                status = await expect("voxtype_status")
            assert status == "idle"
            assert not await plugin.record_stop(), "A delayed Stop must leave the microphone idle"
            ref = await expect("voxtype_transcript_ready")
            assert ref == (await plugin.get_snapshot())["pending_transcript"]
            if speech:
                assert set(ref) == {"id", "expires_at"}
                text = await plugin.get_transcript(ref["id"])
                print("Synthetic speech produced", repr(text), flush=True)
                words = set(re.findall(r"\w+", text.lower()))
                assert len(words & {"bicycle", "garden", "gate", "blue"}) >= 2
                assert text not in config.DAEMON_LOG.read_text(errors="replace")
                assert await plugin.acknowledge_transcript(ref["id"])
                assert await plugin.get_transcript(ref["id"]) is None
            else:
                assert ref is None, "Silence reused an earlier result"
            for filename in (
                "transcription.txt",
                "transcription.txt.done",
                "last-transcript",
                "outcome.json",
            ):
                assert not list(home.rglob(filename))
    except BaseException:
        if config.DAEMON_LOG.exists():
            print(config.DAEMON_LOG.read_text(errors="replace")[-2000:], file=sys.stderr)
        raise
    finally:
        audio.cancel()
        await asyncio.gather(audio, return_exceptions=True)
        os.close(fd)
        await plugin._unload()
    assert await expect("voxtype_status") == "stopped"
    assert not list(home.glob("decky-voxtype-*"))
    print("Packaged dictation, silence, and shutdown passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument(
        "--model", type=Path, help="Local catalog model, default downloaded if omitted"
    )
    parser.add_argument("--vulkan", action="store_true", help="Enable automatic Vulkan selection")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(smoke(Path(tmp), parser.parse_args()))
