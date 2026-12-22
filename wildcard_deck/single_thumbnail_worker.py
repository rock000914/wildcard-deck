from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from .api import ThumbnailApiClient, friendly_api_error
from .models import AppSettings, WildcardEntry
from .repository import WildcardRepository


class SingleThumbnailWorker(QObject):
    finished = Signal(object, str)
    failed = Signal(str)

    def __init__(self, db_path: Path, settings: AppSettings, entry: WildcardEntry,
                 lora_weight_names: set[str] | None = None, api: ThumbnailApiClient | None = None):
        super().__init__()
        self.db_path = db_path
        self.settings = settings
        self.entry = entry
        self.lora_weight_names = lora_weight_names
        self.api = api

    @Slot()
    def run(self) -> None:
        try:
            api = self.api or ThumbnailApiClient()
            path = api.generate_thumbnail(self.settings, self.entry, self.lora_weight_names)
            txt_path = Path(self.entry.abs_path)
            if txt_path.exists():
                repo = WildcardRepository(self.db_path)
                updated = repo.refresh_entry(self.settings, txt_path)
                self.finished.emit(updated, path.name)
            else:
                self.entry.thumbnail_path = str(path)
                self.finished.emit(self.entry, path.name)
        except Exception as exc:
            self.failed.emit(friendly_api_error(exc, self.settings))
