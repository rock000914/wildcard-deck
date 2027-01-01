"""Background worker classes extracted from main_window.py."""

from __future__ import annotations

import base64
import copy as _copy
import io
import json
import logging
import os
import random
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from PySide6.QtCore import QObject, QThread, Signal, Slot

from .api import ThumbnailApiClient, friendly_api_error
from .models import AppSettings, WildcardEntry
from .repository import (
    OperationCancelledError,
    WildcardRepository,
    _safe_resolve_path,
)
from .repository import extract_lora_names
from .thumbnail_model import lora_name_key, lora_names_missing_weights


def collect_txt_files(root: Path, include_subfolders: bool) -> list[Path]:
    if not root.exists():
        return []
    files = root.rglob("*.txt") if include_subfolders else root.glob("*.txt")
    return sorted((path for path in files if path.is_file()), key=lambda path: path.as_posix().lower())


def extract_prompt_line(text: str) -> str:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            return line
    return ""

log = logging.getLogger(__name__)


@dataclass(slots=True)
class RandomGenerationRequest:
    prompt: str
    negative_prompt: str
    output_root: str
    save_mode: str
    wildcard_root: str
    wildcard_include_subfolders: bool
    wildcard_per_generation: bool
    character_text: str
    width: int
    height: int
    steps: int
    batch_count: int
    batch_size: int
    cfg_scale: float
    sampler_name: str
    seed_mode: str
    seed: int
    checkpoint_name: str
    adetailer_enabled: bool
    lora_weight_names: set[str] | None = None


class RandomGenerationWorker(QObject):
    finished = Signal(list, str)
    failed = Signal(str)

    def __init__(self, settings: AppSettings, api: ThumbnailApiClient, repo: WildcardRepository, request: RandomGenerationRequest):
        super().__init__()
        self.settings = settings
        self.api = api
        self.repo = repo
        self.request = request
        self._eligible_cache: dict[tuple[str, bool], list[tuple[Path, str]]] = {}
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _pick_random_prompt(self, root_text: str, include_subfolders: bool) -> tuple[str, str]:
        root = Path(root_text)
        cache_key = (str(_safe_resolve_path(root)) if root.exists() else str(root), include_subfolders)
        if self.request.lora_weight_names is None:
            eligible = self._eligible_cache.get(cache_key)
            if eligible is None:
                eligible = []
                for candidate in collect_txt_files(root, include_subfolders):
                    content = self.repo.load_entry_content(candidate)
                    prompt = extract_prompt_line(content)
                    if prompt:
                        eligible.append((candidate, prompt))
                self._eligible_cache[cache_key] = eligible
            if not eligible:
                raise FileNotFoundError(f"ワイルドカード候補が見つかりません: {root}")
            path, prompt = random.choice(eligible)
            return prompt, str(path)
        eligible = self._eligible_cache.get(cache_key)
        if eligible is None:
            eligible = []
            total = lost = 0
            for candidate in collect_txt_files(root, include_subfolders):
                content = self.repo.load_entry_content(candidate)
                prompt = extract_prompt_line(content)
                if not prompt:
                    continue
                total += 1
                if lora_names_missing_weights(extract_lora_names(content), self.request.lora_weight_names):
                    lost += 1
                    continue
                eligible.append((candidate, prompt))
            self._eligible_cache[cache_key] = eligible
            log.info("ランダムwildcard候補: total=%d lost=%d remaining=%d", total, lost, len(eligible))
            if not eligible:
                raise ValueError(f"抽選候補がすべてLOSTのため生成できません（候補{total}件中LOST{lost}件）")
        if not eligible:
            raise FileNotFoundError(f"ワイルドカード候補が見つかりません: {root}")
        path, prompt = random.choice(eligible)
        return prompt, str(path)

    def _build_prompt(self, wildcard_text: str) -> str:
        prompt_parts = [self.request.prompt.strip(), self.request.character_text.strip(), wildcard_text]
        prompt_parts = [part for part in prompt_parts if part]
        prompt = ThumbnailApiClient._compose_prompt("", ", ".join(prompt_parts))
        if not prompt:
            raise ValueError("生成用プロンプトが空です。")
        return prompt

    def _build_payload(self, prompt: str) -> dict[str, object]:
        payload: dict[str, object] = {
            "prompt": prompt,
            "negative_prompt": self.request.negative_prompt.strip(),
            "steps": self.request.steps,
            "cfg_scale": self.request.cfg_scale,
            "width": self.request.width,
            "height": self.request.height,
            "sampler_name": self.request.sampler_name,
            "batch_size": self.request.batch_size,
            "n_iter": self.request.batch_count,
            "seed": self.request.seed if self.request.seed_mode == "fixed" else -1,
        }

        if self.request.checkpoint_name.strip():
            payload["override_settings"] = {
                "sd_model_checkpoint": self.request.checkpoint_name.strip(),
            }

        if self.request.adetailer_enabled:
            payload["alwayson_scripts"] = {
                "ADetailer": {
                    "args": [
                        {
                            "ad_model": "face_yolov8n.pt",
                        }
                    ]
                }
            }

        return payload

    def _generate_and_save_batch(
        self,
        output_root: Path,
        stamp: str,
        batch_size: int,
        batch_count: int,
        generation_index: int | None = None,
    ) -> tuple[list[str], str]:
        wildcard_text, wildcard_source = self._pick_random_prompt(
            self.request.wildcard_root,
            self.request.wildcard_include_subfolders,
        )
        prompt = self._build_prompt(wildcard_text)
        payload = self._build_payload(prompt)
        payload["batch_size"] = batch_size
        payload["n_iter"] = batch_count
        data = self.api.request_txt2img(self.settings, payload)
        images = data.get("images") or []
        if not images:
            raise ValueError("API から画像が返りませんでした。")
        saved_paths: list[str] = []
        for idx0, image_data in enumerate(images):
            image_index = idx0 + 1
            parameters_text, extra_metadata = self._build_png_metadata(
                prompt=prompt,
                negative_prompt=self.request.negative_prompt.strip(),
                wildcard_text=wildcard_text,
                wildcard_source=wildcard_source,
                payload=payload,
                api_data=data,
                image_index=idx0,
            )
            image_bytes = base64.b64decode(str(image_data).split(",", 1)[-1])
            image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            if generation_index is not None:
                filename = f"random_{stamp}_{uuid.uuid4().hex[:8]}_{generation_index + 1:03d}_{image_index:02d}.png"
            else:
                filename = f"random_{stamp}_{uuid.uuid4().hex[:8]}_{image_index:02d}.png"
            destination = output_root / filename
            pnginfo = PngInfo()
            pnginfo.add_text("parameters", parameters_text)
            for key, value in extra_metadata.items():
                pnginfo.add_text(key, value)
            image.save(destination, "PNG", pnginfo=pnginfo)
            saved_paths.append(str(destination))
        return saved_paths, prompt

    @Slot()
    def run(self) -> None:
        try:
            output_root = _safe_resolve_path(Path(self.request.output_root or self.settings.library_root))
            if self.request.save_mode == "date_folder":
                output_root = output_root / datetime.now().strftime("%Y-%m-%d")
            output_root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            saved_paths: list[str] = []
            prompt = ""
            if self.request.wildcard_per_generation:
                total = max(1, self.request.batch_count * self.request.batch_size)
                for generation_index in range(total):
                    if self._cancelled:
                        break
                    batch_paths, prompt = self._generate_and_save_batch(
                        output_root, stamp, batch_size=1, batch_count=1, generation_index=generation_index
                    )
                    saved_paths.extend(batch_paths)
            else:
                if not self._cancelled:
                    saved_paths, prompt = self._generate_and_save_batch(
                        output_root, stamp, batch_size=self.request.batch_size, batch_count=self.request.batch_count
                    )
            self.finished.emit(saved_paths, prompt)
        except Exception as exc:
            self.failed.emit(friendly_api_error(exc, self.settings))

    @staticmethod
    def _build_png_metadata(
        *,
        prompt: str,
        negative_prompt: str,
        wildcard_text: str,
        wildcard_source: str,
        payload: dict[str, object],
        api_data: dict[str, object],
        image_index: int = 0,
    ) -> tuple[str, dict[str, str]]:
        parameters_text = ""
        # Forge/A1111 の /sdapi/v1/txt2img は実シード入りの生成情報を info JSON の infotexts[i] に返す
        raw_info = api_data.get("info")
        if isinstance(raw_info, str) and raw_info.strip():
            try:
                parsed_info = json.loads(raw_info)
                if isinstance(parsed_info, dict):
                    infotexts = parsed_info.get("infotexts")
                    if isinstance(infotexts, list) and 0 <= image_index < len(infotexts):
                        candidate = str(infotexts[image_index] or "").strip()
                        if candidate:
                            parameters_text = candidate
            except Exception:
                pass
        if not parameters_text and isinstance(api_data.get("parameters"), str) and api_data["parameters"].strip():
            parameters_text = str(api_data["parameters"]).strip()
        if not parameters_text:
            parameters_text = "\n".join(
                [
                    prompt,
                    f"Negative prompt: {negative_prompt}",
                    (
                        "Steps: {steps}, Sampler: {sampler}, CFG scale: {cfg}, Seed: {seed}, "
                        "Size: {width}x{height}, Batch size: {batch_size}, Batch count: {batch_count}"
                    ).format(
                        steps=payload.get("steps", ""),
                        sampler=payload.get("sampler_name", ""),
                        cfg=payload.get("cfg_scale", ""),
                        seed=payload.get("seed", ""),
                        width=payload.get("width", ""),
                        height=payload.get("height", ""),
                        batch_size=payload.get("batch_size", ""),
                        batch_count=payload.get("n_iter", payload.get("batch_count", "")),
                    ),
                ]
            )

        extra_metadata = {
            "random_wildcard": wildcard_text,
            "random_wildcard_source": wildcard_source,
        }
        if isinstance(api_data.get("info"), str) and api_data["info"].strip():
            extra_metadata["random_generation_info"] = str(api_data["info"]).strip()
        return parameters_text, extra_metadata


class CachedEntriesLoader(QObject):
    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, db_path: Path, settings: AppSettings):
        super().__init__()
        self.db_path = db_path
        self.settings = settings

    @Slot()
    def run(self) -> None:
        try:
            repo = WildcardRepository(self.db_path)
            entries = repo.load_entries_summary(self.settings)
            self.finished.emit(entries)
        except Exception as exc:
            self.failed.emit(str(exc))


class RescanWorker(QObject):
    finished = Signal(dict)
    failed = Signal(str)
    progress = Signal(int, int, str)

    def __init__(self, db_path: Path, settings):
        super().__init__()
        self.db_path = db_path
        self.settings = settings
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        try:
            repo = WildcardRepository(self.db_path)

            # 【2026-12-07 修正】旧実装は「DB件数 == ディスク件数」だけで
            # quick 完了し、内容編集（mtime 更新のみ）を一切反映しなかった。
            # scan_library 自体がファイル単位で mtime を比較して差分だけを
            # upsert するため、quick スキップは不要かつ有害。常にスキャンする。
            _PROGRESS_INTERVAL = 50
            _last_emitted: list[int] = [-1]

            def _progress(i: int, total: int, name: str) -> bool | None:
                if self._cancelled:
                    return False
                if (i == 1 or i == total or (i - _last_emitted[0]) >= _PROGRESS_INTERVAL):
                    _last_emitted[0] = i
                    self.progress.emit(i, total, name)

            stats = repo.scan_library(
                self.settings,
                progress=_progress,
            )
            self.finished.emit(stats)
        except OperationCancelledError:
            self.finished.emit({"scanned": 0, "updated": 0, "deleted": 0, "cancelled": True})
        except Exception as exc:
            self.failed.emit(str(exc))


class UnmadeWildcardScanWorker(QObject):
    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, lora_root: str, haystack: str | set[str], *, known_keys: set[str] | None = None):
        super().__init__()
        self.lora_root = lora_root
        if known_keys is not None:
            self.known_keys: set[str] | None = {lora_name_key(k) for k in known_keys if lora_name_key(k)}
            self.haystack = ""
        elif isinstance(haystack, set):
            self.known_keys = {lora_name_key(k) for k in haystack if lora_name_key(k)}
            self.haystack = ""
        else:
            self.known_keys = None
            self.haystack = str(haystack or "").lower()
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @staticmethod
    def _find_lora_preview(directory: Path, stem: str) -> Path | None:
        for ext in [".preview.png", ".preview.jpg", ".preview.jpeg", ".preview.webp", ".png", ".jpg", ".jpeg", ".webp"]:
            candidate = directory / f"{stem}{ext}"
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _load_sidecar_json(path: Path) -> dict:
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            log.debug("Failed to load sidecar json: %s", path, exc_info=True)
            return {}

    def _is_already_made(self, stem: str) -> bool:
        key = lora_name_key(stem)
        if not key:
            return False
        if self.known_keys is not None:
            return key in self.known_keys
        if not self.haystack:
            return False
        return bool(re.search(rf"(?<![a-z0-9_]){re.escape(key)}(?![a-z0-9_])", self.haystack))

    @Slot()
    def run(self) -> None:
        try:
            lora_root = Path(self.lora_root)
            if not lora_root.exists():
                self.finished.emit([])
                return

            preview_exts = (
                ".preview.png", ".preview.jpg", ".preview.jpeg", ".preview.webp",
                ".png", ".jpg", ".jpeg", ".webp",
            )
            results = []
            stack = [str(lora_root)]
            while stack and not self._cancelled:
                cur_dir = stack.pop()
                subdirs: list[str] = []
                files_lower: dict[str, str] = {}
                safetensors_entries: list[tuple[str, str, float, float]] = []
                try:
                    with os.scandir(cur_dir) as it:
                        for dir_entry in it:
                            try:
                                if dir_entry.is_dir(follow_symlinks=False):
                                    subdirs.append(dir_entry.path)
                                    continue
                                lname = dir_entry.name.lower()
                                files_lower[lname] = dir_entry.path
                                if lname.endswith(".safetensors"):
                                    st = dir_entry.stat(follow_symlinks=False)
                                    safetensors_entries.append(
                                        (dir_entry.name[:-12], dir_entry.path, st.st_ctime, st.st_mtime)
                                    )
                            except OSError:
                                continue
                except OSError:
                    continue

                stack.extend(reversed(subdirs))
                folder_name = os.path.basename(cur_dir)
                for stem, st_path, ctime, mtime in safetensors_entries:
                    if self._cancelled:
                        break
                    if self._is_already_made(stem):
                        continue

                    lstem = stem.lower()
                    preview_path = None
                    for ext in preview_exts:
                        cand = files_lower.get(f"{lstem}{ext}")
                        if cand is not None:
                            preview_path = cand
                            break

                    cm_path = files_lower.get(f"{lstem}.cm-info.json")
                    civitai_path = None if cm_path else files_lower.get(f"{lstem}.civitai.info")
                    cm_data = self._load_sidecar_json(Path(cm_path)) if cm_path else {}
                    civitai_data = self._load_sidecar_json(Path(civitai_path)) if civitai_path else {}

                    raw_words = cm_data.get("TrainedWords")
                    if raw_words is None:
                        raw_words = civitai_data.get("trainedWords")
                    trained_words = [str(w) for w in raw_words if w] if isinstance(raw_words, list) else []

                    civitai_model = civitai_data.get("model")
                    model_name = str(
                        cm_data.get("ModelName")
                        or (civitai_model.get("name", "") if isinstance(civitai_model, dict) else "")
                    )
                    base_model = str(cm_data.get("BaseModel") or civitai_data.get("baseModel") or "Unknown")

                    results.append({
                        "path": st_path,
                        "name": stem,
                        "preview": preview_path,
                        "trained_words": trained_words,
                        "model_name": model_name,
                        "base_model": base_model,
                        "folder": folder_name,
                        "ctime": ctime,
                        "mtime": mtime,
                    })

            self.finished.emit(results)
        except Exception as exc:
            self.failed.emit(str(exc))


class ApiMonitorWorker(QThread):
    state_changed = Signal(str)
    POLL_INTERVAL_MS = 5000
    MONITOR_TIMEOUT_SEC = 5

    def __init__(self, api: ThumbnailApiClient, get_settings, parent=None):
        super().__init__(parent)
        self.api = api
        self._get_settings = get_settings
        self._running = True

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        last_state = None
        while self._running:
            settings = self._get_settings()
            probe_timeout = max(1.0, min(float(getattr(settings, "api_timeout_sec", 5) or 5), float(self.MONITOR_TIMEOUT_SEC)))
            try:
                self.api.test_connection(settings, timeout=probe_timeout)
                if not self._running:
                    break
                try:
                    generating = self.api.is_generating(settings)
                except Exception:
                    log.debug("Failed to check generation state", exc_info=True)
                    generating = False
                if not self._running:
                    break
                self.state_changed.emit("generating" if generating else "connected")
                last_state = "connected"
            except Exception:
                if not self._running:
                    break
                if last_state != "off":
                    log.warning("API connection check failed; monitor is now offline")
                self.state_changed.emit("off")
                last_state = "off"
            slept = 0
            while slept < self.POLL_INTERVAL_MS and self._running:
                self.msleep(100)
                slept += 100


class MissingThumbnailBatchWorker(QObject):
    progress = Signal(int, int, str)
    item_finished = Signal(object)
    item_failed = Signal(str, str)
    finished = Signal(int, int)
    # C7: cancelled には未着手分のエントリ一覧を載せて再開できるようにする
    cancelled = Signal(list)

    def __init__(self, db_path: Path, settings: AppSettings,
                 api: ThumbnailApiClient,
                 entries: list[WildcardEntry],
                 use_random_wildcard: bool,
                 lora_weight_names: set[str] | None = None):
        super().__init__()
        self.db_path = db_path
        self.settings = settings
        self.api = api
        self.entries = list(entries)
        self.use_random_wildcard = use_random_wildcard
        self.lora_weight_names = lora_weight_names
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        total = len(self.entries)
        done = 0
        remaining: list[WildcardEntry] = list(self.entries)
        worker_settings = _copy.copy(self.settings)
        worker_settings.thumbnail_random_wildcard = self.use_random_wildcard
        repo = WildcardRepository(self.db_path)
        for index, entry in enumerate(self.entries):
            if self._cancelled:
                # C7: 開始前のチェックで止まった1件も含めて未着手分を残す
                remaining = list(self.entries[index:])
                break
            self.progress.emit(index + 1, total, entry.name)
            try:
                self.api.generate_thumbnail(worker_settings, entry, self.lora_weight_names)
                refreshed = repo.refresh_entry(worker_settings, Path(entry.abs_path))
                done += 1
                remaining = list(self.entries[index + 1:])
                self.item_finished.emit(refreshed)
            except Exception as exc:
                remaining = list(self.entries[index + 1:])
                self.item_failed.emit(entry.abs_path, friendly_api_error(exc, worker_settings))
        else:
            remaining = []
        if self._cancelled and remaining:
            self.cancelled.emit(remaining)
        else:
            self.finished.emit(done, total)
