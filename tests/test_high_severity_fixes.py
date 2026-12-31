from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QPlainTextEdit

from wildcard_deck.api import ThumbnailApiClient, friendly_api_error
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.generation_service import GenerationServiceController
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings, WildcardEntry
from wildcard_deck.new_wildcard_dialog import CharacterTabContent, NewWildcardDialog
from wildcard_deck.repository import THUMB_BACKUP_SUBDIR, WildcardRepository, atomic_write_text, safe_replace
from wildcard_deck.single_thumbnail_worker import SingleThumbnailWorker
from wildcard_deck.thumbnail_model import ThumbnailListModel, wrap_text_lines
from wildcard_deck.ui_utils import _delete_selected_text, open_in_file_manager
from wildcard_deck.workers import RandomGenerationWorker, UnmadeWildcardScanWorker


def _ensure_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _make_settings(lib: Path, thumbs: Path, src_wc: Path | str = "", src_th: Path | str = "", **kw) -> AppSettings:
    return AppSettings(
        library_root=str(lib),
        thumbnail_root=str(thumbs),
        source_wildcard_root=str(src_wc),
        source_thumbnail_root=str(src_th),
        **kw,
    )


def _dummy_png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (40, 120, 200)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class HighSeverityFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    # ── R-01: 非同期本文読込破壊 & 初回ダブルクリックコピー ──

    def test_async_content_load_preserves_multiline_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp)
            lib = app_dir / "library" / "wildcards" / "Char1"
            thumbs = app_dir / "library" / "thumbnails"
            lib.mkdir(parents=True)
            thumbs.mkdir(parents=True)
            multiline = "# header comment\n1girl, solo\n<lora:test_lora:0.8>, blue eyes, 1girl"
            card_path = lib / "sample.txt"
            card_path.write_text(multiline, encoding="utf-8")

            window = MainWindow(app_dir)
            self.addCleanup(window.close)
            window.repo.scan_library(window.settings)
            window.entries = window.repo.load_entries_summary(window.settings)
            window._rebuild_entry_indexes()
            window.apply_filters()

            entry = window.entries[0]
            window.current_entry = entry
            window._set_edit_mode(False)
            window._on_entry_content_loaded(entry.abs_path, multiline)

            self.assertEqual(window.editor.toPlainText(), multiline)

            # 未キャッシュの1枚カード初回ダブルクリックで「読み込み中...」ではなく本文をコピーする
            window._content_load_cache.clear()
            idx = window.list_model.index(0, 0)
            window._on_card_double_clicked(idx)
            copied = QApplication.clipboard().text()
            self.assertEqual(copied, multiline.strip())
            self.assertNotIn("読み込み中", copied)

    # ── R-06 / R-08: ショートカット・読取専用削除・shell=False ──

    def test_readonly_delete_blocked_and_shortcut_context(self) -> None:
        ed = QPlainTextEdit("hello world")
        ed.setReadOnly(True)
        ed.selectAll()
        _delete_selected_text(ed)
        self.assertEqual(ed.toPlainText(), "hello world")

        with tempfile.TemporaryDirectory() as tmp:
            window = MainWindow(Path(tmp))
            self.addCleanup(window.close)
            self.assertEqual(window.action_delete_card.shortcutContext(), Qt.WidgetWithChildrenShortcut)
            self.assertEqual(window.action_copy_with_lora.shortcutContext(), Qt.WidgetWithChildrenShortcut)
            self.assertIn(window.action_delete_card, window.card_view.actions())
            self.assertIn(window.action_copy_with_lora, window.card_view.actions())

    def test_open_in_file_manager_uses_shell_false_on_windows(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows only")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a&b%1.txt"
            target.write_text("1girl", encoding="utf-8")
            with patch("subprocess.Popen") as mock_popen:
                ok = open_in_file_manager(target, select=True)
                self.assertTrue(ok)
                mock_popen.assert_called_once()
                args, kwargs = mock_popen.call_args
                self.assertIsInstance(args[0], list)
                self.assertFalse(kwargs.get("shell", False))

    # ── R-07a: UIStateStore 破損回復 & ホワイトリスト ──

    def test_ui_state_store_recovers_corrupt_json_and_blocks_non_ui_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = UIStateStore(root)
            store.path.write_text("{corrupt json", encoding="utf-8")
            s = _make_settings(root / "lib", root / "th")
            loaded = store.load_into(s)
            self.assertEqual(loaded.library_root, str(root / "lib"))
            self.assertTrue((root / "ui_state.json.broken").exists())

            store.path.write_text(
                json.dumps({
                    "library_root": "C:/evil/override",
                    "thumbnail_size": "not_an_int",
                    "hide_lost_cards": True,
                }),
                encoding="utf-8",
            )
            s2 = _make_settings(root / "legit", root / "th")
            store.load_into(s2)
            self.assertEqual(s2.library_root, str(root / "legit"))
            self.assertEqual(s2.thumbnail_size, 260)
            self.assertTrue(s2.hide_lost_cards)

    # ── R-02: rename_folder / move_folder / delete_folder ──

    def test_rename_folder_preserves_nested_thumbs_backup_and_case_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "wildcards"
            thumbs = root / "thumbnails"
            (lib / "foo" / "sub").mkdir(parents=True)
            (thumbs / "foo" / "sub").mkdir(parents=True)
            (thumbs / THUMB_BACKUP_SUBDIR / "foo" / "sub").mkdir(parents=True)
            (lib / "foo" / "sub" / "card.txt").write_text("1girl, smile", encoding="utf-8")
            Image.new("RGB", (16, 16), (255, 0, 0)).save(thumbs / "foo" / "sub" / "card.preview.webp", "WEBP")
            (thumbs / THUMB_BACKUP_SUBDIR / "foo" / "sub" / "card.preview.webp.bak").write_bytes(b"bak")

            settings = _make_settings(lib, thumbs)
            repo = WildcardRepository(root / "deck.db")
            repo.scan_library(settings)

            repo.rename_folder(settings, "foo", "bar")
            rows = repo.load_entries(settings=None)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].rel_path, "bar/sub/card.txt")
            self.assertTrue(Path(rows[0].thumbnail_path).exists())
            self.assertIn("sub", Path(rows[0].thumbnail_path).parts)
            self.assertTrue((thumbs / THUMB_BACKUP_SUBDIR / "bar" / "sub" / "card.preview.webp.bak").exists())

            # Windows 大文字小文字のみ変更
            repo.rename_folder(settings, "bar", "Bar")
            rows2 = repo.load_entries(settings=None)
            self.assertEqual(rows2[0].rel_path, "Bar/sub/card.txt")

            # delete_folder が DB 行も即時削除する
            with patch("wildcard_deck.repository.move_to_trash", return_value=True):
                repo.delete_folder(settings, "Bar")
            self.assertEqual(repo.load_entries(settings=None), [])

    # ── R-13: import PNG -> real WEBP ──

    def test_import_single_converts_png_to_real_webp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_wc, src_th, lib, thumbs = root / "sw", root / "st", root / "lib", root / "th"
            for d in (src_wc, src_th, lib, thumbs):
                d.mkdir()
            (src_wc / "hero.txt").write_text("1boy", encoding="utf-8")
            Image.new("RGB", (32, 32), (0, 255, 0)).save(src_th / "hero.png", "PNG")
            settings = _make_settings(lib, thumbs, src_wc, src_th)
            repo = WildcardRepository(root / "deck.db")
            repo.import_single_from_sources(settings, Path("hero.txt"), mode="copy", conflict_policy="overwrite")
            dest = thumbs / "hero.preview.webp"
            self.assertTrue(dest.exists())
            header = dest.read_bytes()[:12]
            self.assertTrue(header.startswith(b"RIFF") and header[8:12] == b"WEBP", f"unexpected header: {header!r}")

    # ── R-14: move_entry same folder & case-insensitive gallery ──

    def test_move_entry_same_folder_noop_and_case_insensitive_gallery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib, thumbs = root / "lib", root / "thumbs"
            (lib / "A").mkdir(parents=True)
            (lib / "B").mkdir(parents=True)
            (thumbs / "A").mkdir(parents=True)
            (lib / "A" / "CardA.txt").write_text("1girl", encoding="utf-8")
            Image.new("RGB", (16, 16), (255, 0, 0)).save(thumbs / "A" / "carda.preview.webp", "WEBP")
            Image.new("RGB", (16, 16), (0, 0, 255)).save(thumbs / "A" / "carda.g2.webp", "WEBP")

            settings = _make_settings(lib, thumbs)
            repo = WildcardRepository(root / "deck.db")
            repo.scan_library(settings)
            entry = repo.load_entries(settings)[0]

            same = repo.move_entry(settings, entry, "A", conflict_policy="error")
            self.assertEqual(same.rel_path, entry.rel_path)

            moved = repo.move_entry(settings, entry, "B", conflict_policy="error")
            self.assertEqual(moved.rel_path, "B/CardA.txt")
            self.assertTrue((thumbs / "B" / "CardA.g2.webp").exists())
            self.assertFalse((thumbs / "A" / "carda.g2.webp").exists())

    # ── R-04: ThumbnailListModel cache eviction, protection, wrap_text_lines ──

    def test_thumbnail_model_evicts_stale_cache_and_wrap_text_lines_works(self) -> None:
        m = ThumbnailListModel()
        e1 = WildcardEntry(
            rel_path="a.txt", abs_path="/a.txt", folder="", name="a.txt", stem="a",
            thumbnail_path="/a.webp", has_thumbnail=True,
        )
        m.set_entries([e1])
        key = (e1.rel_path, m.thumbnail_size)
        m.set_icon_directly("a.txt", QImage(10, 10, QImage.Format_RGB32), protect=True)
        self.assertIn(key, m.icon_cache)

        # has_thumbnail True -> False で保護中でもキャッシュを確実に破棄する
        e2 = WildcardEntry(
            rel_path="a.txt", abs_path="/a.txt", folder="", name="a.txt", stem="a",
            thumbnail_path="", has_thumbnail=False,
        )
        m.set_entries([e2])
        self.assertNotIn(key, m.icon_cache)

        # F5 (force_reload_all) は 3 秒保護と variant_index もクリアする
        m.set_icon_directly("a.txt", QImage(10, 10, QImage.Format_RGB32), protect=True)
        m.variant_index["a.txt"] = 2
        m.force_reload_all()
        self.assertNotIn(key, m.icon_cache)
        self.assertNotIn("a.txt", m.variant_index)

        # wrap_text_lines は QFontMetrics.font() を使わず正常動作する
        font = QFont()
        lines = wrap_text_lines("hello world sample title", QFontMetrics(font), 60, 2, font=font)
        self.assertTrue(len(lines) >= 1)

    # ── R-05 / R-18: API error, extra_payload, RandomGeneration metadata, GenerationService ──

    def test_api_errors_and_extra_payload_merging(self) -> None:
        s = _make_settings(Path("."), Path("."))
        msg = friendly_api_error(requests.exceptions.ConnectTimeout("timed out"), s)
        self.assertIn("タイムアウト", msg)
        self.assertNotIn("接続拒否", msg)

        resp = MagicMock()
        resp.status_code = 500
        resp.json.return_value = {"detail": "CUDA out of memory"}
        http_err = requests.exceptions.HTTPError("500", response=resp)
        msg2 = friendly_api_error(http_err, s)
        self.assertIn("CUDA out of memory", msg2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = ThumbnailApiClient()
            captured = []

            def fake_req(_settings, payload):
                captured.append(payload)
                return {"images": [_dummy_png_b64()]}

            client.request_txt2img = fake_req  # type: ignore[method-assign]
            entry = WildcardEntry(
                rel_path="a.txt", abs_path=str(root / "a.txt"), folder="",
                name="a.txt", stem="a", content="1girl",
            )
            # alwayson_scripts: null でもクラッシュしない
            s_null = _make_settings(
                root, root / "thumbs",
                generation_adetailer_enabled=True,
                generation_extra_payload_json='{"alwayson_scripts": null}',
            )
            client.generate_thumbnail(s_null, entry)
            self.assertIn("ADetailer", captured[-1]["alwayson_scripts"])

            # ユーザー独自の ADetailer 指定は上書きしない
            s_custom = _make_settings(
                root, root / "thumbs",
                generation_adetailer_enabled=True,
                generation_extra_payload_json='{"alwayson_scripts": {"ADetailer": {"args": [{"ad_model": "custom.pt"}]}}}',
            )
            client.generate_thumbnail(s_custom, entry)
            self.assertEqual(
                captured[-1]["alwayson_scripts"]["ADetailer"]["args"][0]["ad_model"],
                "custom.pt",
            )

    def test_random_gen_png_metadata_uses_forge_infotexts(self) -> None:
        fake_api = {
            "parameters": {"prompt": "1girl", "seed": -1},
            "info": json.dumps({"infotexts": [
                "1girl\nSteps: 20, Seed: 111111, Size: 512x512",
                "1girl\nSteps: 20, Seed: 222222, Size: 512x512",
            ]}),
        }
        meta0, _ = RandomGenerationWorker._build_png_metadata(
            prompt="1girl", negative_prompt="", wildcard_text="", wildcard_source="",
            payload={"steps": 20, "sampler_name": "Euler a", "cfg_scale": 7.0, "seed": -1, "width": 512, "height": 512, "batch_size": 2, "n_iter": 1},
            api_data=fake_api, image_index=0,
        )
        meta1, _ = RandomGenerationWorker._build_png_metadata(
            prompt="1girl", negative_prompt="", wildcard_text="", wildcard_source="",
            payload={"steps": 20, "sampler_name": "Euler a", "cfg_scale": 7.0, "seed": -1, "width": 512, "height": 512, "batch_size": 2, "n_iter": 1},
            api_data=fake_api, image_index=1,
        )
        self.assertIn("Seed: 111111", meta0)
        self.assertIn("Seed: 222222", meta1)

    def test_generation_service_terminates_on_cancel(self) -> None:
        fake_api = MagicMock()
        fake_api.is_generation_api_available.return_value = False
        fake_proc = MagicMock()
        fake_proc.pid = -1  # taskkill を呼ばせない
        fake_proc.poll.side_effect = [None, None, None, 0, 0]
        fake_proc.returncode = 0

        popen_kwargs = {}

        def fake_popen(argv, **kwargs):
            popen_kwargs.update(kwargs)
            return fake_proc

        ctrl = GenerationServiceController(fake_api, popen_factory=fake_popen)
        settings = _make_settings(
            Path("."), Path("."),
            generation_start_command="echo",
            generation_stop_after_generation=True,
        )
        ev = threading.Event()
        ev.set()
        ok, _msg = ctrl.ensure_available(settings, ev)
        self.assertFalse(ok)
        self.assertIn("stdin", popen_kwargs)
        fake_proc.terminate.assert_called()

    # ── R-07b: UnmadeWildcardScanWorker ──

    def test_unmade_scan_includes_no_cminfo_and_avoids_substring_false_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 自作 LoRA (.cm-info.json なし) かつ "cat" が "catch" の部分一致にならないこと
            (root / "cat.safetensors").write_bytes(b"0" * 16)
            (root / "catch.safetensors").write_bytes(b"0" * 16)
            # BOM 付き .cm-info.json + TrainedWords: null
            (root / "bom_lora.safetensors").write_bytes(b"0" * 16)
            (root / "bom_lora.cm-info.json").write_text(
                json.dumps({"ModelName": "BOM", "TrainedWords": None, "BaseModel": "Anima"}),
                encoding="utf-8-sig",
            )

            worker = UnmadeWildcardScanWorker(str(root), {"catch"})
            results = []
            worker.finished.connect(results.extend)
            worker.run()
            names = {r["name"] for r in results}
            self.assertIn("cat", names)
            self.assertIn("bom_lora", names)
            self.assertNotIn("catch", names)
            bom_item = next(r for r in results if r["name"] == "bom_lora")
            self.assertEqual(bom_item["trained_words"], [])

    # ── R-03: NewWildcardDialog & SingleThumbnailWorker ──

    def test_new_wildcard_picked_thumb_persisted_and_nested_rel_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "lib" / "Char1" / "Sub"
            thumbs = root / "thumbs"
            lib.mkdir(parents=True)
            thumbs.mkdir(parents=True)
            img_file = root / "picked.png"
            Image.new("RGB", (64, 64), (0, 0, 255)).save(img_file, "PNG")

            settings = _make_settings(root / "lib", thumbs)
            repo = WildcardRepository(root / "deck.db")
            tab = CharacterTabContent(
                settings=settings, repo=repo, api=ThumbnailApiClient(),
                folder_map={"Char1": {"Sub"}}, default_root=str(lib),
            )
            tab.inp_name.setText("Alice")
            tab._add_costume()
            tab.inp_prompt.setPlainText("1girl, smile")
            tab._set_thumb(str(img_file))
            self.assertEqual(tab._costumes[0].get("thumbnail"), str(img_file))

            created = tab.create_entries()
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0].rel_path, "Char1/Sub/Alice_01.txt")
            self.assertTrue(created[0].has_thumbnail)
            self.assertTrue(Path(created[0].thumbnail_path).exists())
            header = Path(created[0].thumbnail_path).read_bytes()[:12]
            self.assertTrue(header.startswith(b"RIFF") and header[8:12] == b"WEBP")

    def test_single_thumbnail_worker_preview_only_ignores_existing_txt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib, thumbs = root / "lib", root / "thumbs"
            lib.mkdir()
            thumbs.mkdir()
            existing_txt = lib / "hero.txt"
            existing_txt.write_text("old prompt", encoding="utf-8")
            settings = _make_settings(lib, thumbs)
            repo = WildcardRepository(root / "deck.db")
            repo.scan_library(settings)

            client = ThumbnailApiClient()
            client.request_txt2img = lambda _s, _p: {"images": [_dummy_png_b64()]}  # type: ignore[method-assign]
            preview_entry = WildcardEntry(
                rel_path="_preview_thumbs/lib/hero_00.txt",
                abs_path=str(existing_txt),
                folder="_preview_thumbs/lib",
                name="hero_00.txt",
                stem="hero_00",
                content="new preview prompt",
            )
            worker = SingleThumbnailWorker(
                repo.db_path, settings, preview_entry, api=client, preview_only=True
            )
            emitted = []
            worker.finished.connect(lambda e, fname: emitted.append((e, fname)))
            worker.run()
            self.assertEqual(len(emitted), 1)
            updated, _fname = emitted[0]
            self.assertTrue(updated.has_thumbnail)
            self.assertIn("_preview_thumbs", str(updated.thumbnail_path))
            self.assertIsNone(preview_entry.thumbnail_path)  # 元の共有オブジェクトは未改変

    def test_winerror32_safe_replace_retry_and_direct_write_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.tmp"
            dst = root / "dst.json"
            src.write_text("ok", encoding="utf-8")

            # 2回 PermissionError (WinError 32相当) 後に成功するリトライ
            calls = {"n": 0}
            real_replace = os.replace

            def flaky_replace(a, b):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError(13, "locked")
                return real_replace(a, b)

            with patch("wildcard_deck.repository.os.replace", side_effect=flaky_replace), \
                 patch("wildcard_deck.repository.time.sleep"):
                safe_replace(src, dst)
            self.assertEqual(calls["n"], 3)
            self.assertEqual(dst.read_text(encoding="utf-8"), "ok")

            # os.replace が全リトライ失敗しても config.json / atomic_write_text が直接書込で保存成功する
            store = SettingsStore(root)
            s = AppSettings.default(root)
            s.api_timeout_sec = 77
            with patch("wildcard_deck.repository.os.replace", side_effect=PermissionError(13, "locked")), \
                 patch("wildcard_deck.repository.time.sleep"), \
                 patch("wildcard_deck.config.move_to_trash", return_value=True):
                store.save(s)
            loaded = store.load()
            self.assertEqual(loaded.api_timeout_sec, 77)

            txt_target = root / "cache.json"
            with patch("wildcard_deck.repository.os.replace", side_effect=PermissionError(13, "locked")), \
                 patch("wildcard_deck.repository.time.sleep"), \
                 patch("wildcard_deck.repository.move_to_trash", return_value=True):
                atomic_write_text(txt_target, '{"ok": true}')
            self.assertEqual(txt_target.read_text(encoding="utf-8"), '{"ok": true}')


if __name__ == "__main__":
    unittest.main()
