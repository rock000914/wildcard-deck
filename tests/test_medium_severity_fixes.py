from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QListWidget

from wildcard_deck import i18n
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.integrity import collect_integrity_report, startup_integrity_warnings
from wildcard_deck.logging_setup import setup_logging
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.repository import (
    OperationCancelledError,
    THUMB_BACKUP_SUBDIR,
    WildcardRepository,
)
from wildcard_deck.settings_dialog import SettingsDialog
from wildcard_deck.tag_editor import TagEditorWidget
from wildcard_deck.ui_utils import parse_float
from wildcard_deck.widgets import ToastPopup


def _ensure_app() -> QApplication:
    return QApplication.instance() or QApplication([])


class MediumSeverityFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    def test_parse_float_rejects_nan_and_inf(self) -> None:
        self.assertEqual(parse_float("nan", 7.0), 7.0)
        self.assertEqual(parse_float("inf", 7.0), 7.0)
        self.assertEqual(parse_float("-inf", 7.0), 7.0)
        self.assertEqual(parse_float("NaN", 7.0), 7.0)
        self.assertEqual(parse_float("6.5", 7.0), 6.5)

    def test_settings_dialog_empty_source_thumb_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = AppSettings.default(root)
            repo = WildcardRepository(root / "deck.db")
            insp = repo.inspect_source_thumbnail_roots(settings)
            self.assertTrue(insp["configured_empty"])
            self.assertFalse(insp["configured_exists"])

            dlg = SettingsDialog(settings, repo, ThumbnailApiClient())
            self.addCleanup(dlg.close)
            self.assertFalse(hasattr(dlg, "random_checkpoint_name"))
            self.assertIn("未設定", dlg.source_thumbnail_status.text())

            dlg.api_timeout_sec.setText("0")
            dlg.thumbnail_size.setText("9999")
            dlg.generation_cfg_scale.setText("nan")
            built = dlg.build_settings(settings)
            self.assertEqual(built.api_timeout_sec, 1)
            self.assertEqual(built.thumbnail_size, 420)
            self.assertEqual(built.generation_cfg_scale, settings.generation_cfg_scale)

    def test_integrity_ignores_thumb_backup_and_checks_ui_state_and_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "lib"
            thumbs = root / "thumbs"
            lib.mkdir()
            (thumbs / THUMB_BACKUP_SUBDIR).mkdir(parents=True)
            (thumbs / "_PREVIEW_THUMBS").mkdir(parents=True)
            (lib / "a.txt").write_text("1girl", encoding="utf-8")
            Image.new("RGB", (8, 8)).save(thumbs / "a.preview.webp", "WEBP")
            Image.new("RGB", (8, 8)).save(thumbs / THUMB_BACKUP_SUBDIR / "old.webp", "WEBP")
            Image.new("RGB", (8, 8)).save(thumbs / "_PREVIEW_THUMBS" / "tmp.webp", "WEBP")

            settings = AppSettings.default(root)
            settings.library_root = str(lib)
            settings.thumbnail_root = str(thumbs)
            repo = WildcardRepository(root / "deck.db")
            repo.scan_library(settings)
            entries = repo.load_entries(settings)

            report = collect_integrity_report(lib, thumbs, entries, set())
            self.assertEqual(report["orphan_thumbnails"], [])

            # config.json 正常・ui_state.json 破損・同件数だが別ファイル名へ差し替え
            (root / "config.json").write_text("{}", encoding="utf-8")
            (root / "ui_state.json").write_text("{broken", encoding="utf-8")
            (lib / "a.txt").rename(lib / "b.txt")
            warnings = startup_integrity_warnings(root, lib, entries, set())
            self.assertTrue(any("ui_state.json" in w for w in warnings), warnings)
            self.assertTrue(any("差分" in w for w in warnings), warnings)

    def test_setup_logging_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logger = logging.getLogger("wildcard_deck")
            before = len(logger.handlers)
            setup_logging(root)
            after1 = len(logger.handlers)
            setup_logging(root)
            after2 = len(logger.handlers)
            self.assertEqual(after1, after2)
            # Cleanup handlers added by this test
            for h in list(logger.handlers)[before:]:
                logger.removeHandler(h)
                h.close()

    def test_scan_library_skip_dirs_boundary_and_cancel_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "lib"
            thumbs = root / "thumbs"
            (lib / "foo").mkdir(parents=True)
            (lib / "foobar").mkdir(parents=True)
            thumbs.mkdir()
            (lib / "foo" / "c1.txt").write_text("tag1", encoding="utf-8")
            (lib / "foobar" / "c2.txt").write_text("tag2", encoding="utf-8")
            settings = AppSettings.default(root)
            settings.library_root = str(lib)
            settings.thumbnail_root = str(thumbs)
            repo = WildcardRepository(root / "deck.db")
            repo.scan_library(settings)
            self.assertEqual(len(repo.load_entries(settings)), 2)

            # skip_dirs に foo を指定しても foobar はスキップされず、foo の DB 行も消されない
            (lib / "foobar" / "c3.txt").write_text("tag3", encoding="utf-8")
            repo.scan_library(settings, skip_dirs=[str(lib / "foo")])
            rels = {e.rel_path for e in repo.load_entries(settings)}
            self.assertEqual(rels, {"foo/c1.txt", "foobar/c2.txt", "foobar/c3.txt"})

            # 途中キャンセル時はトランザクションがロールバックされる
            (lib / "foobar" / "c4.txt").write_text("tag4", encoding="utf-8")
            with self.assertRaises(OperationCancelledError):
                repo.scan_library(settings, progress=lambda i, _t, _n: False if i >= 1 else None)
            rels_after = {e.rel_path for e in repo.load_entries(settings)}
            self.assertNotIn("foobar/c4.txt", rels_after)

    def test_tag_editor_overflow_label_does_not_leak_layout_items(self) -> None:
        editor = TagEditorWidget()
        many_tags = [f"tag_{i}" for i in range(320)]
        editor.set_tags(many_tags)
        count1 = editor.flow_layout.count()
        editor.set_tags(many_tags)
        count2 = editor.flow_layout.count()
        self.assertEqual(count1, count2)
        editor.set_tags(["solo"])
        self.assertEqual(editor.flow_layout.count(), 1)

    def test_toast_popup_delete_on_close_and_timer_stop(self) -> None:
        toast = ToastPopup(None, "hello")
        self.assertTrue(toast.testAttribute(Qt.WA_DeleteOnClose))
        toast.show_for(5000)
        self.assertTrue(toast._dismiss_timer.isActive())
        toast.close()
        self.assertFalse(toast._dismiss_timer.isActive())

    def test_i18n_catalogs_valid_and_skip_items_respected(self) -> None:
        i18n_dir = Path(i18n.__file__).resolve().with_name("i18n")
        key_sets = {}
        for code in ("en", "ko", "zh"):
            data = json.loads((i18n_dir / f"{code}.json").read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            self.assertIn("すべてのカードを表示", data)
            self.assertIn("検索履歴", data)
            key_sets[code] = set(data.keys())
        self.assertEqual(key_sets["en"], key_sets["ko"])
        self.assertEqual(key_sets["en"], key_sets["zh"])

        prev_lang = i18n.current_language()
        try:
            i18n.set_language("en")
            lw = QListWidget()
            lw.setProperty("i18n_skip_items", True)
            lw.addItem("フォルダ")
            i18n.apply_widget(lw)
            self.assertEqual(lw.item(0).text(), "フォルダ")
        finally:
            i18n.set_language(prev_lang)

    def test_unfavorite_under_favorites_subfolder_refreshes_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            lib = app_dir / "library" / "wildcards" / "Char1"
            thumbs = app_dir / "library" / "thumbnails"
            lib.mkdir(parents=True)
            thumbs.mkdir(parents=True)
            (lib / "a.txt").write_text("1girl", encoding="utf-8")

            window = MainWindow(app_dir)
            self.addCleanup(window.close)
            window.repo.scan_library(window.settings)
            window.entries = window.repo.load_entries_summary(window.settings)
            window._rebuild_entry_indexes()
            entry = window.entries[0]
            window.favorite_paths.add(entry.abs_path)
            window.current_folder_prefix = "__favorites__/Char1"
            window.apply_filters()
            self.assertEqual(len(window.filtered_entries), 1)

            window._toggle_favorites([entry], remove=True)
            self.assertEqual(len(window.filtered_entries), 0)


if __name__ == "__main__":
    unittest.main()
