from __future__ import annotations

import json
import os
from pathlib import Path

from .repository import (
    THUMB_BACKUP_SUBDIR,
    THUMBNAIL_EXTENSIONS,
    build_thumbnail_gallery_index,
    sidecar_metadata_path,
)

_IGNORED_THUMB_DIRS = {"_preview_thumbs", THUMB_BACKUP_SUBDIR.casefold()}


def _key(value: str | Path) -> str:
    return Path(str(value).replace("\\", "/")).as_posix().casefold()


def collect_integrity_report(library_root: Path, thumbnail_root: Path, entries, favorite_paths) -> dict:
    """カード・サムネイル・sidecar・お気に入りの読み取り専用照合結果を返す。"""
    library_root = Path(library_root)
    thumbnail_root = Path(thumbnail_root)
    disk_cards = [
        path for path in library_root.rglob("*")
        if path.is_file() and path.suffix.casefold() == ".txt"
    ] if library_root.exists() else []
    disk_by_key = {_key(path.relative_to(library_root)): path for path in disk_cards}
    db_by_key = {_key(entry.rel_path): entry for entry in entries}
    missing_db_cards = [entry.abs_path for key, entry in db_by_key.items() if not Path(entry.abs_path).is_file()]
    unindexed_cards = [str(path) for key, path in disk_by_key.items() if key not in db_by_key]
    missing_sidecars = [
        str(path) for path in disk_cards if not sidecar_metadata_path(path).is_file()
    ]

    images_by_folder: dict[Path, list[Path]] = {}
    if thumbnail_root.exists():
        for path in thumbnail_root.rglob("*"):
            if path.is_file() and path.suffix.casefold() in THUMBNAIL_EXTENSIONS:
                rel_parts_lower = {part.casefold() for part in path.relative_to(thumbnail_root).parts}
                if rel_parts_lower & _IGNORED_THUMB_DIRS:
                    continue
                images_by_folder.setdefault(path.parent, []).append(path)
    orphan_thumbnails: list[str] = []
    for folder, images in images_by_folder.items():
        index = build_thumbnail_gallery_index([path.name for path in images])
        group_by_name = {name: stem for stem, names in index.items() for name in names}
        rel_folder = folder.relative_to(thumbnail_root)
        for image_path in images:
            group_stem = group_by_name.get(image_path.name)
            candidate_stems = {image_path.stem}
            if group_stem:
                candidate_stems.add(group_stem)
            if not any(_key(rel_folder / f"{stem}.txt") in disk_by_key for stem in candidate_stems):
                orphan_thumbnails.append(str(image_path))

    missing_favorites = [path for path in sorted(favorite_paths) if not Path(path).is_file()]
    return {
        "disk_card_count": len(disk_cards),
        "db_card_count": len(entries),
        "missing_db_cards": sorted(missing_db_cards),
        "unindexed_cards": sorted(unindexed_cards),
        "orphan_thumbnails": sorted(set(orphan_thumbnails)),
        "missing_sidecars": sorted(missing_sidecars),
        "missing_favorites": missing_favorites,
    }


def startup_integrity_warnings(app_dir: Path, library_root: Path, entries, favorite_paths) -> list[str]:
    """起動時に知らせる不整合だけを短くまとめる。"""
    warnings: list[str] = []
    config_path = Path(app_dir) / "config.json"
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            if not isinstance(json.load(handle), dict):
                warnings.append("config.json の形式を確認してください")
    except (OSError, ValueError, json.JSONDecodeError):
        warnings.append("config.json を読み取れません")
    broken_configs = list(Path(app_dir).glob("config.json.broken*"))
    if broken_configs:
        warnings.append(f"config.jsonの破損退避ファイルが{len(broken_configs)}件あります")
    ui_state_path = Path(app_dir) / "ui_state.json"
    if ui_state_path.exists():
        try:
            with ui_state_path.open("r", encoding="utf-8") as handle:
                if not isinstance(json.load(handle), dict):
                    warnings.append("ui_state.json の形式を確認してください")
        except (OSError, ValueError, json.JSONDecodeError):
            warnings.append("ui_state.json を読み取れません")
    broken_ui_states = list(Path(app_dir).glob("ui_state.json.broken*"))
    if broken_ui_states:
        warnings.append(f"ui_state.jsonの破損退避ファイルが{len(broken_ui_states)}件あります")
    fav_path = Path(app_dir) / "favorites.json"
    if fav_path.exists():
        try:
            with fav_path.open("r", encoding="utf-8") as handle:
                if not isinstance(json.load(handle), list):
                    warnings.append("favorites.json の形式を確認してください")
        except (OSError, ValueError, json.JSONDecodeError):
            warnings.append("favorites.json を読み取れません")
    disk_rel_keys: set[str] = set()
    if Path(library_root).exists():
        for root, _dirs, files in os.walk(library_root):
            root_path = Path(root)
            for name in files:
                if name.casefold().endswith(".txt"):
                    disk_rel_keys.add(_key((root_path / name).relative_to(library_root)))
    db_rel_keys = {_key(entry.rel_path) for entry in entries}
    if len(entries) != len(disk_rel_keys):
        warnings.append(
            f"カード件数がDB {len(entries)}件／ファイル {len(disk_rel_keys)}件で異なります"
        )
    elif db_rel_keys != disk_rel_keys:
        diff = len(db_rel_keys ^ disk_rel_keys)
        warnings.append(f"DBとファイルのカード一覧に差分があります（{diff}件）")
    missing_favorites = sum(1 for path in favorite_paths if not Path(path).is_file())
    if missing_favorites:
        warnings.append(f"存在しないお気に入りが{missing_favorites}件あります")
    return warnings
