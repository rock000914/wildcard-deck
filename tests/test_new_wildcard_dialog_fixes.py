"""新規ワイルドカード作成ダイアログ（NewWildcardDialog）の修正群の回帰テスト。"""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QScrollArea

from wildcard_deck import i18n
from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.new_wildcard_dialog import (
    CharacterTabContent,
    NewWildcardDialog,
    UnmadeLoraGridWidget,
)
from wildcard_deck.repository import WildcardRepository


def _dummy_png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 96), (80, 120, 200)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _wait_thread(app: QApplication, thread, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while thread is not None and thread.isRunning() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


class NewWildcardDialogFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _make_env(self, *, with_lora_dir: bool = True):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_nwd_fix_"))
        lib = app_dir / "library" / "wildcards" / "Char1"
        thumbs = app_dir / "library" / "thumbnails"
        lib.mkdir(parents=True)
        thumbs.mkdir(parents=True)
        lora = app_dir / "lora"
        if with_lora_dir:
            lora.mkdir(parents=True)
        settings = AppSettings.default(app_dir)
        settings.library_root = str(app_dir / "library" / "wildcards")
        settings.thumbnail_root = str(thumbs)
        settings.lora_root = str(lora) if with_lora_dir else ""
        repo = WildcardRepository(app_dir / "db.sqlite")
        api = ThumbnailApiClient()
        return app_dir, settings, repo, api, lib, thumbs, lora

    def test_dialog_opens_without_sync_db_reload_and_sorts_without_stat(self):
        _app_dir, settings, repo, api, _lib, _thumbs, lora = self._make_env(with_lora_dir=True)
        items = [
            {
                "path": str(lora / f"item_{i}.safetensors"),
                "name": f"item_{i}",
                "preview": None,
                "trained_words": [],
                "model_name": "",
                "base_model": "Anima" if i % 2 == 0 else "Illustrious",
                "folder": "lora",
                "ctime": float(1000 + i),
                "mtime": float(2000 + i),
            }
            for i in range(300)
        ]
        # NewWildcardDialog._build() が同期 load_entries_summary を呼ばないこと
        with patch.object(repo, "load_entries_summary", side_effect=AssertionError("must not reload DB synchronously")):
            dlg = NewWildcardDialog(
                settings,
                repo,
                api,
                {},
                unmade_items=items,
                known_lora_keys={"already_made"},
            )
        try:
            self.assertIsNotNone(dlg._unmade_grid)
            self.assertEqual(dlg._unmade_grid._model.rowCount(), 300)
            # ソート時に UI スレッドで os.stat を呼ばないこと
            with patch("wildcard_deck.new_wildcard_dialog.os.stat", side_effect=AssertionError("must not stat on UI thread")):
                dlg._unmade_grid._sort_combo.setCurrentIndex(
                    dlg._unmade_grid._sort_combo.findData("modified_desc")
                )
                dlg._unmade_grid._sort_combo.setCurrentIndex(
                    dlg._unmade_grid._sort_combo.findData("name")
                )
            self.assertEqual(dlg._unmade_grid._model.item_at(dlg._unmade_grid._model.index(0, 0))["name"], "item_0")
        finally:
            dlg.close()

    def test_empty_list_input_preserved_and_rename_keeps_thumbnail(self):
        app_dir, settings, repo, api, lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        img_file = app_dir / "sample.png"
        Image.new("RGB", (64, 64), (10, 120, 220)).save(img_file, "PNG")

        tab = CharacterTabContent(settings, repo, api, {}, default_root=str(lib))
        tab.inp_name.setText("Alice")
        # カード一覧が空（0件）のまま入力すると自動で1件目として取り込まれ、
        # 続けて + カード追加 を押しても1件目の内容・サムネイルが消えないこと
        tab.inp_cname.setText("casual")
        tab.inp_prompt.setPlainText("1girl, smiling, blue sweater")
        tab._set_thumb(str(img_file))
        self.assertEqual(len(tab._costumes), 1)
        self.assertEqual(tab._costumes[0]["prompt"], "1girl, smiling, blue sweater")
        tab._add_costume()
        self.assertEqual(len(tab._costumes), 2)
        self.assertEqual(tab._costumes[0]["name"], "casual")
        self.assertEqual(tab._costumes[0]["prompt"], "1girl, smiling, blue sweater")
        self.assertEqual(tab._costumes[0].get("thumbnail"), str(img_file))

        # 1件目へ戻ってバリエーション名を変えてもサムネイルが消えないこと
        tab.costume_list.setCurrentRow(0)
        tab.inp_cname.setText("winter_coat")
        tab._save_detail()
        self.assertEqual(tab._costumes[0]["name"], "winter_coat")
        self.assertEqual(tab._costumes[0].get("thumbnail"), str(img_file))

        # サムネイル枠クリックで _pick_thumb が呼ばれること
        with patch.object(tab, "_pick_thumb") as mock_pick:
            ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(10, 10), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            tab.thumb.mousePressEvent(ev)
            mock_pick.assert_called_once()

    def test_builtin_copyright_character_insert_and_preset_generation(self):
        _app_dir, settings, repo, api, lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        captured_calls: list[dict] = []

        def fake_with_preset(s, entry, preset, **kwargs):
            captured_calls.append({"preset": preset.id, "content": entry.content, "char": kwargs.get("character_tag")})
            out = Path(s.thumbnail_root) / "_preview_thumbs" / "Char1" / f"{entry.stem}.preview.webp"
            out.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 96), (40, 80, 160)).save(out, "WEBP")
            return out

        api.generate_thumbnail_with_preset = fake_with_preset  # type: ignore[method-assign]
        api.request_txt2img = lambda _s, payload: {"images": [_dummy_png_b64()]}  # type: ignore[method-assign]

        tab = CharacterTabContent(settings, repo, api, {}, default_root=str(lib))
        self.assertGreater(tab.cmb_builtin_char.count(), 10)
        tab.inp_name.setText("PoseCard")
        tab.inp_prompt.setPlainText("sitting on a chair, smiling")

        # 内蔵版権キャラ選択 → プロンプトへ挿入
        tab.cmb_builtin_char.setCurrentIndex(2)  # 最初の固定キャラ
        chosen_tag = tab.cmb_builtin_char.currentData()
        self.assertTrue(tab.btn_insert_builtin_char.isEnabled())
        tab._insert_builtin_char_to_prompt()
        self.assertIn(chosen_tag, tab.inp_prompt.toPlainText())

        # モデルプリセット指定でプレビュー生成 → プリセット＆版権キャラが渡される
        tab.cmb_thumb_preset.setCurrentIndex(tab.cmb_thumb_preset.findData("anima_turbo"))
        tab._gen_thumb()
        _wait_thread(self.app, tab._thumb_thread)
        self.assertEqual(len(captured_calls), 1)
        self.assertEqual(captured_calls[0]["preset"], "anima_turbo")
        self.assertEqual(captured_calls[0]["char"], chosen_tag)

        # 既定（API設定）＋内蔵版権キャラでも _prepend_char_after_loras で前置される
        merged = tab._prepend_char_after_loras("<lora:pose:0.8>, sitting", chosen_tag)
        self.assertEqual(merged, f"<lora:pose:0.8>, {chosen_tag}, sitting")

    def test_batch_progress_persists_and_failures_reported(self):
        _app_dir, settings, repo, api, lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        tab = CharacterTabContent(settings, repo, api, {}, default_root=str(lib))
        tab._start_thumb_loading_animation("サムネイル生成中... (1/3)")
        tab._advance_thumb_loading()
        self.assertIn("(1/3)", tab.thumb.text())
        tab._stop_thumb_loading_animation()

        # 一括失敗時は警告ダイアログでエラーを通知する
        tab.inp_name.setText("BatchFail")
        tab._costumes = [{"name": "a", "prompt": "1girl, smile", "tags": []}]
        tab.costume_list.addItem("a")
        tab.costume_list.setCurrentRow(0)
        api.request_txt2img = lambda _s, _p: (_ for _ in ()).throw(RuntimeError("API down"))  # type: ignore[method-assign]
        warnings: list[tuple[str, str]] = []
        with patch.object(QMessageBox, "warning", side_effect=lambda _p, t, m: warnings.append((t, m))):
            tab._gen_all_thumbs()
            _wait_thread(self.app, tab._thumb_thread)
        self.assertEqual(len(warnings), 1)
        self.assertIn("一部のサムネイル生成に失敗しました", warnings[0][0])
        self.assertIn("a:", warnings[0][1])

    def test_overwrite_from_new_dialog_replaces_existing_entry_without_duplicate(self):
        app_dir, settings, repo, _api, lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)
        existing_file = lib / "Hero_01.txt"
        existing_file.write_text("old prompt", encoding="utf-8")
        repo.scan_library(settings)
        entries = repo.load_entries_summary(settings)

        window = MainWindow(app_dir)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._startup_load_requested = True
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        self.assertEqual(len(window.entries), 1)

        existing_file.write_text("new prompt", encoding="utf-8")
        created_entry = repo.refresh_entry(settings, existing_file)

        class _FakeDialog:
            custom_tabs_result = []
            created_entries = [created_entry]

            def exec(self):
                return 1

        with patch("wildcard_deck.main_window.NewWildcardDialog", return_value=_FakeDialog()):
            window._launch_new_wildcard_dialog(None, None)

        # 重複追加されず 1 件のまま置換される
        self.assertEqual(len(window.entries), 1)
        self.assertEqual(window.entries[0].first_line, "new prompt")

    def test_missing_lora_dir_still_shows_lora_panel_without_scanning(self):
        app_dir, settings, repo, api, _lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        missing_dir = str(app_dir / "does_not_exist" / "Lora")
        settings.lora_root = missing_dir

        dlg = NewWildcardDialog(
            settings,
            repo,
            api,
            {},
            unmade_items=None,
            auto_scan_unmade=False,
            show_lora_panel=True,
        )
        try:
            self.assertIsNotNone(dlg._unmade_grid)
            self.assertIsNone(dlg._unmade_grid._scan_thread)
            self.assertIn("LoRAフォルダが見つかりません", dlg._unmade_grid._status_label.text())
            tab = dlg._current_tab_content()
            self.assertIsNotNone(tab)
            self.assertIsNotNone(tab.inp_lora)
            self.assertEqual(dlg._tab_footer_callbacks()["on_cancel"], dlg._on_close_clicked)

            # _rescan_folder() に存在しないパスを入れてもスレッド起動せず案内文を更新すること
            dlg._unmade_grid._folder_picker.setText(str(app_dir / "still_missing"))
            dlg._unmade_grid._rescan_folder()
            self.assertIsNone(dlg._unmade_grid._scan_thread)
            self.assertIn("LoRAフォルダが見つかりません", dlg._unmade_grid._status_label.text())

            # 空文字にすると未設定の案内文になること
            dlg._unmade_grid._folder_picker.setText("")
            dlg._unmade_grid._rescan_folder()
            self.assertIsNone(dlg._unmade_grid._scan_thread)
            self.assertIn("LoRAフォルダ未設定", dlg._unmade_grid._status_label.text())
        finally:
            dlg.close()

    def test_manual_create_with_empty_lora_panel_does_not_show_all_done_popup(self):
        app_dir, settings, repo, api, lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        settings.lora_root = str(app_dir / "missing_lora")

        dlg = NewWildcardDialog(
            settings,
            repo,
            api,
            {},
            unmade_items=None,
            auto_scan_unmade=False,
            show_lora_panel=True,
        )
        try:
            tab = dlg._current_tab_content()
            self.assertIsNotNone(tab)
            tab.inp_folder.setText(str(lib))
            tab.inp_name.setText("ManualCard")
            tab.inp_prompt.setPlainText("1girl, smiling")

            with patch.object(QMessageBox, "information") as mock_info:
                dlg._do_create()
                mock_info.assert_not_called()

            self.assertEqual(len(dlg.created_entries), 1)
            self.assertEqual(tab.inp_name.text(), "")
            self.assertEqual(tab.inp_prompt.toPlainText(), "")
        finally:
            dlg._skip_close_confirm = True
            dlg.close()

    def test_sidebar_controls_do_not_clip_past_scroll_viewport(self):
        app_dir, settings, repo, api, _lib, _thumbs, _lora = self._make_env(with_lora_dir=False)
        settings.lora_root = str(app_dir / "missing_lora")

        dlg = NewWildcardDialog(
            settings,
            repo,
            api,
            {},
            unmade_items=None,
            auto_scan_unmade=False,
            show_lora_panel=True,
        )
        try:
            dlg.resize(1560, 800)
            dlg.show()
            self.app.processEvents()
            self.assertIsNotNone(dlg._unmade_grid)
            self.assertTrue(dlg._unmade_grid._status_label.wordWrap())

            tab = dlg._current_tab_content()
            self.assertIsNotNone(tab)
            scroll = tab.findChild(QScrollArea, "sidebarScrollArea")
            self.assertIsNotNone(scroll)
            vp_w = scroll.viewport().width()
            body = scroll.widget()
            for name, widget in (
                ("thumb", tab.thumb),
                ("inp_lora", tab.inp_lora),
                ("cmb_thumb_preset", tab.cmb_thumb_preset),
                ("cmb_builtin_char", tab.cmb_builtin_char),
                ("btn_insert_builtin_char", tab.btn_insert_builtin_char),
                ("_btn_gen", tab._btn_gen),
                ("_btn_gen_all", tab._btn_gen_all),
            ):
                top_right = widget.mapTo(body, widget.rect().topRight())
                self.assertLessEqual(
                    top_right.x(),
                    vp_w,
                    f"{name} clips past viewport width ({top_right.x()} > {vp_w})",
                )

            dlg.resize(1200, 680)
            self.app.processEvents()
            picker_btn = dlg._unmade_grid._folder_picker._btn
            rescan_btn = dlg._unmade_grid._btn_rescan
            self.assertGreaterEqual(picker_btn.width(), picker_btn.minimumSizeHint().width())
            self.assertGreaterEqual(rescan_btn.width(), rescan_btn.minimumSizeHint().width())
        finally:
            dlg._skip_close_confirm = True
            dlg.close()

    def test_unmade_lora_delegate_paints_and_selects_item(self):
        import json

        app_dir, settings, repo, api, _lib, _thumbs, lora = self._make_env(with_lora_dir=True)
        preview_path = lora / "with_preview.preview.png"
        Image.new("RGB", (64, 96), (90, 160, 220)).save(preview_path, "PNG")
        (lora / "with_preview.cm-info.json").write_text(
            json.dumps({"ModelName": "Hero", "TrainedWords": ["hero_girl", "blue hair"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        items = [
            {
                "path": str(lora / "with_preview.safetensors"),
                "name": "with_preview",
                "preview": str(preview_path),
                "trained_words": ["hero_girl", "blue hair"],
                "model_name": "Hero",
                "base_model": "Anima",
                "folder": "lora",
                "ctime": 3000.0,
                "mtime": 3000.0,
            },
            {
                "path": str(lora / "no_preview.safetensors"),
                "name": "no_preview",
                "preview": None,
                "trained_words": ["mage"],
                "model_name": "Mage",
                "base_model": "Illustrious",
                "folder": "lora",
                "ctime": 1001.0,
                "mtime": 2001.0,
            },
        ]
        dlg = NewWildcardDialog(
            settings,
            repo,
            api,
            {},
            unmade_items=items,
            known_lora_keys=set(),
        )
        try:
            dlg.show()
            self.app.processEvents()
            pixmap = dlg.grab()
            self.assertFalse(pixmap.isNull())

            # アイテムクリックで LoRA タグ・cm-info.json のトリガー語がフォームへ反映されること
            idx = dlg._unmade_grid._model.index(0, 0)
            clicked_item = dlg._unmade_grid._model.item_at(idx)
            self.assertIsNotNone(clicked_item)
            self.assertEqual(clicked_item["name"], "with_preview")
            dlg._unmade_grid._on_item_clicked(idx)
            self.app.processEvents()
            tab = dlg._current_tab_content()
            self.assertIsNotNone(tab)
            self.assertIn(f"<lora:{clicked_item['name']}:1>", tab.inp_lora.toPlainText())
            self.assertIn("hero_girl", tab.inp_prompt.toPlainText())

            # cm-info.json が無いアイテムでも LoRA 名・タグがフォームへ入ること
            idx2 = dlg._unmade_grid._model.index(1, 0)
            dlg._unmade_grid._on_item_clicked(idx2)
            self.app.processEvents()
            self.assertEqual(tab.inp_name.text(), "no_preview")
            self.assertEqual(tab.inp_lora.toPlainText(), "<lora:no_preview:1>")
        finally:
            dlg._skip_close_confirm = True
            dlg.close()


if __name__ == "__main__":
    unittest.main()
