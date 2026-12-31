"""`<lora:...>` 有無によるコピーボタン・右クリックメニュー・通知文言出し分けの回帰テスト。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QItemSelectionModel, QPoint
from PySide6.QtWidgets import QApplication, QMenu

from wildcard_deck import i18n
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.repository import WildcardRepository


class CopyButtonsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _make_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_copy_buttons_"))
        lib = app_dir / "library" / "wildcards"
        thumbs = app_dir / "library" / "thumbnails"
        lora = app_dir / "lora"
        lib.mkdir(parents=True)
        thumbs.mkdir(parents=True)
        lora.mkdir(parents=True)
        (lora / "aria.safetensors").write_bytes(b"")

        (lib / "with_lora.txt").write_text("<lora:aria:0.8>, 1girl, solo, standing", encoding="utf-8")
        (lib / "without_lora.txt").write_text(
            "Front view at sitting height, a girl sits calmly on a wooden chair in the warm bedroom while looking at the viewer.",
            encoding="utf-8",
        )

        settings = AppSettings.default(app_dir)
        settings.library_root = str(lib)
        settings.thumbnail_root = str(thumbs)
        settings.lora_root = str(lora)
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)

        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = repo.load_entries(settings)

        window = MainWindow(app_dir)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._startup_load_requested = True
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        window._apply_lora_lost_ready(set())
        window.filter_timer.stop()
        window.apply_filters()
        window.show()
        self.app.processEvents()
        return window, {e.stem: e for e in entries}

    def _select_entry(self, window: MainWindow, entry):
        row = window.list_model.row_by_path[entry.rel_path]
        idx = window.list_model.index(row, 0)
        window.card_view.selectionModel().setCurrentIndex(
            idx, QItemSelectionModel.ClearAndSelect
        )
        window.current_entry = entry
        loaded = window.repo.load_entry_content(Path(entry.abs_path))
        window._content_load_cache[entry.abs_path] = loaded
        window._show_entry(entry)
        self.app.processEvents()
        return idx

    def test_copy_buttons_switch_by_lora_presence(self):
        window, by_stem = self._make_window()

        # カード未選択時: コピー1つ（無効）
        window._clear_detail()
        self.assertEqual(window.copy_all_with_lora_button.text(), "コピー")
        self.assertTrue(window.copy_all_without_lora_button.isHidden())
        self.assertFalse(window.copy_all_with_lora_button.isEnabled())

        # <lora:...> ありカード: 両ボタン表示
        self._select_entry(window, by_stem["with_lora"])
        self.assertEqual(window.copy_all_with_lora_button.text(), "LoRAありでコピー")
        self.assertEqual(window.copy_all_without_lora_button.text(), "LoRAなしでコピー")
        self.assertFalse(window.copy_all_with_lora_button.isHidden())
        self.assertFalse(window.copy_all_without_lora_button.isHidden())
        self.assertTrue(window.copy_all_with_lora_button.isEnabled())

        # <lora:...> なしカード: 「コピー」1つだけ表示
        self._select_entry(window, by_stem["without_lora"])
        self.assertEqual(window.copy_all_with_lora_button.text(), "コピー")
        self.assertFalse(window.copy_all_with_lora_button.isHidden())
        self.assertTrue(window.copy_all_without_lora_button.isHidden())
        self.assertTrue(window.copy_all_with_lora_button.isEnabled())

    def test_edit_mode_toggles_copy_buttons_immediately(self):
        window, by_stem = self._make_window()
        self._select_entry(window, by_stem["with_lora"])
        window._set_edit_mode(True)
        self.assertFalse(window.copy_all_without_lora_button.isHidden())

        # <lora:...> を削除すると即座に「コピー」1つになる
        window.editor.setPlainText("1girl, solo, standing")
        self.app.processEvents()
        self.assertEqual(window.copy_all_with_lora_button.text(), "コピー")
        self.assertTrue(window.copy_all_without_lora_button.isHidden())

        # <lora:...> を再追加すると即座に2ボタンに戻る
        window.editor.setPlainText("<lora:aria:0.8>, 1girl, solo, standing")
        self.app.processEvents()
        self.assertEqual(window.copy_all_with_lora_button.text(), "LoRAありでコピー")
        self.assertFalse(window.copy_all_without_lora_button.isHidden())
        window._set_edit_mode(False)

    def test_context_menu_items_switch_by_lora_presence(self):
        window, by_stem = self._make_window()
        captured_labels: list[str] = []

        class _CapturingMenu(QMenu):
            def exec(self, *_args, **_kwargs):
                captured_labels.clear()
                captured_labels.extend(a.text() for a in self.actions() if not a.isSeparator())
                return None

        with patch("wildcard_deck.main_window.QMenu", _CapturingMenu):
            idx_with = self._select_entry(window, by_stem["with_lora"])
            rect_with = window.card_view.visualRect(idx_with)
            window._show_card_context_menu(rect_with.center() if rect_with.isValid() else QPoint(10, 10))
            self.assertIn("LoRAありでコピー", captured_labels)
            self.assertIn("LoRAなしでコピー", captured_labels)

            idx_without = self._select_entry(window, by_stem["without_lora"])
            rect_without = window.card_view.visualRect(idx_without)
            window._show_card_context_menu(rect_without.center() if rect_without.isValid() else QPoint(10, 10))
            self.assertIn("コピー", captured_labels)
            self.assertNotIn("LoRAありでコピー", captured_labels)
            self.assertNotIn("LoRAなしでコピー", captured_labels)

    def test_copy_notification_omits_lora_label_when_no_lora(self):
        window, by_stem = self._make_window()
        toasts: list[str] = []
        window.show_toast = lambda msg, duration=3000: toasts.append(msg)

        self._select_entry(window, by_stem["without_lora"])
        window.copy_all_text(True)
        status_plain = window.statusBar().currentMessage()
        self.assertEqual(status_plain, "コピーしました")
        self.assertEqual(toasts[-1], "コピーしました")
        self.assertNotIn("LoRAあり", status_plain)
        self.assertNotIn("LoRAなし", status_plain)

        # 修飾子ありでも LoRAあり / LoRAなし は付かない
        window.angle_combo.setCurrentIndex(window.angle_combo.findData("low_angle"))
        self.app.processEvents()
        window.copy_all_text(True)
        status_mod = window.statusBar().currentMessage()
        self.assertIn("アングル: ローアングル（見上げ）", status_mod)
        self.assertNotIn("LoRAあり", status_mod)
        self.assertNotIn("LoRAなし", status_mod)
        self.assertNotIn("LoRAあり", toasts[-1])
        self.assertNotIn("LoRAなし", toasts[-1])


if __name__ == "__main__":
    unittest.main()
