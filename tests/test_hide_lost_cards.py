"""LOST判定・表示状態永続化・抽選候補除外の純ロジック回帰テスト。"""
import json
import os
import base64
import io
import copy
import tempfile
import time
import unittest
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
from dataclasses import fields

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.models import AppSettings
from wildcard_deck.thumbnail_model import entry_lost_loras, lora_names_missing_weights
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.repository import WildcardRepository
from wildcard_deck.workers import RandomGenerationWorker
from wildcard_deck.main_window import MainWindow, RandomGenerationDialog
from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtCore import QFile
from PySide6.QtGui import QFont, QFontDatabase
from PIL import Image
from wildcard_deck import i18n


class HideLostCardsTests(unittest.TestCase):
    def test_scan_cancel_keeps_existing_rows(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_scan_cancel_"))
        settings = AppSettings.default(app_dir)
        root = Path(settings.library_root)
        root.mkdir(parents=True)
        for index in range(4):
            (root / f"card{index}.txt").write_text(f"prompt {index}", encoding="utf-8")
        repo = WildcardRepository(app_dir / "db.sqlite")
        repo.scan_library(settings)
        with self.assertRaises(Exception):
            repo.scan_library(settings, progress=lambda *_args: False)
        self.assertEqual(len(repo.load_entries(settings)), 4)

    def test_random_wildcard_cache_refreshes_when_folder_changes(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_cache_refresh_"))
        root = app_dir / "wildcards"
        root.mkdir()
        (root / "first.txt").write_text("first", encoding="utf-8")
        api = ThumbnailApiClient()
        api._pick_random_wildcard(str(root), "", set())
        self.assertEqual(len(api._random_wildcard_cache), 1)
        (root / "second.txt").write_text("second", encoding="utf-8")
        api._pick_random_wildcard(str(root), "", set())
        self.assertEqual(len(api._random_wildcard_cache), 2)

    def test_bom_text_load_drops_bom_and_only_safetensors_count_as_lora(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_bom_lora_ext_"))
        settings = AppSettings.default(app_dir)
        card = Path(settings.library_root) / "bom.txt"
        card.parent.mkdir(parents=True)
        card.write_text("\ufefffirst prompt", encoding="utf-8")
        repo = WildcardRepository(app_dir / "db.sqlite")
        self.assertEqual(repo.load_entry_content(card).splitlines()[0], "first prompt")
        root = app_dir / "weights"
        root.mkdir()
        (root / "only.ckpt").write_bytes(b"")
        index, _cm, _info = MainWindow._walk_lora_files([root])
        self.assertEqual(index, {})
        (root / "only.safetensors").write_bytes(b"")
        index, _cm, _info = MainWindow._walk_lora_files([root])
        self.assertIn("only", index)

    def test_corrupt_sidecar_is_backed_up_and_custom_tags_survive_save(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_sidecar_backup_"))
        settings = AppSettings.default(app_dir)
        card = Path(settings.library_root) / "tagged.txt"
        card.parent.mkdir(parents=True)
        card.write_text("body", encoding="utf-8")
        repo = WildcardRepository(app_dir / "db.sqlite")
        entry = repo.refresh_entry(settings, card)
        sidecar = card.with_suffix(card.suffix + ".wcm.json")
        sidecar.write_text("{broken", encoding="utf-8")
        repo.save_entry(settings, entry, "edited", ["tagA", "tagB"])
        self.assertTrue(Path(str(sidecar) + ".bak").exists())
        self.assertEqual(json.loads(sidecar.read_text(encoding="utf-8"))["custom_tags"], ["tagA", "tagB"])

    def test_sqlite_context_closes_connection(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_db_close_"))
        repo = WildcardRepository(app_dir / "db.sqlite")
        with repo._connect() as connection:
            connection.execute("SELECT 1")
        with self.assertRaises(Exception):
            connection.execute("SELECT 1")

    def test_corrupt_config_is_retained_and_defaults_load(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_corrupt_config_"))
        config = app_dir / "config.json"
        config.write_text('{"broken":', encoding="utf-8")
        settings = SettingsStore(app_dir).load()
        self.assertEqual(settings.library_root, str(app_dir / "library" / "wildcards"))
        self.assertTrue((app_dir / "config.json.broken").exists())
        self.assertIn("library_root", json.loads(config.read_text(encoding="utf-8")))

    def test_config_and_ui_state_are_written_as_complete_json(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_atomic_config_"))
        settings = AppSettings.default(app_dir)
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        self.assertIsInstance(json.loads((app_dir / "config.json").read_text(encoding="utf-8")), dict)
        self.assertIsInstance(json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8")), dict)

    def test_delete_folder_uses_recycle_bin_api(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_folder_trash_"))
        settings = AppSettings.default(app_dir)
        folder = Path(settings.library_root) / "A"
        folder.mkdir(parents=True)
        (folder / "card.txt").write_text("fixture", encoding="utf-8")
        thumbs = Path(settings.thumbnail_root) / "A"
        thumbs.mkdir(parents=True)
        (thumbs / "card.preview.webp").write_bytes(b"fixture")
        repo = WildcardRepository(app_dir / "db.sqlite")
        calls = []
        with patch.object(QFile, "moveToTrash", side_effect=lambda path: calls.append(path) or True):
            result = repo.delete_folder(settings, "A")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, {"wildcards": 1, "thumbnails": 1})

    def test_shared_lost_and_weight_checks(self):
        refs = ["\ufeffsub/Exists", "Missing"]
        missing = {"missing"}
        self.assertEqual(entry_lost_loras(refs, missing), ["Missing"])
        self.assertTrue(lora_names_missing_weights(refs, {"exists"}))
        self.assertFalse(lora_names_missing_weights(refs, {"exists", "missing"}))
        self.assertFalse(lora_names_missing_weights(refs, None))
        self.assertTrue(lora_names_missing_weights(["<lora:exists:1>", "<lora:other:1>"], {"exists"}))

    def test_hide_setting_is_saved_only_to_ui_state(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_ui_state_"))
        settings = AppSettings.default(app_dir)
        settings.hide_lost_cards = True
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        config = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
        state = json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8"))
        self.assertNotIn("hide_lost_cards", config)
        self.assertTrue(state["hide_lost_cards"])

    def test_old_ui_state_defaults_to_off(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_ui_old_state_"))
        (app_dir / "ui_state.json").write_text("{}", encoding="utf-8")
        settings = UIStateStore(app_dir).load_into(AppSettings.default(app_dir))
        self.assertFalse(settings.hide_lost_cards)

    def test_random_generation_and_thumbnail_candidates_exclude_lost(self):
        root = Path(tempfile.mkdtemp(prefix="wildcard_deck_random_"))
        all_lost = root / "all_lost"
        all_lost.mkdir()
        (all_lost / "lost.txt").write_text("<lora:missing:1>, lost", encoding="utf-8")
        (root / "lost_candidate.txt").write_text("<lora:missing:1>, lost", encoding="utf-8")
        (root / "good.txt").write_text("<lora:exists:1>, good", encoding="utf-8")

        reads = []

        class Repo:
            @staticmethod
            def load_entry_content(path):
                reads.append(path)
                return path.read_text(encoding="utf-8")

        request = SimpleNamespace(lora_weight_names={"exists"})
        worker = RandomGenerationWorker(None, None, Repo(), request)
        for _ in range(10):
            prompt, _ = worker._pick_random_prompt(str(root), False)
            self.assertIn("good", prompt)
        self.assertEqual(len(reads), 2, "生成ごとの抽選で候補ファイルを再読込していない")
        worker = RandomGenerationWorker(None, None, Repo(), request)
        with self.assertRaisesRegex(ValueError, "すべてLOST"):
            worker._pick_random_prompt(str(all_lost), False)

        api_calls = []
        failing_request = SimpleNamespace(
            lora_weight_names={"exists"}, wildcard_root=str(all_lost), wildcard_include_subfolders=False
        )
        failing_worker = RandomGenerationWorker(
            None, SimpleNamespace(request_txt2img=lambda *_args, **_kwargs: api_calls.append(1)), Repo(), failing_request
        )
        with self.assertRaisesRegex(ValueError, "すべてLOST"):
            failing_worker._generate_and_save_batch(root, "test", 1, 1)
        self.assertEqual(api_calls, [], "全候補LOST時はランダム生成APIを呼んでいない")

        client = ThumbnailApiClient()
        for _ in range(10):
            self.assertIn("good", client._pick_random_wildcard(str(root), "", {"exists"}))

    def test_thumbnail_generation_reloads_empty_summary_content(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_empty_summary_"))
        card = app_dir / "card.txt"
        card.write_text("real card body", encoding="utf-8")
        settings = AppSettings.default(app_dir)
        settings.generation_prompt_prefix = "prefix"
        entry = SimpleNamespace(content="", abs_path=str(card), rel_path="card.txt")
        api = ThumbnailApiClient()
        payloads = []
        png = base64.b64encode(Image.new("RGB", (2, 2), "red").tobytes()).decode("ascii")
        # PNG応答を作る
        stream = io.BytesIO()
        Image.new("RGB", (2, 2), "red").save(stream, format="PNG")
        response = {"images": [base64.b64encode(stream.getvalue()).decode("ascii")]}
        with patch.object(api, "request_txt2img", side_effect=lambda _settings, payload: (payloads.append(payload) or response)):
            api.generate_thumbnail(settings, entry)
            self.assertIn("real card body", payloads[0]["prompt"])
            card.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "本文が空"):
                api.generate_thumbnail(settings, entry)
            self.assertEqual(len(payloads), 1)

    def test_move_entry_refuses_same_name_without_overwriting_destination(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_move_collision_"))
        settings = AppSettings.default(app_dir)
        source = Path(settings.library_root) / "A" / "same.txt"
        destination = Path(settings.library_root) / "B" / "same.txt"
        source.parent.mkdir(parents=True)
        destination.parent.mkdir(parents=True)
        source.write_text("source body", encoding="utf-8")
        destination.write_text("destination body", encoding="utf-8")
        repo = WildcardRepository(app_dir / "db.sqlite")
        entry = repo.refresh_entry(settings, source)
        with self.assertRaisesRegex(FileExistsError, "同名カード"):
            repo.move_entry(settings, entry, "B")
        self.assertEqual(source.read_text(encoding="utf-8"), "source body")
        self.assertEqual(destination.read_text(encoding="utf-8"), "destination body")

    def test_move_entry_moves_all_gallery_pages(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_move_gallery_"))
        settings = AppSettings.default(app_dir)
        source = Path(settings.library_root) / "A" / "same.txt"
        source.parent.mkdir(parents=True)
        source.write_text("body", encoding="utf-8")
        thumb_dir = Path(settings.thumbnail_root) / "A"
        thumb_dir.mkdir(parents=True)
        for name in ("same.preview.webp", "same.g2.webp", "same.g3.webp"):
            (thumb_dir / name).write_bytes(b"fixture")
        repo = WildcardRepository(app_dir / "db.sqlite")
        entry = repo.refresh_entry(settings, source)
        repo.move_entry(settings, entry, "B")
        self.assertFalse(any(thumb_dir.glob("same*")))
        self.assertTrue(all((Path(settings.thumbnail_root) / "B" / name).exists()
                            for name in ("same.preview.webp", "same.g2.webp", "same.g3.webp")))

    def test_shutdown_cancels_worker_and_waits_for_thread(self):
        calls = []

        class Worker:
            def cancel(self):
                calls.append("cancel")

        class Thread:
            running = True
            def isRunning(self):
                return self.running
            def quit(self):
                calls.append("quit")
                self.running = False
            def wait(self, _timeout_ms=None):
                calls.append("wait")

        MainWindow._cancel_and_wait_worker(Worker(), Thread())
        self.assertEqual(calls, ["cancel", "quit", "wait"])

    def test_shutdown_wait_has_finite_timeout(self):
        seen = []
        class Thread:
            def isRunning(self): return True
            def quit(self): pass
            def wait(self, timeout):
                seen.append(timeout)
                return False
        self.assertFalse(MainWindow._cancel_and_wait_worker(None, Thread(), timeout_ms=5000))
        self.assertEqual(seen, [5000])


class GuiHideLostAcceptanceTests(unittest.TestCase):
    """対応条件1〜14の一時ライブラリGUI操作と、条件8〜9の再起動を確認する。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\segoeui.ttf")
        cls.app.setFont(QFont("Segoe UI", 9))
        i18n.install(cls.app)
        i18n.set_language("en")

    def _make_window(self, *, lora_root="configured", hide=False):
        from wildcard_deck.repository import WildcardRepository, ensure_thumbnail_destination

        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_gui_acceptance_"))
        library = app_dir / "library" / "wildcards"
        thumbnails = app_dir / "library" / "thumbnails"
        weights = app_dir / "lora"
        library.mkdir(parents=True)
        weights.mkdir(parents=True)
        (weights / "Present.safetensors").write_bytes(b"")
        cards = {
            "A/real.txt": "<lora:Present:1>, good present",
            "A/lost.txt": "<lora:Missing:1>, lost target",
            "B/mixed.txt": "<lora:Present:1>, <lora:Missing:1>, mixed",
            "B/plain.txt": "plain prompt",
            "B/Sub/favorite.txt": "<lora:Missing:1>, favorite lost",
            "C/AllLost/only.txt": "<lora:Missing:1>, only lost",
        }
        for rel, body in cards.items():
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
            if rel != "B/plain.txt":
                thumb = ensure_thumbnail_destination(thumbnails, rel)
                thumb.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (96, 96), (170, 80, 70)).save(thumb, "WEBP")

        settings = AppSettings.default(app_dir)
        settings.library_root = str(library)
        settings.thumbnail_root = str(thumbnails)
        settings.lora_root = str(weights if lora_root == "configured" else app_dir / "missing-lora-root")
        settings.hide_lost_cards = hide
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        favorite_path = str((library / "B/Sub/favorite.txt").resolve())
        (app_dir / "favorites.json").write_text(json.dumps([favorite_path]), encoding="utf-8")
        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = repo.load_entries(settings)

        window = MainWindow(app_dir)
        window._startup_load_requested = True
        # 非同期LoRAスキャンの完了ハンドラは個別テストで注入するため、起動スキャンは開始しない。
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        window._apply_lora_base_model_result(({}, set()))
        window.filter_timer.stop()
        window.apply_filters()
        window.show()
        self.app.processEvents()
        return app_dir, window

    def _stems(self, window):
        return [Path(entry.abs_path).stem for entry in window.filtered_entries]

    def test_multi_delete_defaults_to_no_and_is_copy_safe(self):
        app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        entry = window.entries[0]
        calls = []
        window._ask_yes_no = lambda *args, **kwargs: calls.append(kwargs) or QMessageBox.No

        window._delete_selected_cards(entries=[entry])

        self.assertEqual(calls[0].get("default_button"), QMessageBox.No)
        self.assertTrue(Path(entry.abs_path).exists())

    def test_lost_hidden_count_is_kept_in_status_line(self):
        _app_dir, window = self._make_window(hide=True)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._lost_lora_names = {"missing"}

        window._set_result_count_label(len(window.filtered_entries))

        self.assertIn("LOST非表示:4件", window.statusBar().currentMessage())

    def test_integrity_report_menu_uses_read_only_dialog(self):
        from unittest.mock import patch
        app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        report = {
            "disk_card_count": len(window.entries), "db_card_count": len(window.entries),
            "missing_db_cards": [], "unindexed_cards": [], "orphan_thumbnails": [],
            "missing_sidecars": [], "missing_favorites": [],
        }
        with patch("wildcard_deck.main_window.collect_integrity_report", return_value=report) as collect, \
             patch("wildcard_deck.main_window.QDialog.exec", return_value=0):
            window.action_integrity_report.trigger()
        collect.assert_called_once()
        self.assertEqual(Path(window.settings.library_root).parent, app_dir / "library")

    def test_startup_integrity_check_runs_once_and_reports_clean_state(self):
        _app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)

        window._run_startup_integrity_check()
        message = window.statusBar().currentMessage()
        window._run_startup_integrity_check()

        self.assertIn("起動時の整合性確認: 問題ありません", message)
        self.assertEqual(window.statusBar().currentMessage(), message)

    def _item(self, window, key):
        item = window._find_folder_item(key)
        self.assertIsNotNone(item, key)
        return item

    def _wait_for_thread(self, thread, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                running = thread.isRunning()
            except RuntimeError:
                return
            if not running:
                break
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        try:
            self.assertFalse(thread.isRunning(), "GUIスレッドへ完了シグナルを処理させたが、ワーカーが終了しなかった")
        except RuntimeError:
            pass

    def test_real_widgets_filters_counts_selection_edit_and_restart(self):
        """受入1〜14: QAction/tree/search/cloud/base/favorites、選択・編集・保持を実操作する。"""
        app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        self.assertFalse(window.action_hide_lost_cards.isChecked())
        self.assertEqual(len(window.filtered_entries), 6)
        self.assertTrue(window.list_model.entry_at(window.list_model.index(1, 0)).lora_names)

        artifact_dir = os.environ.get("WILDCARD_DECK_GUI_ARTIFACT_DIR")
        if artifact_dir:
            out = Path(artifact_dir)
            out.mkdir(parents=True, exist_ok=True)
            off_path = out / "wildcard_deck_lost_off.png"
            if off_path.exists():
                off_path = out / f"wildcard_deck_lost_off_{os.getpid()}.png"
            self.assertTrue(window.grab().save(str(off_path)))

        all_item = self._item(window, "")
        a_item = self._item(window, "A")
        c_item = self._item(window, "C/AllLost")
        fav_item = self._item(window, "__favorites__")
        self.assertEqual(all_item.text(1), "6")
        self.assertEqual(a_item.text(1), "2")
        self.assertEqual(c_item.text(1), "1")
        self.assertEqual(fav_item.text(1), "1")
        a_item.setExpanded(True)
        window.folder_tree.setCurrentItem(a_item)
        self.app.processEvents()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(set(self._stems(window)), {"real", "lost"})

        # 実際の QAction.trigger 経路で切替。LOSTだけが消え、0件フォルダは残る。
        window.action_hide_lost_cards.trigger()
        self.app.processEvents()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertTrue(window.action_hide_lost_cards.isChecked())
        self.assertEqual(self._stems(window), ["real"])
        self.assertEqual(a_item.text(1), "1")
        self.assertEqual(c_item.text(1), "0")
        self.assertIs(window.folder_tree.currentItem(), a_item)
        self.assertTrue(a_item.isExpanded())

        if artifact_dir:
            on_path = Path(artifact_dir) / "wildcard_deck_lost_on.png"
            if on_path.exists():
                on_path = Path(artifact_dir) / f"wildcard_deck_lost_on_{os.getpid()}.png"
            self.assertTrue(window.grab().save(str(on_path)))

        # 検索・LoRAクラウド・BaseModel・お気に入りのAND条件。
        window.search_edit.setText("good")
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(self._stems(window), ["real"])
        window.search_edit.clear()
        for i in range(window.lora_cloud.count()):
            if window.lora_cloud.item(i).data(Qt.UserRole) == "Present":
                window.lora_cloud.item(i).setCheckState(Qt.Checked)
                break
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(self._stems(window), ["real"])
        window.lora_cloud.clear()
        window._apply_lora_base_model_result(({"present": "Anima"}, {"missing"}))
        idx = window.model_filter_combo.findData("anima")
        self.assertGreaterEqual(idx, 0)
        window.model_filter_combo.setCurrentIndex(idx)
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(self._stems(window), ["real"])
        window.model_filter_combo.setCurrentIndex(0)
        window.folder_tree.setCurrentItem(fav_item)
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(self._stems(window), [])
        self.assertEqual(fav_item.text(1), "0")
        window.action_hide_lost_cards.trigger()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(self._stems(window), ["favorite"])
        window.folder_tree.setCurrentItem(all_item)
        window.filter_timer.stop()
        window.apply_filters()

        # 未保存編集のキャンセルはチェックと選択を戻す。破棄を選ぶと右ペインもクリア。
        lost_row = next(i for i, entry in enumerate(window.filtered_entries) if Path(entry.abs_path).stem == "lost")
        window.card_view.selectionModel().setCurrentIndex(
            window.list_model.index(lost_row, 0), QItemSelectionModel.ClearAndSelect
        )
        self.app.processEvents()
        window.toggle_edit_mode()
        window.editor.setPlainText("unsaved dummy edit")
        window._ask_yes_no_cancel = Mock(return_value=QMessageBox.Cancel)
        window.action_hide_lost_cards.trigger()
        self.assertFalse(window.action_hide_lost_cards.isChecked())
        self.assertEqual(window.editor.toPlainText(), "unsaved dummy edit")
        self.assertEqual(window.current_entry.stem, "lost")
        window._ask_yes_no_cancel = Mock(return_value=QMessageBox.No)
        window.action_hide_lost_cards.trigger()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertTrue(window.action_hide_lost_cards.isChecked())
        self.assertIsNone(window.current_entry)
        self.assertEqual(window.card_view.selectionModel().selectedIndexes(), [])

        # 表示OFFで元順へ復帰し、UI状態だけに保存して実ウィンドウを再生成する。
        window.action_hide_lost_cards.trigger()
        window.filter_timer.stop()
        window.apply_filters()
        order_off = self._stems(window)
        self.assertEqual(len(order_off), 6)
        window.action_hide_lost_cards.trigger()
        window.close()
        state = json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8"))
        config = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(state["hide_lost_cards"])
        self.assertNotIn("hide_lost_cards", config)
        reopened = MainWindow(app_dir)
        reopened._startup_load_requested = True
        self.assertTrue(reopened.action_hide_lost_cards.isChecked())
        reopened.action_hide_lost_cards.trigger()
        self.assertFalse(reopened.action_hide_lost_cards.isChecked())
        reopened.close()
        reopened_off = MainWindow(app_dir)
        self.assertFalse(reopened_off.action_hide_lost_cards.isChecked())
        reopened_off.close()

    def test_unknown_lora_root_does_not_hide_cards_and_scan_updates_counts(self):
        """受入12〜14・20: 走査完了注入、判定不能root、候補集合のNone/空集合を確認。"""
        _app_dir, window = self._make_window(lora_root="missing", hide=True)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        # 起動時の未確定状態は空集合。LOSTを全件扱いしない。
        window._apply_lora_base_model_result(({}, {"missing"}))
        self.assertEqual(window._lost_lora_names, set())
        # 判定不能ルートでの実際のスキャン結果は空集合になることを確認。
        roots = [root for root in window._lora_search_roots() if root.is_dir()]
        _mapping, lost = window._scan_lora_base_model_snapshot(roots, {"missing"})
        self.assertEqual(lost, set())
        window._apply_lora_base_model_result(({}, lost))
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(len(window.filtered_entries), 6)
        self.assertIsNone(window._latest_lora_weight_names())
        self.assertFalse(lora_names_missing_weights(["<lora:Missing:1>"], None))
        self.assertTrue(lora_names_missing_weights(["<lora:Missing:1>"], set()))

    def test_copy_check_finds_new_lost_reference_and_hides_it(self):
        """受入14: コピー検査の再走査で新規LOSTを見つけ、一覧と件数を更新する。"""
        _app_dir, window = self._make_window(hide=True)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        late_path = Path(window.settings.library_root) / "A/late_missing.txt"
        late_path.write_text("<lora:NewMissing:1>, late missing", encoding="utf-8")
        window.repo.scan_library(window.settings)
        window._on_cached_entries_loaded(window.repo.load_entries(window.settings))
        missing = window._missing_copy_lora_names("<lora:NewMissing:1>")
        self.assertEqual(missing, ["NewMissing"])
        window.filter_timer.stop()
        window.apply_filters()
        self.assertNotIn("late_missing", self._stems(window))
        self.assertEqual(self._item(window, "A").text(1), "1")

    def test_startup_scan_completion_hides_selected_card(self):
        """F-10: 古い走査集合で現在の参照から計算したLOST状態を上書きしない。"""
        _app_dir, window = self._make_window(hide=True)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._apply_lora_base_model_result(({}, set()))
        window.filter_timer.stop()
        window.apply_filters()
        # 現在の weight root には Present のみ。古い空集合を注入しても Missing はLOST。
        window._apply_lora_base_model_result(({}, {"missing"}))
        window.filter_timer.stop()
        window.apply_filters()
        self.assertNotIn("lost", self._stems(window))

    def test_random_thumbnail_payloads_all_generation_entry_points(self):
        """受入15〜24: APIをモックし、選択・不足分・新規プレビューの実入口を検証する。"""
        from unittest.mock import patch
        from wildcard_deck.new_wildcard_dialog import NewWildcardDialog
        from wildcard_deck.main_window import RandomGenerationDialog
        from PySide6.QtWidgets import QLabel

        app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        # 起動確認は本テスト対象外。実APIを使わず、利用可能なサービスとして事前確認を通す。
        window._ensure_generation_service_ready = lambda: True
        external = app_dir / "external_wildcards"
        external.mkdir()
        (external / "lost_candidate.txt").write_text("<lora:Missing:1>, must never appear", encoding="utf-8")
        (external / "valid_candidate.txt").write_text("<lora:Present:1>, safe composition", encoding="utf-8")
        all_lost = app_dir / "external_all_lost"
        all_lost.mkdir()
        (all_lost / "only_lost.txt").write_text("<lora:Missing:1>, only lost", encoding="utf-8")
        window.settings.thumbnail_random_wildcard_root = str(external)
        window.settings.thumbnail_random_wildcard = True
        window._ask_use_random_wildcard = lambda: True
        real = next(entry for entry in window.entries if entry.stem == "real")
        plain = next(entry for entry in window.entries if entry.stem == "plain")
        random_dialog = RandomGenerationDialog(
            window.settings, window.repo, window.api, window,
            lora_weight_names=window._latest_lora_weight_names(),
        )
        random_dialog.show()
        self.app.processEvents()
        self.assertTrue(any("LOST cards are excluded from random picks" in label.text()
                            for label in random_dialog.findChildren(QLabel)))
        random_dialog.close()

        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 140, 190)).save(encoded, "PNG")
        png64 = base64.b64encode(encoded.getvalue()).decode("ascii")
        prompts = []

        def fake_request(_client, _settings, payload):
            prompts.append(payload["prompt"])
            return {"images": [png64]}

        with patch.object(ThumbnailApiClient, "request_txt2img", fake_request):
            # 選択カードの生成入口からワーカーを起動し、送信プロンプトを捕捉。
            window.generate_thumbnail_for_current(entries=[real])
            thread = window.thumbnail_generation_thread
            self.assertIsNotNone(thread)
            self._wait_for_thread(thread)
            self.assertIn("safe composition", prompts[-1])
            self.assertNotIn("must never appear", prompts[-1])
            self.assertNotIn("only lost", prompts[-1])

            # 不足分一括生成でも同じ重み集合で候補を除外する。
            window._ask_yes_no = lambda *_args, **_kwargs: QMessageBox.Yes
            self.assertFalse(plain.has_thumbnail)
            window.generate_missing_thumbnails()
            thread = window._missing_thumb_thread
            self.assertIsNotNone(thread)
            self._wait_for_thread(thread)
            self.assertIn("safe composition", prompts[-1])
            self.assertNotIn("must never appear", prompts[-1])

            # 新規作成ダイアログの単体プレビュー経路。プレビュー先は別の保持型一時root。
            preview_settings = copy.copy(window.settings)
            preview_settings.thumbnail_root = str(app_dir / "preview_thumbnails")
            preview_settings.thumbnail_random_wildcard_root = str(external)
            dialog = NewWildcardDialog(
                preview_settings, window.repo, window.api, window.folder_children_map,
                parent=window, lora_weight_names_provider=window._latest_lora_weight_names,
            )
            tab = dialog.tabs.widget(0)
            tab.inp_name.setText("PreviewCard")
            tab.inp_folder.setText(str(Path(window.settings.library_root) / "B"))
            tab._costumes = [{"name": "1", "prompt": "explicit preview body", "tags": []}]
            tab.costume_list.addItem("1")
            tab.costume_list.setCurrentRow(0)
            tab.chk_use_random_wc.setChecked(True)
            tab._gen_thumb()
            self.assertIsNotNone(tab._thumb_thread)
            self._wait_for_thread(tab._thumb_thread)
            self.assertIn("safe composition", prompts[-1])
            self.assertIn("explicit preview body", prompts[-1])
            self.assertNotIn("must never appear", prompts[-1])

            # 全候補がLOSTなら合成だけを省き、対象カード本文のままAPIを呼ぶ。
            window.settings.thumbnail_random_wildcard_root = str(all_lost)
            before = len(prompts)
            window.generate_thumbnail_for_current(entries=[real])
            thread = window.thumbnail_generation_thread
            self._wait_for_thread(thread)
            self.assertEqual(len(prompts), before + 1)
            self.assertIn("good present", prompts[-1])
            self.assertNotIn("only lost", prompts[-1])

    def test_lora_context_menu_copies_clicked_name(self):
        app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._copy_lora_name("CopyTarget")
        self.assertEqual(QApplication.clipboard().text(), "CopyTarget")

    def test_rename_keeps_favorite_path_and_gallery_pages(self):
        _app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        entry = next(e for e in window.entries if e.stem == "favorite")
        thumb_root = Path(window.settings.thumbnail_root) / "B" / "Sub"
        (thumb_root / "favorite.g2.webp").write_bytes(b"gallery")
        with patch("wildcard_deck.main_window.QInputDialog.getText", return_value=("renamed", True)):
            window._rename_card(entry)
        renamed = Path(entry.abs_path).with_stem("renamed")
        self.assertIn(str(renamed), window.favorite_paths)
        self.assertTrue((thumb_root / "renamed.g2.webp").exists())
        self.assertFalse((thumb_root / "favorite.g2.webp").exists())

    def test_replacing_thumbnail_resets_gallery_variant(self):
        _app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        entry = next(e for e in window.entries if e.stem == "real")
        window.list_model.variant_index[entry.rel_path] = 2
        window._replace_entry(entry)
        self.assertNotIn(entry.rel_path, window.list_model.variant_index)

    def test_lora_filter_search_hides_nonmatching_items(self):
        _app_dir, window = self._make_window()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        self.assertGreater(window.lora_cloud.count(), 1)

        window.lora_filter_search.setText("Missing")
        self.app.processEvents()
        visible_names = [
            window.lora_cloud.item(i).data(Qt.UserRole)
            for i in range(window.lora_cloud.count())
            if not window.lora_cloud.item(i).isHidden()
        ]
        self.assertEqual(visible_names, ["Missing"])

        window.lora_filter_search.clear()
        self.app.processEvents()
        self.assertTrue(all(not window.lora_cloud.item(i).isHidden() for i in range(window.lora_cloud.count())))

    def test_random_dialog_preserves_all_unedited_settings(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_random_settings_"))
        settings = AppSettings.default(app_dir)
        settings.ui_language = "en"
        settings.thumbnail_random_wildcard = True
        settings.thumbnail_random_wildcard_root = str(app_dir / "wildcards")
        settings.generation_adetailer_enabled = True
        settings.hide_lost_cards = True
        settings.lora_sort_mode = "name_asc"
        repo = __import__("wildcard_deck.repository", fromlist=["WildcardRepository"]).WildcardRepository(app_dir / "db.sqlite")
        dialog = RandomGenerationDialog(settings, repo, ThumbnailApiClient())
        result = dialog.build_settings(settings)
        for name in ("ui_language", "thumbnail_random_wildcard", "thumbnail_random_wildcard_root",
                     "generation_adetailer_enabled", "hide_lost_cards", "lora_sort_mode"):
            self.assertEqual(getattr(result, name), getattr(settings, name), name)
        self.assertEqual(len(fields(AppSettings)), len(fields(type(result))))
        dialog.close()


if __name__ == "__main__":
    unittest.main()
