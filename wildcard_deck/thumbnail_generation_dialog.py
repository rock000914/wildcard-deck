"""サムネイル生成オプションダイアログ（BaseModel別プリセット＋キャラ選択）。"""
from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .models import AppSettings, WildcardEntry
from .thumbnail_presets import (
    CHAR_MODE_BUILTIN_FIXED,
    CHAR_MODE_BUILTIN_MD5,
    CHAR_MODE_BUILTIN_RANDOM,
    CHAR_MODE_FOLDER_FIXED,
    CHAR_MODE_FOLDER_RANDOM,
    CHAR_MODE_NONE,
    PRESET_ANIMA_TURBO_ID,
    PRESET_ILLUSTRIOUS_WAI_V17_ID,
    PRESET_MODE_AUTO,
    THUMBNAIL_PRESETS,
    ThumbnailGenerationJob,
    ThumbnailGenerationOptions,
    collect_character_folder_cards,
    load_thumbnail_characters,
    plan_thumbnail_generation_jobs,
)
from .ui_utils import setup_japanese_context_menu
from .widgets import NoWheelComboBox


class ThumbnailGenerationDialog(QDialog):
    """右クリック／ツールメニューから毎回開くサムネイル生成設定ダイアログ。"""

    def __init__(
        self,
        entries: list[WildcardEntry],
        settings: AppSettings,
        *,
        base_map: dict[str, str] | None = None,
        lora_weight_names: set[str] | None = None,
        initial_options: ThumbnailGenerationOptions | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._entries = list(entries)
        self._settings = settings
        self._base_map = base_map or {}
        self._lora_weight_names = lora_weight_names
        self._builtins = load_thumbnail_characters()
        self._folder_cards: list[dict[str, str]] = []
        self._rng = random.Random()
        self._jobs: list[ThumbnailGenerationJob] = []

        opts = initial_options or ThumbnailGenerationOptions(
            character_folder=settings.random_character_root or "",
            character_folder_include_subfolders=bool(settings.random_character_include_subfolders),
        )
        if not opts.character_folder and settings.random_character_root:
            opts.character_folder = settings.random_character_root

        self.setWindowTitle(f"サムネイル生成（{len(self._entries)}件）")
        self.resize(760, 720)
        self.setMinimumSize(680, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)

        # 概要バナー
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            f"background: {theme.PANEL_SIDE}; border: 1px solid {theme.BORDER};"
            f" border-radius: {theme.RADIUS_PANEL}px; padding: 8px 12px; color: {theme.TEXT};"
        )
        root.addWidget(self.summary_label)

        # ── モデル / プリセット ──────────────────────────────────
        preset_box = QGroupBox("モデル / プリセット")
        preset_form = QFormLayout(preset_box)
        preset_form.setContentsMargins(12, 16, 12, 12)
        preset_form.setHorizontalSpacing(12)
        preset_form.setVerticalSpacing(8)
        preset_form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self.preset_mode_combo = NoWheelComboBox()
        self.preset_mode_combo.addItem("自動（カードの BaseModel に合わせる）", PRESET_MODE_AUTO)
        self.preset_mode_combo.addItem(
            THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID].label, PRESET_ANIMA_TURBO_ID
        )
        self.preset_mode_combo.addItem(
            THUMBNAIL_PRESETS[PRESET_ILLUSTRIOUS_WAI_V17_ID].label, PRESET_ILLUSTRIOUS_WAI_V17_ID
        )
        idx = self.preset_mode_combo.findData(opts.preset_mode)
        self.preset_mode_combo.setCurrentIndex(idx if idx >= 0 else 0)

        self.default_preset_combo = NoWheelComboBox()
        self.default_preset_combo.addItem(
            THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID].label, PRESET_ANIMA_TURBO_ID
        )
        self.default_preset_combo.addItem(
            THUMBNAIL_PRESETS[PRESET_ILLUSTRIOUS_WAI_V17_ID].label, PRESET_ILLUSTRIOUS_WAI_V17_ID
        )
        didx = self.default_preset_combo.findData(opts.default_preset_id)
        self.default_preset_combo.setCurrentIndex(didx if didx >= 0 else 0)

        self.preset_detail_edit = QPlainTextEdit()
        self.preset_detail_edit.setReadOnly(True)
        self.preset_detail_edit.setFixedHeight(128)
        self.preset_detail_edit.setStyleSheet(
            f"background: {theme.PANEL_MAIN}; color: {theme.TEXT_MUTED};"
            f" border: 1px solid {theme.BORDER}; border-radius: {theme.RADIUS_CHIP}px;"
            f" font-size: {theme.SMALL_SIZE + 1}px; padding: 4px 6px;"
        )
        setup_japanese_context_menu(self.preset_detail_edit)

        preset_form.addRow("プリセット選択", self.preset_mode_combo)
        preset_form.addRow("LoRAなし/混在時の既定", self.default_preset_combo)
        preset_form.addRow("固定設定内容", self.preset_detail_edit)
        self._preset_form = preset_form
        root.addWidget(preset_box)

        # ── キャラクター合成 ─────────────────────────────────────
        char_box = QGroupBox("キャラクター合成")
        char_form = QFormLayout(char_box)
        char_form.setContentsMargins(12, 16, 12, 12)
        char_form.setHorizontalSpacing(12)
        char_form.setVerticalSpacing(8)
        char_form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self.char_mode_combo = NoWheelComboBox()
        self.char_mode_combo.addItem("なし（カード本文のみ）", CHAR_MODE_NONE)
        self.char_mode_combo.addItem("版権キャラ（50選から指定）", CHAR_MODE_BUILTIN_FIXED)
        self.char_mode_combo.addItem("版権キャラ（50選から自動 / md5固定）", CHAR_MODE_BUILTIN_MD5)
        self.char_mode_combo.addItem("版権キャラ（50選からランダム）", CHAR_MODE_BUILTIN_RANDOM)
        self.char_mode_combo.addItem("キャラフォルダから指定", CHAR_MODE_FOLDER_FIXED)
        self.char_mode_combo.addItem("キャラフォルダからランダム（互換のみ）", CHAR_MODE_FOLDER_RANDOM)
        cidx = self.char_mode_combo.findData(opts.character_mode)
        self.char_mode_combo.setCurrentIndex(cidx if cidx >= 0 else 0)

        # 版権キャラ検索＋選択行
        self.builtin_row = QWidget()
        self.builtin_row.setStyleSheet("background: transparent;")
        builtin_layout = QHBoxLayout(self.builtin_row)
        builtin_layout.setContentsMargins(0, 0, 0, 0)
        builtin_layout.setSpacing(6)
        self.builtin_filter_edit = QLineEdit()
        self.builtin_filter_edit.setPlaceholderText("キャラ名で絞り込み...")
        self.builtin_filter_edit.setMinimumWidth(160)
        self.builtin_filter_edit.setMaximumWidth(200)
        setup_japanese_context_menu(self.builtin_filter_edit)
        self.builtin_combo = NoWheelComboBox()
        self.builtin_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        builtin_layout.addWidget(self.builtin_filter_edit)
        builtin_layout.addWidget(self.builtin_combo, 1)

        # キャラフォルダ選択行
        self.folder_row = QWidget()
        self.folder_row.setStyleSheet("background: transparent;")
        folder_layout = QHBoxLayout(self.folder_row)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        folder_layout.setSpacing(6)
        self.char_folder_edit = QLineEdit(opts.character_folder)
        self.char_folder_edit.setPlaceholderText("キャラカードフォルダ（例: library/wildcards/Char1）")
        setup_japanese_context_menu(self.char_folder_edit)
        self.char_folder_browse_btn = QPushButton("参照")
        self.char_folder_browse_btn.setFixedWidth(68)
        self.char_folder_browse_btn.setFixedHeight(theme.BUTTON_HEIGHT - 2)
        self.char_folder_browse_btn.clicked.connect(self._browse_character_folder)
        folder_layout.addWidget(self.char_folder_edit, 1)
        folder_layout.addWidget(self.char_folder_browse_btn)

        self.folder_card_row = QWidget()
        self.folder_card_row.setStyleSheet("background: transparent;")
        fcard_layout = QHBoxLayout(self.folder_card_row)
        fcard_layout.setContentsMargins(0, 0, 0, 0)
        fcard_layout.setSpacing(6)
        self.folder_card_combo = NoWheelComboBox()
        self.folder_card_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.folder_sub_chk = QCheckBox("サブフォルダ含む")
        self.folder_sub_chk.setChecked(bool(opts.character_folder_include_subfolders))
        fcard_layout.addWidget(self.folder_card_combo, 1)
        fcard_layout.addWidget(self.folder_sub_chk)

        self.girl_only_chk = QCheckBox("girl を含むカードのみキャラを合成する")
        self.girl_only_chk.setChecked(bool(opts.character_girl_only))

        char_form.addRow("キャラ選択", self.char_mode_combo)
        char_form.addRow("版権キャラ", self.builtin_row)
        char_form.addRow("キャラフォルダ", self.folder_row)
        char_form.addRow("フォルダ内カード", self.folder_card_row)
        char_form.addRow("", self.girl_only_chk)
        self._char_form = char_form
        for form in (preset_form, char_form):
            for r in range(form.rowCount()):
                lbl = form.itemAt(r, QFormLayout.LabelRole)
                if lbl is not None and lbl.widget() is not None:
                    lbl.widget().setMinimumWidth(160)
        root.addWidget(char_box)

        # ── 実行プレビュー ───────────────────────────────────────
        preview_box = QGroupBox("実行プレビュー（プリセット順にグルーピング済み・先頭20件）")
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(10, 14, 10, 10)
        self.preview_edit = QPlainTextEdit()
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setMinimumHeight(140)
        setup_japanese_context_menu(self.preview_edit)
        preview_layout.addWidget(self.preview_edit)
        root.addWidget(preview_box, 1)

        # ボタン行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("キャンセル")
        self.cancel_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        self.cancel_btn.setMinimumWidth(104)
        self.cancel_btn.setStyleSheet(theme.button("secondary"))
        self.cancel_btn.clicked.connect(self.reject)
        self.start_btn = QPushButton("生成開始")
        self.start_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        self.start_btn.setMinimumWidth(128)
        self.start_btn.setStyleSheet(theme.button("primary"))
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.start_btn)
        root.addLayout(btn_row)

        # 初期化
        self._populate_builtin_combo(preferred_tag=opts.builtin_character_tag)
        self._reload_folder_cards(preferred_path=opts.character_folder_card_path)
        self._connect_signals()
        self._sync_visibility()
        self._refresh_plan()

    def _connect_signals(self) -> None:
        self.preset_mode_combo.currentIndexChanged.connect(self._on_option_changed)
        self.default_preset_combo.currentIndexChanged.connect(self._on_option_changed)
        self.char_mode_combo.currentIndexChanged.connect(self._on_option_changed)
        self.builtin_filter_edit.textChanged.connect(self._on_builtin_filter_changed)
        self.builtin_combo.currentIndexChanged.connect(self._refresh_plan)
        self.char_folder_edit.editingFinished.connect(self._on_folder_changed)
        self.folder_sub_chk.toggled.connect(self._on_folder_changed)
        self.folder_card_combo.currentIndexChanged.connect(self._refresh_plan)
        self.girl_only_chk.toggled.connect(self._refresh_plan)

    def _on_option_changed(self) -> None:
        self._sync_visibility()
        self._refresh_plan()

    def _on_builtin_filter_changed(self, _text: str) -> None:
        self._populate_builtin_combo()
        self._refresh_plan()

    def _on_folder_changed(self) -> None:
        self._reload_folder_cards()
        self._refresh_plan()

    def _browse_character_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "キャラフォルダを選択", self.char_folder_edit.text().strip()
        )
        if selected:
            self.char_folder_edit.setText(selected)
            self._on_folder_changed()

    def _populate_builtin_combo(self, preferred_tag: str = "") -> None:
        query = self.builtin_filter_edit.text().strip().lower()
        current_tag = preferred_tag or str(self.builtin_combo.currentData() or "")
        self.builtin_combo.blockSignals(True)
        try:
            self.builtin_combo.clear()
            for item in self._builtins:
                label = item["label"]
                tag = item["tag"]
                if query and query not in label.lower() and query not in tag.lower():
                    continue
                self.builtin_combo.addItem(label, tag)
            if current_tag:
                pos = self.builtin_combo.findData(current_tag)
                if pos >= 0:
                    self.builtin_combo.setCurrentIndex(pos)
        finally:
            self.builtin_combo.blockSignals(False)

    def _reload_folder_cards(self, preferred_path: str = "") -> None:
        folder = self.char_folder_edit.text().strip()
        include_sub = self.folder_sub_chk.isChecked()
        self._folder_cards = collect_character_folder_cards(
            folder,
            include_subfolders=include_sub,
            lora_weight_names=self._lora_weight_names,
            base_map=self._base_map,
        )
        current_path = preferred_path or str(self.folder_card_combo.currentData() or "")
        self.folder_card_combo.blockSignals(True)
        try:
            self.folder_card_combo.clear()
            for item in self._folder_cards:
                self.folder_card_combo.addItem(item["label"], item["path"])
            if current_path:
                pos = self.folder_card_combo.findData(current_path)
                if pos >= 0:
                    self.folder_card_combo.setCurrentIndex(pos)
        finally:
            self.folder_card_combo.blockSignals(False)

    def _sync_visibility(self) -> None:
        preset_mode = str(self.preset_mode_combo.currentData() or PRESET_MODE_AUTO)
        self.default_preset_combo.setEnabled(preset_mode == PRESET_MODE_AUTO)

        char_mode = str(self.char_mode_combo.currentData() or CHAR_MODE_NONE)
        self._char_form.setRowVisible(self.builtin_row, char_mode == CHAR_MODE_BUILTIN_FIXED)
        is_folder_mode = char_mode in (CHAR_MODE_FOLDER_FIXED, CHAR_MODE_FOLDER_RANDOM)
        self._char_form.setRowVisible(self.folder_row, is_folder_mode)
        self._char_form.setRowVisible(self.folder_card_row, is_folder_mode)
        self.folder_card_combo.setEnabled(char_mode == CHAR_MODE_FOLDER_FIXED)
        self.girl_only_chk.setEnabled(char_mode != CHAR_MODE_NONE)

    def build_options(self) -> ThumbnailGenerationOptions:
        folder_path = str(self.folder_card_combo.currentData() or "")
        folder_tag = ""
        for item in self._folder_cards:
            if item["path"] == folder_path:
                folder_tag = item["tag"]
                break
        return ThumbnailGenerationOptions(
            preset_mode=str(self.preset_mode_combo.currentData() or PRESET_MODE_AUTO),
            default_preset_id=str(self.default_preset_combo.currentData() or PRESET_ANIMA_TURBO_ID),
            character_mode=str(self.char_mode_combo.currentData() or CHAR_MODE_NONE),
            builtin_character_tag=str(self.builtin_combo.currentData() or ""),
            character_folder=self.char_folder_edit.text().strip(),
            character_folder_include_subfolders=self.folder_sub_chk.isChecked(),
            character_folder_card_path=folder_path,
            character_folder_card_tag=folder_tag,
            character_girl_only=self.girl_only_chk.isChecked(),
        )

    def _refresh_plan(self) -> None:
        opts = self.build_options()
        self._jobs = plan_thumbnail_generation_jobs(
            self._entries,
            opts,
            base_map=self._base_map,
            characters=self._builtins,
            lora_weight_names=self._lora_weight_names,
            rng=self._rng,
        )
        counts: dict[str, int] = {}
        mixed_count = 0
        for job in self._jobs:
            counts[job.preset.label] = counts.get(job.preset.label, 0) + 1
            if job.is_mixed_base:
                mixed_count += 1
        breakdown = " / ".join(f"{label}: {cnt}件" for label, cnt in counts.items()) or "なし"
        summary = f"対象: {len(self._jobs)}件（{breakdown}）"
        if mixed_count:
            summary += f"\n※注意: 複数ベースモデル混在カード {mixed_count}件は既定プリセットで生成します。"
        self.summary_label.setText(summary)

        # 選択中プリセットの固定設定詳細
        if opts.preset_mode != PRESET_MODE_AUTO and opts.preset_mode in THUMBNAIL_PRESETS:
            self.preset_detail_edit.setPlainText(THUMBNAIL_PRESETS[opts.preset_mode].summary_text())
        else:
            used_ids = list(dict.fromkeys(j.preset.id for j in self._jobs)) or [opts.default_preset_id]
            blocks = [f"【{THUMBNAIL_PRESETS[pid].label}】\n{THUMBNAIL_PRESETS[pid].summary_text()}" for pid in used_ids]
            self.preset_detail_edit.setPlainText("\n\n".join(blocks))

        lines: list[str] = []
        for job in self._jobs[:20]:
            char_info = job.character_source or "キャラなし"
            warn = f"  ⚠ {', '.join(job.warnings)}" if job.warnings else ""
            lines.append(f"[{job.preset.label}] {job.entry.rel_path}  →  {char_info}{warn}")
        if len(self._jobs) > 20:
            lines.append(f"... 他 {len(self._jobs) - 20} 件")
        self.preview_edit.setPlainText("\n".join(lines))

    def planned_jobs(self) -> list[ThumbnailGenerationJob]:
        return list(self._jobs)
