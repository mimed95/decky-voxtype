import asyncio
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import tomllib

# Decky adds py_modules to sys.path and injects its API into sys.modules.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))
decky = types.SimpleNamespace(
    DECKY_PLUGIN_DIR=str(ROOT),
    DECKY_USER_HOME="/unused",
    DECKY_PLUGIN_SETTINGS_DIR="/unused",
    DECKY_PLUGIN_RUNTIME_DIR="/unused",
    DECKY_PLUGIN_LOG_DIR="/unused",
    logger=logging.getLogger("test.plugin"),
    emit=AsyncMock(),
)
decky.logger.addHandler(logging.NullHandler())
decky.logger.propagate = False
sys.modules["decky"] = decky

import voxtype_config as config  # noqa: E402
from voxtype_runtime import daemon_env, host_env  # noqa: E402

import main  # noqa: E402

MODEL = b"lmgg" + b"test model"
MODEL_ID = len(MODEL), hashlib.sha256(MODEL).hexdigest()


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.events = []
        self.start_patch(patch.object(decky, "DECKY_USER_HOME", str(self.root)))
        self.start_patch(
            patch.object(decky, "emit", AsyncMock(side_effect=lambda *e: self.events.append(e)))
        )
        self.start_patch(
            patch.multiple(
                config,
                MODEL_DIR=self.root / "models",
                SETTINGS_PATH=self.root / "settings.json",
                VOXTYPE_BIN=self.root / "voxtype",
                DAEMON_LOG=self.root / "daemon.log",
            )
        )
        self.start_patch(patch.dict(config.MODELS, {"base.en": MODEL_ID, "tiny": MODEL_ID}))
        self.start_patch(
            patch.dict(
                os.environ,
                {
                    "XDG_RUNTIME_DIR": str(self.root),
                    "XDG_DATA_HOME": str(self.root / ".local/share"),
                    "PATH": f"{self.root}:{os.environ['PATH']}",
                },
            )
        )
        config.MODEL_DIR.mkdir()
        self.model = config.MODEL_DIR / "ggml-base.en.bin"
        self.model.write_bytes(MODEL)
        shutil.copyfile(ROOT / "tests/fake_voxtype.py", config.VOXTYPE_BIN)
        config.VOXTYPE_BIN.chmod(0o755)
        self.plugin = main.Plugin()
        self.addAsyncCleanup(self.plugin._unload)

    def start_patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    async def until(self, condition, timeout=5):
        async def wait():
            while not condition():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait(), timeout)

    async def start(self):
        self.assertTrue(await self.plugin.start_daemon())
        await self.until(lambda: self.plugin.current_status == "idle")
        return self.plugin.daemon_proc

    def test_invalid_saved_settings_and_defaults(self):
        for invalid in (
            "[1]",
            "{",
            '""',
            "null",
            '{"auto_start": 1, "model": [], "controller_primary": false}',
        ):
            config.SETTINGS_PATH.write_text(invalid)
            self.assertEqual(config.read_settings(), config.DEFAULT_SETTINGS)
        self.assertEqual(config.DEFAULT_SETTINGS["controller_primary"], 45)

    def test_migrate_grips_once_preserving_label_and_chord(self):
        for old, new in ((32, 44), (33, 45), (44, 32), (45, 33)):
            config.SETTINGS_PATH.write_text(
                json.dumps(
                    {
                        "controller_primary": old,
                        "controller_secondary": new,
                        "old_field": 1,
                    }
                )
            )
            settings = config.read_settings()
            self.assertEqual(settings["controller_primary"], new)
            self.assertEqual(settings["controller_secondary"], old)
            self.assertNotIn("old_field", settings)
            config.write_settings(settings)
            self.assertEqual(config.read_settings(), settings)

    async def test_invalid_changes_leave_settings_intact(self):
        original = await self.plugin.get_settings()
        for change in (
            {"model": "../elsewhere"},
            {"model": 'tiny"\n[other]'},
            {"auto_start": 0},
            {"gpu_enabled": "no"},
            {"controller_primary": False},
            {"controller_secondary": 45},
            {"controller_primary": 34},
            {"controller_secondary": []},
            {"extra": True},
            None,
        ):
            with self.assertRaises(ValueError):
                await self.plugin.set_settings(change)
        self.assertEqual(await self.plugin.get_settings(), original)
        self.assertFalse(config.SETTINGS_PATH.exists())
        self.assertFalse(await self.plugin.download_model("../elsewhere"))

    async def test_atomic_save_failure_preserves_previous_settings(self):
        await self.plugin.set_settings({"auto_start": False})
        previous = config.SETTINGS_PATH.read_bytes()
        with (
            patch.object(Path, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            await self.plugin.set_settings({"controller_primary": 0})
        self.assertEqual(config.SETTINGS_PATH.read_bytes(), previous)
        self.assertEqual(config.read_settings(), await self.plugin.get_settings())

    def test_environments_keep_audio_and_clean_bundled_libraries(self):
        with patch.dict(
            os.environ, {"LD_LIBRARY_PATH": "/bundle", "VOXTYPE_ENGINE": "remote"}, clear=True
        ):
            self.assertNotIn("LD_LIBRARY_PATH", host_env())
            self.assertNotIn("VOXTYPE_ENGINE", host_env())
            self.assertEqual(host_env()["XDG_RUNTIME_DIR"], f"/run/user/{os.getuid()}")
            os.environ["LD_LIBRARY_PATH_ORIG"] = "/system"
            os.environ["XDG_RUNTIME_DIR"] = "/session"
            os.environ["GGML_VK_VISIBLE_DEVICES"] = "0"
            env = daemon_env(self.root)
            self.assertEqual(env["GGML_VK_VISIBLE_DEVICES"], "")
            self.assertNotIn("GGML_VK_VISIBLE_DEVICES", daemon_env(self.root, True))
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(self.root))
            self.assertEqual(env["PIPEWIRE_RUNTIME_DIR"], "/session")
            self.assertEqual(env["PULSE_RUNTIME_PATH"], "/session/pulse")
            self.assertEqual(env["LD_LIBRARY_PATH"], "/system")
            self.assertNotIn("LD_LIBRARY_PATH_ORIG", env)

    async def test_start_requires_valid_model_and_executable(self):
        self.model.write_bytes(b"<html>")
        await self.plugin._main()
        self.assertFalse(self.events)
        self.assertFalse(await self.plugin.start_daemon())
        self.assertFalse(await self.plugin.record_toggle())
        self.assertFalse((await self.plugin.check_dependencies())["model_downloaded"])
        self.model.write_bytes(MODEL)
        config.VOXTYPE_BIN.unlink()
        self.assertFalse(await self.plugin.start_daemon())
        self.assertFalse((await self.plugin.get_status())["daemon_running"])
        self.assertEqual(list(self.root.glob("decky-voxtype-*")), [])

    async def test_old_model_reused_and_desktop_config_untouched(self):
        old = self.root / ".local/share/voxtype/models" / self.model.name
        old.parent.mkdir(parents=True)
        self.model.rename(old)
        desktop = self.root / ".config/voxtype/config.toml"
        desktop.parent.mkdir(parents=True)
        desktop.write_text("my config")
        await self.plugin._main()
        await self.until(lambda: self.plugin.current_status == "idle")
        cfg = Path(self.plugin._runtime.name) / "config.toml"
        whisper = tomllib.loads(cfg.read_text())["whisper"]
        self.assertEqual(whisper["model"], str(old))
        self.assertEqual(whisper["language"], "en")
        self.assertEqual(desktop.read_text(), "my config")

    async def test_concurrent_start_remap_and_stop(self):
        results = await asyncio.gather(*(self.plugin.start_daemon() for _ in range(5)))
        self.assertTrue(all(results))
        await self.until(lambda: self.plugin.current_status == "idle")
        proc = self.plugin.daemon_proc
        await asyncio.gather(
            self.plugin.set_settings({"controller_primary": 0}),
            self.plugin.set_settings({"auto_start": False}),
        )
        self.assertIs(self.plugin.daemon_proc, proc)
        self.assertEqual(self.events.count(("voxtype_status", "starting")), 1)
        self.assertEqual(config.read_settings()["controller_primary"], 0)
        self.assertFalse(config.read_settings()["auto_start"])
        await asyncio.gather(self.plugin.stop_daemon(), self.plugin.stop_daemon())
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(self.plugin._tasks)

    async def test_record_stop_silence_and_short_recording(self):
        await self.start()
        runtime = Path(self.plugin._runtime.name)
        self.assertFalse(await self.plugin.record_stop())
        results = await asyncio.gather(self.plugin.record_toggle(), self.plugin.record_toggle())
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.plugin.current_status, "recording")
        with self.assertRaises(ValueError):
            await self.plugin.set_settings({"gpu_enabled": True})
        self.assertTrue(await self.plugin.record_stop())
        await self.until(lambda: self.plugin.current_status == "idle")
        self.assertIn(("voxtype_status", "transcribing"), self.events)
        ref = (await self.plugin.get_snapshot())["pending_transcript"]
        self.assertIn(("voxtype_transcript_ready", ref), self.events)
        self.assertEqual(await self.plugin.get_transcript(ref["id"]), "hello\nworld!")
        self.assertNotIn("hello", repr(self.events))
        self.assertFalse((runtime / "transcription.txt").exists())
        self.assertFalse((runtime / "voxtype/last-transcript").exists())
        (runtime / "fast").touch()
        (runtime / "silent").touch()
        self.assertTrue(await self.plugin.record_start())
        self.assertIsNone(await self.plugin.get_transcript(ref["id"]))
        self.assertTrue(await self.plugin.record_stop())
        await self.until(lambda: self.plugin.current_status == "idle")
        self.assertEqual(self.events[-1], ("voxtype_transcript_ready", None))
        self.assertIsNone((await self.plugin.get_snapshot())["pending_transcript"])
        await self.plugin.stop_daemon()
        self.assertFalse(runtime.exists())

    async def finish(self, text):
        runtime = self.root / "runtime"
        (runtime / "voxtype").mkdir(parents=True, exist_ok=True)
        (runtime / "transcription.txt").write_text(text)
        await self.plugin._finish_recording(runtime)
        self.assertFalse((runtime / "transcription.txt").exists())
        return (await self.plugin.get_snapshot())["pending_transcript"]

    async def test_disconnect_keeps_text_out_of_events_and_allows_recovery(self):
        text = "Private phrase — München 🦋"

        # Decky logs the full event when there is no connected socket.
        async def drop(*args):
            decky.logger.warning("Dropping %r", args)

        with patch.object(decky, "emit", drop), self.assertLogs(decky.logger) as logs:
            ref = await self.finish(text)
        self.assertEqual(set(ref), {"id", "expires_at"})
        self.assertIn(ref["id"], repr(logs.output))
        self.assertNotIn(text, repr(logs.output))
        self.assertNotIn(text, repr(await self.plugin.get_snapshot()))
        self.assertIsNone(await self.plugin.get_transcript("wrong-id"))
        self.assertEqual(await self.plugin.get_transcript(ref["id"]), text)
        self.assertEqual(await self.plugin.get_transcript(ref["id"]), text)
        self.assertTrue(await self.plugin.acknowledge_transcript(ref["id"]))
        self.assertIsNone(await self.plugin.get_transcript(ref["id"]))
        self.assertFalse(await self.plugin.acknowledge_transcript(ref["id"]))
        self.assertIsNone((await self.plugin.get_snapshot())["pending_transcript"])

    async def test_stale_acknowledgement_cannot_discard_new_result(self):
        first = await self.finish("first")
        second = await self.finish("second")
        self.assertNotEqual(first["id"], second["id"])
        self.assertIsNone(await self.plugin.get_transcript(first["id"]))
        self.assertFalse(await self.plugin.acknowledge_transcript(first["id"]))
        self.assertEqual(await self.plugin.get_transcript(second["id"]), "second")
        await self.plugin._unload()
        self.assertIsNone(await self.plugin.get_transcript(second["id"]))
        self.assertIsNone(self.plugin._transcript_timer)

    async def test_transcript_expires_without_a_client_and_after_suspend(self):
        with patch("main.TRANSCRIPT_TTL", 0.1):
            ref = await self.finish("expire after timeout")
        await self.until(lambda: self.plugin._transcript_text == "")
        self.assertIsNone(await self.plugin.get_transcript(ref["id"]))
        ref = await self.finish("expire after suspend")
        with patch("main.time.time", return_value=ref["expires_at"] / 1000 + 1):
            self.assertIsNone(await self.plugin.get_transcript(ref["id"]))
        self.assertIsNone((await self.plugin.get_snapshot())["pending_transcript"])
        self.assertEqual(self.plugin._transcript_text, "")

    async def test_changing_model_restarts_only_if_available(self):
        proc = await self.start()
        (config.MODEL_DIR / "ggml-tiny.bin").write_bytes(MODEL)
        await self.plugin.set_settings({"model": "tiny"})
        await self.until(lambda: self.plugin.current_status == "idle")
        self.assertIsNotNone(proc.returncode)
        runtime = Path(self.plugin._runtime.name)
        cfg = tomllib.loads((runtime / "config.toml").read_text())
        self.assertEqual(cfg["whisper"]["language"], "auto")
        await self.plugin.set_settings({"model": "medium"})
        panel = await self.plugin.get_snapshot()
        self.assertEqual(panel["settings"]["model"], "medium")
        self.assertEqual(panel["status"], "stopped")
        self.assertFalse(panel["deps"]["model_downloaded"])

    async def test_daemon_crash_cleans_up_and_can_restart(self):
        proc = await self.start()
        runtime = Path(self.plugin._runtime.name)
        proc.kill()
        await self.until(lambda: any(e[0] == "voxtype_error" for e in self.events))
        self.assertFalse(runtime.exists())
        self.assertEqual(self.plugin.current_status, "stopped")
        self.assertFalse(self.plugin._tasks)
        self.assertIsNot(proc, await self.start())

    async def test_gpu_crash_pauses_acceleration_until_explicit_retry(self):
        for marker in ("gpu-inflight", "gpu-quarantine.json"):
            await self.plugin.set_settings({"gpu_enabled": True})
            proc = await self.start()
            (Path(self.plugin._runtime.name) / "voxtype" / marker).touch()
            proc.kill()
            await self.until(lambda: self.plugin._last_error)
            self.assertEqual(self.plugin.current_status, "stopped")
            self.assertIn("CPU", (await self.plugin.get_snapshot())["error"])
            self.assertTrue(config.read_settings()["gpu_enabled"])
            with patch("main.daemon_env", wraps=daemon_env) as env:
                await self.start()
                self.assertFalse(env.call_args.args[1])
                self.assertTrue((await self.plugin.check_dependencies())["gpu_paused"])
                await self.plugin.set_settings({"gpu_enabled": False})
                await self.until(lambda: self.plugin.current_status == "idle")
                await self.plugin.set_settings({"gpu_enabled": True})
                self.assertTrue(env.call_args.args[1])
                self.assertFalse((await self.plugin.check_dependencies())["gpu_paused"])
            await self.plugin.stop_daemon()

    async def test_spawn_failure_cleans_up(self):
        with patch("asyncio.create_subprocess_exec", side_effect=OSError("bad ELF")):
            self.assertFalse(await self.plugin.start_daemon())
        self.assertIsNone(self.plugin.daemon_proc)
        self.assertIsNone(self.plugin._runtime)
        self.assertEqual(self.plugin.current_status, "stopped")

    def curl(self, body):
        curl = self.root / "curl"
        curl.write_text('#!/bin/sh\nset -eu\nwhile [ "$1" != --output ]; do shift; done\n' + body)
        curl.chmod(0o755)

    async def test_model_download_verifies_before_replacing(self):
        for body in (
            'echo bad > "$2"',
            "echo failure >&2; exit 22",
            'printf "lmggbad content" > "$2"',
        ):
            self.curl(body)
            self.assertFalse(await self.plugin.download_model("base.en"))
            self.assertEqual(self.model.read_bytes(), MODEL)
            self.assertEqual(list(config.MODEL_DIR.iterdir()), [self.model])
        self.model.unlink()
        self.curl('printf "lmggtest model" > "$2"')
        self.assertTrue(await self.plugin.download_model("base.en"))
        self.assertEqual(self.events[-1], ("voxtype_model_downloaded", "base.en"))
        self.assertEqual(self.model.read_bytes(), MODEL)

    async def test_abandoned_transfer_reclaimed_on_startup_and_before_free_space_check(self):
        # Hard exit skips Python cleanup, just like a killed Decky backend.
        script = """
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, "tests")
from test_backend import config, main, MODEL_ID
config.MODEL_DIR = Path(sys.argv[1])
config.MODELS["tiny"] = MODEL_ID
async def interrupted(*args, **kwargs):
    Path(args[args.index("--output") + 1]).write_bytes(b"partial")
    os._exit(47)
main.spawn = interrupted
asyncio.run(main.Plugin().download_model("tiny"))
"""
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, str(config.MODEL_DIR), cwd=ROOT
        )
        self.assertEqual(await child.wait(), 47)
        (partial,) = [p for p in config.MODEL_DIR.rglob("*") if p.is_file() and p != self.model]
        self.assertEqual(partial.read_bytes(), b"partial")
        unrelated = config.MODEL_DIR / "another-download.part"
        unrelated.write_bytes(b"keep")
        self.plugin.settings["auto_start"] = False
        await self.plugin._main()
        self.assertFalse(partial.exists())
        self.assertEqual(self.model.read_bytes(), MODEL)
        partial.write_bytes(b"partial")
        self.curl('printf "lmggtest model" > "$2"')

        def constrained_disk(_):
            return types.SimpleNamespace(free=0 if partial.exists() else len(MODEL))

        with patch("shutil.disk_usage", side_effect=constrained_disk):
            self.assertTrue(await self.plugin.download_model("tiny"))
        self.assertFalse(partial.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertEqual((config.MODEL_DIR / "ggml-tiny.bin").read_bytes(), MODEL)

    async def test_another_backend_cannot_clean_or_replace_an_active_download(self):
        self.curl('printf "lmgg" > "$2"\nexec sleep 30')
        transfer = asyncio.create_task(self.plugin.download_model("base.en"))
        await self.until(lambda: self.plugin._progress and self.plugin._progress > 0)
        (partial,) = [p for p in config.MODEL_DIR.rglob("*") if p.is_file() and p != self.model]
        other = main.Plugin()
        self.addAsyncCleanup(other._unload)
        other.settings["auto_start"] = False
        await other._main()
        self.assertEqual(partial.read_bytes(), b"lmgg")
        with patch("main.spawn") as spawn:
            self.assertFalse(await other.download_model("tiny"))
            spawn.assert_not_called()
        self.assertEqual(partial.read_bytes(), b"lmgg")
        self.assertTrue(await self.plugin.cancel_download())
        self.assertFalse(await transfer)
        self.assertEqual(list(config.MODEL_DIR.iterdir()), [self.model])
        self.curl('printf "lmggtest model" > "$2"')
        self.assertTrue(await other.download_model("tiny"))

    async def test_download_interlock_and_unload(self):
        self.curl('echo $$ > "$XDG_RUNTIME_DIR/curl-pid"\nexec sleep 30')
        first = asyncio.create_task(self.plugin.download_model("base.en"))
        pidfile = self.root / "curl-pid"
        await self.until(pidfile.exists)
        self.assertFalse(await self.plugin.download_model("base.en"))
        self.assertEqual((await self.plugin.check_dependencies())["download_progress"], 0)
        with self.assertRaises(ValueError):
            await self.plugin.set_settings({"model": "tiny"})
        await self.plugin._unload()
        self.assertFalse(await first)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)
        self.assertFalse(await self.plugin.start_daemon())
        self.assertEqual(list(config.MODEL_DIR.iterdir()), [self.model])

    def test_toml_paths_and_private_defaults(self):
        model = self.root / 'a"b\\c$日本語/ggml-tiny.bin'
        cfg = tomllib.loads(config.write_config(self.root, model, "tiny").read_text())
        self.assertEqual(cfg["whisper"]["model"], str(model))
        self.assertTrue(cfg["whisper"]["on_demand_loading"])
        self.assertEqual(cfg["whisper"]["runtime"], "native")
        self.assertEqual(cfg["whisper"]["gpu_device"], 0)
        self.assertEqual(cfg["whisper"]["language"], "auto")
        self.assertFalse(cfg["output"]["notification"]["on_transcription"])
        self.assertFalse(cfg["audio"]["keep_failed_recordings"])
        self.assertFalse(cfg["output"]["keep_undelivered_text"])
        self.assertFalse(cfg["output"]["fallback_to_clipboard"])
        self.assertEqual(cfg["vad"], {"enabled": True, "backend": "energy"})
        for key in ("api", "history", "osd", "meeting", "tray", "hotkey"):
            self.assertFalse(cfg[key]["enabled"])

    async def test_cancel_during_spawn_reaps_child(self):
        created = asyncio.Event()
        child = None
        original = asyncio.create_subprocess_exec

        async def slow_spawn(*args, **kwargs):
            nonlocal child
            child = await original(*args, **kwargs)
            created.set()
            await asyncio.sleep(0.05)
            return child

        with patch("asyncio.create_subprocess_exec", side_effect=slow_spawn):
            launch = asyncio.create_task(self.plugin.start_daemon())
            await asyncio.wait_for(created.wait(), 5)
            launch.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await launch
        self.assertIsNotNone(child.returncode)
        self.assertIsNone(self.plugin._runtime)
        self.assertIsNone(self.plugin.daemon_proc)

    async def test_cancel_during_stop_finishes_cleanup_before_restarting(self):
        proc = await self.start()
        runtime = Path(self.plugin._runtime.name)
        terminate = main.terminate
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def slow_terminate(child):
            entered.set()
            await resume.wait()
            await terminate(child)

        try:
            with patch("main.terminate", slow_terminate):
                stop = asyncio.create_task(self.plugin.stop_daemon())
                await asyncio.wait_for(entered.wait(), 5)
                stop.cancel()
                resume.set()
                with self.assertRaises(asyncio.CancelledError):
                    await stop
            self.assertIsNotNone(proc.returncode)
            self.assertFalse(runtime.exists())
            self.assertEqual(self.plugin.current_status, "stopped")
            self.assertIsNot(proc, await self.start())
        finally:
            await terminate(proc)

    async def test_startup_error_is_visible_to_a_late_frontend(self):
        config.VOXTYPE_BIN.unlink()
        config.VOXTYPE_BIN.mkdir()
        await self.plugin._main()
        snapshot = await self.plugin.get_snapshot()
        self.assertIn("Reinstall", snapshot["error"])
        self.assertFalse(snapshot["deps"]["voxtype"])

    async def test_zip_permissions_and_gpu_fallback(self):
        config.VOXTYPE_BIN.chmod(0o644)
        await self.plugin.set_settings({"gpu_enabled": True})
        await self.plugin._main()
        await self.until(lambda: self.plugin.current_status == "idle")
        snapshot = await self.plugin.get_snapshot()
        self.assertTrue(snapshot["deps"]["voxtype"])
        self.assertIsNone(snapshot["deps"]["gpu_active"])
        runtime = Path(self.plugin._runtime.name)
        cfg = tomllib.loads((runtime / "config.toml").read_text())
        self.assertEqual(cfg["whisper"]["runtime"], "native")
        (runtime / "fast").touch()
        for state, active in (("cpu-only", False), ("gpu", True), ("cpu-fallback", False)):
            (runtime / "voxtype/accel.json").write_text(json.dumps({"state": state}))
            self.assertTrue(await self.plugin.record_start())
            self.assertTrue(await self.plugin.record_stop())
            self.assertEqual((await self.plugin.check_dependencies())["gpu_active"], active)
            self.assertIn(("voxtype_gpu_active", active), self.events)
        proc = self.plugin.daemon_proc
        await self.plugin.set_settings({"gpu_enabled": False})
        self.assertIsNotNone(proc.returncode)
        snapshot = await self.plugin.get_snapshot()
        self.assertIsNone(snapshot["deps"]["gpu_active"])
        runtime = Path(self.plugin._runtime.name)
        cfg = tomllib.loads((runtime / "config.toml").read_text())
        self.assertEqual(cfg["whisper"]["gpu_device"], 0)

    async def test_recording_errors_leave_clipboard_alone(self):
        await self.start()
        runtime = Path(self.plugin._runtime.name)
        (runtime / "fast").touch()
        for outcome, message in (("no_input", "microphone"), ("error", "Transcription failed")):
            (runtime / "failure").write_text(outcome)
            await self.plugin.record_start()
            await self.plugin.record_stop()
            await self.until(lambda expected=message: expected in self.events[-1][-1])
            self.assertEqual(self.events[-1][0], "voxtype_error")
            self.assertFalse((runtime / "voxtype/outcome.json").exists())
            self.assertFalse((runtime / "transcription.txt.done").exists())
        self.assertFalse(any(name == "voxtype_transcript_ready" for name, *_ in self.events))
        self.assertIsNone((await self.plugin.get_snapshot())["pending_transcript"])

    async def test_lack_of_disk_space_preserves_install(self):
        with (
            patch("shutil.disk_usage", return_value=types.SimpleNamespace(free=0)),
            patch("main.spawn") as spawn,
        ):
            self.assertFalse(await self.plugin.download_model("base.en"))
            spawn.assert_not_called()
        self.assertIn("free space", (await self.plugin.get_snapshot())["error"])
        self.assertEqual(self.model.read_bytes(), MODEL)

    async def test_download_progress_and_cancel_then_retry(self):
        self.curl('printf "lmgg" > "$2"\nexec sleep 30')
        transfer = asyncio.create_task(self.plugin.download_model("base.en"))
        await self.until(lambda: self.plugin._progress and self.plugin._progress > 0)
        self.assertEqual((await self.plugin.check_dependencies())["download_progress"], 28)
        self.assertFalse(await self.plugin.start_daemon())
        self.assertTrue(await self.plugin.cancel_download())
        self.assertFalse(await transfer)
        self.assertFalse(await self.plugin.cancel_download())
        self.assertEqual(list(config.MODEL_DIR.iterdir()), [self.model])
        self.assertEqual(self.model.read_bytes(), MODEL)
        self.assertIsNone((await self.plugin.check_dependencies())["download_progress"])
        self.curl('printf "lmggtest model" > "$2"')
        self.assertTrue(await self.plugin.download_model("base.en"))
        self.assertIn(("voxtype_download_progress", 100), self.events)
        await self.start()
        self.assertFalse(await self.plugin.download_model("base.en"))

    async def test_monitor_failure_stops_process_and_recovers(self):
        async def broken(_):
            raise asyncio.TimeoutError()
            yield  # async generator like the state stream

        with patch("main.states", broken):
            self.assertTrue(await self.plugin.start_daemon())
            await self.until(lambda: self.plugin.current_status == "stopped")
        self.assertIsNone(self.plugin._runtime)
        self.assertFalse(self.plugin._tasks)
        self.assertIn("timed out", (await self.plugin.get_snapshot())["error"])
        await self.start()
        self.assertFalse((await self.plugin.get_snapshot())["error"])

    async def test_set_enabled_returns_consistent_snapshot(self):
        for invalid in ("yes", 1, None):
            with self.assertRaises(TypeError):
                await self.plugin.set_enabled(invalid)
        snapshot = await self.plugin.set_enabled(True)
        self.assertIn(snapshot["status"], ("starting", "idle"))
        self.assertTrue(snapshot["deps"]["model_downloaded"])
        self.assertEqual((await self.plugin.set_enabled(False))["status"], "stopped")
        self.model.unlink()
        error = await self.plugin.set_enabled(True)
        self.assertIn("Download", error["error"])
        self.assertFalse(error["deps"]["model_downloaded"])

    async def test_shutdown_releases_unacknowledged_command(self):
        with config.VOXTYPE_BIN.open("w") as f:
            f.write("""#!/usr/bin/env python3
import os, signal
from pathlib import Path
signal.signal(signal.SIGUSR1, signal.SIG_IGN)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
(Path(os.environ["XDG_RUNTIME_DIR"]) / "voxtype/state").write_text("idle")
while True:
    signal.pause()
""")
        proc = await self.start()
        command = asyncio.create_task(self.plugin.record_start())
        await self.until(lambda: self.plugin._pending is not None)
        await asyncio.wait_for(self.plugin._unload(), timeout=4)
        self.assertFalse(await command)
        self.assertIsNotNone(proc.returncode)
        self.assertIsNone(self.plugin._pending)
        self.assertIsNone(self.plugin._runtime)
