import asyncio
import json
import os
import shutil
import signal
import tempfile
import time
import uuid
from contextlib import aclosing
from pathlib import Path

import voxtype_config as config
from voxtype_runtime import daemon_env, host_env, spawn, states, terminate

import decky

TRANSCRIPT_TTL = 120


def executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


async def emit(event: str, *args) -> None:
    try:
        await decky.emit(event, *args)
    except Exception:
        # A disconnected UI must not interrupt process cleanup.
        decky.logger.exception("Cannot deliver %s", event)


class Plugin:
    def __init__(self):
        self.settings = config.read_settings()
        self.daemon_proc: asyncio.subprocess.Process | None = None
        self.current_status = "stopped"
        self._lock = asyncio.Lock()
        self._runtime: tempfile.TemporaryDirectory | None = None
        self._tasks: list[asyncio.Task] = []
        self._pending: asyncio.Event | None = None
        self._download: asyncio.Task | None = None
        self._progress: int | None = None
        self._gpu_active: bool | None = None
        self._gpu_paused = False
        self._closing = False
        self._last_error = ""
        self._transcript_ref: dict | None = None
        self._transcript_text = ""
        self._transcript_timer: asyncio.TimerHandle | None = None

    async def get_status(self) -> dict:
        proc = self.daemon_proc
        pid = proc.pid if proc is not None and proc.returncode is None else None
        return {
            "status": self.current_status if pid else "stopped",
            "daemon_running": pid is not None,
            "daemon_pid": pid,
        }

    async def get_settings(self) -> dict:
        return self.settings.copy()

    async def check_dependencies(self) -> dict:
        return {
            "voxtype": executable(config.VOXTYPE_BIN),
            "gpu_active": self._gpu_active,
            "gpu_paused": self._gpu_paused,
            "model_downloaded": config.find_model(self.settings["model"]) is not None,
            "download_progress": self._progress,
        }

    async def get_snapshot(self) -> dict:
        """Load the whole panel with one round trip, even when it is closed."""
        return {
            "settings": await self.get_settings(),
            "deps": await self.check_dependencies(),
            "status": (await self.get_status())["status"],
            "error": self._last_error,
            "pending_transcript": self._pending_transcript(),
        }

    def _clear_transcript(self) -> None:
        if self._transcript_timer:
            self._transcript_timer.cancel()
            self._transcript_timer = None
        self._transcript_ref = None
        self._transcript_text = ""

    def _pending_transcript(self) -> dict | None:
        # A suspended Deck can wake before the event loop's timer runs.
        ref = self._transcript_ref
        if ref and ref["expires_at"] <= time.time() * 1000:
            self._clear_transcript()
            return None
        return ref

    async def get_transcript(self, result_id: str) -> str | None:
        ref = self._pending_transcript()
        return self._transcript_text if ref and ref["id"] == result_id else None

    async def acknowledge_transcript(self, result_id: str) -> bool:
        ref = self._pending_transcript()
        if not ref or ref["id"] != result_id:
            return False
        self._clear_transcript()
        return True

    async def set_settings(self, settings: dict) -> dict:
        async with self._lock:
            updated = config.update_settings(self.settings, settings)
            if updated == self.settings:
                return await self.get_snapshot()
            restart = self.daemon_proc is not None and any(
                updated[k] != self.settings[k] for k in ("model", "gpu_enabled")
            )
            if restart and (self.current_status != "idle" or self._pending):
                raise ValueError("Finish recording before changing the model or GPU.")
            if self._download and updated["model"] != self.settings["model"]:
                raise ValueError("Wait for the current model download to finish.")
            config.write_settings(updated)
            if updated["gpu_enabled"] != self.settings["gpu_enabled"]:
                self._gpu_paused = False
            self.settings = updated
            self._last_error = ""
            if restart:
                await self._stop()
                if config.find_model(updated["model"]):
                    await self._start()
            return await self.get_snapshot()

    async def _error(self, message: str) -> bool:
        self._last_error = message
        decky.logger.error("%s", message)
        await emit("voxtype_error", message)
        return False

    async def start_daemon(self) -> bool:
        async with self._lock:
            return await self._start()

    async def set_enabled(self, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            raise TypeError("Invalid Voxtype switch value")
        if enabled:
            await self.start_daemon()
        else:
            await self.stop_daemon()
        return await self.get_snapshot()

    async def _start(self) -> bool:
        if self._closing or self._download:
            return False
        self._last_error = ""
        if self.daemon_proc is not None:
            if self.daemon_proc.returncode is None:
                return True
            await self._stop()
        binary = config.VOXTYPE_BIN
        if not executable(binary):
            return await self._error(
                "Voxtype binary missing or not executable. Reinstall the plugin."
            )
        name = self.settings["model"]
        model = config.find_model(name)
        if not model:
            return await self._error(f"Download {name} before enabling Voxtype.")
        try:
            self._runtime = tempfile.TemporaryDirectory(
                dir=host_env()["XDG_RUNTIME_DIR"], prefix="decky-voxtype-"
            )
            runtime = Path(self._runtime.name)
            (runtime / "voxtype").mkdir()
            cfg = config.write_config(runtime, model, name)
            config.DAEMON_LOG.parent.mkdir(parents=True, exist_ok=True)
            with config.DAEMON_LOG.open("wb") as log:
                proc = await spawn(
                    str(binary),
                    "--config",
                    str(cfg),
                    "--no-hotkey",
                    "daemon",
                    stdout=log,
                    stderr=asyncio.subprocess.STDOUT,
                    env=daemon_env(runtime, self.settings["gpu_enabled"] and not self._gpu_paused),
                )
            self.daemon_proc = proc
            self.current_status = "starting"
            self._tasks = [
                asyncio.create_task(self._monitor(proc, runtime)),
                asyncio.create_task(self._watch_exit(proc)),
            ]
            await emit("voxtype_status", "starting")
            return True
        except (Exception, asyncio.CancelledError) as exc:
            await self._stop()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return await self._error(f"Could not start Voxtype: {exc}")

    async def stop_daemon(self) -> bool:
        async with self._lock:
            await self._stop()
            return True

    async def _stop(self) -> None:
        proc, self.daemon_proc = self.daemon_proc, None
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        self._tasks = []
        for task in tasks:
            task.cancel()
        if self._pending:
            self._pending.set()
            self._pending = None
        # A cancelled RPC must still reap the detached child. Hold the lock
        # until cleanup finishes, so a restart cannot reuse its resources.
        cleanup = asyncio.create_task(self._finish_stop(proc, tasks))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise

    async def _finish_stop(self, proc, tasks) -> None:
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if proc:
            await terminate(proc)
        self.current_status = "stopped"
        self._gpu_active = None
        if self._runtime:
            try:
                self._runtime.cleanup()
            except OSError as exc:
                decky.logger.warning("Cannot remove Voxtype session files: %s", exc)
            self._runtime = None
        await emit("voxtype_status", "stopped")

    async def restart_daemon(self) -> bool:
        async with self._lock:
            await self._stop()
            return await self._start()

    async def _failed(self, proc, reason: str) -> None:
        async with self._lock:
            if self.daemon_proc is proc:
                await self._stop()
                await self._error(f"{reason} See {config.DAEMON_LOG}.")

    async def _watch_exit(self, proc) -> None:
        code = await proc.wait()
        reason = f"Voxtype exited (code {code})."
        if self.daemon_proc is proc and self._runtime and self.settings["gpu_enabled"]:
            # Voxtype leaves these crash markers in our temporary session.
            # Remember the failure before cleanup, without permanently
            # changing the user's preference or restarting the microphone.
            state = Path(self._runtime.name) / "voxtype"
            if (state / "gpu-inflight").is_file() or (state / "gpu-quarantine.json").is_file():
                self._gpu_paused = True
                reason = "Voxtype stopped during GPU use. Enable it again to record on the CPU."
        await self._failed(proc, reason)

    async def _monitor(self, proc, runtime: Path) -> None:
        try:
            async with aclosing(states(runtime / "voxtype/state")) as stream:
                # Wait until Voxtype has installed its signal handlers.
                state = await asyncio.wait_for(anext(stream), 60)
                while self.daemon_proc is proc:
                    previous = self.current_status
                    if state != previous:
                        self.current_status = state
                        if self._pending:
                            self._pending.set()
                        # Very short transcriptions may skip an observable
                        # 'transcribing' state. Silence produces no output file.
                        if state == "idle" and previous in ("recording", "transcribing"):
                            await self._finish_recording(runtime)
                        else:
                            if state == "recording":
                                self._clear_transcript()
                            await emit("voxtype_status", state)
                    state = await anext(stream)
        except asyncio.TimeoutError:
            await self._failed(proc, "Voxtype timed out during startup.")
        except Exception as exc:  # noqa: BLE001 - never leave an unmonitored daemon running
            await self._failed(proc, f"Voxtype status monitor failed: {exc}.")

    async def _finish_recording(self, runtime: Path) -> None:
        transcript = runtime / "transcription.txt"
        result = runtime / "voxtype/outcome.json"
        try:
            outcome = json.loads(result.read_text()).get("outcome") if result.is_file() else None
            text = transcript.read_text(encoding="utf-8").strip() if transcript.is_file() else ""
        finally:
            # Voxtype also writes the raw transcript for its 'learn' command.
            for path in (
                transcript,
                result,
                runtime / "transcription.txt.done",
                runtime / "voxtype/last-transcript",
            ):
                path.unlink(missing_ok=True)
        # Decky logs dropped events with all their arguments. Publish only a
        # reference and make it recoverable before announcing the idle state.
        self._clear_transcript()
        error = ""
        if outcome == "no_input":
            error = "No microphone input. Check the selected input and mute switch."
        elif outcome in ("error", "output_failed") or (outcome == "ok" and not text):
            error = "Transcription failed. Check the model, GPU setting and Voxtype log."
        elif (
            text
            and outcome not in ("empty", "no_speech", "too_short", "cancelled")
            and not self._closing
        ):
            self._transcript_ref = {
                "id": uuid.uuid4().hex,
                "expires_at": int((time.time() + TRANSCRIPT_TTL) * 1000),
            }
            self._transcript_text = text
            self._transcript_timer = asyncio.get_running_loop().call_later(
                TRANSCRIPT_TTL, self._clear_transcript
            )
        await emit("voxtype_status", "idle")
        if self.settings["gpu_enabled"] and text:
            await self._report_acceleration(runtime)
        if error:
            await self._error(error)
        else:
            await emit("voxtype_transcript_ready", self._pending_transcript())

    async def _report_acceleration(self, runtime: Path) -> None:
        # The native engine can fall back to the CPU when Vulkan is unavailable.
        try:
            report = json.loads((runtime / "voxtype/accel.json").read_text())
        except (OSError, ValueError):
            return
        state = report.get("state") if isinstance(report, dict) else None
        if state in ("gpu", "cpu-only", "cpu-fallback"):
            active = state == "gpu"
            if active != self._gpu_active:
                self._gpu_active = active
                await emit("voxtype_gpu_active", active)

    async def record_start(self) -> bool:
        return await self._record_command("start")

    async def record_stop(self) -> bool:
        return await self._record_command("stop")

    async def record_toggle(self) -> bool:
        return await self._record_command("toggle")

    async def _record_command(self, action: str) -> bool:
        async with self._lock:
            proc = self.daemon_proc
            state = self.current_status
            if not proc or proc.returncode is not None or self._pending:
                return False
            if state not in ("idle", "recording"):
                return False
            start = state == "idle"
            if action != "toggle" and (action == "start") != start:
                return False
            # Same signals as Voxtype's record CLI. Target only our
            # own child and avoid spawning a process on every button press.
            try:
                proc.send_signal(signal.SIGUSR1 if start else signal.SIGUSR2)
            except ProcessLookupError:
                return False
            if start:
                self._clear_transcript()
            self._last_error = ""
            self._pending = changed = asyncio.Event()
        try:
            await asyncio.wait_for(changed.wait(), 5)
            return self.daemon_proc is proc
        except asyncio.TimeoutError:
            return await self._error(
                "No response from Voxtype. Check the microphone and daemon log."
            )
        finally:
            if self._pending is changed:
                self._pending = None

    async def download_model(self, model_name: str) -> bool:
        if not isinstance(model_name, str) or model_name not in config.MODELS:
            return await self._error("Unknown Whisper model.")
        async with self._lock:
            if self._closing or self._download or self.daemon_proc:
                return False
            self._last_error = ""
            self._progress = 0
            self._download = asyncio.create_task(self._fetch_model(model_name))
        try:
            await self._download
        except asyncio.CancelledError:
            return False
        except (OSError, ValueError, RuntimeError) as exc:
            return await self._error(f"Model download failed: {exc}")
        finally:
            self._download = None
            self._progress = None
            await emit("voxtype_download_progress", None)
        await emit("voxtype_model_downloaded", model_name)
        return True

    async def cancel_download(self) -> bool:
        async with self._lock:
            task = self._download
            if task is None or task.done():
                return False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return True

    async def _fetch_model(self, model_name: str) -> None:
        config.MODEL_DIR.mkdir(parents=True, exist_ok=True)
        size, _ = config.MODELS[model_name]
        name = f"ggml-{model_name}.bin"
        # Reclaim abandoned bytes before checking space. Install atomically
        # only after the new model has passed verification.
        with config.model_staging() as path:
            if path is None:
                raise RuntimeError("A model download is already running.")
            if shutil.disk_usage(config.MODEL_DIR).free < size:
                raise OSError("Not enough free space for this model.")
            proc = await spawn(
                "curl",
                "--disable",
                "--fail",
                "--location",
                "--proto",
                "=https",
                "--silent",
                "--show-error",
                "--connect-timeout",
                "20",
                "--speed-limit",
                "1024",
                "--speed-time",
                "60",
                "--retry",
                "2",
                "--max-filesize",
                str(size),
                "--max-time",
                "1800",
                "--output",
                str(path),
                f"{config.MODEL_URL}/{name}",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=host_env(),
            )
            transfer = asyncio.create_task(proc.communicate())
            try:
                while not transfer.done():
                    await asyncio.wait({transfer}, timeout=0.5)
                    if path.is_file():
                        percent = min(99, path.stat().st_size * 100 // size)
                        if self._progress != percent:
                            self._progress = percent
                            await emit("voxtype_download_progress", percent)
            finally:
                if proc.returncode is None:
                    await terminate(proc)
                _, stderr = await transfer
            if proc.returncode:
                raise RuntimeError(
                    stderr.decode(errors="replace").strip()[-300:]
                    or f"curl exited with {proc.returncode}"
                )
            self._progress = 100
            await emit("voxtype_download_progress", 100)
            await asyncio.to_thread(config.verify_model, path, model_name)
            path.replace(config.MODEL_DIR / name)

    async def _main(self) -> None:
        if config.MODEL_DIR.is_dir():
            try:
                with config.model_staging():
                    pass  # Reclaim a partial transfer left by an interrupted session.
            except OSError as exc:
                decky.logger.warning("Cannot clean up the previous model download: %s", exc)
        binary = config.VOXTYPE_BIN
        if binary.is_file() and not os.access(binary, os.X_OK):
            try:
                binary.chmod(0o755)
            except OSError as exc:
                decky.logger.warning("Cannot make %s executable: %s", binary, exc)
        if self.settings["auto_start"] and config.find_model(self.settings["model"]):
            await self.start_daemon()

    async def _unload(self) -> None:
        self._closing = True
        self._clear_transcript()
        await self.cancel_download()
        await self.stop_daemon()

    async def _uninstall(self) -> None:
        await self._unload()
