from __future__ import annotations

import logging
import os
import shlex
import subprocess
import time
from pathlib import Path
from threading import Event
from typing import Callable

from .models import AppSettings

log = logging.getLogger(__name__)


def build_launch_command(command: str, arguments: str, windows: bool | None = None):
    """Popen向けコマンドを組み立て、各OSの引用規則を保つ。"""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        quoted_executable = subprocess.list2cmdline([command])
        return f"{quoted_executable} {arguments}" if arguments.strip() else quoted_executable
    return [command, *shlex.split(arguments, posix=True)]


class GenerationServiceController:
    """起動済みAPIを再利用し、設定された生成サービスだけを起動・所有する。"""

    def __init__(self, api, popen_factory=subprocess.Popen):
        self.api = api
        self._popen_factory = popen_factory
        self._owned_process = None

    @property
    def owns_running_process(self) -> bool:
        return self._owned_process is not None and self._owned_process.poll() is None

    def ensure_available(
        self,
        settings: AppSettings,
        cancelled: Event,
        progress: Callable[[int, str], None] | None = None,
    ) -> tuple[bool, str]:
        if self.api.is_generation_api_available(settings):
            return True, ""
        if self.owns_running_process:
            return self._wait_ready(settings, cancelled, progress)
        command = settings.generation_start_command.strip()
        if not command:
            return False, "生成APIに接続できません。設定の『生成サービス起動コマンド』を入力してください。"
        try:
            argv = build_launch_command(command, settings.generation_start_arguments)
            cwd = settings.generation_start_working_dir.strip() or None
            if cwd and not Path(cwd).is_dir():
                return False, f"起動時の作業フォルダが見つかりません: {cwd}"
            process_options: dict = {
                "cwd": cwd,
                "shell": False,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                process_options["creationflags"] = flags
            self._owned_process = self._popen_factory(argv, **process_options)
            log.info("生成サービスを起動しました: command=%s cwd=%s", command, cwd or "(未指定)")
        except Exception as exc:
            log.exception("生成サービスの起動に失敗しました: %s", command)
            return False, f"生成サービスを起動できませんでした: {exc}"
        return self._wait_ready(settings, cancelled, progress)

    def _terminate_owned_process(self) -> None:
        """このアプリが起動した生成サービスをプロセスツリーごと停止する。"""
        process = self._owned_process
        if process is None:
            return
        try:
            if process.poll() is None:
                pid = getattr(process, "pid", None)
                if os.name == "nt" and isinstance(pid, int) and pid > 0:
                    # cmd.exe /c webui-user.bat 経由で起動した子 python.exe も確実に終了させる
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=10,
                            check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    except Exception:
                        log.debug("taskkill failed; falling back to terminate()", exc_info=True)
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except Exception:
                    if hasattr(process, "kill"):
                        process.kill()
                        try:
                            process.wait(timeout=3)
                        except Exception:
                            pass
            log.info("このアプリが起動した生成サービスを終了しました")
        except Exception:
            log.exception("自動起動した生成サービスを終了できませんでした")
        finally:
            if process.poll() is not None:
                self._owned_process = None

    def _wait_ready(self, settings, cancelled, progress):
        timeout = max(5, int(settings.generation_start_timeout_sec))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancelled.is_set():
                self._terminate_owned_process()
                return False, "生成サービスの起動待機をキャンセルしました。"
            if self.api.is_generation_api_available(settings):
                return True, ""
            process = self._owned_process
            if process is not None and process.poll() is not None:
                code = process.returncode
                self._owned_process = None
                log.error("生成サービスがAPI応答前に終了しました: exit_code=%s", code)
                return False, f"起動した生成サービスがAPI応答前に終了しました（終了コード {code}）。起動コマンドとログを確認してください。"
            remaining = max(0, int(deadline - time.monotonic()))
            if progress:
                progress(remaining, "生成サービスのAPI応答を待っています…")
            cancelled.wait(0.25)
        log.error("生成サービスのAPI待機がタイムアウトしました: timeout=%ss", timeout)
        self._terminate_owned_process()
        return False, f"生成APIが{timeout}秒以内に応答しませんでした。URL、起動引数、サービス側ログを確認してください。"

    def finish_generation(self, settings: AppSettings) -> None:
        if not settings.generation_stop_after_generation or not self.owns_running_process:
            return
        self._terminate_owned_process()
