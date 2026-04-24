import os
import json
import asyncio
import ctypes
import signal

import decky

# --- Paths --------------------------------------------------------------

VOXTYPE_BIN_CPU = os.path.join(decky.DECKY_PLUGIN_DIR, "bin", "voxtype")
VOXTYPE_BIN_VULKAN = os.path.join(decky.DECKY_PLUGIN_DIR, "bin", "voxtype-vulkan")
VOXTYPE_CONFIG_DIR = os.path.join(decky.DECKY_USER_HOME, ".config", "voxtype")
VOXTYPE_CONFIG_PATH = os.path.join(VOXTYPE_CONFIG_DIR, "config.toml")
SETTINGS_PATH = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
TRANSCRIPTION_FILE = f"/run/user/{os.getuid()}/voxtype/last_transcription.txt"
# Daemon stdout+stderr goes here so unread pipe buffers can't wedge the
# daemon, and crash diagnostics survive for post-mortem. Truncated on each
# daemon start — we only care about the most recent run.
DAEMON_LOG_FILE = os.path.join(decky.DECKY_PLUGIN_LOG_DIR, "voxtype-daemon.log")

DEFAULT_SETTINGS = {
    "auto_start": True,
    "model": "base.en",
    "language": "en",
    "gpu_enabled": False,
    # Steam Deck controller binding — handled in the plugin frontend.
    # -1 for controller_secondary means single-button mode.
    # Button values are ControllerInputGamepadButton enum indexes.
    "controller_primary": 33,       # R4 (right back grip)
    "controller_secondary": -1,     # none
}


# --- Helpers ------------------------------------------------------------

# PR_SET_PDEATHSIG: the kernel sends SIGKILL to the child when main.py
# dies for any reason. Prevents voxtype subprocesses from surviving our
# backend being SIGKILL'd and leaving orphans holding voxtype's port.
_PR_SET_PDEATHSIG = 1
_libc = ctypes.CDLL("libc.so.6", use_errno=True)


def _die_with_parent() -> None:
    _libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)


def _voxtype_env() -> dict:
    """Environment for voxtype subprocesses.

    Plugin_loader strips XDG_RUNTIME_DIR when dropping privileges from root
    to the deck user, so voxtype's `state_file = "auto"` can't resolve to
    /run/user/<uid>/voxtype/. That breaks daemon↔CLI IPC — `voxtype record
    toggle` reports "daemon not running" even when it is. Re-inject.
    """
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def _host_env() -> dict:
    """Env for subprocesses that must resolve against SteamOS system libs.

    Decky's plugin_loader is a PyInstaller bundle; it prepends its own
    /tmp/_MEIxxxxx to LD_LIBRARY_PATH so the bundled Python interpreter
    finds its .so files. That env var leaks to every child process. When
    `voxtype setup --download` shells out to curl, curl picks up the
    bundled older libssl.so.3 and fails to find OPENSSL_3.2+ symbols that
    /usr/lib/libcurl.so.4 was linked against. Restore LD_LIBRARY_PATH_ORIG
    (PyInstaller's saved pre-injection value) so system binaries resolve
    against /usr/lib.
    """
    env = _voxtype_env()
    orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if orig is not None:
        env["LD_LIBRARY_PATH"] = orig
    else:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def _read_settings() -> dict:
    """Return saved settings merged over defaults, filtered to known keys.

    Filtering drops stale fields from older plugin versions (e.g.
    `output_mode` / `hotkey` pre-cleanup) so the frontend never sees them.
    """
    try:
        with open(SETTINGS_PATH, "r") as f:
            stored = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        stored = {}
    merged = {**DEFAULT_SETTINGS, **stored}
    return {k: merged[k] for k in DEFAULT_SETTINGS}


def _voxtype_bin(settings: dict | None = None) -> str:
    """Return CPU or Vulkan binary path based on gpu_enabled.

    Falls back to CPU if the Vulkan binary is missing (e.g. a partial
    install without the optional remote_binary).
    """
    if settings is None:
        settings = _read_settings()
    if settings.get("gpu_enabled") and os.path.isfile(VOXTYPE_BIN_VULKAN):
        return VOXTYPE_BIN_VULKAN
    return VOXTYPE_BIN_CPU


def _write_settings(settings: dict) -> None:
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w") as f:
        json.dump(settings, f, indent=2)


def _write_voxtype_config(settings: dict) -> None:
    """Generate voxtype config.toml from plugin settings.

    Voxtype always writes transcriptions to a file; the plugin reads the
    file and hands the text to the frontend, which writes to the system
    clipboard via the Web Clipboard API. This sidesteps the fact that
    SteamOS has none of voxtype's daemon-side output drivers installed
    (wtype, ydotool, wl-copy).
    """
    os.makedirs(VOXTYPE_CONFIG_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(TRANSCRIPTION_FILE), exist_ok=True)

    # [hotkey] is required by voxtype's config schema even though we launch
    # the daemon with --no-hotkey (we drive PTT from the plugin frontend).
    # The key value is inert but must be a valid name.
    config = f"""[hotkey]
key = "SCROLLLOCK"

[audio]
device = "default"
sample_rate = 16000
max_duration_secs = 60

[whisper]
model = "{settings.get('model', 'base.en')}"
language = "{settings.get('language', 'en')}"

[output]
mode = "file"
file_path = "{TRANSCRIPTION_FILE}"
file_mode = "overwrite"

[integration]
state_file = "auto"
"""
    with open(VOXTYPE_CONFIG_PATH, "w") as f:
        f.write(config)


class Plugin:
    daemon_proc: asyncio.subprocess.Process | None = None
    status_proc: asyncio.subprocess.Process | None = None
    monitor_task: asyncio.Task | None = None
    daemon_watch_task: asyncio.Task | None = None
    daemon_log_fp = None
    current_status: str = "stopped"
    _stopping: bool = False

    async def get_status(self) -> dict:
        daemon_running = self.daemon_proc is not None and self.daemon_proc.returncode is None
        return {
            "status": self.current_status,
            "daemon_running": daemon_running,
            "daemon_pid": self.daemon_proc.pid if daemon_running else None,
        }

    async def get_settings(self) -> dict:
        return _read_settings()

    async def set_settings(self, settings: dict) -> None:
        current = _read_settings()
        current.update(settings)
        _write_settings(current)
        _write_voxtype_config(current)
        # Restart daemon if it's running so new config (and possibly a
        # different binary via gpu_enabled) takes effect.
        if self.daemon_proc is not None and self.daemon_proc.returncode is None:
            await self.restart_daemon()

    async def start_daemon(self) -> bool:
        self._stopping = False
        if self.daemon_proc is not None and self.daemon_proc.returncode is None:
            decky.logger.info("voxtype daemon already running (pid=%d), ignoring start",
                              self.daemon_proc.pid)
            await decky.emit("voxtype_status", self.current_status or "idle")
            return True
        settings = _read_settings()
        bin_path = _voxtype_bin(settings)
        if not os.path.isfile(bin_path):
            decky.logger.error("voxtype binary not found at %s", bin_path)
            await decky.emit("voxtype_error", f"voxtype binary not found: {bin_path}")
            return False
        decky.logger.info("Using voxtype binary: %s", bin_path)

        # Ensure config exists
        if not os.path.isfile(VOXTYPE_CONFIG_PATH):
            _write_voxtype_config(settings)

        try:
            env = _voxtype_env()
            # Redirect daemon stdout+stderr to a log file. Piping into the
            # plugin process and never reading would let the OS pipe
            # buffer fill (~64 KB on Linux) and block the daemon on the
            # next write — which is exactly what stalled the Vulkan
            # variant. File redirection also preserves crash diagnostics.
            os.makedirs(decky.DECKY_PLUGIN_LOG_DIR, exist_ok=True)
            # Truncate on each start — only the most recent run matters.
            self.daemon_log_fp = open(DAEMON_LOG_FILE, "wb", buffering=0)
            self.daemon_log_fp.write(
                f"===== daemon start: {bin_path} =====\n".encode()
            )

            self.daemon_proc = await asyncio.create_subprocess_exec(
                # --no-hotkey is a top-level flag, must come before the
                # "daemon" subcommand. Disables the daemon's evdev hotkey
                # listener since we drive PTT from the plugin frontend.
                bin_path, "--no-hotkey", "daemon",
                stdout=self.daemon_log_fp,
                stderr=asyncio.subprocess.STDOUT,
                preexec_fn=_die_with_parent,
                env=env,
            )
            decky.logger.info("voxtype daemon started (pid=%d)", self.daemon_proc.pid)

            # Status monitor uses the same binary as the daemon.
            self.status_proc = await asyncio.create_subprocess_exec(
                bin_path, "status", "--follow", "--format", "json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                preexec_fn=_die_with_parent,
                env=env,
            )

            self.monitor_task = asyncio.get_event_loop().create_task(self._monitor_status())
            # Detect daemon crashes directly — don't rely on status_proc EOF.
            self.daemon_watch_task = asyncio.get_event_loop().create_task(
                self._watch_daemon_exit()
            )
            self.current_status = "idle"
            await decky.emit("voxtype_status", "idle")
            return True
        except Exception as e:
            decky.logger.error("Failed to start voxtype daemon: %s", e)
            await decky.emit("voxtype_error", str(e))
            return False

    async def stop_daemon(self) -> bool:
        self._stopping = True
        if self.monitor_task and not self.monitor_task.done():
            self.monitor_task.cancel()
            self.monitor_task = None
        if self.daemon_watch_task and not self.daemon_watch_task.done():
            self.daemon_watch_task.cancel()
            self.daemon_watch_task = None

        if self.status_proc and self.status_proc.returncode is None:
            try:
                self.status_proc.terminate()
                await asyncio.wait_for(self.status_proc.wait(), timeout=3)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    self.status_proc.kill()
                except ProcessLookupError:
                    pass
            self.status_proc = None

        if self.daemon_proc and self.daemon_proc.returncode is None:
            try:
                self.daemon_proc.terminate()
                await asyncio.wait_for(self.daemon_proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                try:
                    self.daemon_proc.kill()
                    await self.daemon_proc.wait()
                except ProcessLookupError:
                    pass
            except ProcessLookupError:
                pass
            decky.logger.info("voxtype daemon stopped")

        self.daemon_proc = None
        self.current_status = "stopped"
        if self.daemon_log_fp is not None:
            try:
                self.daemon_log_fp.close()
            except Exception:
                pass
            self.daemon_log_fp = None
        await decky.emit("voxtype_status", "stopped")
        return True

    async def _watch_daemon_exit(self) -> None:
        """Detect daemon crashes independently of the status-follow stream.

        voxtype status --follow reads the state file and keeps emitting
        events even after the daemon dies, so _monitor_status alone won't
        notice a crash. This task awaits the daemon process directly.
        """
        proc = self.daemon_proc
        if proc is None:
            return
        try:
            rc = await proc.wait()
        except asyncio.CancelledError:
            return
        if self._stopping:
            return
        decky.logger.warning("voxtype daemon exited unexpectedly (code=%s)", rc)
        await decky.emit(
            "voxtype_error",
            f"Daemon exited (code={rc}). See {DAEMON_LOG_FILE} for details.",
        )
        # Ensure status_proc / monitor / log fp are torn down and UI
        # reflects the stopped state.
        self._stopping = True
        try:
            await self.stop_daemon()
        finally:
            self._stopping = False

    async def restart_daemon(self) -> bool:
        await self.stop_daemon()
        return await self.start_daemon()

    async def record_start(self) -> bool:
        return await self._record_command("start")

    async def record_stop(self) -> bool:
        return await self._record_command("stop")

    async def record_toggle(self) -> bool:
        return await self._record_command("toggle")

    async def _record_command(self, action: str) -> bool:
        bin_path = _voxtype_bin()
        if not os.path.isfile(bin_path):
            await decky.emit("voxtype_error", "voxtype binary not found")
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                bin_path, "record", action,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=_voxtype_env(),
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                err = stderr.decode().strip() if stderr else "unknown error"
                decky.logger.error("voxtype record %s failed: %s", action, err)
                await decky.emit("voxtype_error", f"Record {action} failed: {err}")
                return False
            return True
        except Exception as e:
            decky.logger.error("voxtype record %s error: %s", action, e)
            await decky.emit("voxtype_error", str(e))
            return False

    async def check_dependencies(self) -> dict:
        # "voxtype" is present as long as at least the CPU binary is on disk.
        voxtype_exists = os.path.isfile(VOXTYPE_BIN_CPU)
        model_downloaded = False

        if voxtype_exists:
            settings = _read_settings()
            model_name = settings.get("model", "base.en")
            model_dir = os.path.join(
                decky.DECKY_USER_HOME, ".local", "share", "voxtype", "models"
            )
            expected = f"ggml-{model_name}.bin"
            model_downloaded = os.path.isfile(os.path.join(model_dir, expected))

        return {
            "voxtype": voxtype_exists,
            "model_downloaded": model_downloaded,
        }

    async def download_model(self, model_name: str) -> bool:
        bin_path = _voxtype_bin()
        if not os.path.isfile(bin_path):
            await decky.emit("voxtype_error", "voxtype binary not found")
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                bin_path, "setup", "--download", "--model", model_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_host_env(),
            )
            _, stderr = await proc.communicate()
            if proc.returncode == 0:
                decky.logger.info("Model %s downloaded successfully", model_name)
                await decky.emit("voxtype_model_downloaded", model_name)
                return True
            else:
                err = stderr.decode().strip() if stderr else "unknown error"
                decky.logger.error("Model download failed: %s", err)
                await decky.emit("voxtype_error", f"Model download failed: {err}")
                return False
        except Exception as e:
            decky.logger.error("Model download error: %s", e)
            await decky.emit("voxtype_error", str(e))
            return False

    async def _monitor_status(self) -> None:
        """Read JSON status lines from voxtype status --follow.

        Emits `voxtype_transcription_complete` when state transitions from
        `transcribing` to `idle` — voxtype provides no way to read the
        transcribed text itself, but we can detect that one finished.
        """
        try:
            while self.status_proc and self.status_proc.returncode is None:
                line = await self.status_proc.stdout.readline()
                if not line:
                    break
                try:
                    data = json.loads(line.decode().strip())
                    state = data.get("class", "")
                    # Ignore "stopped" from voxtype status --follow. It fires
                    # during the brief window between daemon spawn and daemon
                    # readiness, which would otherwise flip the UI toggle off
                    # right after the user turned it on. Real stop transitions
                    # go through stop_daemon / the daemon-exit handler below.
                    if state == "stopped":
                        continue
                    if state and state != self.current_status:
                        prev = self.current_status
                        self.current_status = state
                        await decky.emit("voxtype_status", state)
                        if prev == "transcribing" and state == "idle":
                            text = ""
                            try:
                                with open(TRANSCRIPTION_FILE, "r") as f:
                                    text = f.read().strip()
                            except (FileNotFoundError, OSError) as e:
                                decky.logger.warning(
                                    "Could not read transcription file: %s", e
                                )
                            await decky.emit("voxtype_transcription_complete", text)
                except json.JSONDecodeError:
                    # Non-JSON lines from voxtype stdout are not transcriptions
                    # (voxtype types directly to cursor or copies to clipboard)
                    continue
        except asyncio.CancelledError:
            return
        except Exception as e:
            decky.logger.error("Status monitor error: %s", e)

        # Daemon-exit handling is done by _watch_daemon_exit, not here.

    async def _main(self) -> None:
        decky.logger.info("Voxtype plugin loading")

        # Ensure binaries are executable
        for p in (VOXTYPE_BIN_CPU, VOXTYPE_BIN_VULKAN):
            if os.path.isfile(p):
                os.chmod(p, 0o755)

        # Generate voxtype config from current settings on every load.
        # This avoids shipping a defaults/config.toml with a hardcoded UID
        # in file_path — the generated config uses the runtime UID.
        settings = _read_settings()
        _write_voxtype_config(settings)

        if settings.get("auto_start", False):
            await self.start_daemon()

    async def _unload(self) -> None:
        decky.logger.info("Voxtype plugin unloading")
        await self.stop_daemon()

    async def _uninstall(self) -> None:
        decky.logger.info("Voxtype plugin uninstalling")
        await self.stop_daemon()

    async def _migration(self) -> None:
        decky.logger.info("Voxtype migration check")
