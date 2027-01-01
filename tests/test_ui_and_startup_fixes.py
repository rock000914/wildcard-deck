"""起動時LOST即時反映・ヘッダーキャッシュ・LOST 3状態UI・各種UI内部バグの回帰テスト。"""
from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from wildcard_deck import i18n
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.repository import WildcardRepository
from wildcard_deck.tag_editor import TagEditorWidget


def _write_fake_safetensors(path: Path, metadata: dict[str, str]) -> None:
    header = json.dumps({"__metadata__": metadata}).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(header)) + header)


class UiAndStartupFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _make_window(self, *, hide: bool = True):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_ui_fixes_"))
        lib = app_dir / "library" / "wildcards"
        thumbs = app_dir / "library" / "thumbnails"
        lora = app_dir / "lora"
        (lib / "A").mkdir(parents=True)
        (lib / "B").mkdir(parents=True)
        thumbs.mkdir(parents=True)
        lora.mkdir(parents=True)
        _write_fake_safetensors(lora / "Present.safetensors", {"ss_new_sd_model_hash": "abc123"})
        (lib / "A" / "ok.txt").write_text("<lora:Present:1>, ok card", encoding="utf-8")
        (lib / "A" / "gone.txt").write_text("<lora:Missing:1>, gone card", encoding="utf-8")
        (lib / "B" / "other.txt").write_text("plain other", encoding="utf-8")

        settings = AppSettings.default(app_dir)
        settings.library_root = str(lib)
        settings.thumbnail_root = str(thumbs)
        settings.lora_root = str(lora)
        settings.hide_lost_cards = hide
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
        window._apply_lora_lost_ready({"missing"})
        window._apply_lora_base_model_result(({}, {"missing"}))
        window.filter_timer.stop()
        window.apply_filters()
        window.show()
        self.app.processEvents()
        return app_dir, window

    def test_lost_ready_fires_before_header_scan(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_lost_order_"))
        lora = app_dir / "lora"
        lora.mkdir()
        _write_fake_safetensors(lora / "Present.safetensors", {"ss_new_sd_model_hash": "h1"})

        events: list[str] = []
        original_scan = MainWindow._scan_lora_weight_headers

        def wrapped_scan(weights, cache_path=None):
            events.append("header_scan")
            return original_scan(weights, cache_path=cache_path)

        with patch.object(MainWindow, "_scan_lora_weight_headers", side_effect=wrapped_scan):
            _mapping, lost = MainWindow._scan_lora_base_model_snapshot(
                [lora],
                {"present", "missing"},
                lost_ready=lambda found: events.append(f"lost_ready:{sorted(found)}"),
            )
        self.assertEqual(lost, {"missing"})
        self.assertEqual(events[0], "lost_ready:['missing']")
        self.assertIn("header_scan", events)
        self.assertLess(events.index("lost_ready:['missing']"), events.index("header_scan"))

    def test_lora_header_cache_reuses_unchanged_files(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_header_cache_"))
        lora = app_dir / "lora"
        lora.mkdir()
        weight = lora / "Sample.safetensors"
        _write_fake_safetensors(weight, {"ss_new_sd_model_hash": "deadbeef"})
        cache_file = app_dir / "lora_header_cache.json"

        weights = {"sample": weight}
        first = MainWindow._scan_lora_weight_headers(weights, cache_path=cache_file)
        self.assertEqual(first["sample"][1].get("new_hash"), "deadbeef")
        self.assertTrue(cache_file.exists())

        # 2回目はキャッシュヒットするため safetensors を open("rb") せずに値が返る
        real_open = Path.open

        def guarded_open(self_path, *args, **kwargs):
            if self_path.suffix == ".safetensors":
                raise AssertionError(f"should not reopen cached weight: {self_path}")
            return real_open(self_path, *args, **kwargs)

        with patch.object(Path, "open", autospec=True, side_effect=guarded_open):
            second = MainWindow._scan_lora_weight_headers(weights, cache_path=cache_file)
        self.assertEqual(second["sample"][1].get("new_hash"), "deadbeef")

    def test_lost_view_three_state_menu_sync(self):
        _app_dir, window = self._make_window(hide=True)
        self.assertFalse(hasattr(window, "lost_filter_combo"))
        self.assertTrue(window.action_hide_lost_cards.isChecked())
        self.assertFalse(window.action_show_all_cards.isChecked())

        # すべて表示へ切替
        window.action_show_all_cards.trigger()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertTrue(window.action_show_all_cards.isChecked())
        self.assertFalse(window.action_hide_lost_cards.isChecked())
        self.assertFalse(window.action_show_lost_only.isChecked())
        self.assertEqual({e.stem for e in window.filtered_entries}, {"ok", "gone", "other"})

        # メニューから「LOSTカードだけを表示」へ切替
        window.action_show_lost_only.trigger()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertTrue(window.action_show_lost_only.isChecked())
        self.assertFalse(window.action_show_all_cards.isChecked())
        self.assertFalse(window.action_hide_lost_cards.isChecked())
        self.assertEqual({e.stem for e in window.filtered_entries}, {"gone"})

    def test_ctrl3_syncs_folder_container_and_button(self):
        _app_dir, window = self._make_window(hide=False)
        self.assertFalse(window.folder_tree_container.isHidden())
        window._toggle_folder_tree_visibility()
        self.assertTrue(window.folder_tree_container.isHidden())
        self.assertFalse(window.folder_tree_button.isChecked())
        window._toggle_folder_tree_visibility()
        self.assertFalse(window.folder_tree_container.isHidden())
        self.assertTrue(window.folder_tree_button.isChecked())

    def test_tag_editor_set_tags_emits_once(self):
        editor = TagEditorWidget()
        fired: list[int] = []
        editor.tagsChanged.connect(lambda: fired.append(1))
        editor.set_tags([f"tag_{i}" for i in range(15)])
        self.assertEqual(len(fired), 1)

    def test_lora_cloud_preserves_checks_and_sets_tooltips(self):
        _app_dir, window = self._make_window(hide=False)
        self.assertGreater(window.lora_cloud.count(), 0)
        first_item = window.lora_cloud.item(0)
        self.assertTrue(bool(first_item.toolTip()))
        target_name = first_item.data(Qt.UserRole)
        first_item.setCheckState(Qt.Checked)
        self.assertTrue(window.lora_deselect_all.isEnabled())

        window._populate_lora_cloud()
        reloaded = [
            window.lora_cloud.item(i)
            for i in range(window.lora_cloud.count())
            if window.lora_cloud.item(i).data(Qt.UserRole) == target_name
        ]
        self.assertEqual(len(reloaded), 1)
        self.assertEqual(reloaded[0].checkState(), Qt.Checked)
        self.assertTrue(window.lora_deselect_all.isEnabled())

    def test_status_bar_restores_summary_after_temporary_message(self):
        _app_dir, window = self._make_window(hide=True)
        window.statusBar().showMessage("一時メッセージ", 10)
        window._on_status_message_changed("")
        self.assertIn("件表示中", window.statusBar().currentMessage())
        self.assertIn("LOST非表示:1件", window.statusBar().currentMessage())

    def test_startup_auto_diff_rescan_picks_up_offline_additions(self):
        app_dir, window = self._make_window(hide=False)
        # 起動外（アプリ終了中想定）で新規カードが追加された状態を再現
        new_card = Path(window.settings.library_root) / "A" / "added_offline.txt"
        new_card.write_text("1girl, offline_added", encoding="utf-8")

        window._startup_rescan_scheduled = False
        window._startup_integrity_checked = False
        # 起動時キャッシュ読込→自動差分スキャン完了→一覧再反映まで待機
        window.load_cached_entries()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            if any(e.stem == "added_offline" for e in window.entries) and window.rescan_thread is None:
                break
            time.sleep(0.02)

        self.assertTrue(window._startup_rescan_scheduled)
        self.assertIn("added_offline", {e.stem for e in window.entries})
        self.assertIn("added_offline", {e.stem for e in window.filtered_entries})

    def test_folder_tree_has_branch_indicator_assets_and_policy(self):
        from PySide6.QtWidgets import QTreeWidgetItem
        from wildcard_deck import theme

        assets_dir = Path(theme.__file__).resolve().parent / "assets"
        self.assertTrue((assets_dir / "branch_closed.png").exists())
        self.assertTrue((assets_dir / "branch_open.png").exists())
        branch_qss = theme.tree_branch_style()
        self.assertIn("branch_closed.png", branch_qss)
        self.assertIn("branch_open.png", branch_qss)

        _app_dir, window = self._make_window(hide=False)
        (Path(window.settings.library_root) / "A" / "Sub").mkdir(parents=True, exist_ok=True)
        window._rebuild_folder_maps()
        window._rebuild_folder_tree()
        item_a = window._find_folder_item("A")
        item_b = window._find_folder_item("B")
        self.assertIsNotNone(item_a)
        self.assertIsNotNone(item_b)
        self.assertEqual(item_a.childIndicatorPolicy(), QTreeWidgetItem.ShowIndicator)
        self.assertNotEqual(item_b.childIndicatorPolicy(), QTreeWidgetItem.ShowIndicator)
        self.assertIn("branch_closed.png", window.styleSheet())

    def test_f5_rescan_refreshes_prompt_and_clears_content_cache(self):
        _app_dir, window = self._make_window(hide=False)
        target = next(e for e in window.entries if e.stem == "ok")
        window.current_entry = target
        window._on_entry_content_loaded(target.abs_path, "<lora:Present:1>, ok card")
        self.assertIn("ok card", window.editor.toPlainText())
        self.assertIn(target.abs_path, window._content_load_cache)

        # 外部からプロンプトファイルを書き換えて mtime を進める
        txt_path = Path(target.abs_path)
        new_text = "<lora:Present:1>, updated_after_f5, bright_smile"
        txt_path.write_text(new_text, encoding="utf-8")
        st = txt_path.stat()
        os.utime(txt_path, (st.st_atime + 2, st.st_mtime + 2))

        window.rescan_library()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            if window.editor.toPlainText() == new_text and window.rescan_thread is None:
                break
            time.sleep(0.02)

        self.assertEqual(window.editor.toPlainText(), new_text)
        self.assertIn("updated_after_f5", window.prompt_tags_edit.tags())

        # mtime 変更なし（updated=0）で F5 した場合も、本文キャッシュを破棄して再読込する
        same_mtime = txt_path.stat()
        new_text2 = "<lora:Present:1>, updated_same_mtime"
        txt_path.write_text(new_text2, encoding="utf-8")
        os.utime(txt_path, (same_mtime.st_atime, same_mtime.st_mtime))
        window.rescan_library()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            if window.editor.toPlainText() == new_text2 and window.rescan_thread is None:
                break
            time.sleep(0.02)

        self.assertEqual(window.editor.toPlainText(), new_text2)
        self.assertIn("updated_same_mtime", window.prompt_tags_edit.tags())

    def test_preview_click_and_thumbnail_zoom_dialog(self):
        from PIL import Image
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent, QPixmap
        from wildcard_deck.widgets import ResponsivePixmapLabel, ThumbnailZoomDialog

        label = ResponsivePixmapLabel("サムネイルなし")
        clicked = []
        label.clicked.connect(lambda: clicked.append(True))

        # 画像なし時はクリックで発火しない
        ev = QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(10, 10), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        label.mousePressEvent(ev)
        self.assertEqual(clicked, [])

        # 画像あり時はカーソルがポインティングハンドになり clicked が発火する
        label.setPixmap(QPixmap(32, 32))
        self.assertEqual(label.cursor().shape(), Qt.PointingHandCursor)
        label.mousePressEvent(ev)
        self.assertEqual(len(clicked), 1)

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "a.preview.webp"
            p2 = Path(tmp) / "a.g2.webp"
            Image.new("RGB", (512, 768), (200, 80, 60)).save(p1, "WEBP")
            Image.new("RGB", (600, 400), (60, 160, 220)).save(p2, "WEBP")

            dlg = ThumbnailZoomDialog([str(p1), str(p2)], current_index=0, title="card_a")
            self.assertFalse(dlg.prev_btn.isHidden())
            self.assertEqual(dlg.page_label.text(), "1 / 2")
            self.assertIn("512×768", dlg.info_label.text())

            # ページ送り
            dlg._step_page(1)
            self.assertEqual(dlg.page_label.text(), "2 / 2")
            self.assertIn("600×400", dlg.info_label.text())

            # フィット ↔ 100% 切替 & ズーム
            dlg._toggle_fit_or_actual()
            self.assertFalse(dlg._fit_mode)
            self.assertEqual(dlg.zoom_label.text(), "100%")
            dlg._step_zoom(1)
            self.assertEqual(dlg.zoom_label.text(), "125%")
            dlg._toggle_fit_or_actual()
            self.assertTrue(dlg._fit_mode)
            dlg.close()


class RepositoryScanPerformanceTests(unittest.TestCase):
    def test_scan_and_load_summary_avoid_per_file_resolve(self):
        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="wd_scan_perf_") as tmp:
            app_dir = Path(tmp)
            lib = app_dir / "library" / "wildcards"
            thumbs = app_dir / "library" / "thumbnails"
            sub = lib / "Char1"
            sub_thumb = thumbs / "Char1"
            sub.mkdir(parents=True)
            sub_thumb.mkdir(parents=True)

            for i in range(25):
                (sub / f"card_{i}.txt").write_text(f"<lora:c{i}:1>, card {i}", encoding="utf-8")
            Image.new("RGB", (32, 48), (120, 130, 140)).save(sub_thumb / "card_0.preview.webp", "WEBP")

            settings = AppSettings.default(app_dir)
            settings.library_root = str(lib)
            settings.thumbnail_root = str(thumbs)
            repo = WildcardRepository(app_dir / "db.sqlite")

            first = repo.scan_library(settings)
            self.assertEqual(first["scanned"], 25)
            self.assertEqual(first["updated"], 25)
            self.assertEqual(first["deleted"], 0)

            orig_resolve = Path.resolve
            resolve_calls = 0

            def _counting_resolve(self, *args, **kwargs):
                nonlocal resolve_calls
                resolve_calls += 1
                return orig_resolve(self, *args, **kwargs)

            # 変更なし再スキャンはファイル数（25）より大幅に少ない O(1) 回しか resolve しない
            with patch.object(Path, "resolve", _counting_resolve):
                second = repo.scan_library(settings)
            self.assertEqual(second, {"scanned": 25, "updated": 0, "deleted": 0})
            self.assertLessEqual(resolve_calls, 2)

            # load_entries_summary も行数（25）ではなく library_root の 1 回のみ
            resolve_calls = 0
            with patch.object(Path, "resolve", _counting_resolve):
                summaries = repo.load_entries_summary(settings)
            self.assertEqual(len(summaries), 25)
            self.assertLessEqual(resolve_calls, 2)

            # .txt / .wcm.json / サムネイル更新をそれぞれ検出できること
            c1 = sub / "card_1.txt"
            c1.write_text("<lora:c1:1>, card 1 updated", encoding="utf-8")
            st1 = c1.stat()
            os.utime(c1, (st1.st_atime + 2, st1.st_mtime + 2))

            sc2 = sub / "card_2.txt.wcm.json"
            sc2.write_text('{"custom_tags": ["favtag"], "is_favorite": false}', encoding="utf-8")

            Image.new("RGB", (32, 48), (200, 50, 50)).save(sub_thumb / "card_3.preview.webp", "WEBP")

            third = repo.scan_library(settings)
            self.assertEqual(third["scanned"], 25)
            self.assertEqual(third["updated"], 3)
            self.assertEqual(third["deleted"], 0)


if __name__ == "__main__":
    unittest.main()
