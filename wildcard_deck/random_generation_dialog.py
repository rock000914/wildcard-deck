"""ランダム生成ダイアログ（B2: main_window.py から分離）。"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .api import ThumbnailApiClient
from .models import AppSettings
from .repository import WildcardRepository
from .ui_utils import parse_float, parse_int, setup_japanese_context_menu
from .widgets import NoWheelComboBox
from .workers import RandomGenerationRequest, RandomGenerationWorker

_OUTER_MARGIN = theme.SPACE + theme.SPACE_SM        # 12
_SECTION_SPACING = theme.SPACE + theme.SPACE_SM     # 12
_CARD_MARGIN_X = theme.SPACE + theme.SPACE_SM       # 12
_CARD_PADDING_X = theme.SPACE + theme.SPACE_SM      # 12
_CARD_PADDING_Y = theme.SPACE + theme.SPACE_SM      # 12


class RandomGenerationDialog(QDialog):
    def __init__(
        self,
        settings: AppSettings,
        repo: WildcardRepository,
        api: ThumbnailApiClient,
        parent=None,
        *,
        preset_prompt_text: str = "",
        lora_weight_names: set[str] | None = None,
        before_generation=None,
        after_generation=None,
    ):
        super().__init__(parent)
        self.settings = settings
        self.repo = repo
        self.api = api
        self.preset_prompt_text = preset_prompt_text.strip()
        self.lora_weight_names = lora_weight_names
        self._before_generation = before_generation
        self._after_generation = after_generation
        self.setWindowTitle("ランダム生成")
        # 外観は theme.app_style() に統一する。

        layout = QVBoxLayout(self)
        layout.setContentsMargins(_OUTER_MARGIN, _OUTER_MARGIN, _OUTER_MARGIN, _OUTER_MARGIN)
        layout.setSpacing(_SECTION_SPACING)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet(theme.scroll_area())
        layout.addWidget(scroll, 3)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 12, 0)
        content_layout.setSpacing(10)
        scroll.setWidget(content)

        overview = QLabel(
            "毎回 1 件の wildcard を抽選して、固定プロンプトと固定キャラクターに合成して生成します。"
        )
        overview.setWordWrap(True)
        overview.setStyleSheet(f"QLabel {{ {theme.note()} background: transparent; padding: 2px 4px; }}")
        content_layout.addWidget(overview)
        lost_notice = QLabel(
            "LOSTカードは抽選から除外されます"
            if lora_weight_names is not None
            else "LoRAフォルダ未設定のためLOST除外できません"
        )
        lost_notice.setWordWrap(True)
        lost_notice.setStyleSheet(f"QLabel {{ {theme.note()} background: transparent; padding: 2px 4px; }}")
        content_layout.addWidget(lost_notice)

        source_box = QGroupBox("抽選元")
        source_layout = QGridLayout(source_box)
        source_layout.setContentsMargins(_CARD_PADDING_X, _CARD_PADDING_Y, _CARD_PADDING_X, _CARD_PADDING_Y + 8)
        source_layout.setHorizontalSpacing(_SECTION_SPACING)
        source_layout.setVerticalSpacing(8)
        source_layout.setColumnStretch(1, 1)

        fixed_box = QGroupBox("固定入力")
        fixed_layout = QGridLayout(fixed_box)
        fixed_layout.setContentsMargins(_CARD_PADDING_X, _CARD_PADDING_Y, _CARD_PADDING_X, _CARD_PADDING_Y + 8)
        fixed_layout.setHorizontalSpacing(_SECTION_SPACING)
        fixed_layout.setVerticalSpacing(8)
        fixed_layout.setColumnStretch(1, 1)

        param_box = QGroupBox("生成パラメータ")
        param_layout = QGridLayout(param_box)
        param_layout.setContentsMargins(_CARD_PADDING_X, _CARD_PADDING_Y, _CARD_PADDING_X, _CARD_PADDING_Y + 8)
        param_layout.setHorizontalSpacing(16)
        param_layout.setVerticalSpacing(8)
        param_layout.setColumnStretch(1, 1)
        param_layout.setColumnStretch(3, 1)

        advanced_box = QGroupBox("高度な設定")
        advanced_layout = QGridLayout(advanced_box)
        advanced_layout.setContentsMargins(_CARD_PADDING_X, _CARD_PADDING_Y, _CARD_PADDING_X, _CARD_PADDING_Y + 8)
        advanced_layout.setHorizontalSpacing(16)
        advanced_layout.setVerticalSpacing(8)
        advanced_layout.setColumnStretch(1, 1)

        self.output_root = self._path_row(settings.random_output_root)
        self.save_mode = NoWheelComboBox()
        self.save_mode.addItem("直接保存", "direct")
        self.save_mode.addItem("日付フォルダを作成", "date_folder")
        self.save_mode.setCurrentIndex(1 if settings.random_save_mode == "date_folder" else 0)
        self.wildcard_root = self._path_row(settings.random_concept_root)
        self.wildcard_include_subfolders = NoWheelComboBox()
        self.wildcard_include_subfolders.addItem("直下のみ", False)
        self.wildcard_include_subfolders.addItem("サブフォルダ含む", True)
        self.wildcard_include_subfolders.setCurrentIndex(1 if settings.random_concept_include_subfolders else 0)
        self.wildcard_per_generation = QCheckBox("生成ごとに wildcard を変える")
        self.wildcard_per_generation.setChecked(settings.random_wildcard_per_generation)

        self.prompt_edit = QPlainTextEdit(self.preset_prompt_text or settings.random_prompt)
        self.prompt_edit.setPlaceholderText("固定プロンプト")
        self.prompt_edit.setMinimumHeight(92)
        self.prompt_edit.setMaximumHeight(120)
        self.character_text = QPlainTextEdit("")
        self.character_text.setPlaceholderText("固定キャラクター")
        self.character_text.setMinimumHeight(92)
        self.character_text.setMaximumHeight(120)
        self.negative_prompt_edit = QPlainTextEdit(settings.random_negative_prompt)
        self.negative_prompt_edit.setPlaceholderText("ネガティブプロンプト")
        self.negative_prompt_edit.setMinimumHeight(76)
        self.negative_prompt_edit.setMaximumHeight(100)

        self.random_steps = QLineEdit(str(settings.random_steps))
        self.random_width = QLineEdit(str(settings.random_width))
        self.random_height = QLineEdit(str(settings.random_height))
        self.random_batch_count = QLineEdit(str(settings.random_batch_count))
        self.random_batch_size = QLineEdit(str(settings.random_batch_size))
        self.random_cfg_scale = QLineEdit(str(settings.random_cfg_scale))
        self.random_sampler_name = QLineEdit(settings.random_sampler_name)
        self.random_seed_mode = NoWheelComboBox()
        self.random_seed_mode.addItem("ランダム", "random")
        self.random_seed_mode.addItem("固定", "fixed")
        self.random_seed_mode.setCurrentIndex(0 if settings.random_seed_mode != "fixed" else 1)
        self.random_seed = QLineEdit(str(settings.random_seed))
        self.random_checkpoint_name = NoWheelComboBox()
        self.random_checkpoint_name.setEditable(True)
        self.random_checkpoint_name.setInsertPolicy(QComboBox.NoInsert)
        self.random_checkpoint_name.addItem(settings.random_checkpoint_name or "")
        self.random_checkpoint_name.setCurrentText(settings.random_checkpoint_name)
        self.random_refresh_checkpoints_button = QPushButton("候補更新")
        self.random_refresh_checkpoints_button.clicked.connect(self._refresh_random_checkpoint_list)
        self.random_refresh_checkpoints_button.setFixedHeight(theme.BUTTON_HEIGHT)
        self.random_checkpoint_status = QLabel("checkpoint 候補を取得できます")
        self.random_checkpoint_status.setWordWrap(True)
        self.random_checkpoint_status.setMinimumHeight(20)
        self.random_checkpoint_status.setStyleSheet(f"color: {theme.WARNING};")
        self.random_adetailer_enabled = QCheckBox("ADetailer を使う")
        self.random_adetailer_enabled.setChecked(settings.random_adetailer_enabled)

        for widget in (
            self.random_steps,
            self.random_width,
            self.random_height,
            self.random_batch_count,
            self.random_batch_size,
            self.random_cfg_scale,
            self.random_sampler_name,
            self.random_seed,
        ):
            self._style_compact_line_field(widget)
        for widget in (
            self.wildcard_include_subfolders,
            self.random_seed_mode,
            self.random_checkpoint_name,
            self.save_mode,
        ):
            self._style_compact_combo_field(widget)
        self._style_compact_line_field(self.output_root["line_edit"])
        self._style_compact_line_field(self.wildcard_root["line_edit"])
        self.random_refresh_checkpoints_button.setFixedHeight(30)

        source_layout.addWidget(self._field_label("保存先"), 0, 0)
        source_layout.addWidget(self.output_root["widget"], 0, 1, 1, 3)
        source_layout.addWidget(self._field_label("保存方法"), 1, 0)
        source_layout.addWidget(self.save_mode, 1, 1, 1, 3)
        source_layout.addWidget(self._field_label("ワイルドカードフォルダ"), 2, 0)
        source_layout.addWidget(self.wildcard_root["widget"], 2, 1, 1, 3)
        source_layout.addWidget(self._field_label("範囲"), 3, 0)
        source_layout.addWidget(self.wildcard_include_subfolders, 3, 1)
        source_layout.addWidget(self.wildcard_per_generation, 4, 0, 1, 4)

        fixed_layout.addWidget(self._field_label("固定プロンプト"), 0, 0)
        fixed_layout.addWidget(self.prompt_edit, 0, 1, 1, 3)
        fixed_layout.addWidget(self._field_label("固定キャラクター"), 1, 0)
        fixed_layout.addWidget(self.character_text, 1, 1, 1, 3)
        fixed_layout.addWidget(self._field_label("ネガティブ"), 2, 0)
        fixed_layout.addWidget(self.negative_prompt_edit, 2, 1, 1, 3)

        param_layout.addWidget(self._field_label("Steps"), 0, 0)
        param_layout.addWidget(self.random_steps, 0, 1)
        param_layout.addWidget(self._field_label("CFG"), 0, 2)
        param_layout.addWidget(self.random_cfg_scale, 0, 3)
        param_layout.addWidget(self._field_label("Width"), 1, 0)
        param_layout.addWidget(self.random_width, 1, 1)
        param_layout.addWidget(self._field_label("Height"), 1, 2)
        param_layout.addWidget(self.random_height, 1, 3)
        param_layout.addWidget(self._field_label("Batch Size"), 2, 0)
        param_layout.addWidget(self.random_batch_size, 2, 1)
        param_layout.addWidget(self._field_label("Batch Count"), 2, 2)
        param_layout.addWidget(self.random_batch_count, 2, 3)
        param_layout.addWidget(self._field_label("サンプラー"), 3, 0)
        param_layout.addWidget(self.random_sampler_name, 3, 1, 1, 3)

        seed_row = QWidget()
        seed_layout = QHBoxLayout(seed_row)
        seed_layout.setContentsMargins(0, 0, 0, 0)
        seed_layout.setSpacing(_SECTION_SPACING)
        seed_layout.addWidget(self.random_seed_mode, 0)
        seed_layout.addWidget(self.random_seed, 1)
        param_layout.addWidget(self._field_label("Seed"), 4, 0)
        param_layout.addWidget(seed_row, 4, 1, 1, 3)

        checkpoint_row = QWidget()
        checkpoint_layout = QHBoxLayout(checkpoint_row)
        checkpoint_layout.setContentsMargins(0, 0, 0, 0)
        checkpoint_layout.setSpacing(_SECTION_SPACING)
        checkpoint_layout.addWidget(self.random_checkpoint_name, 1)
        checkpoint_layout.addWidget(self.random_refresh_checkpoints_button, 0)
        advanced_layout.addWidget(self._field_label("Checkpoint"), 0, 0)
        advanced_layout.addWidget(checkpoint_row, 0, 1, 1, 3)
        advanced_layout.addWidget(self.random_checkpoint_status, 1, 1, 1, 3)
        advanced_layout.addWidget(self.random_adetailer_enabled, 2, 0, 1, 4)
        advanced_layout.setRowMinimumHeight(1, 24)

        content_layout.addWidget(source_box)
        content_layout.addWidget(fixed_box)
        content_layout.addWidget(param_box)
        content_layout.addWidget(advanced_box)
        self._stabilize_random_dialog_layout(content, scroll, [source_box, fixed_box, param_box, advanced_box])

        self.result_box = QPlainTextEdit()
        self.result_box.setReadOnly(True)
        self.result_box.setPlaceholderText("生成結果がここに表示されます")
        self.result_box.setMinimumHeight(80)
        self.result_box.setMaximumHeight(96)
        layout.addWidget(self.result_box, 1)

        self.status_label = QLabel("待機中")
        layout.addWidget(self.status_label)

        button_row = QHBoxLayout()
        button_row.setSpacing(theme.GAP_PAIR + 2)
        button_row.addStretch(1)
        self.close_button = QPushButton("閉じる")
        self.close_button.clicked.connect(self.reject)
        self.close_button.setFixedHeight(theme.BUTTON_HEIGHT)
        self.close_button.setMinimumWidth(104)
        self.close_button.setStyleSheet(theme.button("secondary"))
        self.generate_button = QPushButton("生成開始")
        self.generate_button.clicked.connect(self.start_generation)
        self.generate_button.setFixedHeight(theme.BUTTON_HEIGHT)
        self.generate_button.setMinimumWidth(132)
        self.generate_button.setStyleSheet(theme.button("primary"))
        button_row.addWidget(self.close_button)
        button_row.addWidget(self.generate_button)
        layout.addLayout(button_row)

        self._apply_random_dialog_geometry(scroll, content, [source_box, fixed_box, param_box, advanced_box])

        self._thread: QThread | None = None
        self._worker: RandomGenerationWorker | None = None

        setup_japanese_context_menu(self.prompt_edit)
        setup_japanese_context_menu(self.character_text)
        setup_japanese_context_menu(self.negative_prompt_edit)
        setup_japanese_context_menu(self.result_box)

    def start_generation(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            return
        if self._before_generation is not None and not self._before_generation():
            return

        request = RandomGenerationRequest(
            prompt=self.prompt_edit.toPlainText().strip(),
            negative_prompt=self.negative_prompt_edit.toPlainText(),
            output_root=self.output_root["line_edit"].text().strip(),
            save_mode=str(self.save_mode.currentData() or "direct"),
            wildcard_root=self.wildcard_root["line_edit"].text().strip(),
            wildcard_include_subfolders=bool(self.wildcard_include_subfolders.currentData()),
            wildcard_per_generation=self.wildcard_per_generation.isChecked(),
            character_text=self.character_text.toPlainText(),
            width=parse_int(self.random_width.text(), self.settings.random_width),
            height=parse_int(self.random_height.text(), self.settings.random_height),
            steps=parse_int(self.random_steps.text(), self.settings.random_steps),
            batch_count=parse_int(self.random_batch_count.text(), self.settings.random_batch_count),
            batch_size=parse_int(self.random_batch_size.text(), self.settings.random_batch_size),
            cfg_scale=parse_float(self.random_cfg_scale.text(), self.settings.random_cfg_scale),
            sampler_name=self.random_sampler_name.text().strip() or self.settings.random_sampler_name,
            seed_mode=str(self.random_seed_mode.currentData() or self.settings.random_seed_mode),
            seed=parse_int(self.random_seed.text(), self.settings.random_seed),
            checkpoint_name=self.random_checkpoint_name.currentText().strip(),
            adetailer_enabled=self.random_adetailer_enabled.isChecked(),
            lora_weight_names=self.lora_weight_names,
        )
        self.generate_button.setEnabled(False)
        self.status_label.setText("生成中...")
        self.result_box.clear()

        self._thread = QThread(self)
        self._worker = RandomGenerationWorker(self.settings, self.api, self.repo, request)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_generation_finished)
        self._worker.failed.connect(self._on_generation_failed)
        self._worker.finished.connect(self._cleanup_worker)
        self._worker.failed.connect(self._cleanup_worker)
        self._thread.start()

    def build_settings(self, base_settings: AppSettings) -> AppSettings:
        """RandomGenerationDialog の確定設定を構築する。M8 修正で安全パース。"""
        return replace(
            base_settings,
            random_output_root=self.output_root["line_edit"].text().strip() or base_settings.random_output_root,
            random_save_mode=str(self.save_mode.currentData() or "direct"),
            random_concept_root=self.wildcard_root["line_edit"].text().strip() or base_settings.random_concept_root,
            random_concept_include_subfolders=bool(self.wildcard_include_subfolders.currentData()),
            random_wildcard_per_generation=self.wildcard_per_generation.isChecked(),
            random_prompt=self.prompt_edit.toPlainText().strip(),
            random_negative_prompt=self.negative_prompt_edit.toPlainText(),
            random_width=parse_int(self.random_width.text(), base_settings.random_width),
            random_height=parse_int(self.random_height.text(), base_settings.random_height),
            random_steps=parse_int(self.random_steps.text(), base_settings.random_steps),
            random_batch_count=parse_int(self.random_batch_count.text(), base_settings.random_batch_count),
            random_batch_size=parse_int(self.random_batch_size.text(), base_settings.random_batch_size),
            random_cfg_scale=parse_float(self.random_cfg_scale.text(), base_settings.random_cfg_scale),
            random_sampler_name=self.random_sampler_name.text().strip() or base_settings.random_sampler_name,
            random_seed_mode=str(self.random_seed_mode.currentData() or base_settings.random_seed_mode),
            random_seed=parse_int(self.random_seed.text(), base_settings.random_seed),
            random_checkpoint_name=self.random_checkpoint_name.currentText().strip(),
            random_adetailer_enabled=self.random_adetailer_enabled.isChecked(),
        )

    def _on_generation_finished(self, saved_paths: list[str], prompt: str) -> None:
        self.status_label.setText(f"{len(saved_paths)} 件を保存しました")
        self.result_box.setPlainText("\n".join(saved_paths) + (f"\n\nPrompt:\n{prompt}" if prompt else ""))

    def _on_generation_failed(self, message: str) -> None:
        self.status_label.setText("失敗")
        self.result_box.setPlainText(message)

    def _cleanup_worker(self, *args) -> None:
        self.generate_button.setEnabled(True)
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(2000)
            self._thread.deleteLater()
        if self._worker is not None:
            self._worker.deleteLater()
        self._thread = None
        self._worker = None
        if self._after_generation is not None:
            try:
                self._after_generation()
            except Exception:
                pass

    def _stop_running_worker(self, timeout_ms: int = 5000) -> bool:
        if self._worker is not None:
            self._worker.cancel()
        if self._thread is not None and self._thread.isRunning():
            self._thread.quit()
            if not self._thread.wait(timeout_ms):
                return False
        self._cleanup_worker()
        return True

    def reject(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            if not self._stop_running_worker(timeout_ms=5000):
                QMessageBox.warning(
                    self,
                    "生成中",
                    "ランダム生成の終了待ちがタイムアウトしました。現在の生成が終わってから閉じてください。",
                )
                return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._thread is not None and self._thread.isRunning():
            if not self._stop_running_worker(timeout_ms=5000):
                QMessageBox.warning(
                    self,
                    "生成中",
                    "ランダム生成の終了待ちがタイムアウトしました。現在の生成が終わってから閉じてください。",
                )
                event.ignore()
                return
        super().closeEvent(event)

    def _refresh_random_checkpoint_list(self) -> None:
        current = self.random_checkpoint_name.currentText().strip()
        try:
            checkpoints = self.api.list_checkpoints(self.settings)
        except Exception as exc:
            self.random_checkpoint_status.setStyleSheet(f"color: {theme.DANGER_TEXT};")
            self.random_checkpoint_status.setText(f"候補一覧を取得できません: {exc}")
            return

        self.random_checkpoint_name.blockSignals(True)
        try:
            self.random_checkpoint_name.clear()
            self.random_checkpoint_name.addItem("")
            for checkpoint in checkpoints:
                self.random_checkpoint_name.addItem(checkpoint)
            if current and current not in checkpoints:
                self.random_checkpoint_name.addItem(current)
            self.random_checkpoint_name.setCurrentText(current)
            if checkpoints:
                self.random_checkpoint_status.setStyleSheet(f"color: {theme.OK};")
                self.random_checkpoint_status.setText(f"{len(checkpoints)} 件の checkpoint 候補を取得しました")
            else:
                self.random_checkpoint_status.setStyleSheet(f"color: {theme.WARNING};")
                self.random_checkpoint_status.setText("checkpoint 候補が見つかりませんでした")
        finally:
            self.random_checkpoint_name.blockSignals(False)

    def _path_row(self, value: str) -> dict[str, QWidget]:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        line_edit = QLineEdit(value)
        line_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        setup_japanese_context_menu(line_edit)
        button = QPushButton("参照")
        button.setFixedWidth(72)
        button.setFixedHeight(theme.BUTTON_HEIGHT)
        button.clicked.connect(lambda: self._pick_directory(line_edit))
        layout.addWidget(line_edit)
        layout.addWidget(button)
        return {"widget": row, "line_edit": line_edit}

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        label.setMinimumWidth(132)
        label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-weight: 600;")
        return label

    def _stabilize_random_dialog_layout(self, content: QWidget, scroll: QScrollArea, boxes: list[QGroupBox]) -> None:
        content.adjustSize()
        content_width = max(box.sizeHint().width() for box in boxes)
        scrollbar_width = scroll.verticalScrollBar().sizeHint().width() + 8
        target_width = content_width + scrollbar_width + (_OUTER_MARGIN * 2)
        content.setMinimumWidth(content_width)
        scroll.setMinimumWidth(target_width)
        self.setMinimumWidth(max(self.minimumWidth(), target_width + (_OUTER_MARGIN * 2)))
        if self.width() < self.minimumWidth():
            self.resize(self.minimumWidth(), self.height())

    def _apply_random_dialog_geometry(self, scroll: QScrollArea, content: QWidget, boxes: list[QGroupBox]) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        screen_w = available.width() if available else 1280
        screen_h = available.height() if available else 900

        w = min(max(860, self.minimumWidth()), screen_w - 80)
        h = min(screen_h - 80, screen_h - 80)
        self.resize(w, h)

    def _pick_directory(self, line_edit: QLineEdit) -> None:
        selected = QFileDialog.getExistingDirectory(self, "フォルダ選択", line_edit.text())
        if selected:
            line_edit.setText(selected)

    def _style_compact_line_field(self, widget: QLineEdit) -> None:
        widget.setFixedHeight(theme.INPUT_HEIGHT - 4)

    def _style_compact_combo_field(self, widget: QComboBox) -> None:
        widget.setFixedHeight(theme.INPUT_HEIGHT - 4)
