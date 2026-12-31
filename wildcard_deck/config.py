from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, fields
from pathlib import Path

from .models import AppSettings
from .repository import move_to_trash, safe_replace

log = logging.getLogger(__name__)


def _ui_field_names() -> tuple[str, ...]:
    """B3: UI状態として ui_state.json へ保存するフィールド名（metadata={"store": "ui"}）。"""
    return tuple(f.name for f in fields(AppSettings) if f.metadata.get("store") == "ui")


def _atomic_json_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    serialized = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            safe_replace(temp_name, path)
            return
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if not (isinstance(exc, PermissionError) or winerr in (5, 32)):
                raise
            # Google Drive 等の一時ロックで os.replace が通らない場合は直接上書きへフォールバック
            log.warning("_atomic_json_write replace locked (%s); falling back to direct write: %s", exc, path)
            with path.open("w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            if Path(temp_name).exists():
                try:
                    move_to_trash(temp_name)
                except Exception:
                    log.debug("一時ファイルをゴミ箱へ移動できませんでした: %s", temp_name, exc_info=True)
    except Exception:
        if Path(temp_name).exists():
            try:
                move_to_trash(temp_name)
            except Exception:
                pass
        raise


class SettingsStore:
    def __init__(self, app_dir: Path):
        self.app_dir = app_dir
        self.path = app_dir / "config.json"

    def load(self) -> AppSettings:
        if not self.path.exists():
            settings = AppSettings.default(self.app_dir)
            self.save(settings)
            return settings

        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("config.json のトップレベルは object である必要があります")
        except (OSError, ValueError, json.JSONDecodeError):
            broken = self.path.with_name(self.path.name + ".broken")
            suffix = 1
            while broken.exists():
                broken = self.path.with_name(f"{self.path.name}.broken.{suffix}")
                suffix += 1
            safe_replace(self.path, broken)
            settings = AppSettings.default(self.app_dir)
            self.save(settings)
            return settings

        defaults = asdict(AppSettings.default(self.app_dir))
        defaults.update({k: v for k, v in data.items() if k in defaults})
        settings = AppSettings(**defaults)
        return self._normalize_portable_paths(settings)

    def _normalize_portable_paths(self, settings: AppSettings) -> AppSettings:
        default_settings = AppSettings.default(self.app_dir)
        if not Path(settings.library_root).exists() and Path(default_settings.library_root).exists():
            settings.library_root = default_settings.library_root
        if not Path(settings.thumbnail_root).exists() and Path(default_settings.thumbnail_root).exists():
            settings.thumbnail_root = default_settings.thumbnail_root
        return settings

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(settings)
        # B3: UI状態フィールドは設定ファイルへ書かない（models.py の metadata が正）
        for key in _ui_field_names():
            data.pop(key, None)
        _atomic_json_write(self.path, data)


class UIStateStore:
    def __init__(self, app_dir: Path):
        self.app_dir = app_dir
        self.path = app_dir / "ui_state.json"

    @staticmethod
    def _is_valid_ui_value(default_val, value) -> bool:
        if isinstance(default_val, bool):
            return isinstance(value, bool)
        if isinstance(default_val, int):
            return isinstance(value, int) and not isinstance(value, bool)
        if isinstance(default_val, str):
            return isinstance(value, str)
        if isinstance(default_val, dict):
            return isinstance(value, dict)
        if isinstance(default_val, list):
            if not isinstance(value, list):
                return False
            if default_val and isinstance(default_val[0], int):
                return all(isinstance(v, int) and not isinstance(v, bool) for v in value)
            return all(isinstance(v, str) for v in value)
        return True

    def load_into(self, settings: AppSettings) -> AppSettings:
        if not self.path.exists():
            return settings
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("ui_state.json のトップレベルは object である必要があります")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            log.warning("ui_state.json の読み込みに失敗したため既定UI状態を使用します: %s", exc)
            try:
                broken = self.path.with_name(self.path.name + ".broken")
                suffix = 1
                while broken.exists():
                    broken = self.path.with_name(f"{self.path.name}.broken.{suffix}")
                    suffix += 1
                safe_replace(self.path, broken)
            except OSError:
                log.debug("破損した ui_state.json の退避に失敗", exc_info=True)
            return settings

        allowed = set(_ui_field_names())
        defaults = AppSettings.default(self.app_dir)
        for key, value in data.items():
            if key not in allowed or not hasattr(settings, key):
                continue
            default_val = getattr(defaults, key)
            if not self._is_valid_ui_value(default_val, value):
                log.warning("ui_state.json の不正な値型を無視します: %s=%r", key, value)
                continue
            setattr(settings, key, list(value) if isinstance(value, list) else value)
        return settings

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # B3: UI状態フィールドのみを metadata から集める（list はコピーする）
        data = {}
        for name in _ui_field_names():
            value = getattr(settings, name)
            if isinstance(value, list):
                data[name] = list(value)
            elif isinstance(value, dict):
                data[name] = dict(value)
            else:
                data[name] = value
        _atomic_json_write(self.path, data)
