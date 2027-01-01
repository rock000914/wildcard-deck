"""ポーズ固定＋サムネイル一覧直接割当・文頭追加合成機能の回帰テスト。"""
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

from PIL import Image
from PySide6.QtCore import QItemSelectionModel, QPoint
from PySide6.QtWidgets import QApplication, QMenu

from wildcard_deck import i18n
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings, WildcardEntry
from wildcard_deck.prompt_modifier import apply_modifiers
from wildcard_deck.repository import WildcardRepository
from wildcard_deck.slot_composer import (
    ROLE_PRESETS,
    compose_prefix_prompt,
    detect_initial_slots,
    make_pose_slot,
    prepare_character_text,
)


POSE_2F1M = (
    "In a bright cafe by the window, the left girl chats happily while "
    "the right girl leans forward holding a coffee cup. "
    "Between them, the center man stands calmly with his hands resting on the table."
)

POSE_WITH_LORA_2F1M = f"<lora:cafe_style:0.6>, {POSE_2F1M}"

POSE_NO_LORA_1F = (
    "In a quiet library, a young girl reads a book beside the sunlit window."
)

GIRL_A_TEXT = (
    "<lora:series_v1:1>, <lora:hana_v2:0.8>, hana_trigger, "
    "Hana in her blue cardigan outfit with long brown hair, warm green eyes, "
    "wearing a knitted blue cardigan and pleated skirt."
)

GIRL_B_TEXT = (
    "<lora:series_v1:0.9>, <lora:mio_v1:0.75>, mio_trigger, "
    "Mio with short silver hair, amber eyes, wearing a white blouse and dark vest."
)

MAN_A_TEXT = (
    "<lora:ren_v1:1>, ren_trigger, "
    "Ren, a tall young man with neat black hair, brown eyes, "
    "wearing a charcoal jacket and striped shirt."
)

CHAR_NO_LORA_TEXT = (
    "aoi_trigger, Aoi with short navy hair and hazel eyes, wearing a cream sweater."
)


class SlotComposerLogicTests(unittest.TestCase):
    def test_role_presets_contains_all_16_required_roles(self):
        expected = {
            "girl", "left_girl", "right_girl", "center_girl", "front_girl", "back_girl", "girl_1", "girl_2",
            "man", "left_man", "right_man", "center_man", "front_man", "back_man", "man_1", "man_2",
        }
        self.assertEqual({p.key for p in ROLE_PRESETS}, expected)
        self.assertEqual(len(ROLE_PRESETS), 16)

    def test_detect_initial_slots_configurations(self):
        # 1女1男
        s_1f1m = detect_initial_slots("A girl waves at a man across the crosswalk.")
        self.assertEqual([s.role for s in s_1f1m], ["girl", "man"])

        # 2女1男（位置指定）
        s_2f1m = detect_initial_slots(POSE_2F1M)
        self.assertEqual([s.role for s in s_2f1m], ["left_girl", "right_girl", "center_man"])

        # 1女2男
        s_1f2m = detect_initial_slots("The foreground girl speaks to the left man and the background man.")
        self.assertEqual([s.role for s in s_1f2m], ["front_girl", "left_man", "back_man"])

        # 2女2男
        s_2f2m = detect_initial_slots("The left girl talks with the left man while the right girl greets the right man.")
        self.assertEqual([s.role for s in s_2f2m], ["left_girl", "left_man", "right_girl", "right_man"])

        # 複数指定（two girls / two men / 2girls / 2boys）
        s_plural_words = detect_initial_slots("Two girls and two men stand in a sunlit courtyard.")
        self.assertEqual([s.role for s in s_plural_words], ["girl_1", "girl_2", "man_1", "man_2"])
        s_plural_tags = detect_initial_slots("2girls, 2boys, smiling, outdoor, park")
        self.assertEqual([s.role for s in s_plural_tags], ["girl_1", "girl_2", "man_1", "man_2"])

        # 位置指定が人数分ある場合は重複生成しない
        s_pos_and_plural = detect_initial_slots("Two girls stand together: the left girl smiles and the right girl waves.")
        self.assertEqual([s.role for s in s_pos_and_plural], ["left_girl", "right_girl"])

        # 所有格（girl's / man's）を誤カウントしない
        s_possessive = detect_initial_slots("A girl holds a man's umbrella in the rain.")
        self.assertEqual([s.role for s in s_possessive], ["girl"])

        # 人物語が1つもない場合は女性1枠へフォールバック
        s_fallback = detect_initial_slots("An empty wooden bench inside a quiet autumn park at sunset.")
        self.assertEqual([s.role for s in s_fallback], ["girl"])

        # LoRA名に girl/man が入っていても誤検出しない
        s_lora_safe = detect_initial_slots("<lora:superman_style:1>, an empty sunlit room with a sofa.")
        self.assertEqual([s.role for s in s_lora_safe], ["girl"])

    def test_prefix_prepend_lora_dedup_and_verbatim_pose(self):
        slots = [
            make_pose_slot("left_girl", char_text=GIRL_A_TEXT),
            make_pose_slot("right_girl", char_text=GIRL_B_TEXT),
            make_pose_slot("center_man", char_text=MAN_A_TEXT),
        ]
        res = compose_prefix_prompt(POSE_WITH_LORA_2F1M, slots)
        self.assertEqual(res.assigned_count, 3)
        self.assertEqual(res.total_slots, 3)
        self.assertEqual(
            res.merged_loras,
            (
                "<lora:cafe_style:0.6>",
                "<lora:series_v1:1>",
                "<lora:hana_v2:0.8>",
                "<lora:mio_v1:0.75>",
                "<lora:ren_v1:1>",
            ),
        )
        # 統合 LoRA が最先頭、その直後にキャラ定義、その直後に元ポーズ本文が一字一句そのまま続く
        self.assertTrue(res.text.startswith(
            "<lora:cafe_style:0.6>, <lora:series_v1:1>, <lora:hana_v2:0.8>, "
            "<lora:mio_v1:0.75>, <lora:ren_v1:1>, "
            "The left girl is "
        ))
        self.assertTrue(res.text.endswith(POSE_2F1M))
        self.assertTrue(res.text_without_lora.endswith(POSE_2F1M))
        self.assertIn("The left girl is hana_trigger,", res.text_without_lora)
        self.assertIn(". The right girl is mio_trigger,", res.text_without_lora)
        self.assertIn(". The center man is ren_trigger,", res.text_without_lora)
        # 本文・キャラ定義内に <lora:...> が残らない
        after_header = res.text.split("The left girl is ", 1)[1]
        self.assertNotIn("<lora:", after_header)
        self.assertNotIn("<lora:", res.text_without_lora)

    def test_unassigned_omitted_and_appearance_only_mode(self):
        # 一部未割当 → 未割当枠は何も出力されない
        partial_slots = [
            make_pose_slot("left_girl", char_text=GIRL_A_TEXT),
            make_pose_slot("right_girl"),  # 未割当
            make_pose_slot("center_man"),  # 未割当
        ]
        partial = compose_prefix_prompt(POSE_2F1M, partial_slots)
        self.assertEqual(partial.assigned_count, 1)
        self.assertEqual(partial.total_slots, 3)
        self.assertIn("The left girl is ", partial.text_without_lora)
        self.assertNotIn("The right girl is", partial.text_without_lora)
        self.assertNotIn("The center man is", partial.text_without_lora)
        self.assertTrue(partial.text_without_lora.endswith(POSE_2F1M))

        # 割当0件 → ポーズ本文のみ
        empty_res = compose_prefix_prompt(POSE_WITH_LORA_2F1M, [make_pose_slot("girl")])
        self.assertEqual(empty_res.assigned_count, 0)
        self.assertEqual(empty_res.text_without_lora, POSE_2F1M)
        self.assertEqual(empty_res.merged_loras, ("<lora:cafe_style:0.6>",))

        # appearance_only=True → 衣装節のみ除去して外見＋トリガー語を残す
        cleaned, loras = prepare_character_text(GIRL_A_TEXT, appearance_only=True)
        self.assertEqual(loras, ["<lora:series_v1:1>", "<lora:hana_v2:0.8>"])
        self.assertNotIn("cardigan outfit", cleaned)
        self.assertNotIn("wearing", cleaned)
        self.assertIn("long brown hair, warm green eyes", cleaned)

        appear_res = compose_prefix_prompt(
            POSE_2F1M,
            [make_pose_slot("girl", char_text=GIRL_A_TEXT, appearance_only=True)],
        )
        self.assertIn("The girl is hana_trigger, Hana with long brown hair, warm green eyes.", appear_res.text_without_lora)
        self.assertNotIn("wearing", appear_res.text_without_lora)

        # アングル・表情適用後に文頭キャラ定義＋LoRAが前へ連結される順序
        mod_res = apply_modifiers(POSE_2F1M, angle="low_angle", expression="gentle_smile")
        composed_mod = compose_prefix_prompt(mod_res.text, [make_pose_slot("left_girl", char_text=GIRL_A_TEXT)])
        self.assertTrue(composed_mod.text.startswith("<lora:series_v1:1>, <lora:hana_v2:0.8>, The left girl is "))
        self.assertIn("Low-angle view looking up", composed_mod.text_without_lora)


class PinnedComposeDockGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _make_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_pinned_compose_"))
        lib = app_dir / "library" / "wildcards"
        thumbs = app_dir / "library" / "thumbnails"
        lora = app_dir / "lora"
        pose_dir = lib / "Position_anima_nat"
        char_dir = lib / "Char1"
        pose_dir.mkdir(parents=True)
        char_dir.mkdir(parents=True)
        (thumbs / "Char1").mkdir(parents=True)
        (thumbs / "Position_anima_nat").mkdir(parents=True)
        lora.mkdir(parents=True)
        for name in ("cafe_style.safetensors", "series_v1.safetensors", "hana_v2.safetensors", "mio_v1.safetensors", "ren_v1.safetensors"):
            (lora / name).write_bytes(b"")

        (pose_dir / "cafe_pose.txt").write_text(POSE_WITH_LORA_2F1M, encoding="utf-8")
        (pose_dir / "library_pose.txt").write_text(POSE_NO_LORA_1F, encoding="utf-8")
        (char_dir / "hana_nat.txt").write_text(GIRL_A_TEXT, encoding="utf-8")
        (char_dir / "mio_nat.txt").write_text(GIRL_B_TEXT, encoding="utf-8")
        (char_dir / "ren_nat.txt").write_text(MAN_A_TEXT, encoding="utf-8")
        (char_dir / "aoi_no_lora.txt").write_text(CHAR_NO_LORA_TEXT, encoding="utf-8")
        (char_dir / "lost_char.txt").write_text(
            "<lora:missing_lora_xyz:1>, ghost, a girl with silver hair.",
            encoding="utf-8",
        )

        # 小サムネイル画像を1枚用意してサムネ表示経路も検証
        img = Image.new("RGB", (60, 80), (100, 140, 210))
        img.save(thumbs / "Char1" / "hana_nat.preview.webp", "WEBP")
        img.save(thumbs / "Position_anima_nat" / "cafe_pose.preview.webp", "WEBP")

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
        window._apply_lora_lost_ready({"missing_lora_xyz"})
        window.filter_timer.stop()
        window.apply_filters()
        window.show()
        self.app.processEvents()
        return window, {e.stem: e for e in entries}, pose_dir, char_dir

    def _select_entry(self, window: MainWindow, entry: WildcardEntry):
        row = window.list_model.row_by_path[entry.rel_path]
        idx = window.list_model.index(row, 0)
        window.card_view.selectionModel().setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect)
        window.current_entry = entry
        loaded = window.repo.load_entry_content(Path(entry.abs_path))
        window._content_load_cache[entry.abs_path] = loaded
        window._show_entry(entry)
        self.app.processEvents()
        return idx

    def test_pin_persist_quick_assign_copy_and_unpin(self):
        window, by_stem, pose_dir, char_dir = self._make_window()
        pose_file = pose_dir / "cafe_pose.txt"
        char_file = char_dir / "hana_nat.txt"
        orig_pose_disk = pose_file.read_text(encoding="utf-8")
        orig_char_disk = char_file.read_text(encoding="utf-8")

        # 初期状態: 合成ドック非表示
        self.assertTrue(window.compose_dock.isHidden())

        # ポーズ固定 → 3枠（左の女性 / 右の女性 / 中央の男性）が生成される
        self._select_entry(window, by_stem["cafe_pose"])
        self.assertTrue(window.pin_pose_button.isEnabled())
        window.pin_current_entry_for_compose()
        self.app.processEvents()
        self.assertFalse(window.compose_dock.isHidden())
        self.assertEqual([s.role for s in window._compose_slots], ["left_girl", "right_girl", "center_man"])
        self.assertEqual(window._compose_active_index, 0)

        # 別フォルダ検索・別カード選択をしてもドックは維持される
        window.search_edit.setText("hana")
        window.apply_filters()
        self._select_entry(window, by_stem["hana_nat"])
        self.assertFalse(window.compose_dock.isHidden())
        self.assertEqual(window._pinned_pose_entry.stem, "cafe_pose")
        window.search_edit.clear()
        window.apply_filters()

        # 連続セットON → クリックで枠0→枠1へ自動遷移＆サムネ表示
        window.compose_quick_assign_check.setChecked(True)
        # 固定ポーズ自身をクリックしても誤セットされない
        idx_pose = window.list_model.index(window.list_model.row_by_path[by_stem["cafe_pose"].rel_path], 0)
        window._on_card_clicked_for_compose(idx_pose)
        self.assertEqual(window._compose_slots[0].char_label, "")

        idx_hana = window.list_model.index(window.list_model.row_by_path[by_stem["hana_nat"].rel_path], 0)
        window._on_card_clicked_for_compose(idx_hana)
        self.assertEqual(window._compose_slots[0].char_label, "hana_nat")
        self.assertEqual(window._compose_active_index, 1)
        # hana_nat はサムネイル画像付き
        self.assertFalse(window._compose_slot_widgets[0]["thumb"].pixmap().isNull())

        idx_mio = window.list_model.index(window.list_model.row_by_path[by_stem["mio_nat"].rel_path], 0)
        window._on_card_clicked_for_compose(idx_mio)
        self.assertEqual(window._compose_slots[1].char_label, "mio_nat")
        self.assertEqual(window._compose_active_index, 2)

        # 右クリックメニュー「合成スロットにセット」で枠2へ ren_nat を割当
        idx_ren = self._select_entry(window, by_stem["ren_nat"])
        rect_ren = window.card_view.visualRect(idx_ren)

        class _CapturingMenu(QMenu):
            def exec(self, *_args, **_kwargs):
                for action in self.actions():
                    sub = action.menu()
                    if sub is not None and action.text() == "キャラ合成の枠にセット":
                        for sa in sub.actions():
                            if sa.text().startswith("3. "):
                                sa.trigger()
                                return sa
                return None

        with patch("wildcard_deck.main_window.QMenu", _CapturingMenu):
            window._show_card_context_menu(rect_ren.center() if rect_ren.isValid() else QPoint(10, 10))
        self.assertEqual(window._compose_slots[2].char_label, "ren_nat")

        # 合成コピー（LoRAあり / LoRAなし）
        self.assertEqual(window.compose_copy_with_lora_button.text(), "LoRAありで合成コピー")
        self.assertFalse(window.compose_copy_without_lora_button.isHidden())
        missing = window.copy_composed_prompt(True)
        self.assertEqual(missing, [])
        clip_with = QApplication.clipboard().text()
        self.assertTrue(clip_with.startswith(
            "<lora:cafe_style:0.6>, <lora:series_v1:1>, <lora:hana_v2:0.8>, "
            "<lora:mio_v1:0.75>, <lora:ren_v1:1>, The left girl is "
        ))
        self.assertTrue(clip_with.endswith(POSE_2F1M))
        self.assertEqual(clip_with.count("<lora:series_v1"), 1)

        window.copy_composed_prompt(False)
        clip_without = QApplication.clipboard().text()
        self.assertNotIn("<lora:", clip_without)
        self.assertTrue(clip_without.endswith(POSE_2F1M))

        # 元ファイル・元エディタは一切改変されていない
        self.assertEqual(pose_file.read_text(encoding="utf-8"), orig_pose_disk)
        self.assertEqual(char_file.read_text(encoding="utf-8"), orig_char_disk)
        self.assertEqual(window.editor.toPlainText(), MAN_A_TEXT)

        # 解除で通常モードへ復帰
        window.unpin_compose_pose()
        self.assertTrue(window.compose_dock.isHidden())
        self.assertFalse(window.pin_pose_button.isHidden())
        self.assertIsNone(window._pinned_pose_entry)
        self.assertEqual(window._compose_slots, [])

    def test_double_click_assigns_character_and_hides_lower_pin_button(self):
        window, by_stem, _, _ = self._make_window()
        self._select_entry(window, by_stem["cafe_pose"])
        self.assertFalse(window.pin_pose_button.isHidden())

        # 合成モード中は下の「このポーズでキャラ合成」ボタンを非表示にする
        window.pin_current_entry_for_compose()
        self.assertTrue(window.pin_pose_button.isHidden())
        self.assertFalse(window.compose_quick_assign_check.isChecked())

        # 固定ポーズ自身のダブルクリックでは誤セットしない
        idx_pose = window.list_model.index(window.list_model.row_by_path[by_stem["cafe_pose"].rel_path], 0)
        window._on_card_double_clicked(idx_pose)
        self.assertEqual(window._compose_slots[0].char_label, "")

        # 通常ダブルクリックで枠0→枠1へ順番にセットされる
        idx_hana = window.list_model.index(window.list_model.row_by_path[by_stem["hana_nat"].rel_path], 0)
        window._on_card_double_clicked(idx_hana)
        self.assertEqual(window._compose_slots[0].char_label, "hana_nat")
        self.assertEqual(window._compose_active_index, 1)

        idx_mio = window.list_model.index(window.list_model.row_by_path[by_stem["mio_nat"].rel_path], 0)
        window._on_card_double_clicked(idx_mio)
        self.assertEqual(window._compose_slots[1].char_label, "mio_nat")
        self.assertEqual(window._compose_active_index, 2)

        # 一覧クリック自動セットが ON のときはダブルクリックで二重セットしない
        window.compose_quick_assign_check.setChecked(True)
        idx_ren = window.list_model.index(window.list_model.row_by_path[by_stem["ren_nat"].rel_path], 0)
        window._on_card_clicked_for_compose(idx_ren)
        self.assertEqual(window._compose_slots[2].char_label, "ren_nat")
        # 次の枠(0)に同じカードが重複セットされないこと
        window._on_card_double_clicked(idx_ren)
        self.assertEqual(window._compose_slots[0].char_label, "hana_nat")

        # 終了で下のボタンが再表示される
        window.unpin_compose_pose()
        self.assertFalse(window.pin_pose_button.isHidden())

    def test_role_change_add_remove_random_visible_and_replace_pose(self):
        window, by_stem, _, _ = self._make_window()

        # LoRAなしポーズ＋LoRAなしキャラ → 「合成プロンプトをコピー」1ボタン表示
        self._select_entry(window, by_stem["library_pose"])
        window.pin_current_entry_for_compose()
        self.assertEqual([s.role for s in window._compose_slots], ["girl"])
        self._select_entry(window, by_stem["aoi_no_lora"])
        window.assign_current_entry_to_active_slot()
        self.assertEqual(window.compose_copy_with_lora_button.text(), "合成プロンプトをコピー")
        self.assertTrue(window.compose_copy_without_lora_button.isHidden())

        # 役割切替
        role_combo = window._compose_slot_widgets[0]["role_combo"]
        role_combo.setCurrentIndex(role_combo.findData("center_girl"))
        self.assertEqual(window._compose_slots[0].role, "center_girl")
        self.assertIn("The center girl is aoi_trigger,", window.compose_preview_edit.toPlainText())

        # + 女性枠 / + 男性枠
        window.add_compose_slot("girl")
        window.add_compose_slot("man")
        self.assertEqual(len(window._compose_slots), 3)

        # ✕ 解除: 割当ありなら空に、空のときにもう一度押すと枠削除
        window._clear_or_remove_compose_slot(0)
        self.assertEqual(window._compose_slots[0].char_label, "")
        self.assertEqual(len(window._compose_slots), 3)
        window._clear_or_remove_compose_slot(0)
        self.assertEqual(len(window._compose_slots), 2)

        # 表示中一覧からランダム: 固定ポーズ自身と LOST カードは除外・重複なし
        window.search_edit.clear()
        window.apply_filters()
        picked_count = window.randomize_compose_slots_from_visible()
        self.assertEqual(picked_count, 2)
        paths = [s.char_abs_path for s in window._compose_slots]
        self.assertEqual(len(set(paths)), 2)
        self.assertNotIn(by_stem["library_pose"].abs_path, paths)
        self.assertNotIn(by_stem["lost_char"].abs_path, paths)

        # ポーズ差替: 割当済みキャラを維持したまま固定ポーズだけ差し替わる
        saved_labels = [s.char_label for s in window._compose_slots]
        self._select_entry(window, by_stem["cafe_pose"])
        window.replace_pinned_pose_with_current()
        self.assertEqual(window._pinned_pose_entry.stem, "cafe_pose")
        self.assertEqual([s.char_label for s in window._compose_slots], saved_labels)
        self.assertTrue(window.compose_preview_edit.toPlainText().endswith(POSE_2F1M))

    def test_folder_switch_is_immediate_and_caches_stats_and_gallery_index(self):
        window, by_stem, _, _ = self._make_window()
        window.settings.sort_key = "created"
        window.settings.sort_order = "desc"
        window._invalidate_entry_stat_cache()

        # _folder_index にダミーキャッシュを入れてフォルダ切替で消えないことを確認
        window.list_model._folder_index["Char1"] = {"hana_nat": []}
        window.current_folder_prefix = "Char1"
        window.folder_tree.setCurrentItem(None)
        # フォルダ切替はデバウンスタイマーを待たず同期反映される
        with patch.object(window, "schedule_apply_filters") as mock_sched:
            window._select_folder_in_tree("Char1") if hasattr(window, "_select_folder_in_tree") else window._on_folder_changed()
            mock_sched.assert_not_called()
        self.assertFalse(window.filter_timer.isActive())
        self.assertIn("Char1", window.list_model._folder_index)

        # force_reload_all (F5) ではクリアされる
        window.list_model.force_reload_all()
        self.assertNotIn("Char1", window.list_model._folder_index)

        # 作成日ソート2回目は os.scandir / os.stat を再実行しない
        char_entries = [e for e in window.entries if e.folder == "Char1"]
        window._invalidate_entry_stat_cache()
        first_sorted = window._sort_entries(char_entries)
        self.assertEqual(len(first_sorted), len(char_entries))
        with patch("wildcard_deck.main_window.os.scandir", side_effect=AssertionError("should be cached")), \
             patch("wildcard_deck.main_window.os.stat", side_effect=AssertionError("should be cached")):
            second_sorted = window._sort_entries(char_entries)
        self.assertEqual([e.abs_path for e in first_sorted], [e.abs_path for e in second_sorted])


if __name__ == "__main__":
    unittest.main()
