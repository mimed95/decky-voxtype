import os
import shutil
import json
import asyncio

import decky

VOXTYPE_BIN = os.path.join(decky.DECKY_PLUGIN_DIR, "bin", "voxtype")
VOXTYPE_CONFIG_DIR = os.path.join(decky.DECKY_USER_HOME, ".config", "voxtype")
VOXTYPE_CONFIG_PATH = os.path.join(VOXTYPE_CONFIG_DIR, "config.toml")
DEFAULT_CONFIG_PATH = os.path.join(decky.DECKY_PLUGIN_DIR, "defaults", "config.toml")
SETTINGS_PATH = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")

DEFAULT_SETTINGS = {
    "auto_start": False,
    "model": "base.en",
    "language": "en",
    "output_mode": "clipboard",
    "hotkey": "SCROLLLOCK",
    "gpu_enabled": True,
}


def _read_settings() -> dict:
    try:
        with open(SETTINGS_PATH, "r") as f:
            return {**DEFAULT_SETTINGS, **json.load(f)}
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(DEFAULT_SETTINGS)


def _write_settings(settings: dict) -> None:
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w") as f:
        json.dump(settings, f, indent=2)


def _write_voxtype_config(settings: dict) -> None:
    """Generate voxtype config.toml from plugin settings."""
    os.makedirs(VOXTYPE_CONFIG_DIR, exist_ok=True)

    output_section = f'mode = "{settings.get("output_mode", "clipboard")}"'
    if settings.get("output_mode") == "paste":
        output_section += "\nrestore_clipboard = true\nrestore_clipboard_delay_ms = 200"

    config = f"""[whisper]
model = "{settings.get('model', 'base.en')}"
language = "{settings.get('language', 'en')}"
short_audio_optimization = true

[hotkey]
key = "{settings.get('hotkey', 'SCROLLLOCK')}"

[output]
{output_section}

[status]
state_file = "auto"
"""
    with open(VOXTYPE_CONFIG_PATH, "w") as f:
        f.write(config)


class Plugin:
    daemon_proc: asyncio.subprocess.Process | None = None
    status_proc: asyncio.subprocess.Process | None = None
    monitor_task: asyncio.Task | None = None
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
        # Restart daemon if it's running so new config takes effect
        if self.daemon_proc is not None and self.daemon_proc.returncode is None:
            await self.restart_daemon()

    async def start_daemon(self) -> bool:
        self._stopping = False
        if not os.path.isfile(VOXTYPE_BIN):
            decky.logger.error("voxtype binary not found at %s", VOXTYPE_BIN)
            await decky.emit("voxtype_error", "voxtype binary not found")
            return False

        # Ensure config exists
        if not os.path.isfile(VOXTYPE_CONFIG_PATH):
            settings = _read_settings()
            _write_voxtype_config(settings)

        # Apply GPU setting before starting daemon
        settings = _read_settings()
        gpu_flag = "--enable" if settings.get("gpu_enabled", True) else "--disable"
        try:
            gpu_proc = await asyncio.create_subprocess_exec(
                VOXTYPE_BIN, "setup", "gpu", gpu_flag,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await gpu_proc.wait()
        except Exception as e:
            decky.logger.warning("Failed to set GPU mode: %s", e)

        try:
            self.daemon_proc = await asyncio.create_subprocess_exec(
                VOXTYPE_BIN, "daemon",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            decky.logger.info("voxtype daemon started (pid=%d)", self.daemon_proc.pid)

            # Start status monitor
            self.status_proc = await asyncio.create_subprocess_exec(
                VOXTYPE_BIN, "status", "--follow", "--format", "json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )

            self.monitor_task = asyncio.get_event_loop().create_task(self._monitor_status())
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
        await decky.emit("voxtype_status", "stopped")
        return True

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
        if not os.path.isfile(VOXTYPE_BIN):
            await decky.emit("voxtype_error", "voxtype binary not found")
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                VOXTYPE_BIN, "record", action,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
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
        voxtype_exists = os.path.isfile(VOXTYPE_BIN)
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

    async def check_paste_mode_ready(self) -> dict:
        checks: dict = {}

        try:
            result = await asyncio.create_subprocess_exec(
                "id", "-nG",
                stdout=asyncio.subprocess.PIPE,
            )
            stdout, _ = await result.communicate()
            groups = stdout.decode().strip().split()
            checks["input_group"] = "input" in groups
        except Exception:
            checks["input_group"] = False

        try:
            result = await asyncio.create_subprocess_exec(
                "pgrep", "-x", "ydotoold",
                stdout=asyncio.subprocess.DEVNULL,
            )
            await result.wait()
            checks["ydotoold_running"] = result.returncode == 0
        except Exception:
            checks["ydotoold_running"] = False

        checks["ydotool_installed"] = os.path.isfile("/usr/bin/ydotool")

        return checks

    async def download_model(self, model_name: str) -> bool:
        if not os.path.isfile(VOXTYPE_BIN):
            await decky.emit("voxtype_error", "voxtype binary not found")
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                VOXTYPE_BIN, "setup", "--download", "--model", model_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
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
                    if state and state != self.current_status:
                        prev = self.current_status
                        self.current_status = state
                        await decky.emit("voxtype_status", state)
                        if prev == "transcribing" and state == "idle":
                            await decky.emit("voxtype_transcription_complete")
                except json.JSONDecodeError:
                    # Non-JSON lines from voxtype stdout are not transcriptions
                    # (voxtype types directly to cursor or copies to clipboard)
                    continue
        except asyncio.CancelledError:
            return
        except Exception as e:
            decky.logger.error("Status monitor error: %s", e)

        # If we get here, daemon likely crashed — attempt one restart unless
        # the user explicitly stopped the daemon.
        if self._stopping:
            return
        if self.daemon_proc and self.daemon_proc.returncode is not None:
            decky.logger.warning("voxtype daemon exited (code=%s), attempting restart",
                                 self.daemon_proc.returncode)
            await decky.emit("voxtype_error", "Daemon exited unexpectedly, restarting...")
            self.daemon_proc = None
            self.status_proc = None
            await self.start_daemon()

    async def _main(self) -> None:
        decky.logger.info("Voxtype plugin loading")

        # Ensure binary is executable
        if os.path.isfile(VOXTYPE_BIN):
            os.chmod(VOXTYPE_BIN, 0o755)

        # Copy default config if none exists
        if not os.path.isfile(VOXTYPE_CONFIG_PATH) and os.path.isfile(DEFAULT_CONFIG_PATH):
            os.makedirs(VOXTYPE_CONFIG_DIR, exist_ok=True)
            shutil.copy2(DEFAULT_CONFIG_PATH, VOXTYPE_CONFIG_PATH)
            decky.logger.info("Copied default config to %s", VOXTYPE_CONFIG_PATH)

        settings = _read_settings()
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
