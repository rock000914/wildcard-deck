from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from .api import ThumbnailApiClient, friendly_api_error
from .models import AppSettings, WildcardEntry
from .repository import WildcardRepository


class SingleThumbnailWorker(QObject):
    finished = Signal(object, str)
    failed = Signal(str)

    def __init__(self, db_path: Path, settings: AppSettings, entry: WildcardEntry,
                 lora_weight_names: set[str] | None = None, api: ThumbnailApiClient | None = None,
                 *, preview_only: bool = False,
                 preset=None,
                 character_tag: str | None = None,
                 character_source: str = "",
                 manifest_path: Path | None = None):
        super().__init__()
        self.db_path = db_path
        self.settings = settings
        self.entry = entry
        self.lora_weight_names = lora_weight_names
        self.api = api
        self.preview_only = preview_only
        self.preset = preset
        self.character_tag = character_tag
        self.character_source = character_source
        self.manifest_path = manifest_path

    @Slot()
    def run(self) -> None:
        try:
            api = self.api or ThumbnailApiClient()
            if self.preset is not None:
                path = api.generate_thumbnail_with_preset(
                    self.settings,
                    self.entry,
                    self.preset,
                    character_tag=self.character_tag,
                    character_source=self.character_source,
                    manifest_path=self.manifest_path,
                )
            else:
                path = api.generate_thumbnail(self.settings, self.entry, self.lora_weight_names)
            txt_path = Path(self.entry.abs_path)
            if not self.preview_only and txt_path.exists():
                repo = WildcardRepository(self.db_path)
                updated = repo.refresh_entry(self.settings, txt_path)
                self.finished.emit(updated, path.name)
            else:
                # ワーカースレッドから UI 共有オブジェクトを直接書き換えない
                updated = replace(self.entry, thumbnail_path=str(path), has_thumbnail=True)
                self.finished.emit(updated, path.name)
        except Exception as exc:
            self.failed.emit(friendly_api_error(exc, self.settings))
