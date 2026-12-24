"""アプリ内の全削除処理が完全消去ではなくゴミ箱（QFile.moveToTrash）を経由することを検証するテスト。"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtCore import QFile
from PySide6.QtWidgets import QApplication, QMessageBox

from wildcard_deck import i18n
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow, PREVIEW_THUMB_SUBDIR
from wildcard_deck.models import AppSettings
from wildcard_deck.new_wildcard_dialog import CharacterTabContent
from wildcard_deck.repository import (
    THUMB_BACKUP_SUBDIR,
    WildcardRepository,
    backup_existing_thumbnail,
    ensure_thumbnail_destination,
    thumbnail_backup_destination,
)


class TrashDeletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)

    def test_no_permanent_delete_calls_in_package(self):
        """wildcard_deck パッケージ内に rmtree / unlink / os.remove 呼び出しが残っていないこと。"""
        pkg_dir = ROOT / "wildcard_deck"
        forbidden_attr = {"rmtree", "unlink"}
        violations: list[str] = []
        for py_file in sorted(pkg_dir.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in forbidden_attr:
                        violations.append(f"{py_file.name}:{node.lineno} ({node.func.attr})")
                    elif (
                        node.func.attr == "remove"
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"
                    ):
                        violations.append(f"{py_file.name}:{node.lineno} (os.remove)")
        self.assertEqual(violations, [], f"完全消去の呼び出しが残っています: {violations}")

    def test_delete_folder_trashes_library_thumbnails_and_backups(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_trash_folder_"))
        settings = AppSettings.default(app_dir)
        lib_folder = Path(settings.library_root) / "Grp"
        thumb_folder = Path(settings.thumbnail_root) / "Grp"
        backup_folder = Path(settings.thumbnail_root) / THUMB_BACKUP_SUBDIR / "Grp"
        lib_folder.mkdir(parents=True)
        thumb_folder.mkdir(parents=True)
        backup_folder.mkdir(parents=True)
        (lib_folder / "card.txt").write_text("prompt", encoding="utf-8")
        Image.new("RGB", (8, 8)).save(thumb_folder / "card.preview.webp", "WEBP")
        (backup_folder / "card.preview.webp.bak").write_bytes(b"bak")

        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        trashed: list[str] = []
        with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed.append(p) or True):
            stats = repo.delete_folder(settings, "Grp")

        self.assertEqual(stats["wildcards"], 1)
        self.assertEqual(stats["thumbnails"], 1)
        norm_trashed = {os.path.normcase(p) for p in trashed}
        self.assertIn(os.path.normcase(str(lib_folder.resolve())), norm_trashed)
        self.assertIn(os.path.normcase(str(thumb_folder.resolve())), norm_trashed)
        self.assertIn(os.path.normcase(str(backup_folder.resolve())), norm_trashed)

    def test_preview_cleanup_uses_trash(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_trash_preview_"))
        settings = AppSettings.default(app_dir)
        Path(settings.library_root).mkdir(parents=True)
        preview_dir = Path(settings.thumbnail_root) / PREVIEW_THUMB_SUBDIR / "Char"
        preview_dir.mkdir(parents=True)
        preview_file = preview_dir / "hero_0.preview.webp"
        preview_file.write_bytes(b"img")
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)

        # CharacterTabContent._cleanup_preview_thumbs
        from types import SimpleNamespace
        dummy_tab = SimpleNamespace(_settings=settings)
        trashed_files: list[str] = []
        with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed_files.append(p) or True):
            CharacterTabContent._cleanup_preview_thumbs(
                dummy_tab, str(Path(settings.library_root) / "Char"), "hero"
            )
        self.assertEqual([os.path.normcase(p) for p in trashed_files], [os.path.normcase(str(preview_file))])

        # MainWindow._cleanup_wildcard_preview_thumbnails
        dummy_win = SimpleNamespace(settings=settings)
        trashed_dirs: list[str] = []
        with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed_dirs.append(p) or True):
            MainWindow._cleanup_wildcard_preview_thumbnails(dummy_win)
        expected_dir = Path(settings.thumbnail_root) / PREVIEW_THUMB_SUBDIR
        self.assertEqual([os.path.normcase(p) for p in trashed_dirs], [os.path.normcase(str(expected_dir))])

    def test_temp_file_cleanup_on_failure_uses_trash(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_trash_tmp_"))
        src = app_dir / "src.webp"
        src.write_bytes(b"data")
        dst = app_dir / "bak" / "src.webp.bak"

        trashed: list[str] = []
        with patch("wildcard_deck.repository.shutil.copy2", side_effect=OSError("disk full")):
            with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed.append(p) or True):
                with self.assertRaises(OSError):
                    backup_existing_thumbnail(src, dst)
        self.assertEqual(len(trashed), 1)
        self.assertTrue(trashed[0].endswith(".bak.tmp"))

    def test_delete_card_files_trashes_gallery_backup_and_clears_favorite(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_trash_card_"))
        settings = AppSettings.default(app_dir)
        lib = Path(settings.library_root)
        thumbs = Path(settings.thumbnail_root)
        (lib / "A").mkdir(parents=True)
        (thumbs / "A").mkdir(parents=True)
        txt = lib / "A" / "hero.txt"
        txt.write_text("hero prompt", encoding="utf-8")
        sidecar = Path(str(txt) + ".wcm.json")
        sidecar.write_text('{"custom_tags": []}', encoding="utf-8")
        p1 = ensure_thumbnail_destination(thumbs, "A/hero.txt")
        p2 = thumbs / "A" / "hero.g2.webp"
        Image.new("RGB", (8, 8)).save(p1, "WEBP")
        Image.new("RGB", (8, 8)).save(p2, "WEBP")
        bak = thumbnail_backup_destination(thumbs, "A/hero.txt")
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(b"old")

        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        fav_abs = str(txt.resolve())
        (app_dir / "favorites.json").write_text(json.dumps([fav_abs]), encoding="utf-8")
        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = repo.load_entries(settings)

        window = MainWindow(app_dir)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._startup_load_requested = True
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        window.load_cached_entries = lambda: None

        trashed: list[str] = []
        with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed.append(p) or True):
            window._delete_card_files(entries)

        norm_trashed = {os.path.normcase(p) for p in trashed}
        for expected in (txt, sidecar, p1, p2, bak):
            self.assertIn(os.path.normcase(str(expected.resolve())), norm_trashed)
        self.assertNotIn(fav_abs, window.favorite_paths)
        saved_favs = json.loads((app_dir / "favorites.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_favs, [])

    def test_move_entry_conflict_policies_skip_rename_and_trash_overwrite(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_move_conflict_"))
        settings = AppSettings.default(app_dir)
        lib = Path(settings.library_root)
        thumbs = Path(settings.thumbnail_root)
        for folder in ("A", "B"):
            (lib / folder).mkdir(parents=True)
            (thumbs / folder).mkdir(parents=True)

        # A/dup.txt と B/dup.txt を用意（両方ギャラリー2枚付き）
        (lib / "A" / "dup.txt").write_text("from A", encoding="utf-8")
        (lib / "B" / "dup.txt").write_text("existing in B", encoding="utf-8")
        for folder in ("A", "B"):
            Image.new("RGB", (8, 8)).save(thumbs / folder / "dup.preview.webp", "WEBP")
            Image.new("RGB", (8, 8)).save(thumbs / folder / "dup.g2.webp", "WEBP")

        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = {e.rel_path: e for e in repo.load_entries(settings)}

        # 事前衝突検出
        conflicts = repo.find_move_conflicts(settings, [entries["A/dup.txt"]], "B")
        self.assertEqual([e.rel_path for e in conflicts], ["A/dup.txt"])

        # skip: 移動せず None、両方そのまま
        skipped = repo.move_entry(settings, entries["A/dup.txt"], "B", conflict_policy="skip")
        self.assertIsNone(skipped)
        self.assertTrue((lib / "A" / "dup.txt").exists())
        self.assertEqual((lib / "B" / "dup.txt").read_text(encoding="utf-8"), "existing in B")

        # rename: B/dup_2.txt と dup_2.preview.webp / dup_2.g2.webp へ移動
        renamed = repo.move_entry(settings, entries["A/dup.txt"], "B", conflict_policy="rename")
        self.assertIsNotNone(renamed)
        self.assertEqual(renamed.rel_path, "B/dup_2.txt")
        self.assertEqual((lib / "B" / "dup_2.txt").read_text(encoding="utf-8"), "from A")
        self.assertEqual((lib / "B" / "dup.txt").read_text(encoding="utf-8"), "existing in B")
        self.assertTrue((thumbs / "B" / "dup_2.preview.webp").exists())
        self.assertTrue((thumbs / "B" / "dup_2.g2.webp").exists())

        # overwrite: 既存 B/dup.txt とそのサムネイル群をゴミ箱へ移してから移動
        (lib / "A" / "dup.txt").write_text("new A for overwrite", encoding="utf-8")
        Image.new("RGB", (8, 8)).save(thumbs / "A" / "dup.preview.webp", "WEBP")
        new_a = repo.refresh_entry(settings, lib / "A" / "dup.txt")
        trashed: list[str] = []

        def fake_trash(path_str: str) -> bool:
            trashed.append(path_str)
            # 実際のゴミ箱移動と同様に元パスを退避して上書き可能にする
            p = Path(path_str)
            if p.exists():
                p.rename(p.with_name(p.name + ".trashed_in_test"))
            return True

        with patch.object(QFile, "moveToTrash", side_effect=fake_trash):
            overwritten = repo.move_entry(settings, new_a, "B", conflict_policy="overwrite")

        self.assertIsNotNone(overwritten)
        self.assertEqual(overwritten.rel_path, "B/dup.txt")
        self.assertEqual((lib / "B" / "dup.txt").read_text(encoding="utf-8"), "new A for overwrite")
        norm_trashed = {os.path.normcase(p) for p in trashed}
        self.assertIn(os.path.normcase(str((lib / "B" / "dup.txt").resolve())), norm_trashed)
        self.assertIn(os.path.normcase(str((thumbs / "B" / "dup.preview.webp").resolve())), norm_trashed)
        self.assertIn(os.path.normcase(str((thumbs / "B" / "dup.g2.webp").resolve())), norm_trashed)


if __name__ == "__main__":
    unittest.main()
