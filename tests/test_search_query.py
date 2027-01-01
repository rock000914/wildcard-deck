"""`&` 検索および検索オプション（SearchOptions）のユニット＆GUIオフスクリーンテスト。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu

from wildcard_deck import i18n
from wildcard_deck.config import SettingsStore, UIStateStore
from wildcard_deck.main_window import MainWindow
from wildcard_deck.models import AppSettings, WildcardEntry
from wildcard_deck.new_wildcard_dialog import UnmadeLoraGridWidget
from wildcard_deck.repository import WildcardRepository
from wildcard_deck.search_query import (
    SearchOptions,
    compile_search_query,
    compile_simple_text_query,
    extract_body_search_text,
)


def _make_entry(
    rel_path: str,
    *,
    content: str = "",
    first_line: str = "",
    custom_tags: list[str] | None = None,
    lora_names: list[str] | None = None,
    has_thumbnail: bool = False,
    is_favorite: bool = False,
    search_text: str | None = None,
) -> WildcardEntry:
    folder = Path(rel_path).parent.as_posix()
    if folder == ".":
        folder = ""
    name = Path(rel_path).name
    stem = Path(rel_path).stem
    tags = list(custom_tags or [])
    loras = list(lora_names or [])
    if search_text is None:
        search_text = " ".join(
            [
                rel_path.lower(),
                content.lower(),
                " ".join(tags).lower(),
                " ".join(loras).lower(),
            ]
        )
    return WildcardEntry(
        rel_path=rel_path,
        abs_path=f"/tmp/{rel_path}",
        folder=folder,
        name=name,
        stem=stem,
        content=content,
        first_line=first_line or content,
        line_count=1 if (first_line or content) else 0,
        custom_tags=tags,
        lora_names=loras,
        has_thumbnail=has_thumbnail,
        is_favorite=is_favorite,
        search_text=search_text,
    )


class SearchQueryUnitTests(unittest.TestCase):
    def setUp(self):
        self.alice = _make_entry(
            "Char1/alice.txt",
            content="alice, blue eyes, t-shirt, cat ears, dress",
            custom_tags=["黒髪", "制服"],
            lora_names=["alice_v1", "shared_style"],
            has_thumbnail=True,
            is_favorite=True,
        )
        self.bob = _make_entry(
            "Char1/bob.txt",
            content="bob, green eyes, v1-0 jacket, catch ball, skirt, and hat",
            custom_tags=["私服"],
            lora_names=["bob_v1"],
            has_thumbnail=False,
            is_favorite=False,
        )
        self.nat = _make_entry(
            "Pose/park.txt",
            content="The young woman stands peacefully in the sunlit park while holding a flower bouquet with both hands.",
            custom_tags=["屋外"],
            lora_names=[],
            has_thumbnail=True,
            is_favorite=False,
        )
        # サマリー読込相当（content="" で search_text のみ保持）
        self.summary_only = _make_entry(
            "Char2/maya.txt",
            content="",
            first_line="maya, silver hair, kimono",
            custom_tags=["和服"],
            lora_names=["maya_lora"],
            has_thumbnail=False,
            search_text="char2/maya.txt maya, silver hair, kimono 和服 maya_lora",
        )

    def _matches(self, query: str, entry: WildcardEntry, opts: SearchOptions | None = None, *, is_nat: bool = False) -> bool:
        compiled = compile_search_query(query, opts)
        return compiled.matches(
            entry,
            entry.search_text,
            is_favorite=entry.is_favorite,
            is_natural_fn=lambda: is_nat,
        )

    def test_and_operators_half_full_double_and_no_spaces(self):
        for q in ("alice & dress", "alice&dress", "alice && dress", "alice ＆ dress", "alice dress", "alice　dress", "alice AND dress"):
            self.assertTrue(self._matches(q, self.alice), msg=q)
            self.assertFalse(self._matches(q, self.bob), msg=q)
        self.assertTrue(self._matches("黒髪＆制服", self.alice))
        self.assertFalse(self._matches("黒髪＆制服", self.bob))

    def test_or_operator_precedence_and_parentheses(self):
        self.assertTrue(self._matches("alice & (dress | suit)", self.alice))
        self.assertFalse(self._matches("alice & (jacket | suit)", self.alice))
        self.assertTrue(self._matches("alice & dress | bob & jacket", self.alice))
        self.assertTrue(self._matches("alice & dress | bob & jacket", self.bob))
        self.assertTrue(self._matches("dress｜skirt", self.bob))
        self.assertTrue(self._matches("dress OR skirt", self.bob))
        # 小文字の and / or は通常語として照合
        self.assertTrue(self._matches("and", self.bob))
        self.assertFalse(self._matches("and", self.alice))
        # 括弧不整合でも例外を出さない
        self.assertTrue(self._matches("(alice & dress", self.alice))
        self.assertTrue(self._matches("alice & dress)", self.alice))

    def test_negation_and_internal_hyphen_preservation(self):
        self.assertTrue(self._matches("alice -jacket", self.alice))
        self.assertFalse(self._matches("alice -dress", self.alice))
        self.assertTrue(self._matches("bob !dress", self.bob))
        # 語中ハイフンを否定演算子と誤認しない
        self.assertTrue(self._matches("t-shirt", self.alice))
        self.assertTrue(self._matches("v1-0", self.bob))
        self.assertFalse(self._matches("t-shirt", self.bob))

    def test_quoted_phrase_and_field_prefixes(self):
        self.assertTrue(self._matches('"blue eyes"', self.alice))
        self.assertFalse(self._matches('"blue skirt"', self.alice))
        self.assertTrue(self._matches("lora:shared_style", self.alice))
        self.assertFalse(self._matches("lora:shared_style", self.bob))
        self.assertTrue(self._matches("name:alice", self.alice))
        self.assertFalse(self._matches("name:alice", self.bob))
        self.assertTrue(self._matches("tag:制服", self.alice))
        self.assertFalse(self._matches("tag:制服", self.bob))
        self.assertTrue(self._matches("folder:pose", self.nat))
        self.assertFalse(self._matches("folder:pose", self.alice))
        # サマリーエントリ（content=""）でも body: がファイル名 maya やタグに誤爆しない
        self.assertEqual(
            extract_body_search_text(self.summary_only, self.summary_only.search_text),
            "maya, silver hair, kimono",
        )
        self.assertTrue(self._matches("body:silver", self.summary_only))
        self.assertFalse(self._matches("body:char2", self.summary_only))
        self.assertFalse(self._matches("body:和服", self.summary_only))
        self.assertFalse(self._matches("body:maya_lora", self.summary_only))

    def test_state_prefixes(self):
        self.assertTrue(self._matches("has:thumb", self.alice))
        self.assertFalse(self._matches("has:thumb", self.bob))
        self.assertTrue(self._matches("-has:thumb", self.bob))
        self.assertTrue(self._matches("has:lora", self.alice))
        self.assertFalse(self._matches("has:lora", self.nat))
        self.assertTrue(self._matches("is:fav", self.alice))
        self.assertFalse(self._matches("is:fav", self.bob))
        self.assertTrue(self._matches("is:natural", self.nat, is_nat=True))
        self.assertFalse(self._matches("is:natural", self.alice, is_nat=False))
        self.assertTrue(self._matches("is:tags", self.alice, is_nat=False))

    def test_whole_word_or_mode_and_regex_mode(self):
        opts_word = SearchOptions(whole_word=True)
        self.assertTrue(self._matches("cat", self.alice, opts_word))
        self.assertFalse(self._matches("cat", self.bob, opts_word))  # catch に誤爆しない
        self.assertTrue(self._matches("黒髪", self.alice, opts_word))

        opts_or = SearchOptions(mode="or")
        self.assertTrue(self._matches("alice bob -jacket", self.alice, opts_or))
        self.assertFalse(self._matches("alice bob -jacket", self.bob, opts_or))

        opts_regex = SearchOptions(mode="regex")
        self.assertTrue(self._matches(r"blue\s+eyes", self.alice, opts_regex))
        self.assertFalse(self._matches(r"blue\s+eyes", self.bob, opts_regex))
        bad = compile_search_query("[abc", opts_regex)
        self.assertTrue(bad.error)
        self.assertFalse(bad.matches(self.alice, self.alice.search_text))

    def test_simple_text_query_for_lora_lists(self):
        q = compile_simple_text_query("alice＆v1 -old")
        self.assertTrue(q.matches("alice_v1_anime"))
        self.assertFalse(q.matches("alice_v1_old"))
        self.assertFalse(q.matches("bob_v1"))
        q_or = compile_simple_text_query("alice | bob")
        self.assertTrue(q_or.matches("alice_v1"))
        self.assertTrue(q_or.matches("bob_v2"))
        self.assertFalse(q_or.matches("charlie"))


class SearchQueryGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        i18n.install(cls.app)
        i18n.set_language("ja")

    def _create_window(self):
        app_dir = Path(tempfile.mkdtemp(prefix="wd_search_gui_"))
        lib = app_dir / "library" / "wildcards"
        char_dir = lib / "Char1"
        pose_dir = lib / "Pose"
        thumbs = app_dir / "library" / "thumbnails"
        for d in (char_dir, pose_dir, thumbs):
            d.mkdir(parents=True)

        (char_dir / "alice.txt").write_text("<lora:shared_v1:1>, alice, blue eyes, dress", encoding="utf-8")
        (char_dir / "bob.txt").write_text("<lora:bob_v1:1>, bob, green eyes, jacket", encoding="utf-8")
        (pose_dir / "park.txt").write_text(
            "The young woman stands peacefully in the sunlit park while holding a flower bouquet with both hands.",
            encoding="utf-8",
        )
        # alice と park にダミーサムネイルを付与
        (thumbs / "Char1").mkdir(parents=True)
        (thumbs / "Pose").mkdir(parents=True)
        (thumbs / "Char1" / "alice.preview.webp").write_bytes(b"RIFF")
        (thumbs / "Pose" / "park.preview.webp").write_bytes(b"RIFF")

        settings = AppSettings.default(app_dir)
        settings.library_root = str(lib)
        settings.thumbnail_root = str(thumbs)
        SettingsStore(app_dir).save(settings)
        UIStateStore(app_dir).save(settings)

        repo = WildcardRepository(app_dir / "wildcard_deck.db")
        repo.scan_library(settings)
        entries = repo.load_entries_summary(settings)

        window = MainWindow(app_dir)
        self.addCleanup(lambda: window.close() if window.isVisible() else None)
        window._startup_load_requested = True
        window._refresh_lora_base_model_map = lambda: None
        window._on_cached_entries_loaded(entries)
        window.favorite_paths.add(next(e.abs_path for e in window.entries if e.stem == "alice"))
        window.apply_filters()
        return window

    def test_mainwindow_and_or_not_and_search_options(self):
        window = self._create_window()

        # & / ＆ / | / - / lora: / name:
        window.search_edit.setText("alice＆dress")
        window.apply_filters()
        self.assertEqual([e.stem for e in window.filtered_entries], ["alice"])

        window.search_edit.setText("alice | bob")
        window.apply_filters()
        self.assertEqual(sorted(e.stem for e in window.filtered_entries), ["alice", "bob"])

        window.search_edit.setText("eyes -jacket")
        window.apply_filters()
        self.assertEqual([e.stem for e in window.filtered_entries], ["alice"])

        window.search_edit.setText("lora:bob_v1")
        window.apply_filters()
        self.assertEqual([e.stem for e in window.filtered_entries], ["bob"])

        # 検索オプション: サムネなしのみ / お気に入りのみ / 自然文のみ
        window.search_edit.clear()
        window.search_options.thumbnail_filter = "without"
        window._apply_search_option_change()
        self.assertEqual([e.stem for e in window.filtered_entries], ["bob"])
        self.assertIn("(1)", window.search_options_button.text())

        window.search_options.reset()
        window.search_options.favorites_only = True
        window._apply_search_option_change()
        self.assertEqual([e.stem for e in window.filtered_entries], ["alice"])

        window.search_options.reset()
        window.search_options.format_filter = "natural"
        window._apply_search_option_change()
        self.assertEqual([e.stem for e in window.filtered_entries], ["park"])

        # フォルダ絞り込み中に search_all_folders=True で横断検索
        window.search_options.reset()
        window.current_folder_prefix = "Char1"
        window.search_edit.setText("sunlit")
        window.apply_filters()
        self.assertEqual(window.filtered_entries, [])
        window.search_options.search_all_folders = True
        window._apply_search_option_change()
        self.assertEqual([e.stem for e in window.filtered_entries], ["park"])

        # 不正正規表現でもクラッシュせずエラー表示になる
        window.search_options.mode = "regex"
        window.search_edit.setText("[unclosed")
        window.apply_filters()
        self.assertEqual(window.filtered_entries, [])
        self.assertTrue(window._search_regex_error)

        # リセットで通常表示に戻る
        window._reset_search_options()
        self.assertEqual(window.search_options.active_count(), 0)
        self.assertEqual(window.search_options_button.text(), "検索オプション")
        self.assertEqual(window._search_regex_error, "")

        # 検索履歴サブメニューからの再入力・クリア
        window._record_search_history("alice & dress")
        menu = window._build_search_options_menu()
        hist_menu = next(
            act.menu()
            for act in menu.actions()
            if act.menu() is not None and act.text() == "検索履歴"
        )
        self.assertIsInstance(hist_menu, QMenu)
        hist_actions = [a for a in hist_menu.actions() if a.text() == "alice && dress"]
        self.assertEqual(len(hist_actions), 1)
        hist_actions[0].trigger()
        self.assertEqual(window.search_edit.text(), "alice & dress")
        window._clear_search_history()
        self.assertEqual(window.settings.search_history, [])

    def test_lora_cloud_and_unmade_grid_support_and_exclude(self):
        window = self._create_window()
        window._filter_lora_cloud("shared & v1")
        # 初期クラウド項目に shared_v1 と bob_v1 があることを確認しつつフィルタ挙動を検証
        shown = [
            window.lora_cloud.item(i).data(Qt.UserRole)
            for i in range(window.lora_cloud.count())
            if not window.lora_cloud.item(i).isHidden()
        ]
        self.assertEqual(shown, ["shared_v1"])

        grid = UnmadeLoraGridWidget(
            [
                {"name": "alice_v1_dress", "base_model": "Anima"},
                {"name": "alice_v1_old", "base_model": "Anima"},
                {"name": "bob_v2_suit", "base_model": "Anima"},
            ]
        )
        grid._search.setText("alice＆v1 -old")
        self.assertEqual(grid._model.rowCount(), 1)
        self.assertEqual(grid._model.item_at(grid._model.index(0, 0))["name"], "alice_v1_dress")


if __name__ == "__main__":
    unittest.main()
