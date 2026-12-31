"""生成サービスの起動確認とプロセス所有権テスト。"""
from __future__ import annotations

import tempfile
import unittest
import os
import subprocess
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from wildcard_deck.generation_service import GenerationServiceController, build_launch_command
from wildcard_deck.config import SettingsStore
from wildcard_deck.models import AppSettings


class _FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


class GenerationServiceTests(unittest.TestCase):
    def setUp(self):
        self.settings = AppSettings.default(Path(tempfile.mkdtemp()))
        self.settings.generation_start_command = "python"
        self.settings.generation_start_timeout_sec = 5
        self.api = Mock()
        self.spawn = Mock(return_value=_FakeProcess())

    def test_running_api_is_reused_without_second_process(self):
        self.api.is_generation_api_available.return_value = True
        controller = GenerationServiceController(self.api, self.spawn)

        ok, error = controller.ensure_available(self.settings, Event())

        self.assertTrue(ok, error)
        self.spawn.assert_not_called()

    def test_unavailable_api_starts_once_and_waits_until_ready(self):
        self.api.is_generation_api_available.side_effect = [False, False, True]
        controller = GenerationServiceController(self.api, self.spawn)

        ok, error = controller.ensure_available(self.settings, Event())

        self.assertTrue(ok, error)
        self.spawn.assert_called_once()
        self.assertEqual(self.api.is_generation_api_available.call_count, 3)

    def test_start_failure_returns_explanatory_error(self):
        self.api.is_generation_api_available.return_value = False
        self.spawn.side_effect = OSError("executable was not found")
        controller = GenerationServiceController(self.api, self.spawn)

        ok, error = controller.ensure_available(self.settings, Event())

        self.assertFalse(ok)
        self.assertIn("起動できませんでした", error)
        self.assertIn("executable was not found", error)

    def test_timeout_returns_error_without_repeated_start(self):
        self.api.is_generation_api_available.return_value = False
        fake_process = _FakeProcess()
        self.spawn.return_value = fake_process
        controller = GenerationServiceController(self.api, self.spawn)
        clock = [0.0]

        class _ClockEvent:
            def is_set(self):
                return False

            def wait(self, seconds):
                clock[0] += seconds
                return False

        with patch("wildcard_deck.generation_service.time.monotonic", side_effect=lambda: clock[0]):
            ok, error = controller.ensure_available(self.settings, _ClockEvent())

        self.assertFalse(ok)
        self.assertIn("5秒以内", error)
        self.spawn.assert_called_once()

    def test_external_process_is_never_stopped(self):
        self.api.is_generation_api_available.return_value = True
        controller = GenerationServiceController(self.api, self.spawn)
        self.settings.generation_stop_after_generation = True
        ok, error = controller.ensure_available(self.settings, Event())
        self.assertTrue(ok, error)
        # APIが先に応答していた場合は外部起動済みとして扱い、終了対象にしない。
        controller.finish_generation(self.settings)

        self.assertFalse(controller.owns_running_process)
        self.spawn.assert_not_called()

    def test_only_owned_process_can_be_stopped_when_explicitly_configured(self):
        self.api.is_generation_api_available.side_effect = [False, True]
        owned = _FakeProcess()
        self.spawn.return_value = owned
        controller = GenerationServiceController(self.api, self.spawn)
        ok, error = controller.ensure_available(self.settings, Event())
        self.assertTrue(ok, error)

        controller.finish_generation(self.settings)
        self.assertFalse(owned.terminated, "既定では起動したままにする")
        self.settings.generation_stop_after_generation = True
        controller.finish_generation(self.settings)
        self.assertTrue(owned.terminated)

    def test_missing_command_is_reported_without_attempting_launch(self):
        self.api.is_generation_api_available.return_value = False
        self.settings.generation_start_command = ""
        controller = GenerationServiceController(self.api, self.spawn)

        ok, error = controller.ensure_available(self.settings, Event())

        self.assertFalse(ok)
        self.assertIn("起動コマンド", error)
        self.spawn.assert_not_called()

    def test_launch_arguments_and_settings_round_trip(self):
        cwd = Path(tempfile.mkdtemp())
        self.settings.generation_start_working_dir = str(cwd)
        self.settings.generation_start_arguments = "--listen --port 7860"
        store = SettingsStore(cwd / "app")
        store.save(self.settings)
        loaded = store.load()
        self.assertEqual(loaded.generation_start_arguments, "--listen --port 7860")
        self.assertEqual(loaded.generation_start_working_dir, str(cwd))
        self.assertFalse(loaded.generation_stop_after_generation)

        self.api.is_generation_api_available.side_effect = [False, True]
        controller = GenerationServiceController(self.api, self.spawn)
        ok, error = controller.ensure_available(loaded, Event())
        self.assertTrue(ok, error)
        expected_options = {
            "cwd": str(cwd),
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            expected_options["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        self.spawn.assert_called_once_with(
            build_launch_command("python", "--listen --port 7860"), **expected_options
        )

    def test_windows_command_preserves_quoted_script_path(self):
        command = build_launch_command(
            "cmd.exe", '/c "C:\\Program Files\\Stable Diffusion\\webui-user.bat" --api', windows=True
        )
        self.assertEqual(
            command,
            'cmd.exe /c "C:\\Program Files\\Stable Diffusion\\webui-user.bat" --api',
        )


if __name__ == "__main__":
    unittest.main()
