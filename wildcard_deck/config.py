from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, fields
from pathlib import Path

from .models import AppSettings


def _ui_field_names() -> tuple[str, ...]:
    """B3: UI状態として ui_state.json へ保存するフィールド名（metadata={"store": "ui"}）。"""
    return tuple(f.name for f in fields(AppSettings) if f.metadata.get("store") == "ui")


def _atomic_json_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        # Keep recoverability: scratch files are retained for inspection.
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
            os.replace(self.path, broken)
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

    def load_into(self, settings: AppSettings) -> AppSettings:
        if not self.path.exists():
            return settings
        with self.path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        for key, value in data.items():
            if hasattr(settings, key):
                setattr(settings, key, value)
        return settings

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # B3: UI状態フィールドのみを metadata から集める（list はコピーする）
        data = {}
        for name in _ui_field_names():
            value = getattr(settings, name)
            data[name] = list(value) if isinstance(value, list) else value
        _atomic_json_write(self.path, data)
