"""第3回改善（B3/C3/C4/C7）の回帰テスト。一時データとモックのみを使う。"""
import base64
import io
import json
import os
import tempfile
import time
import unittest
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtCore import QFile
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox

from wildcard_deck import i18n
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.config import SettingsStore, UIStateStore, _ui_field_names
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.repository import (
    WildcardRepository,
    backup_existing_thumbnail,
    ensure_thumbnail_destination,
    replace_lora_name,
    thumbnail_backup_destination,
    validate_lora_replacement_name,
)
from wildcard_deck.settings_dialog import SettingsDialog
from wildcard_deck.workers import MissingThumbnailBatchWorker


class B3SettingsMetadataTests(unittest.TestCase):
    def test_ui_fields_are_declared_in_metadata(self):
        expected = {
            "window_width", "window_height", "window_maximized", "splitter_sizes",
            "left_split_sizes", "last_folder", "sort_mode", "sort_key", "sort_order",
            "thumbnail_size", "hide_lost_cards", "lora_sort_mode", "search_history",
            "thumb_gen_options",
        }
        declared = {f.name for f in fields(AppSettings) if f.metadata.get("store") == "ui"}
        self.assertEqual(declared, expected)
        self.assertEqual(set(_ui_field_names()), expected)

    def test_store_split_is_driven_by_metadata(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_b3_store_"))
        settings = AppSettings.default(app_dir)
        settings.sort_key = "size"
        settings.sort_order = "desc"
        settings.lora_sort_mode = "name_asc"
        settings.search_history = ["alpha"]
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        config = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
        state = json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8"))
        for name in _ui_field_names():
            self.assertNotIn(name, config, name)
            self.assertIn(name, state, name)
        self.assertEqual(state["sort_key"], "size")
        self.assertEqual(state["lora_sort_mode"], "name_asc")
        loaded = UIStateStore(app_dir).load_into(AppSettings.default(app_dir))
        self.assertEqual(loaded.search_history, ["alpha"])
        self.assertEqual(loaded.sort_key, "size")


class B3SettingsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\segoeui.ttf")
        cls.app.setFont(QFont("Segoe UI", 9))
        i18n.install(cls.app)
        i18n.set_language("en")

    def test_build_settings_preserves_unedited_fields(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_b3_dialog_"))
        base = AppSettings.default(app_dir)
        distinctive = {
            "search_history": ["keep-me"],
            "generation_extra_payload_json": '{"keep": 1}',
            "window_width": 1111,
            "window_height": 222,
            "window_maximized": True,
            "splitter_sizes": [1, 2, 3],
            "left_split_sizes": [4, 5],
            "last_folder": "Some/Folder",
            "sort_mode": "size",
            "sort_key": "created",
            "sort_order": "desc",
            "hide_lost_cards": True,
            "lora_sort_mode": "name_desc",
            "random_save_mode": "direct",
            "random_wildcard_per_generation": True,
            "scroll_step": 99,
            "include_lora_on_copy": False,
        }
        for name, value in distinctive.items():
            setattr(base, name, value)
        base.new_wildcard_custom_tabs = [{"name": "tab", "save_path": "/tmp"}]
        repo = WildcardRepository(app_dir / "db.sqlite")
        dialog = SettingsDialog(base, repo, ThumbnailApiClient())
        try:
            result = dialog.build_settings(base)
            for name, value in distinctive.items():
                self.assertEqual(getattr(result, name), value, name)
            self.assertEqual(result.new_wildcard_custom_tabs, base.new_wildcard_custom_tabs)
            # 候補設定も同じ構築を使い、未編集項目を保持する
            dialog.generation_adetailer_enabled.setChecked(True)
            candidate = dialog._candidate_settings()
            self.assertTrue(candidate.generation_adetailer_enabled)
            self.assertEqual(candidate.search_history, ["keep-me"])
            self.assertEqual(candidate.window_width, 1111)
            self.assertEqual(candidate.generation_extra_payload_json, '{"keep": 1}')
        finally:
            dialog.close()


class LoraReplacePureTests(unittest.TestCase):
    def test_replace_lora_name_preserves_weight_and_case(self):
        text = "<lora:Missing:0.6>, <LoRA:MISSING:1>, <lora:Other:1>, <lyco:Missing:1>"
        replaced, count = replace_lora_name(text, "missing", "NewName")
        self.assertEqual(count, 2)
        self.assertEqual(replaced, "<lora:NewName:0.6>, <LoRA:NewName:1>, <lora:Other:1>, <lyco:Missing:1>")

    def test_replace_lora_name_requires_full_match(self):
        replaced, count = replace_lora_name("<lora:sub/old:1>", "old", "new")
        self.assertEqual(count, 0)
        self.assertEqual(replaced, "<lora:sub/old:1>")

    def test_validate_replacement_name_rejects_delimiters(self):
        for bad in ("", "  ", "bad:name", "a>b", "a<b", "a\nb"):
            with self.assertRaises(ValueError):
                validate_lora_replacement_name(bad)
        self.assertEqual(validate_lora_replacement_name(" good_name "), "good_name")


class Round3GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\segoeui.ttf")
        cls.app.setFont(QFont("Segoe UI", 9))
        i18n.install(cls.app)
        i18n.set_language("en")

    def _make_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_round3_"))
        library = app_dir / "library" / "wildcards"
        thumbnails = app_dir / "library" / "thumbnails"
        weights = app_dir / "lora"
        library.mkdir(parents=True)
        weights.mkdir(parents=True)
        (weights / "Present.safetensors").write_bytes(b"")
        cards = {
            "A/real.txt": "<lora:Present:1>, good present",
            "A/lost.txt": "<lora:Missing:0.7>, lost target",
            "B/mixed.txt": "<lora:Present:1>, <lora:Missing:1>, mixed",
            "B/plain.txt": "plain prompt",
        }
        for rel, body in cards.items():
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
            if rel != "B/plain.txt":
                thumb = ensure_thumbnail_destination(thumbnails, rel)
                thumb.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (32, 32), (10, 20, 30)).save(thumb, "WEBP")
        settings = AppSettings.default(app_dir)
        settings.library_root = str(library)
        settings.thumbnail_root = str(thumbnails)
        settings.lora_root = str(weights)
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = repo.load_entries(settings)
        window = MainWindow(app_dir)
        window._startup_load_requested = True
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        window._apply_lora_base_model_result(({}, set()))
        window.filter_timer.stop()
        window.apply_filters()
        window.show()
        self.app.processEvents()
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        return app_dir, window

    def _stems(self, window):
        return [Path(entry.abs_path).stem for entry in window.filtered_entries]

    def _wait_until(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return predicate()

    def test_f09_empty_but_existing_lora_folder_is_undecidable(self):
        app_dir, window = self._make_window()
        empty_root = app_dir / "empty_lora"
        empty_root.mkdir()
        window.settings.lora_root = str(empty_root)
        self.assertEqual(window._missing_copy_lora_names("<lora:Missing:1>, prompt"), [])
        self.assertIsNone(window._latest_lora_weight_names())
        _mapping, lost = window._scan_lora_base_model_snapshot([empty_root], {"missing", "present"})
        self.assertEqual(lost, set())
        window._lost_lora_names.clear()
        window._refresh_lora_weight_index()
        self.assertEqual(window._lost_lora_names, set())

    def test_walk_failure_returns_empty_index(self):
        root = Path(tempfile.mkdtemp(prefix="wildcard_deck_walk_fail_"))
        with patch.object(Path, "rglob", side_effect=OSError("boom")):
            weights, cm_infos, civitai_infos = MainWindow._walk_lora_files([root])
        self.assertEqual(weights, {})
        self.assertEqual(cm_infos, [])
        self.assertEqual(civitai_infos, [])

    def test_c3_lost_only_filter_and_mutual_exclusion(self):
        _app_dir, window = self._make_window()
        window._lost_lora_names.clear()
        window._lost_lora_names.update({"missing"})
        window._refresh_folder_counts_in_place()
        window.current_entry = None
        window.action_show_lost_only.trigger()
        self.app.processEvents()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertEqual(set(self._stems(window)), {"lost", "mixed"})
        self.assertEqual(window._folder_counts.get(""), 2)
        self.assertIn("LOSTのみ表示中", window.statusBar().currentMessage())
        # 非表示トグルをONにするとLOSTだけ表示は自動でOFFになる
        window.action_hide_lost_cards.trigger()
        self.app.processEvents()
        window.filter_timer.stop()
        window.apply_filters()
        self.assertFalse(window._show_lost_only)
        self.assertFalse(window.action_show_lost_only.isChecked())
        self.assertEqual(set(self._stems(window)), {"real", "plain"})

    def test_c3_execute_replacement_dry_run_and_cancel(self):
        app_dir, window = self._make_window()
        window._lost_lora_names.clear()
        window._lost_lora_names.update({"missing"})
        captured = {}

        def ask_no(title, text, default_button=QMessageBox.Yes):
            captured.update(title=title, text=text, default_button=default_button)
            return QMessageBox.No

        lost_path = Path(window.settings.library_root) / "A/lost.txt"
        window._ask_yes_no = ask_no
        result = window._execute_lora_name_replacement("Missing", "Present")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(captured["default_button"], QMessageBox.No)
        self.assertIn("対象カード 2 件", captured["text"])
        self.assertIn("lost.txt", captured["text"])
        self.assertIn("<lora:Missing:0.7>", lost_path.read_text(encoding="utf-8"))

        window._ask_yes_no = lambda *a, **k: QMessageBox.Yes
        result = window._execute_lora_name_replacement("Missing", "Present")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["replaced_cards"], 2)
        self.assertEqual(result["replacements"], 2)
        lost_body = lost_path.read_text(encoding="utf-8")
        self.assertIn("<lora:Present:0.7>", lost_body)
        self.assertNotIn("Missing", lost_body)
        window._lost_lora_names.clear()
        window._refresh_lora_weight_index()
        self.assertEqual(window._lost_lora_names, set())

    def test_c4_restore_with_confirmation(self):
        app_dir, window = self._make_window()
        real = next(entry for entry in window.entries if entry.stem == "real")
        thumb_root = Path(window.settings.thumbnail_root)
        dest = ensure_thumbnail_destination(thumb_root, real.rel_path)
        dest.write_bytes(b"current-image")
        backup = thumbnail_backup_destination(thumb_root, real.rel_path)
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(b"previous-image")
        trashed = []
        window._ask_yes_no = lambda *a, **k: QMessageBox.Yes
        with patch.object(QFile, "moveToTrash", side_effect=lambda p: trashed.append(p) or True):
            self.assertTrue(window.restore_previous_thumbnail(real))
        self.assertEqual(dest.read_bytes(), b"previous-image")
        self.assertEqual([str(backup)], [str(p) for p in trashed])

    def test_c7_worker_reports_remaining_on_cancel(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_c7worker_"))
        settings = AppSettings.default(app_dir)
        entries = [
            SimpleNamespace(name=f"c{i}.txt", abs_path=str(app_dir / f"c{i}.txt")) for i in range(3)
        ]
        worker_holder = {}

        class FakeApi:
            def generate_thumbnail(self, _settings, entry, _names=None):
                worker_holder["worker"].cancel()

        worker = MissingThumbnailBatchWorker(
            app_dir / "db.sqlite", settings, FakeApi(), entries, False
        )
        worker_holder["worker"] = worker
        # refresh_entry は使わない（1件目でキャンセルされても例外は item_failed になるため）
        with patch.object(ThumbnailApiClient, "generate_thumbnail", lambda self, *a, **k: worker.cancel()):
            captured = []
            worker.cancelled.connect(lambda remaining: captured.append(list(remaining)))
            worker.run()
        self.assertEqual(len(captured), 1)
        self.assertEqual([entry.name for entry in captured[0]], ["c1.txt", "c2.txt"])

    def test_c7_missing_resume_after_cancel(self):
        _app_dir, window = self._make_window()
        plain = next(entry for entry in window.entries if entry.stem == "plain")
        window._on_missing_thumb_cancelled([plain])
        self.assertEqual([e.stem for e in window._missing_thumb_remaining], ["plain"])
        self.assertTrue(window.action_thumbnail_resume.isEnabled())

        window._ask_yes_no = lambda *a, **k: QMessageBox.Yes
        window._ensure_generation_service_ready = lambda: True
        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 140, 190)).save(encoded, "PNG")
        png64 = base64.b64encode(encoded.getvalue()).decode("ascii")
        prompts = []

        def fake_request(_client, _settings, payload):
            prompts.append(payload["prompt"])
            return {"images": [png64]}

        with patch.object(ThumbnailApiClient, "request_txt2img", fake_request):
            window.resume_thumbnail_generation()
            self.assertTrue(
                self._wait_until(lambda: window._missing_thumb_thread is None)
            )
        self.assertEqual(window._missing_thumb_remaining, [])
        self.assertTrue(any("plain prompt" in prompt for prompt in prompts))

    def test_c7_selection_batch_queue_preserved_on_cancel(self):
        _app_dir, window = self._make_window()
        plain = next(entry for entry in window.entries if entry.stem == "plain")
        real = next(entry for entry in window.entries if entry.stem == "real")
        window._thumbnail_batch_queue = [plain, real]
        window._thumbnail_batch_total = 4
        window._thumbnail_batch_cancelled = True
        window._finish_thumbnail_batch()
        self.assertEqual([e.stem for e in window._thumbnail_batch_queue], ["plain", "real"])
        self.assertTrue(window.action_thumbnail_resume.isEnabled())

        window._ask_yes_no = lambda *a, **k: QMessageBox.Yes
        window._ensure_generation_service_ready = lambda: True
        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 140, 190)).save(encoded, "PNG")
        png64 = base64.b64encode(encoded.getvalue()).decode("ascii")

        def fake_request(_client, _settings, payload):
            return {"images": [png64]}

        with patch.object(ThumbnailApiClient, "request_txt2img", fake_request):
            window.resume_thumbnail_generation()
            self.assertTrue(
                self._wait_until(
                    lambda: not window._thumbnail_batch_queue
                    and window.thumbnail_generation_thread is None
                )
            )
        self.assertEqual(window._thumbnail_batch_queue, [])


class C4BackupUnitTests(unittest.TestCase):
    def test_backup_existing_thumbnail_copies_and_overwrites(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_c4unit_"))
        dest = app_dir / "card.preview.webp"
        backup = app_dir / "backup" / "card.preview.webp.bak"
        self.assertIsNone(backup_existing_thumbnail(dest, backup))
        dest.write_bytes(b"v1")
        self.assertEqual(backup_existing_thumbnail(dest, backup), backup)
        self.assertEqual(backup.read_bytes(), b"v1")
        dest.write_bytes(b"v2")
        backup_existing_thumbnail(dest, backup)
        self.assertEqual(backup.read_bytes(), b"v2")

    def test_generate_thumbnail_backs_up_previous_image(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_c4api_"))
        settings = AppSettings.default(app_dir)
        card = app_dir / "card.txt"
        card.write_text("prompt body", encoding="utf-8")
        dest = ensure_thumbnail_destination(Path(settings.thumbnail_root), "card.txt")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"old-image-bytes")
        entry = SimpleNamespace(content="", abs_path=str(card), rel_path="card.txt")
        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), (200, 30, 30)).save(encoded, "PNG")
        response = {"images": [base64.b64encode(encoded.getvalue()).decode("ascii")]}
        api = ThumbnailApiClient()
        with patch.object(api, "request_txt2img", return_value=response):
            api.generate_thumbnail(settings, entry)
        self.assertNotEqual(dest.read_bytes(), b"old-image-bytes")
        backup = thumbnail_backup_destination(Path(settings.thumbnail_root), "card.txt")
        self.assertEqual(backup.read_bytes(), b"old-image-bytes")


if __name__ == "__main__":
    unittest.main()
