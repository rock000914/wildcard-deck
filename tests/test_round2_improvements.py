"""第2回改善（A2/A4/A5/B1/B7/C6/C8）の回帰テスト。一時データとモックのみを使う。"""
import base64
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox

from wildcard_deck import i18n
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow, RandomGenerationDialog
from wildcard_deck.models import AppSettings
from wildcard_deck.repository import WildcardRepository, ensure_thumbnail_destination, read_text_file
from wildcard_deck.settings_dialog import SettingsDialog
from wildcard_deck.ui_utils import add_search_history, parse_float, parse_int


class ParseHelpersTests(unittest.TestCase):
    def test_parse_int_and_float_fall_back_to_default(self):
        self.assertEqual(parse_int("42", 1), 42)
        self.assertEqual(parse_int(" -3 ", 1), -3)
        self.assertEqual(parse_int("", 7), 7)
        self.assertEqual(parse_int("   ", 7), 7)
        self.assertEqual(parse_int("abc", 7), 7)
        self.assertEqual(parse_int("1.5", 7), 7)
        self.assertEqual(parse_float("2.5", 1.0), 2.5)
        self.assertEqual(parse_float("", 3.5), 3.5)
        self.assertEqual(parse_float("not-a-number", 3.5), 3.5)


class TextReadingTests(unittest.TestCase):
    def test_read_text_file_is_shared_and_drops_bom_and_reads_cp932(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_b1_"))
        bom_file = app_dir / "bom.txt"
        bom_file.write_bytes(b"\xef\xbb\xbf" + "first prompt".encode("utf-8"))
        self.assertEqual(read_text_file(bom_file), "first prompt")
        cp932_file = app_dir / "cp932.txt"
        cp932_file.write_bytes("日本語プロンプト".encode("cp932"))
        self.assertEqual(read_text_file(cp932_file), "日本語プロンプト")
        repo = WildcardRepository(app_dir / "db.sqlite")
        self.assertEqual(repo._read_text_file(bom_file), "first prompt")
        self.assertEqual(repo._read_text_file(cp932_file), "日本語プロンプト")


class SearchHistoryLogicTests(unittest.TestCase):
    def test_add_search_history_order_dedup_cap_and_blank(self):
        self.assertEqual(add_search_history([], "foo"), ["foo"])
        self.assertEqual(add_search_history(["foo"], "  "), ["foo"])
        self.assertEqual(add_search_history(["foo"], ""), ["foo"])
        self.assertEqual(add_search_history(None, "foo"), ["foo"])
        self.assertEqual(add_search_history(["a", "b"], "b"), ["b", "a"])
        hist = [f"q{i}" for i in range(10)]
        updated = add_search_history(hist, "new")
        self.assertEqual(len(updated), 10)
        self.assertEqual(updated[0], "new")
        self.assertEqual(updated[-1], "q8")

    def test_search_history_persisted_to_ui_state_only(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_c6_store_"))
        settings = AppSettings.default(app_dir)
        settings.search_history = ["alpha", "beta"]
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        config = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
        state = json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8"))
        self.assertNotIn("search_history", config)
        self.assertEqual(state["search_history"], ["alpha", "beta"])
        loaded = UIStateStore(app_dir).load_into(AppSettings.default(app_dir))
        self.assertEqual(loaded.search_history, ["alpha", "beta"])


class WordingUnificationTests(unittest.TestCase):
    def test_main_window_uses_unified_japanese_wording(self):
        source = (ROOT / "wildcard_deck" / "main_window.py").read_text(encoding="utf-8")
        self.assertNotIn("Generating thumbnail", source)
        self.assertNotIn('show_toast("Copied"', source)
        self.assertNotIn("リネームエラー", source)
        self.assertNotIn("サムネ生成", source)
        self.assertNotIn("不足分サムネイル生成", source)
        self.assertIn("サムネイルを生成中...", source)
        self.assertIn("名前変更エラー", source)

    def test_i18n_catalogs_have_new_keys(self):
        for name in ("en", "ko", "zh"):
            catalog = json.loads(
                (ROOT / "wildcard_deck" / "i18n" / f"{name}.json").read_text(encoding="utf-8")
            )
            for key in (
                "不足サムネイル一括生成",
                "別のサムネイル生成が実行中です。",
                "コピーしました",
                "コピーしました（LoRAなし）",
                "サムネイル生成",
            ):
                self.assertIn(key, catalog, f"{name}:{key}")


class Round2GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont(r"C:\Windows\Fonts\segoeui.ttf")
        cls.app.setFont(QFont("Segoe UI", 9))
        i18n.install(cls.app)
        i18n.set_language("en")

    def _make_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_round2_"))
        library = app_dir / "library" / "wildcards"
        thumbnails = app_dir / "library" / "thumbnails"
        weights = app_dir / "lora"
        library.mkdir(parents=True)
        weights.mkdir(parents=True)
        (weights / "Present.safetensors").write_bytes(b"")
        cards = {
            "A/real.txt": "<lora:Present:1>, good present",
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

    def _wait_for_thread(self, thread, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if not thread.isRunning():
                    break
            except RuntimeError:
                break
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()

    def test_random_dialog_numeric_parse_uses_shared_helpers(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_b7_dialog_"))
        settings = AppSettings.default(app_dir)
        repo = WildcardRepository(app_dir / "db.sqlite")
        dialog = RandomGenerationDialog(settings, repo, ThumbnailApiClient())
        try:
            dialog.random_width.setText("not-a-number")
            dialog.random_cfg_scale.setText("2.75")
            result = dialog.build_settings(settings)
            self.assertEqual(result.random_width, settings.random_width)
            self.assertEqual(result.random_cfg_scale, 2.75)
        finally:
            dialog.close()

    def test_a4_random_wildcard_follows_setting_without_per_generation_prompt(self):
        app_dir, window = self._make_window()
        self.assertFalse(hasattr(window, "_ask_use_random_wildcard"))
        external = app_dir / "external_wildcards"
        external.mkdir()
        (external / "valid_candidate.txt").write_text(
            "<lora:Present:1>, safe composition", encoding="utf-8"
        )
        window.settings.thumbnail_random_wildcard_root = str(external)
        window._ensure_generation_service_ready = lambda: True
        plain = next(entry for entry in window.entries if entry.stem == "plain")

        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 140, 190)).save(encoded, "PNG")
        png64 = base64.b64encode(encoded.getvalue()).decode("ascii")
        prompts = []

        def fake_request(_client, _settings, payload):
            prompts.append(payload["prompt"])
            return {"images": [png64]}

        with patch.object(ThumbnailApiClient, "request_txt2img", fake_request):
            window.settings.thumbnail_random_wildcard = False
            window.generate_thumbnail_for_current(entries=[plain])
            self._wait_for_thread(window.thumbnail_generation_thread)
            self.assertEqual(len(prompts), 1)
            self.assertNotIn("safe composition", prompts[-1])
            self.assertIn("plain prompt", prompts[-1])

            window.settings.thumbnail_random_wildcard = True
            window.generate_thumbnail_for_current(entries=[plain])
            self._wait_for_thread(window.thumbnail_generation_thread)
            self.assertEqual(len(prompts), 2)
            self.assertIn("safe composition", prompts[-1])

    def test_a4_settings_dialog_checkbox_controls_setting(self):
        _app_dir, window = self._make_window()
        window.settings.thumbnail_random_wildcard = True
        dialog = SettingsDialog(window.settings, window.repo, window.api, window)
        try:
            self.assertTrue(dialog.thumbnail_random_wc_enabled.isChecked())
            dialog.thumbnail_random_wc_enabled.setChecked(False)
            self.assertFalse(dialog.build_settings(window.settings).thumbnail_random_wildcard)
        finally:
            dialog.close()

    def test_a5_automatic_rescan_uses_status_bar_not_progress_dialog(self):
        _app_dir, window = self._make_window()
        window.cached_load_thread = None
        original = window._create_progress_dialog
        calls = []
        window._create_progress_dialog = lambda *a, **k: (calls.append((a, k)), original(*a, **k))[1]

        window._do_fs_refresh()
        thread = window.rescan_thread
        self.assertIsNotNone(thread)
        self.assertEqual(calls, [], "自動再スキャンでモーダル進捗ダイアログを作っていない")
        self._wait_for_thread(thread)

        window.rescan_library()
        thread = window.rescan_thread
        self.assertIsNotNone(thread)
        self.assertEqual(len(calls), 1, "手動再読込では従来どおり進捗ダイアログを出す")
        self._wait_for_thread(thread)

    def test_c6_search_recording_persists_and_feeds_completer(self):
        app_dir, window = self._make_window()
        window.search_edit.setText("good")
        window.search_edit.editingFinished.emit()
        self.assertEqual(window.settings.search_history[0], "good")
        self.assertGreaterEqual(window._search_completer.model().rowCount(), 1)
        state = json.loads((app_dir / "ui_state.json").read_text(encoding="utf-8"))
        self.assertIn("good", state["search_history"])

    def test_c8_dry_run_lines_limit_and_prefix(self):
        _app_dir, window = self._make_window()
        window.settings.generation_prompt_prefix = "masterpiece"
        fake_dir = Path(tempfile.mkdtemp(prefix="wildcard_deck_c8_"))
        body_file = fake_dir / "body.txt"
        body_file.write_text("loaded body prompt", encoding="utf-8")
        empty_file = fake_dir / "empty.txt"
        empty_file.write_text("", encoding="utf-8")
        entries = [
            SimpleNamespace(rel_path=f"card{i}.txt", content=f"prompt{i}", abs_path=str(fake_dir / f"card{i}.txt"))
            for i in range(25)
        ]
        entries.append(SimpleNamespace(rel_path="loaded.txt", content="", abs_path=str(body_file)))
        entries.append(SimpleNamespace(rel_path="empty.txt", content="", abs_path=str(empty_file)))

        lines = window._build_thumbnail_dry_run_lines(entries)
        self.assertEqual(len(lines), 20)
        self.assertEqual(lines[0], "card0.txt: masterpiece, prompt0")
        self.assertIn("prompt19", lines[-1])
        self.assertNotIn("prompt20", "\n".join(lines))

        tail = window._build_thumbnail_dry_run_lines(entries[25:], limit=20)
        self.assertEqual(tail[0], "loaded.txt: masterpiece, loaded body prompt")
        self.assertEqual(tail[1], "empty.txt: masterpiece")

    def test_c8_missing_batch_shows_dry_run_and_no_starts_nothing(self):
        _app_dir, window = self._make_window()
        captured = {}

        def fake_ask(title, text, default_button=QMessageBox.Yes):
            captured["title"] = title
            captured["text"] = text
            captured["default_button"] = default_button
            return QMessageBox.No

        window._ask_yes_no = fake_ask
        window._ensure_generation_service_ready = lambda: True
        window.generate_missing_thumbnails()
        self.assertIsNone(window._missing_thumb_thread)
        self.assertEqual(captured["title"], "不足サムネイル一括生成")
        self.assertEqual(captured["default_button"], QMessageBox.No)
        self.assertIn("plain prompt", captured["text"])
        self.assertIn("送信予定プロンプト", captured["text"])


if __name__ == "__main__":
    unittest.main()
