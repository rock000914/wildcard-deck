"""自然文アングル・表情変更モジュール（prompt_modifier.py）と右パネルUIの回帰テスト。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from wildcard_deck import i18n
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings
from wildcard_deck.prompt_modifier import (
    ORAL_GUARD_WARNING,
    apply_modifiers,
    is_natural_sentence_line,
)
from wildcard_deck.repository import WildcardRepository


AFTERSEX_SAMPLE = (
    "High-angle view looking down diagonally at a single bed with a wooden headboard in a bedroom after sex, "
    "where a completely nude girl lies on her back across the left and center of the sheets while a completely "
    "nude fat man sits on the right edge of the same bed in the upper right. "
    "Resting her head back on a pillow near the headboard with closed eyes, flushed cheeks, and an open "
    "exhausted smile, the girl sprawls limp with her arms resting at her sides."
)

THIGH_SEX_SAMPLE = (
    "Front view at sitting height, cropped at the girl's thighs, with the girl centered facing the camera "
    "and a man seated directly behind her. She sits back against him with flushed cheeks and her mouth open "
    "in a moan, her sweater pushed up over her exposed navel. His hands slide under her sweater from behind."
)

AGAINST_GLASS_SAMPLE = (
    "Viewed from outside through a transparent glass shower wall, a completely nude girl is pressed forward "
    "against the glass inside a tiled bathroom while a nude man has sex with her from behind. "
    "Her bare breasts are pressed flat against the clear glass pane, her palms raised flat against the glass."
)

NO_ANGLE_SENTENCE = (
    "In a warm sunlit bedroom, a girl sits on the edge of the bed leaning slightly forward while she "
    "holds a pillow close against her chest and gazes calmly toward the viewer."
)

GOBLIN_MULTI_PERSON_SAMPLE = (
    "Viewed from the front at eye level in a dim stone chamber, a goblin stands behind a girl with a "
    "snarling expression while gripping her shoulders. She kneels in the center with a strained defeated "
    "expression as she looks toward the viewer."
)

ORAL_DEEPTHROAT_SAMPLE = (
    "From a first-person POV looking down, a girl deepthroats a man's penis with her mouth stretched around "
    "the shaft at the bottom center of the frame. Her half-closed eyes look up at the viewer with sweat on "
    "her flushed face and a strand of saliva hanging from her lips."
)

ORAL_FELLATIO_SAMPLE = (
    "Front view at eye level in a warm bedroom, a girl performs fellatio on a man kneeling before her, "
    "her mouth open and lips wrapped around the shaft. Her eyes look up toward the viewer with a false smile."
)


class PromptModifierCoreTests(unittest.TestCase):
    def test_natural_sentence_detection_positives(self):
        self.assertTrue(is_natural_sentence_line(AFTERSEX_SAMPLE))
        self.assertTrue(is_natural_sentence_line(THIGH_SEX_SAMPLE))
        self.assertTrue(is_natural_sentence_line(AGAINST_GLASS_SAMPLE))
        self.assertTrue(is_natural_sentence_line(NO_ANGLE_SENTENCE))
        # ピリオド省略の1文
        no_period = (
            "a young girl is sitting on a wooden chair in the quiet classroom while "
            "she holds a book tightly against her chest and looks at the viewer"
        )
        self.assertTrue(is_natural_sentence_line(no_period))
        # 行頭 <lora:...> 付き自然文
        with_lora = f"<lora:test_style_v1.0:0.8>, {NO_ANGLE_SENTENCE}"
        res = apply_modifiers(with_lora, angle="low_angle", expression="shy_blush")
        self.assertEqual(res.applied_lines, 1)
        self.assertTrue(res.text.startswith("<lora:test_style_v1.0:0.8>, Low-angle view looking up,"))

    def test_natural_sentence_detection_negatives(self):
        tag_cases = [
            "<lora:foo:0.8>trigger, 1girl, solo, standing, looking at viewer",
            "1girl, solo, from front, standing, blue eyes, brown hair",
            "1girl, solo, from behind, looking back, school uniform, skirt",
            "1girl, solo, bocchi the rock!, looking at the viewer, holding a guitar, sitting on a chair",
            "1girl, standing, on back, with wings, in the bedroom.",
            "1girl, solo, smile BREAK white dress, outdoor, sunlight, trees",
            "女の子がベッドの上に座ってこちらを見ている自然文のテストです。",
            "masterpiece, best quality, 1girl, https://example.com/test, v1.2, __character__",
        ]
        for line in tag_cases:
            with self.subTest(line=line):
                self.assertFalse(is_natural_sentence_line(line))
                res = apply_modifiers(line, angle="low_angle", expression="angry")
                self.assertEqual(res.text, line)
                self.assertEqual(res.applied_lines, 0)
                self.assertEqual(res.skipped_non_natural, 1)

    def test_mixed_multiline_preserves_tag_and_blank_lines(self):
        tag_line = "<lora:char:0.8>1girl, solo, standing, looking at viewer"
        text = f"{tag_line}\r\n\r\n{NO_ANGLE_SENTENCE}\r\n"
        res = apply_modifiers(text, angle="top_down", expression="gentle_smile")
        self.assertEqual(res.total_nonempty_lines, 2)
        self.assertEqual(res.applied_lines, 1)
        self.assertEqual(res.skipped_non_natural, 1)
        lines = res.text.splitlines(keepends=True)
        self.assertEqual(lines[0], f"{tag_line}\r\n")
        self.assertEqual(lines[1], "\r\n")
        self.assertTrue(lines[2].startswith("Top-down overhead view looking straight down, "))
        self.assertTrue(lines[2].endswith("\r\n"))

    def test_angle_and_expression_transforms(self):
        # aftersexbreakv2_01: アングルのみ
        r1 = apply_modifiers(AFTERSEX_SAMPLE, angle="low_angle")
        self.assertTrue(r1.text.startswith("Low-angle view looking up at a single bed"))
        self.assertIn("with closed eyes, flushed cheeks, and an open exhausted smile", r1.text)

        # aftersexbreakv2_01: 表情のみ
        r2 = apply_modifiers(AFTERSEX_SAMPLE, expression="shy_blush")
        self.assertTrue(r2.text.startswith("High-angle view looking down diagonally at a single bed"))
        self.assertIn("with deeply flushed cheeks, shy averted eyes, and slightly parted lips, the girl sprawls", r2.text)

        # aftersexbreakv2_01: 両方
        r3 = apply_modifiers(AFTERSEX_SAMPLE, angle="from_behind", expression="teary")
        self.assertTrue(r3.text.startswith("Rear view from behind at a single bed"))
        self.assertIn("with teary shimmering eyes, trembling brows, and a crying expression", r3.text)

        # thigh_sex
        r4 = apply_modifiers(THIGH_SEX_SAMPLE, angle="side", expression="dazed_ecstasy")
        self.assertTrue(r4.text.startswith("Side profile view from the side, cropped at the girl's thighs"))
        self.assertIn("with heavy-lidded dazed eyes, heavily flushed cheeks, and a melted ecstatic expression", r4.text)

        # against-glass
        r5 = apply_modifiers(AGAINST_GLASS_SAMPLE, angle="dutch_angle", expression="surprised")
        self.assertTrue(r5.text.startswith("Dynamic Dutch angle view with a tilted camera through a transparent glass shower wall"))
        self.assertIn("with wide surprised eyes, raised brows, and a startled parted mouth", r5.text)

        # 視点句なし文
        r6 = apply_modifiers(NO_ANGLE_SENTENCE, angle="three_quarter", expression="gentle_smile")
        self.assertTrue(r6.text.startswith("Three-quarter angle view from the side-front, in a warm sunlit bedroom"))
        self.assertIn("with a gentle closed-mouth smile and soft eyes", r6.text)

    def test_multi_person_preserves_male_or_goblin_expression(self):
        res = apply_modifiers(GOBLIN_MULTI_PERSON_SAMPLE, expression="seductive")
        self.assertIn("a goblin stands behind a girl with a snarling expression", res.text)
        self.assertIn("half-lidded seductive eyes, a faint smirk, and a teasing gaze", res.text)
        self.assertNotIn("strained defeated expression", res.text)

    def test_oral_act_guard_uses_eyes_only_and_warns(self):
        r1 = apply_modifiers(ORAL_DEEPTHROAT_SAMPLE, expression="gentle_smile")
        self.assertIn(ORAL_GUARD_WARNING, r1.warnings)
        self.assertIn("soft gentle eyes and flushed cheeks", r1.text)
        self.assertNotIn("closed-mouth smile", r1.text)
        self.assertIn("deepthroats", r1.text)

        r2 = apply_modifiers(ORAL_FELLATIO_SAMPLE, expression="angry")
        self.assertIn(ORAL_GUARD_WARNING, r2.warnings)
        self.assertIn("sharp glaring eyes and knitted brows", r2.text)
        self.assertNotIn("angry scowl", r2.text)

        r3 = apply_modifiers(ORAL_FELLATIO_SAMPLE, expression="ahegao")
        self.assertIn(ORAL_GUARD_WARNING, r3.warnings)
        self.assertIn("rolled-up tearful eyes and heavily flushed cheeks", r3.text)
        self.assertNotIn("open gasping mouth", r3.text)

    def test_preserves_wildcard_syntax_and_lora_tags(self):
        text = (
            "<lora:my_lora_v2:0.7>, Viewed from the front at eye level, "
            "__character__ wears a {red|blue} dress while she stands in a bright room and smiles softly at the camera."
        )
        res = apply_modifiers(text, angle="low_angle", expression="shy_blush")
        self.assertTrue(res.text.startswith("<lora:my_lora_v2:0.7>, "))
        self.assertIn("__character__", res.text)
        self.assertIn("{red|blue}", res.text)
        self.assertIn("Low-angle view looking up,", res.text)


class PromptModifierGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _make_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_modifier_gui_"))
        lib = app_dir / "library" / "wildcards"
        thumbs = app_dir / "library" / "thumbnails"
        lora = app_dir / "lora"
        lib.mkdir(parents=True)
        thumbs.mkdir(parents=True)
        lora.mkdir(parents=True)
        (lora / "style_a.safetensors").write_bytes(b"")

        self.nat_path = lib / "nat_card.txt"
        self.nat_path.write_text(AFTERSEX_SAMPLE, encoding="utf-8")
        self.nat_lora_path = lib / "nat_lora.txt"
        self.nat_lora_path.write_text(f"<lora:style_a:0.8>, {NO_ANGLE_SENTENCE}", encoding="utf-8")
        self.tag_path = lib / "tag_card.txt"
        self.tag_path.write_text("1girl, solo, standing, looking at viewer, white dress", encoding="utf-8")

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
        window.current_entry = entry
        loaded = window.repo.load_entry_content(Path(entry.abs_path))
        window._content_load_cache[entry.abs_path] = loaded
        window._show_entry(entry)
        self.app.processEvents()

    def test_gui_modifier_never_alters_editor_or_file_and_copies_modified(self):
        window, by_stem = self._make_window()
        nat_entry = by_stem["nat_card"]
        self._select_entry(window, nat_entry)

        # 初期状態は両方 original でプレビュー非表示
        self.assertTrue(window.modifier_preview_container.isHidden())
        self.assertFalse(window.angle_reset_button.isEnabled())
        self.assertFalse(window.expression_reset_button.isEnabled())

        # アングル・表情を変更
        window.angle_combo.setCurrentIndex(window.angle_combo.findData("low_angle"))
        window.expression_combo.setCurrentIndex(window.expression_combo.findData("shy_blush"))
        self.app.processEvents()

        self.assertFalse(window.modifier_preview_container.isHidden())
        self.assertTrue(window.angle_reset_button.isEnabled())
        self.assertTrue(window.expression_reset_button.isEnabled())
        # エディタとファイルは完全不変
        self.assertEqual(window.editor.toPlainText(), AFTERSEX_SAMPLE)
        self.assertEqual(self.nat_path.read_text(encoding="utf-8"), AFTERSEX_SAMPLE)

        # コピー出力は変換後テキスト
        window.copy_all_text(True)
        clip = QApplication.clipboard().text()
        self.assertTrue(clip.startswith("Low-angle view looking up at a single bed"))
        self.assertIn("deeply flushed cheeks, shy averted eyes, and slightly parted lips", clip)

        # LoRAあり自然文カードでも LoRAあり／LoRAなし両方で変換が適用される
        self._select_entry(window, by_stem["nat_lora"])
        window.copy_all_text(True)
        clip_with = QApplication.clipboard().text()
        self.assertTrue(clip_with.startswith("<lora:style_a:0.8>, Low-angle view looking up,"))
        window.copy_all_text(False)
        clip_without = QApplication.clipboard().text()
        self.assertNotIn("<lora:", clip_without)
        self.assertTrue(clip_without.startswith("Low-angle view looking up,"))

        # タグ形式カードへ切り替えても選択は維持し、適用対象外を表示して無変更コピー
        self._select_entry(window, by_stem["tag_card"])
        self.assertEqual(window.angle_combo.currentData(), "low_angle")
        self.assertEqual(window.expression_combo.currentData(), "shy_blush")
        self.assertIn("タグ形式のため適用対象外", window.modifier_status_label.text())
        window.copy_all_text(True)
        self.assertEqual(
            QApplication.clipboard().text(),
            "1girl, solo, standing, looking at viewer, white dress",
        )

        # ランダム・戻すボタン
        window._randomize_angle()
        self.assertNotEqual(window.angle_combo.currentData(), "original")
        window.angle_reset_button.click()
        window.expression_reset_button.click()
        self.app.processEvents()
        self.assertEqual(window.angle_combo.currentData(), "original")
        self.assertEqual(window.expression_combo.currentData(), "original")
        self.assertTrue(window.modifier_preview_container.isHidden())

        # 両方 original で完全一致コピー
        self._select_entry(window, nat_entry)
        window.copy_all_text(True)
        self.assertEqual(QApplication.clipboard().text(), AFTERSEX_SAMPLE)


if __name__ == "__main__":
    unittest.main()
