"""Process and state-file integration for the bundled Linux Voxtype daemon."""

import asyncio
import ctypes
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path

import decky

LIBC = ctypes.CDLL(None, use_errno=True)
LINUX = sys.platform.startswith("linux")


def die_with_parent() -> None:
    # PR_SET_PDEATHSIG. Decky can kill the backend without calling _unload.
    if LINUX:
        LIBC.prctl(1, signal.SIGKILL, 0, 0, 0)


def host_env() -> dict:
    # Restore the host loader path. PyInstaller's libssl is incompatible
    # with SteamOS curl and can also shadow the system audio libraries.
    env = {k: v for k, v in os.environ.items() if not k.startswith("VOXTYPE_")}
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        env["LD_LIBRARY_PATH"] = original
    else:
        env.pop("LD_LIBRARY_PATH", None)
    if not env.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


def daemon_env(runtime: Path, gpu_enabled: bool = False) -> dict:
    env = host_env()
    # Voxtype uses XDG_RUNTIME_DIR/voxtype for its PID, lock and overrides.
    # Give it private IPC without hiding the session's audio servers.
    session = env["XDG_RUNTIME_DIR"]
    env.setdefault("PIPEWIRE_RUNTIME_DIR", session)
    env.setdefault("PULSE_RUNTIME_PATH", os.path.join(session, "pulse"))
    env["XDG_RUNTIME_DIR"] = str(runtime)
    env["XDG_DATA_HOME"] = str(runtime)
    env["XDG_STATE_HOME"] = str(runtime)
    env["XDG_CONFIG_HOME"] = str(runtime)
    # Voxtype 1.4.4's on-demand model manager only passes [whisper] to
    # VoxASR. With gpu_device set there, both engines respect this list.
    # An inherited index can force an unsupported or software Vulkan device,
    # bypassing the normal hardware filter. An empty list forces the CPU.
    if gpu_enabled:
        env.pop("GGML_VK_VISIBLE_DEVICES", None)
    else:
        env["GGML_VK_VISIBLE_DEVICES"] = ""
    env["RUST_LOG"] = "warn"  # info-level daemon logs contain dictated text
    return env


async def spawn(*args, **kwargs) -> asyncio.subprocess.Process:
    # Cancellation can race with creation of the subprocess transport.
    # Keep the process handle so even an interrupted start can reap its child.
    creation = asyncio.create_task(
        asyncio.create_subprocess_exec(*args, preexec_fn=die_with_parent, **kwargs)
    )
    try:
        return await asyncio.shield(creation)
    except asyncio.CancelledError:
        with suppress(OSError):
            await terminate(await creation)
        raise


async def terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                proc.kill()
    await proc.wait()


async def states(path: Path):
    """Observe closed state writes without an idle polling loop or status process.

    Watch before reading to cover writes during startup. Reading the
    latest value also handles coalesced events on very short recordings.
    """
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    fd = -1
    if LINUX:
        fd = LIBC.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        # IN_CLOSE_WRITE | IN_MOVED_TO. Watch the containing directory
        # because the daemon publishes new state files by atomic rename.
        if fd >= 0 and LIBC.inotify_add_watch(fd, os.fsencode(path.parent), 0x88) < 0:
            os.close(fd)
            fd = -1
    if fd < 0:
        decky.logger.warning("inotify unavailable, falling back to status polling")

    def wake() -> None:
        with suppress(BlockingIOError):
            os.read(fd, 65536)
        changed.set()

    try:
        if fd >= 0:
            loop.add_reader(fd, wake)
        while True:
            changed.clear()
            try:
                value = path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                value = ""
            if value in ("idle", "recording", "transcribing"):
                yield value
            if fd >= 0:
                await changed.wait()
            else:
                await asyncio.sleep(0.1)
    finally:
        if fd >= 0:
            loop.remove_reader(fd)
            os.close(fd)
