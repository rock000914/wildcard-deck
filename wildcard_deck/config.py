from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from .models import AppSettings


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
        for key in (
                "window_width",
                "window_height",
                "window_maximized",
                "splitter_sizes",
                "left_split_sizes",
                "last_folder",
                "sort_mode",
                "thumbnail_size",
                "hide_lost_cards",
        ):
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
        data = {
            "window_width": settings.window_width,
            "window_height": settings.window_height,
            "window_maximized": settings.window_maximized,
            "splitter_sizes": settings.splitter_sizes,
            "left_split_sizes": settings.left_split_sizes,
            "last_folder": settings.last_folder,
            "sort_mode": settings.sort_mode,
            "sort_key": settings.sort_key,
            "sort_order": settings.sort_order,
            "thumbnail_size": settings.thumbnail_size,
            "hide_lost_cards": settings.hide_lost_cards,
            "lora_sort_mode": settings.lora_sort_mode,
        }
        _atomic_json_write(self.path, data)
