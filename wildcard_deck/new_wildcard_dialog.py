from __future__ import annotations

from collections import OrderedDict
import json
import logging
import os
import random
import re
import tempfile
from pathlib import Path

from PIL import Image
from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QRect,
    QSize,
    QThread,
    QTimer,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import QCloseEvent, QColor, QFont, QKeySequence, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QListView, QListWidget, QMenu, QMessageBox, QPushButton,
    QPlainTextEdit, QRadioButton, QScrollArea, QSizePolicy, QSplitter, QStyle,
    QStyledItemDelegate, QTabWidget, QVBoxLayout, QWidget, QDialog,
)

from . import i18n, theme
from .api import ThumbnailApiClient
from .models import AppSettings, WildcardEntry
from .repository import (
    LORA_PATTERN,
    WildcardRepository,
    _safe_resolve_path,
    backup_existing_thumbnail,
    move_to_trash,
    safe_replace,
    thumbnail_backup_destination,
)
from .search_query import compile_simple_text_query
from .single_thumbnail_worker import SingleThumbnailWorker
from .tag_editor import FlowLayout, TagEditorWidget
from .thumbnail_model import lora_name_key
from .thumbnail_presets import (
    PRESET_MODE_AUTO,
    PRESET_ORDER,
    THUMBNAIL_PRESETS,
    load_thumbnail_characters,
    resolve_preset_for_entry,
)
from .widgets import NoWheelComboBox
from .workers import UnmadeWildcardScanWorker

log = logging.getLogger(__name__)

# サムネイル生成時の一時プレビューディレクトリ名
PREVIEW_THUMB_SUBDIR = "_preview_thumbs"

# 外側寸法。QSS の min/max-height は content 寸法（枠1px*2を引く前）なので、
# setFixedHeight に同じ値を渡すと2px短いボタンになる。ここは常に外側で揃える。
UI_BUTTON_OUTER_HEIGHT = theme.BUTTON_HEIGHT        # 36
UI_CONTROL_OUTER_HEIGHT = theme.INPUT_HEIGHT        # 36


class _FolderPicker(QWidget):
    """パス入力 + 参照ボタンの複合ウィジェット"""

    folder_picked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.GAP_PAIR)
        self._edit = QLineEdit()
        self._edit.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        layout.addWidget(self._edit, 1)
        self._btn = QPushButton("参照")
        self._btn.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self._btn.setMinimumWidth(50)
        layout.addWidget(self._btn)
        self._btn.clicked.connect(self._browse)
        _setup_japanese_context_menu(self._edit)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "フォルダを選択", self._edit.text())
        if path:
            self._edit.setText(path)
            self.folder_picked.emit(path)

    def currentText(self) -> str:
        return self._edit.text().strip()

    def setText(self, text: str):
        self._edit.setText(text)

    def text(self) -> str:
        return self._edit.text().strip()

    def setFixedHeight(self, h: int):
        self._edit.setFixedHeight(h)
        self._btn.setFixedHeight(h)


def _setup_japanese_context_menu(widget):
    """ui_utils.setup_japanese_context_menu へ委譲（読取専用ガード込み）。"""
    from .ui_utils import setup_japanese_context_menu
    setup_japanese_context_menu(widget)


class NoDropPlainTextEdit(QPlainTextEdit):
    """ファイルドロップを自分で処理せずダイアログへ委譲する"""
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.ignore()   # ← 親（ダイアログ）に伝播させる
        else:
            super().dragEnterEvent(ev)

    def dragMoveEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.ignore()
        else:
            super().dragMoveEvent(ev)

    def dropEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.ignore()   # ← 親（ダイアログ）の dropEvent へ
        else:
            super().dropEvent(ev)


class LoraCardWidget(QWidget):
    """未作成LoRAサムネイルカード"""

    CARD_W = 130
    CARD_H = 160
    THUMB_SIZE = 120

    # BaseModel → バッジ背景色（表示名はフルネーム）
    _BASE_MODEL_COLORS: dict[str, str] = {
        "illustrious": "#2f6fed",
        "anima": "#c243c2",
        "pony": "#2e9e5b",
        "sdxl 1.0": "#1a8a8a",
        "sd 1.5": "#6b7280",
        "noobai": "#d97316",
        "flux.1 d": "#7c3aed",
        "qwen": "#0891b2",
        "ltxv 2.3": "#be123c",
        "other": "#64748b",
        "unknown": "#52525b",
    }

    @classmethod
    def base_model_color(cls, base_model: str) -> str:
        key = (base_model or "Unknown").strip().lower()
        return cls._BASE_MODEL_COLORS.get(key, "#2f6fed")

    def __init__(self, item_data: dict, parent=None):
        super().__init__(parent)
        self.item_data = item_data
        self.setFixedSize(self.CARD_W, self.CARD_H)
        self.setCursor(Qt.PointingHandCursor)
        self._hovered = False
        self._cached_pixmap: QPixmap | None = None
        self._pixmap_loaded = False
        bm = str(item_data.get("base_model", "") or "Unknown")
        self.setToolTip(f"{item_data.get('name', '')}\n[{bm}]")

    def _get_preview_pixmap(self) -> QPixmap | None:
        if not self._pixmap_loaded:
            self._pixmap_loaded = True
            preview = self.item_data.get("preview")
            if preview and Path(preview).exists():
                raw = QPixmap(preview)
                if not raw.isNull():
                    self._cached_pixmap = raw.scaled(
                        self.THUMB_SIZE, self.THUMB_SIZE,
                        Qt.KeepAspectRatio, Qt.SmoothTransformation,
                    )
        return self._cached_pixmap

    def enterEvent(self, ev):
        self._hovered = True
        self.update()

    def leaveEvent(self, ev):
        self._hovered = False
        self.update()

    def paintEvent(self, ev):
        from PySide6.QtGui import QPainter, QColor, QPen, QFont
        from PySide6.QtCore import QRect
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # save() なしで restore() を呼ぶと Qt が警告を出すため、
        # 対になる save() を先に呼ぶ（B3 修正）。
        p.save()

        bg = QColor(theme.HOVER_BG) if self._hovered else QColor(theme.CARD_BG)
        p.setBrush(bg)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRoundedRect(0, 0, self.CARD_W, self.CARD_H, theme.RADIUS_CARD, theme.RADIUS_CARD)

        thumb_rect = QRect(5, 5, self.THUMB_SIZE, self.THUMB_SIZE)
        preview = self.item_data.get("preview")
        px = self._get_preview_pixmap()
        if px is not None and not px.isNull():
            x = thumb_rect.x() + (self.THUMB_SIZE - px.width()) // 2
            y = thumb_rect.y() + (self.THUMB_SIZE - px.height()) // 2
            p.drawPixmap(x, y, px)
        else:
            p.setBrush(QColor(theme.PANEL_SIDE))
            p.setPen(QPen(QColor(theme.BORDER), 1))
            p.drawRoundedRect(thumb_rect, 6, 6)
            p.setPen(QColor(theme.TEXT_MUTED))
            p.setFont(QFont("Yu Gothic UI", 9))
            p.drawText(thumb_rect, Qt.AlignCenter, "No img")

        name = self.item_data.get("name", "")
        p.setPen(QColor(theme.TEXT))
        p.setFont(QFont("Yu Gothic UI", 9))
        name_rect = QRect(0, self.THUMB_SIZE + 6, self.CARD_W, 20)
        elided = p.fontMetrics().elidedText(name, Qt.ElideRight, self.CARD_W - 8)
        p.drawText(name_rect, Qt.AlignHCenter | Qt.AlignTop, elided)

        # 左上に BaseModel バッジ（対象モデル識別用）
        base_model = str(self.item_data.get("base_model", "") or "Unknown").strip() or "Unknown"
        p.setFont(QFont("Yu Gothic UI", 8, QFont.Bold))
        fm = p.fontMetrics()
        badge_h = 16
        pad_x = 5
        w = fm.horizontalAdvance(base_model) + pad_x * 2
        rect = QRect(8, 8, w, badge_h)
        bg = QColor(self.base_model_color(base_model))
        bg.setAlpha(190)
        p.setBrush(bg)
        border = QColor(theme.APP_BG)
        border.setAlpha(175)
        p.setPen(QPen(border, 1))
        p.drawRoundedRect(rect, 4, 4)
        p.setPen(QColor(theme.TEXT))
        p.drawText(rect, Qt.AlignCenter, base_model)

        p.restore()


class _ClickableThumbLabel(QLabel):
    """クリックで画像選択ダイアログを開けるサムネイル表示ラベル。"""

    clicked = Signal()

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _LoraScanWorker(UnmadeWildcardScanWorker):
    """バックグラウンドでLoRAフォルダを高速走査するワーカー（os.scandir共通化）。"""

    def __init__(self, lora_root: str, haystack: set[str]):
        super().__init__(lora_root, haystack, known_keys=haystack)


class _UnmadeLoraListModel(QAbstractListModel):
    """数千件の LoRA でも QWidget を大量生成しない軽量リストモデル。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[dict] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.items)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.items)):
            return None
        item = self.items[index.row()]
        if role == Qt.DisplayRole:
            return item.get("name", "")
        if role == Qt.ToolTipRole:
            bm = str(item.get("base_model", "") or "Unknown")
            return f"{item.get('name', '')}\n[{bm}]"
        if role == Qt.UserRole:
            return item
        return None

    def set_items(self, items: list[dict]) -> None:
        self.beginResetModel()
        self.items = list(items)
        self.endResetModel()

    def item_at(self, index: QModelIndex) -> dict | None:
        if not index.isValid() or not (0 <= index.row() < len(self.items)):
            return None
        return self.items[index.row()]


class _UnmadeLoraDelegate(QStyledItemDelegate):
    """可視領域の LoRA カードだけを描画するデリゲート（LRU サムネキャッシュ付き）。"""

    CARD_W = LoraCardWidget.CARD_W
    CARD_H = LoraCardWidget.CARD_H
    THUMB_SIZE = LoraCardWidget.THUMB_SIZE
    _CACHE_MAX = 256

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap_cache: OrderedDict[str, QPixmap | None] = OrderedDict()

    def clear_cache(self) -> None:
        self._pixmap_cache.clear()

    def sizeHint(self, option, index: QModelIndex) -> QSize:
        return QSize(self.CARD_W, self.CARD_H)

    def _get_pixmap(self, preview: str | None) -> QPixmap | None:
        if not preview:
            return None
        if preview in self._pixmap_cache:
            self._pixmap_cache.move_to_end(preview)
            return self._pixmap_cache[preview]
        px: QPixmap | None = None
        if os.path.isfile(preview):
            raw = QPixmap(preview)
            if not raw.isNull():
                px = raw.scaled(
                    self.THUMB_SIZE,
                    self.THUMB_SIZE,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
        self._pixmap_cache[preview] = px
        while len(self._pixmap_cache) > self._CACHE_MAX:
            self._pixmap_cache.popitem(last=False)
        return px

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        item = index.data(Qt.UserRole)
        if not isinstance(item, dict):
            return
        r = option.rect
        hovered = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)

        bg_color = QColor(theme.SELECTED if selected else (theme.HOVER_BG if hovered else theme.CARD_BG))
        border_color = QColor(theme.ACCENT if selected else theme.BORDER)
        painter.setBrush(bg_color)
        painter.setPen(QPen(border_color, 1))
        painter.drawRoundedRect(r.adjusted(0, 0, -1, -1), theme.RADIUS_CARD, theme.RADIUS_CARD)

        thumb_rect = QRect(r.x() + 5, r.y() + 5, self.THUMB_SIZE, self.THUMB_SIZE)
        px = self._get_pixmap(item.get("preview"))
        if px is not None and not px.isNull():
            x = thumb_rect.x() + (self.THUMB_SIZE - px.width()) // 2
            y = thumb_rect.y() + (self.THUMB_SIZE - px.height()) // 2
            painter.drawPixmap(x, y, px)
        else:
            painter.setBrush(QColor(theme.PANEL_SIDE))
            painter.setPen(QPen(QColor(theme.BORDER), 1))
            painter.drawRoundedRect(thumb_rect, 6, 6)
            painter.setPen(QColor(theme.TEXT_MUTED))
            painter.setFont(QFont("Yu Gothic UI", 9))
            painter.drawText(thumb_rect, Qt.AlignCenter, "No img")

        name = str(item.get("name", ""))
        painter.setPen(QColor(theme.TEXT))
        painter.setFont(QFont("Yu Gothic UI", 9))
        name_rect = QRect(r.x() + 4, r.y() + self.THUMB_SIZE + 6, self.CARD_W - 8, 22)
        elided = painter.fontMetrics().elidedText(name, Qt.ElideRight, name_rect.width())
        painter.drawText(name_rect, Qt.AlignHCenter | Qt.AlignTop, elided)

        base_model = str(item.get("base_model", "") or "Unknown").strip() or "Unknown"
        painter.setFont(QFont("Yu Gothic UI", 8, QFont.Bold))
        fm = painter.fontMetrics()
        badge_rect = QRect(r.x() + 8, r.y() + 8, fm.horizontalAdvance(base_model) + 10, 16)
        badge_bg = QColor(LoraCardWidget.base_model_color(base_model))
        badge_bg.setAlpha(190)
        painter.setBrush(badge_bg)
        badge_border = QColor(theme.APP_BG)
        badge_border.setAlpha(175)
        painter.setPen(QPen(badge_border, 1))
        painter.drawRoundedRect(badge_rect, 4, 4)
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(badge_rect, Qt.AlignCenter, base_model)
        painter.restore()


class UnmadeLoraGridWidget(QWidget):
    """仮想化リスト方式の未作成LoRAサムネイルグリッドパネル。"""

    lora_selected = Signal(dict)
    sort_mode_changed = Signal(str)

    def __init__(self, items: list[dict], lora_root: str = "",
                 search_haystack: set[str] | None = None,
                 sort_mode: str = "added_desc", parent=None,
                 *, auto_scan: bool = False):
        super().__init__(parent)
        self._all_items = list(items)
        self._lora_root = lora_root
        self._search_haystack: set[str] = {
            lora_name_key(h) for h in (search_haystack or set()) if lora_name_key(h)
        }
        self._show_all: bool = False
        self._scan_thread: QThread | None = None
        self._scan_worker: _LoraScanWorker | None = None
        self._scan_generation: int = 0
        self._initial_sort_mode = sort_mode
        self._auto_scan = auto_scan
        self._model = _UnmadeLoraListModel(self)
        self._delegate = _UnmadeLoraDelegate(self)
        self._build()
        if self._auto_scan and self._lora_root:
            self._status_label.setText(i18n.tr("未作成LoRAを検索中..."))
            QTimer.singleShot(0, self._rescan_folder)

    def _build(self):
        self.setObjectName("unmadeLoraPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(theme.panel("unmadeLoraPanel", theme.PANEL_SIDE))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        folder_row = QWidget()
        folder_row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        fr = QHBoxLayout(folder_row)
        fr.setContentsMargins(0, 0, 0, 0)
        fr.setSpacing(theme.GAP_PAIR)
        fr.addWidget(QLabel("LoRA:"), 0)
        self._folder_picker = _FolderPicker()
        self._folder_picker._edit.setMinimumWidth(60)
        self._folder_picker._btn.setMinimumWidth(52)
        self._folder_picker._btn.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        if self._lora_root:
            self._folder_picker.setText(Path(self._lora_root).as_posix())
        self._folder_picker.folder_picked.connect(lambda _p: self._rescan_folder())
        self._folder_picker._edit.returnPressed.connect(self._rescan_folder)
        fr.addWidget(self._folder_picker, 1)
        self._btn_rescan = QPushButton("再読込")
        self._btn_rescan.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self._btn_rescan.setMinimumWidth(68)
        self._btn_rescan.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self._btn_rescan.clicked.connect(self._rescan_folder)
        fr.addWidget(self._btn_rescan, 0)
        layout.addWidget(folder_row)

        self._sort_combo = QComboBox()
        self._sort_combo.addItem("名前順", "name")
        self._sort_combo.addItem("追加日（新しい順）", "added_desc")
        self._sort_combo.addItem("更新日（新しい順）", "modified_desc")
        self._sort_combo.addItem("フォルダ順", "folder")
        self._sort_combo.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        self._sort_combo.currentIndexChanged.connect(self._apply_sort)
        idx = self._sort_combo.findData(self._initial_sort_mode)
        if idx >= 0:
            self._sort_combo.setCurrentIndex(idx)
        layout.addWidget(self._sort_combo)

        self._chk_show_all = QCheckBox("全LoRAを表示（作成済み含む）")
        self._chk_show_all.setChecked(False)
        self._chk_show_all.setFixedHeight(26)
        self._chk_show_all.toggled.connect(self._on_show_all_toggled)
        layout.addWidget(self._chk_show_all)

        self._search = QLineEdit()
        self._search.setPlaceholderText("LoRAを検索...")
        self._search.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        self._search.textChanged.connect(self._apply_filter)
        layout.addWidget(self._search)
        _setup_japanese_context_menu(self._search)

        self._model_combo = QComboBox()
        self._model_combo.addItem("モデル: すべて", "")
        self._model_combo.addItem("Illustrious", "illustrious")
        self._model_combo.addItem("Anima", "anima")
        self._model_combo.addItem("Pony", "pony")
        self._model_combo.addItem("SDXL 1.0", "sdxl 1.0")
        self._model_combo.addItem("SD 1.5", "sd 1.5")
        self._model_combo.addItem("NoobAI", "noobai")
        self._model_combo.addItem("Flux.1 D", "flux.1 d")
        self._model_combo.addItem("Other", "other")
        self._model_combo.addItem("Unknown", "unknown")
        self._model_combo.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        self._model_combo.currentIndexChanged.connect(self._apply_filter)
        layout.addWidget(self._model_combo)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; background: transparent; border: none;"
        )
        layout.addWidget(self._status_label)

        self._list_view = QListView()
        self._list_view.setModel(self._model)
        self._list_view.setItemDelegate(self._delegate)
        self._list_view.setViewMode(QListView.IconMode)
        self._list_view.setResizeMode(QListView.Adjust)
        self._list_view.setMovement(QListView.Static)
        self._list_view.setWrapping(True)
        self._list_view.setUniformItemSizes(True)
        self._list_view.setLayoutMode(QListView.Batched)
        self._list_view.setBatchSize(32)
        self._list_view.setSpacing(6)
        self._list_view.setMouseTracking(True)
        self._list_view.setFrameShape(QListView.NoFrame)
        self._list_view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list_view.setStyleSheet(
            "QListView{background:transparent;border:none}"
            f"QScrollBar:vertical{{background:{theme.APP_BG};width:8px}}"
            f"QScrollBar::handle:vertical{{background:{theme.SURFACE_RAISED};border-radius:4px;min-height:30px}}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0}"
        )
        self._list_view.clicked.connect(self._on_item_clicked)
        layout.addWidget(self._list_view, 1)

        self._apply_sort()

    def _on_item_clicked(self, index: QModelIndex) -> None:
        item = self._model.item_at(index)
        if item is not None:
            self.lora_selected.emit(item)

    def _update_status_label(self, shown_count: int) -> None:
        if not hasattr(self, "_status_label"):
            return
        if self._scan_thread is not None and self._scan_thread.isRunning():
            self._status_label.setText(i18n.tr("未作成LoRAを検索中..."))
            return
        if shown_count == 0 and not self._all_items:
            cur_root = (
                self._folder_picker.text() if hasattr(self, "_folder_picker") else self._lora_root
            ).strip()
            if not cur_root:
                self._status_label.setText(i18n.tr("LoRAフォルダ未設定（上の「参照」から選択してください）"))
                return
            if not Path(cur_root).is_dir():
                self._status_label.setText(i18n.tr("LoRAフォルダが見つかりません（上の「参照」から変更してください）"))
                return
        if self._show_all:
            self._status_label.setText(i18n.tr("全LoRA: {count}件").format(count=shown_count))
        else:
            self._status_label.setText(i18n.tr("未作成LoRA: {count}件").format(count=shown_count))

    def _apply_filter(self, *_):
        raw_q = self._search.text() if hasattr(self, "_search") else ""
        compiled = compile_simple_text_query(raw_q)
        model_filter = ""
        if hasattr(self, "_model_combo"):
            model_filter = (self._model_combo.currentData() or "").strip().lower()
        filtered: list[dict] = []
        for item in self._all_items:
            name = str(item.get("name", ""))
            if not compiled.is_empty and not compiled.matches(name):
                continue
            if model_filter:
                bm = str(item.get("base_model", "") or "Unknown").strip().lower()
                if bm != model_filter:
                    continue
            filtered.append(item)
        self._model.set_items(filtered)
        self._update_status_label(len(filtered))

    def _apply_sort(self):
        """プルダウンで選択された並び順で _all_items を並び替え、モデルを更新する"""
        if not hasattr(self, "_sort_combo"):
            return
        mode = self._sort_combo.currentData()
        if not mode:
            return
        self._all_items.sort(key=lambda item: self._sort_key(item, mode))
        self._apply_filter()
        self.sort_mode_changed.emit(mode)

    def _rebuild_grid(self):
        self._delegate.clear_cache()
        self._apply_sort()

    def _on_show_all_toggled(self, checked: bool):
        self._show_all = checked
        self._rescan_folder()

    def stop_scan(self, timeout_ms: int = 5000) -> bool:
        """進行中の LoRA 再スキャンスレッドを安全に停止・待機する。"""
        if self._scan_worker is not None:
            self._scan_worker.cancel()
        if self._scan_thread is not None and self._scan_thread.isRunning():
            self._scan_thread.quit()
            if not self._scan_thread.wait(timeout_ms):
                return False
        self._cleanup_scan()
        return True

    def _rescan_folder(self):
        lora_root = self._folder_picker.text().strip()
        self._lora_root = lora_root
        if not lora_root or not Path(lora_root).is_dir():
            self._all_items = []
            self._model.set_items([])
            self._update_status_label(0)
            return
        if self._scan_thread is not None and self._scan_thread.isRunning():
            if not self.stop_scan(timeout_ms=3000):
                return
        self._scan_generation += 1
        gen = self._scan_generation
        self._btn_rescan.setEnabled(False)
        self._btn_rescan.setText("読込中...")
        self._status_label.setText(i18n.tr("未作成LoRAを検索中..."))
        self._scan_thread = QThread(self)
        self._scan_worker = _LoraScanWorker(
            lora_root,
            set() if self._show_all else self._search_haystack,
        )
        self._scan_worker.moveToThread(self._scan_thread)
        self._scan_thread.started.connect(self._scan_worker.run)
        self._scan_worker.finished.connect(lambda items, g=gen: self._on_rescan_finished(items, g))
        self._scan_worker.failed.connect(lambda msg, g=gen: self._on_rescan_failed(msg, g))
        self._scan_worker.finished.connect(lambda _items, g=gen: self._cleanup_scan(g))
        self._scan_worker.failed.connect(lambda _msg, g=gen: self._cleanup_scan(g))
        self._scan_thread.start()

    def _on_rescan_finished(self, items: list[dict], gen: int | None = None):
        if gen is not None and gen != self._scan_generation:
            return
        self._all_items = items
        self._cleanup_scan(gen)
        self._rebuild_grid()

    def _on_rescan_failed(self, message: str, gen: int | None = None):
        if gen is not None and gen != self._scan_generation:
            return
        self._cleanup_scan(gen)
        self._status_label.setText(f"検索エラー: {message}")

    def _cleanup_scan(self, gen: int | None = None):
        if gen is not None and gen != self._scan_generation:
            return
        if self._scan_thread is not None:
            self._scan_thread.quit()
            self._scan_thread.wait(2000)
            self._scan_thread.deleteLater()
        if self._scan_worker is not None:
            self._scan_worker.deleteLater()
        self._scan_thread = None
        self._scan_worker = None
        self._btn_rescan.setEnabled(True)
        self._btn_rescan.setText("再読込")

    def _sort_key(self, item: dict, mode: str):
        if mode == "added_desc":
            return -self._get_timestamp(item, ("ctime", "added", "added_at", "created", "created_at"), use_ctime=True)
        if mode == "modified_desc":
            return -self._get_timestamp(item, ("mtime", "modified", "modified_at", "updated", "updated_at"), use_ctime=False)
        if mode == "folder":
            return (self._get_folder(item).lower(), (item.get("name", "") or "").lower())
        return (item.get("name", "") or "").lower()

    @staticmethod
    def _get_folder(item: dict) -> str:
        folder = item.get("folder")
        if folder:
            return str(folder)
        path = item.get("path")
        if path:
            try:
                return Path(path).parent.name
            except Exception:
                pass
        return ""

    @staticmethod
    def _to_timestamp(value) -> float | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                from datetime import datetime
                return datetime.fromisoformat(value).timestamp()
            except Exception:
                return None
        return None

    def _get_timestamp(self, item: dict, keys: tuple[str, ...], use_ctime: bool) -> float:
        for key in keys:
            ts = self._to_timestamp(item.get(key))
            if ts is not None:
                return ts
        # タイムスタンプを持たない旧形式dictが渡された場合のみ stat へフォールバック
        path = item.get("path")
        if path:
            try:
                st = os.stat(path)
                val = getattr(st, "st_ctime", st.st_mtime) if use_ctime else st.st_mtime
                item["ctime" if use_ctime else "mtime"] = val
                return val
            except OSError:
                pass
        return 0.0

    def remove_by_name(self, name: str):
        for i, item in enumerate(self._all_items):
            if item.get("name") == name:
                self._all_items.pop(i)
                self._apply_filter()
                break

    def is_empty(self) -> bool:
        return len(self._all_items) == 0


# ─── キャラクタータブ内容クラス ────────────────────────────────────


class CharacterTabContent(QWidget):
    """1つのキャラクタータブのUIとロジックをカプセル化するウィジェット。

    全タブ（初期キャラクタータブ含む）はこのクラスのインスタンスを持つ。
    タブ名と保存先はダイアログを閉じても保持される。
    中身（衣装・プロンプト等）は毎回空で初期化される。
    """

    THUMB_MAX_W = 200
    THUMB_MAX_H = 240

    def __init__(self, settings: AppSettings, repo: WildcardRepository,
                 api: ThumbnailApiClient, folder_map: dict[str, set[str]],
                 default_root: str = "", parent=None,
                 on_create=None, on_cancel=None, lora_weight_names_provider=None,
                 before_generation=None, after_generation=None,
                 base_map: dict[str, str] | None = None):
        super().__init__(parent)
        self._settings = settings
        self._repo = repo
        self._api = api
        self._base_map = base_map
        self._builtin_characters: list[dict[str, str]] = load_thumbnail_characters()
        self._lora_weight_names_provider = lora_weight_names_provider
        self._before_generation = before_generation
        self._after_generation = after_generation
        self._folder_map = folder_map
        # ダイアログ下部の [キャンセル][作成] をサイドバー最下部に置くためのコールバック
        self._dlg_on_create = on_create
        self._dlg_on_cancel = on_cancel

        # 衣装データ
        self._costumes: list[dict] = []
        self._prev_costume_row: int = -1

        # サムネイル
        self._thumb_path: str | None = None
        self._selected_thumbnail_path: str | None = None
        self._thumb_thread: QThread | None = None
        self._thumb_worker: SingleThumbnailWorker | None = None
        self._thumb_gen_row: int | None = None  # 生成開始時点の衣装行（完了時にcurrentRowを使わない）
        self._thumb_gen_target: dict | None = None  # 衣装追加・削除でインデックスがずれても対象を特定する
        self._batch_gen_targets: list[dict] = []
        self._batch_gen_errors: list[str] = []

        # アニメーション
        self._btn_gen: QPushButton | None = None
        self._btn_gen_all: QPushButton | None = None
        self._thumb_loading_timer = QTimer(self)
        self._thumb_loading_timer.setInterval(120)
        self._thumb_loading_timer.timeout.connect(self._advance_thumb_loading)
        self._thumb_loading_frames = ["[    ]", "[=   ]", "[==  ]", "[=== ]", "[ ===]", "[  ==]", "[   =]"]
        self._thumb_loading_frame = 0
        self._thumb_loading_active = False
        self._thumb_loading_message = "サムネイル生成中..."
        self._batch_gen_queue: list[int] = []
        self._batch_gen_active = False

        # 結合モード
        self._merge_mode = "replace"

        # タグ同期フラグ
        self._syncing_tags = False

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._build(default_root)

    # ── UI構築 ──────────────────────────────────────────────────

    def _build(self, default_root: str = ""):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        # ── 上段: カード名 / 保存先 ─────────────────────────
        header = QWidget()
        hg = QGridLayout(header)
        hg.setContentsMargins(6, 0, 6, 4)
        hg.setHorizontalSpacing(8)
        hg.setVerticalSpacing(4)
        hg.setColumnStretch(1, 1)
        hg.setColumnStretch(3, 2)

        lbl_top_name = QLabel(i18n.tr("ファイル名（ベース名）:"))
        lbl_top_name.setStyleSheet(theme.heading())
        hg.addWidget(lbl_top_name, 0, 0)
        self.inp_name = QLineEdit()
        self.inp_name.setPlaceholderText("例: Alice")
        self.inp_name.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        hg.addWidget(self.inp_name, 0, 1)

        lbl_top_folder = QLabel("保存先:")
        lbl_top_folder.setStyleSheet(theme.heading())
        hg.addWidget(lbl_top_folder, 0, 2)
        self.inp_folder = self._make_folder(default_root)
        hg.addWidget(self.inp_folder, 0, 3)

        outer.addWidget(header)

        # ── 中段: 衣装一覧(左) | 衣装詳細(右) + サムネ ────
        mid_splitter = QSplitter(Qt.Horizontal)
        mid_splitter.setChildrenCollapsible(False)
        mid_splitter.setHandleWidth(6)
        mid_splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        # 左: 衣装一覧 + 結合モード
        left_container = QWidget()
        left_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(6, 0, 4, 0)
        left_layout.setSpacing(6)

        list_box = QGroupBox("カード一覧")
        list_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        list_layout = QVBoxLayout(list_box)
        list_layout.setContentsMargins(8, 8, 8, 8)
        list_layout.setSpacing(6)
        self.costume_list = QListWidget()
        self.costume_list.setProperty("i18n_skip_items", True)
        self.costume_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.costume_list.currentRowChanged.connect(self._costume_row_changing)
        self.costume_list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        list_layout.addWidget(self.costume_list)
        left_layout.addWidget(list_box, 1)

        # 結合モード
        merge_group = QGroupBox("結合モード")
        merge_layout = QVBoxLayout(merge_group)
        merge_layout.setContentsMargins(8, 8, 8, 8)
        merge_layout.setSpacing(8)
        merge_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        radio_row = QHBoxLayout()
        radio_row.setSpacing(12)
        self.radio_replace = QRadioButton("選択")
        self.radio_replace.setChecked(True)
        self.radio_replace.toggled.connect(lambda c: setattr(self, "_merge_mode", "replace") if c else None)
        self.radio_append_up = QRadioButton("上に追加")
        self.radio_append_up.toggled.connect(lambda c: setattr(self, "_merge_mode", "append_up") if c else None)
        self.radio_append_down = QRadioButton("下に追加")
        self.radio_append_down.toggled.connect(lambda c: setattr(self, "_merge_mode", "append_down") if c else None)
        radio_row.addWidget(self.radio_replace)
        radio_row.addWidget(self.radio_append_up)
        radio_row.addWidget(self.radio_append_down)
        radio_row.addStretch(1)
        merge_layout.addLayout(radio_row)

        # 結合ボタン群
        btns = QWidget()
        btns_l = QHBoxLayout(btns)
        btns_l.setContentsMargins(0, 0, 0, 0)
        btns_l.setSpacing(theme.GAP_PAIR)
        self.btn_merge = QPushButton("結合")
        self.btn_merge.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self.btn_merge.clicked.connect(self._on_merge)
        btns_l.addWidget(self.btn_merge)
        self.btn_merge_all = QPushButton("すべて結合")
        self.btn_merge_all.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self.btn_merge_all.clicked.connect(self._merge_all)
        btns_l.addWidget(self.btn_merge_all)
        self.btn_expand_merge = QPushButton("展開結合")
        self.btn_expand_merge.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self.btn_expand_merge.clicked.connect(self._expand_merge)
        self.btn_expand_merge.setToolTip("展開結合には2つ以上のカードが必要です")
        btns_l.addWidget(self.btn_expand_merge)
        merge_layout.addWidget(btns)

        # 衣装追加/削除ボタン
        costume_btn_row = QHBoxLayout()
        costume_btn_row.setContentsMargins(0, 0, 0, 0)
        costume_btn_row.setSpacing(theme.GAP_PAIR)
        self.btn_add = QPushButton("+ カード追加")
        self.btn_add.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self.btn_add.clicked.connect(self._add_costume)
        costume_btn_row.addWidget(self.btn_add)
        self.btn_del = QPushButton("- カード削除")
        self.btn_del.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self.btn_del.clicked.connect(self._del_costume)
        costume_btn_row.addWidget(self.btn_del)
        costume_btn_row.addStretch(1)
        merge_layout.addLayout(costume_btn_row)

        left_layout.addSpacing(6)
        left_layout.addWidget(merge_group)
        self.btn_expand_merge.setEnabled(False)

        mid_splitter.addWidget(left_container)

        # 右: 衣装詳細 + サムネ横並び
        right_container = QWidget()
        right_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        right_h = QHBoxLayout(right_container)
        right_h.setContentsMargins(4, 0, 6, 0)
        right_h.setSpacing(10)

        # 右-左: 衣装詳細
        det = QGroupBox("カード詳細")
        det.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        det_v = QVBoxLayout(det)
        det_v.setContentsMargins(10, 8, 10, 10)
        det_v.setSpacing(8)

        lbl_name = QLabel(i18n.tr("バリエーション名（任意・衣装名など）:"))
        lbl_name.setStyleSheet(theme.heading())
        det_v.addWidget(lbl_name)
        self.inp_cname = QLineEdit()
        self.inp_cname.setPlaceholderText(i18n.tr("省略可（空欄なら _01 等の連番）"))
        self.inp_cname.setFixedHeight(UI_CONTROL_OUTER_HEIGHT)
        det_v.addWidget(self.inp_cname)

        lbl_prompt = QLabel("プロンプト:")
        lbl_prompt.setStyleSheet(theme.heading())
        det_v.addWidget(lbl_prompt)
        self.inp_prompt = NoDropPlainTextEdit()
        self.inp_prompt.setPlaceholderText("カンマ区切り")
        self.inp_prompt.textChanged.connect(self._autosave_current_costume)
        det_v.addWidget(self.inp_prompt, 1)

        # タグ一覧エリア
        tag_header = QHBoxLayout()
        tag_header.setContentsMargins(0, 2, 0, 0)
        tag_header.setSpacing(theme.GAP_PAIR)
        lbl_tags = QLabel("プロンプトタグ")
        lbl_tags.setStyleSheet(theme.heading())
        tag_header.addWidget(lbl_tags)
        self.tag_editor = TagEditorWidget()
        self.tag_editor.help_label.hide()
        self.tag_editor.tagsChanged.connect(self._on_tags_changed)
        self.tag_editor.tagCopied.connect(self._show_copied_tip)
        self.btn_delete_mode = QPushButton("削除モード")
        self.btn_delete_mode.setStyleSheet(theme.button("secondary", content_height=26))
        self.btn_delete_mode.setMinimumWidth(76)
        self.btn_delete_mode.setCheckable(True)
        self.btn_delete_mode.toggled.connect(self._toggle_delete_mode)
        self.btn_delete_selected = QPushButton("選択削除")
        self.btn_delete_selected.setStyleSheet(theme.danger_button(content_height=26))
        self.btn_delete_selected.setMinimumWidth(76)
        self.btn_delete_selected.setVisible(False)
        self.btn_delete_selected.clicked.connect(self._delete_selected_tags)
        tag_header.addStretch(1)
        tag_header.addWidget(self.btn_delete_selected)
        tag_header.addWidget(self.btn_delete_mode)
        det_v.addLayout(tag_header)
        det_v.addWidget(self.tag_editor)

        right_h.addWidget(det, 1)

        # 右-右: サムネ + LoRA
        right_h.addWidget(self._build_sidebar())

        mid_splitter.addWidget(right_container)
        mid_splitter.setSizes([220, 780])

        outer.addWidget(mid_splitter, 1)

        # コンテキストメニューを日本語化
        _setup_japanese_context_menu(self.inp_name)
        _setup_japanese_context_menu(self.inp_cname)
        _setup_japanese_context_menu(self.inp_prompt)

    def _build_sidebar(self) -> QWidget:
        """サムネ + LoRA + 生成ボタンのサイドバー"""
        w = QWidget()
        w.setFixedWidth(256)
        outer = QVBoxLayout(w)
        # 左隣の QGroupBox（margin-top: 14px）の上辺とプレビュー枠の上端を揃える
        outer.setContentsMargins(0, 14, 0, 0)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setObjectName("sidebarScrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea{background:transparent;border:none}"
            "QScrollArea > QWidget > QWidget{background:transparent}"
            f"QScrollBar:vertical{{background:{theme.APP_BG};width:8px}}"
            f"QScrollBar::handle:vertical{{background:{theme.SURFACE_RAISED};border-radius:4px;min-height:30px}}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0}"
        )

        body = QWidget()
        body.setMaximumWidth(244)
        body.setStyleSheet("background:transparent;")
        g = QVBoxLayout(body)
        g.setContentsMargins(0, 0, 10, 0)
        g.setSpacing(8)

        self.thumb = _ClickableThumbLabel("サムネイルなし")
        self.thumb.setFixedSize(self.THUMB_MAX_W, self.THUMB_MAX_W)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setToolTip(i18n.tr("クリックして画像を選択（またはドロップ）"))
        self.thumb.clicked.connect(self._pick_thumb)
        self.thumb.setStyleSheet(
            f"background:{theme.PANEL_MAIN};border:1px solid {theme.BORDER};"
            f"border-radius:{theme.RADIUS_CARD}px;color:{theme.TEXT_SUBTLE};"
        )
        g.addWidget(self.thumb, 0, Qt.AlignHCenter)

        lora_row = QWidget()
        lora_row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lr = QVBoxLayout(lora_row)
        lr.setContentsMargins(0, 2, 0, 0)
        lr.setSpacing(4)
        lbl_lora = QLabel("LoRA:")
        lbl_lora.setStyleSheet(theme.heading())
        lr.addWidget(lbl_lora)
        self.inp_lora = NoDropPlainTextEdit()
        self.inp_lora.setPlaceholderText("<lora:name:1>")
        self.inp_lora.setFixedHeight(58)
        self.inp_lora.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lr.addWidget(self.inp_lora)
        g.addWidget(lora_row)

        # モデルプリセット＋内蔵版権キャラ（サムネイル生成＆プロンプト挿入）
        lbl_preset = QLabel(i18n.tr("モデルプリセット:"))
        lbl_preset.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE + 1}px;")
        g.addWidget(lbl_preset)
        self.cmb_thumb_preset = NoWheelComboBox()
        self.cmb_thumb_preset.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_thumb_preset.setMinimumContentsLength(8)
        self.cmb_thumb_preset.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.cmb_thumb_preset.setMinimumWidth(0)
        self.cmb_thumb_preset.addItem(i18n.tr("既定（API設定）"), "")
        self.cmb_thumb_preset.addItem(i18n.tr("自動判定"), PRESET_MODE_AUTO)
        for pid in PRESET_ORDER:
            preset = THUMBNAIL_PRESETS.get(pid)
            if preset is not None:
                self.cmb_thumb_preset.addItem(preset.label, preset.id)
        g.addWidget(self.cmb_thumb_preset)

        lbl_char = QLabel(i18n.tr("モデル内蔵キャラ（版権）:"))
        lbl_char.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE + 1}px;")
        g.addWidget(lbl_char)
        char_row = QHBoxLayout()
        char_row.setContentsMargins(0, 0, 0, 0)
        char_row.setSpacing(4)
        self.cmb_builtin_char = NoWheelComboBox()
        self.cmb_builtin_char.setProperty("i18n_skip", True)
        self.cmb_builtin_char.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_builtin_char.setMinimumContentsLength(8)
        self.cmb_builtin_char.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.cmb_builtin_char.setMinimumWidth(0)
        self.cmb_builtin_char.view().setMinimumWidth(280)
        self.cmb_builtin_char.addItem(i18n.tr("指定なし"), "")
        self.cmb_builtin_char.addItem(i18n.tr("ランダム（生成時）"), "__random__")
        for ch in self._builtin_characters:
            self.cmb_builtin_char.addItem(ch["label"], ch["tag"])
        self.btn_insert_builtin_char = QPushButton(i18n.tr("プロンプトへ挿入"))
        self.btn_insert_builtin_char.setStyleSheet(theme.button("secondary", content_height=26, font_size=theme.SMALL_SIZE))
        self.btn_insert_builtin_char.setEnabled(False)
        self.btn_insert_builtin_char.clicked.connect(self._insert_builtin_char_to_prompt)
        self.cmb_builtin_char.currentIndexChanged.connect(
            lambda _i: self.btn_insert_builtin_char.setEnabled(bool(self.cmb_builtin_char.currentData()))
        )
        char_row.addWidget(self.cmb_builtin_char, 1)
        g.addLayout(char_row)
        g.addWidget(self.btn_insert_builtin_char)

        self.chk_use_random_wc = QCheckBox("ランダムワイルドカードを使用")
        self.chk_use_random_wc.setChecked(False)
        g.addWidget(self.chk_use_random_wc)

        self._btn_gen = QPushButton("サムネイル生成")
        self._btn_gen.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self._btn_gen.clicked.connect(self._gen_thumb)
        g.addWidget(self._btn_gen)

        self._btn_gen_all = QPushButton("すべて作成")
        self._btn_gen_all.setFixedHeight(UI_BUTTON_OUTER_HEIGHT)
        self._btn_gen_all.clicked.connect(self._gen_all_thumbs)
        g.addWidget(self._btn_gen_all)

        g.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # ダイアログ下部の [キャンセル][作成]（サイズ・見た目はそのまま右列最下部へ）
        if self._dlg_on_create is not None:
            brow = QHBoxLayout()
            brow.setContentsMargins(0, 0, 0, 0)
            brow.setSpacing(8)
            btn_c = QPushButton("キャンセル")
            btn_c.setFixedHeight(theme.BUTTON_HEIGHT)
            btn_c.setMinimumWidth(80)
            btn_c.setStyleSheet(theme.button("secondary"))
            if self._dlg_on_cancel is not None:
                btn_c.clicked.connect(self._dlg_on_cancel)
            brow.addWidget(btn_c)
            btn_ok = QPushButton("作成")
            btn_ok.setFixedHeight(theme.BUTTON_HEIGHT)
            btn_ok.setMinimumWidth(80)
            btn_ok.setStyleSheet(theme.button("primary"))
            btn_ok.clicked.connect(self._dlg_on_create)
            brow.addWidget(btn_ok)
            outer.addLayout(brow)
        return w

    def _make_folder(self, default_root: str = "") -> _FolderPicker:
        picker = _FolderPicker()
        default = default_root or self._settings.random_character_root
        if default:
            picker.setText(Path(default).as_posix())
        else:
            picker.setText(Path(self._settings.library_root).as_posix())
        return picker

    # ── 衣装管理 ────────────────────────────────────────────────

    def _pick_builtin_char_tag(self) -> str | None:
        data = str(self.cmb_builtin_char.currentData() or "")
        if not data:
            return None
        if data == "__random__":
            if not self._builtin_characters:
                return None
            return random.choice(self._builtin_characters)["tag"]
        return data

    def _insert_builtin_char_to_prompt(self) -> None:
        tag = self._pick_builtin_char_tag()
        if not tag:
            return
        cur = self.inp_prompt.toPlainText().strip()
        if not cur:
            self.inp_prompt.setPlainText(tag)
        elif tag not in cur:
            self.inp_prompt.setPlainText(f"{tag}, {cur}")

    @staticmethod
    def _prepend_char_after_loras(prompt: str, char_tag: str) -> str:
        text = prompt.strip()
        leading = re.match(r"^(?:\s*<lora:[^>]+>\s*,?\s*)+", text, flags=re.IGNORECASE)
        if leading:
            prefix = leading.group(0).rstrip(" ,")
            rest = text[leading.end():].lstrip(" ,")
            return f"{prefix}, {char_tag}, {rest}" if rest else f"{prefix}, {char_tag}"
        return f"{char_tag}, {text}" if text else char_tag

    def _resolve_thumb_generation_params(
        self,
        entry: WildcardEntry,
        prompt: str,
    ) -> tuple[str, object | None, str | None, str]:
        preset_mode = str(self.cmb_thumb_preset.currentData() or "")
        char_tag = self._pick_builtin_char_tag()
        if preset_mode:
            preset, _mixed = resolve_preset_for_entry(
                entry,
                self._base_map,
                preset_mode=preset_mode,
            )
            return prompt, preset, char_tag, ("builtin" if char_tag else "")
        effective_prompt = self._prepend_char_after_loras(prompt, char_tag) if char_tag else prompt
        return effective_prompt, None, None, ""

    def _capture_unlisted_input_if_needed(self) -> bool:
        """一覧が空のまま右欄に入力されている内容を1件目として安全に取り込む。"""
        if self._costumes:
            return False
        prompt = self.inp_prompt.toPlainText()
        cname = self.inp_cname.text().strip()
        if not (prompt.strip() or cname or self._selected_thumbnail_path):
            return False
        item: dict = {"name": cname or "1", "prompt": prompt, "tags": []}
        if self._selected_thumbnail_path:
            item["thumbnail"] = self._selected_thumbnail_path
        self._costumes.append(item)
        self.costume_list.blockSignals(True)
        self.costume_list.addItem(item["name"])
        self.costume_list.setCurrentRow(0)
        self.costume_list.blockSignals(False)
        self._prev_costume_row = 0
        self._update_expand_merge_state()
        return True

    def _add_costume(self):
        if not self._costumes:
            # 入力済みの内容があれば消さずに1件目として保持する
            if self._capture_unlisted_input_if_needed():
                return
            self._costumes.append({"name": "1", "prompt": "", "tags": []})
            self.costume_list.addItem("1")
            self.costume_list.setCurrentRow(0)
            self._update_expand_merge_state()
            return
        self._save_detail()
        n = len(self._costumes) + 1
        self._costumes.append({"name": f"{n}", "prompt": "", "tags": []})
        self.costume_list.addItem(f"{n}")
        self.costume_list.setCurrentRow(n - 1)
        self._update_expand_merge_state()

    def _del_costume(self):
        if not self._costumes:
            return
        if len(self._costumes) == 1:
            self._costumes[0] = {"name": "1", "prompt": "", "tags": []}
            self._rebuild_costume_list(select_row=0)
            self._clear_thumb_pixmap()
            self._update_expand_merge_state()
            return
        row = self.costume_list.currentRow()
        if row < 0:
            return
        self._save_detail()
        self._costumes.pop(row)
        self._rebuild_costume_list(select_row=row)
        self._update_expand_merge_state()

    def _costume_row_changing(self, new_row: int):
        self._save_detail_for_row(self._prev_costume_row)
        self._prev_costume_row = new_row
        if 0 <= new_row < len(self._costumes):
            self._load_detail(new_row)

    def _load_detail(self, row: int):
        c = self._costumes[row]
        self.inp_cname.setText(c["name"].replace("衣装", "") if c["name"].startswith("衣装") else c["name"])
        self.inp_prompt.blockSignals(True)
        self.inp_prompt.setPlainText(c["prompt"])
        self.inp_prompt.blockSignals(False)
        self._sync_prompt_to_tags()
        thumb_path = c.get("thumbnail")
        if thumb_path and Path(thumb_path).exists():
            self._set_thumb(thumb_path)
        else:
            self._clear_thumb_pixmap()

    def _autosave_current_costume(self):
        if not self._costumes:
            if self.inp_prompt.toPlainText().strip():
                self._capture_unlisted_input_if_needed()
                self._sync_prompt_to_tags()
            return
        row = self.costume_list.currentRow()
        if 0 <= row < len(self._costumes):
            self._costumes[row]["prompt"] = self.inp_prompt.toPlainText()
            self._sync_prompt_to_tags()

    def _save_detail(self):
        self._save_detail_for_row(self.costume_list.currentRow())

    def _save_detail_for_row(self, row: int):
        if row < 0 or row >= len(self._costumes):
            return
        nm = self.inp_cname.text().strip()
        new_name = f"{row+1}" if not nm else nm
        # バリエーション名を変更してもプレビュー済みサムネイルは消さずに保持する
        self._costumes[row]["name"] = new_name
        self._costumes[row]["prompt"] = self.inp_prompt.toPlainText()
        item = self.costume_list.item(row)
        if item:
            item.setText(self._costumes[row]["name"])

    def _rebuild_costume_list(self, select_row: int = -1):
        self.costume_list.blockSignals(True)
        self.costume_list.clear()
        for c in self._costumes:
            self.costume_list.addItem(c["name"])
        new_row = -1
        if self._costumes:
            new_row = max(0, min(select_row, len(self._costumes) - 1))
            self.costume_list.setCurrentRow(new_row)
        self.costume_list.blockSignals(False)
        if new_row >= 0:
            self._prev_costume_row = new_row
            self._load_detail(new_row)
        else:
            self._prev_costume_row = -1
            self.inp_cname.clear()
            self.inp_prompt.blockSignals(True)
            self.inp_prompt.clear()
            self.inp_prompt.blockSignals(False)

    # ── 結合 ────────────────────────────────────────────────────

    def _on_merge(self):
        sel_items = self.costume_list.selectedItems()
        if not sel_items:
            return
        self._save_detail()
        target_row = None
        if len(sel_items) == 1:
            row = self.costume_list.row(sel_items[0])
            if self._merge_mode == "append_up" and row > 0:
                above = self._costumes[row - 1]["prompt"]
                cur = self._costumes[row]["prompt"]
                self._costumes[row - 1]["prompt"] = f"{above.rstrip()}, {cur.lstrip()}" if above and cur else (above or cur)
                self._costumes.pop(row)
                target_row = row - 1
            elif self._merge_mode == "append_down" and row < len(self._costumes) - 1:
                cur = self._costumes[row]["prompt"]
                below = self._costumes[row + 1]["prompt"]
                self._costumes[row]["prompt"] = f"{cur.rstrip()}, {below.lstrip()}" if cur and below else (cur or below)
                self._costumes.pop(row + 1)
                target_row = row
        else:
            sel_rows = sorted([self.costume_list.row(it) for it in sel_items])
            target = sel_rows[0]
            merged = ", ".join(self._costumes[r]["prompt"] for r in sel_rows if self._costumes[r]["prompt"])
            self._costumes[target]["prompt"] = merged
            for r in reversed(sel_rows):
                if r != target:
                    self._costumes.pop(r)
            target_row = target
        if target_row is None:
            return
        self._rebuild_costume_list(select_row=target_row)

    def _merge_all(self):
        count = self.costume_list.count()
        if count <= 1:
            return
        self.costume_list.selectAll()
        self._on_merge()

    def _expand_merge(self):
        row = self.costume_list.currentRow()
        if row < 0 or len(self._costumes) < 2:
            return
        self._save_detail_for_row(row)
        axis = self._costumes[row]
        others = [c for i, c in enumerate(self._costumes) if i != row]
        if not others:
            return
        confirm = QMessageBox.question(
            self, "展開結合確認",
            f"カード「{axis['name']}」を軸に展開結合します。\n"
            f"軸カードと他の{len(others)}個のカードは削除され、{len(others)}個の新しいカードが生成されます。\nよろしいですか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if confirm != QMessageBox.Yes:
            return
        new_costumes = []
        for other in others:
            new_name = f"{axis['name']}+{other['name']}"
            new_prompt = f"{axis['prompt']}, {other['prompt']}" if axis['prompt'] and other['prompt'] else (axis['prompt'] or other['prompt'])
            new_costumes.append({"name": new_name, "prompt": new_prompt, "tags": []})
        self._costumes = new_costumes
        self._rebuild_costume_list(select_row=0)
        self._update_expand_merge_state()

    def _update_expand_merge_state(self):
        count = self.costume_list.count()
        self.btn_expand_merge.setEnabled(count >= 2)

    # ── タグ ────────────────────────────────────────────────────

    def _on_tags_changed(self):
        if self._syncing_tags:
            return
        self._syncing_tags = True
        tags = self.tag_editor.tags()
        self.inp_prompt.setPlainText(", ".join(tags))
        self._syncing_tags = False
        self._autosave_current_costume()

    def _sync_prompt_to_tags(self):
        if self._syncing_tags:
            return
        self._syncing_tags = True
        text = self.inp_prompt.toPlainText()
        tags = [t.strip() for t in text.split(",") if t.strip()]
        self.tag_editor.set_tags(tags)
        self._syncing_tags = False

    def _toggle_delete_mode(self, checked: bool):
        if checked:
            self.tag_editor.set_editable(True)
            self.btn_delete_mode.setStyleSheet(theme.danger_button(content_height=26))
            self.tag_editor.border_frame.setStyleSheet(
                "#tagBorderFrame {"
                f" background: {theme.DANGER_BG};"
                f" border: {self.tag_editor._BORDER_WIDTH}px solid {theme.DANGER};"
                f" border-radius: {theme.RADIUS_PANEL}px;"
                "}"
            )
            self.btn_delete_selected.setVisible(True)
        else:
            self.tag_editor.set_editable(False)
            self.btn_delete_mode.setStyleSheet(theme.button("secondary", content_height=26))
            self.tag_editor.border_frame.setStyleSheet(
                "#tagBorderFrame {"
                f" background: {theme.PANEL_MAIN};"
                f" border: {self.tag_editor._BORDER_WIDTH}px solid {theme.BORDER};"
                f" border-radius: {theme.RADIUS_PANEL}px;"
                "}"
            )
            self.btn_delete_selected.setVisible(False)

    def _delete_selected_tags(self):
        if not self.tag_editor.has_selected_tags():
            # 選択がない場合は保存しない（削除モードを解除するだけ）
            self.btn_delete_mode.setChecked(False)
            return
        self.tag_editor.delete_selected_tags()
        self.btn_delete_mode.setChecked(False)

    def _update_delete_button_state(self):
        # 削除モード中は常に「選択削除」ボタンを表示
        pass

    def _show_copied_tip(self, tag: str) -> None:
        # ベースの TagEditorWidget はコピー完了を tagCopied で通知するだけ。
        # 表示フィードバックは所有者側の方針で、このダイアログは QToolTip（3秒）を使う
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QToolTip
        QToolTip.showText(QCursor.pos(), f"コピー: {tag}", self.tag_editor, QRect(), 3000)

    # ── サムネイル ──────────────────────────────────────────────

    def _set_thumb(self, path: str, *, persist_to_costume: bool = True):
        self._thumb_path = path
        self._selected_thumbnail_path = path
        if persist_to_costume:
            row = self.costume_list.currentRow()
            if 0 <= row < len(self._costumes):
                self._costumes[row]["thumbnail"] = path
        raw = QPixmap(path)
        if raw.isNull():
            self._clear_thumb_pixmap()
            return
        px = raw.scaled(
            self.THUMB_MAX_W, self.THUMB_MAX_H,
            Qt.KeepAspectRatio, Qt.SmoothTransformation,
        )
        self.thumb.setFixedSize(px.size())
        self.thumb.setPixmap(px)
        self.thumb.setStyleSheet(
            f"background:{theme.PANEL_MAIN};border:1px solid {theme.BORDER};border-radius:{theme.RADIUS_CARD}px;"
        )
        self.thumb.setToolTip("クリックして別の画像に変更できます")

    def _clear_thumb_pixmap(self):
        self.thumb.setFixedSize(self.THUMB_MAX_W, self.THUMB_MAX_W)
        self.thumb.setPixmap(QPixmap())
        self.thumb.setText("サムネイルなし")
        self.thumb.setStyleSheet(
            f"background:{theme.PANEL_MAIN};border:1px solid {theme.BORDER};"
            f"border-radius:{theme.RADIUS_CARD}px;color:{theme.TEXT_SUBTLE};"
        )

    def _start_thumb_loading_animation(self, message: str = "サムネイル生成中..."):
        self._thumb_loading_active = True
        self._thumb_loading_frame = 0
        self._thumb_loading_message = message
        self.thumb.setFixedSize(self.THUMB_MAX_W, self.THUMB_MAX_W)
        self.thumb.setPixmap(QPixmap())
        self._advance_thumb_loading(message)
        self._thumb_loading_timer.start()

    def _advance_thumb_loading(self, message: str | None = None):
        if not self._thumb_loading_active:
            return
        if message is not None:
            self._thumb_loading_message = message
        frame = self._thumb_loading_frames[self._thumb_loading_frame % len(self._thumb_loading_frames)]
        self._thumb_loading_frame += 1
        self.thumb.setStyleSheet(
            f"background:{theme.PANEL_MAIN};border:1px solid {theme.BORDER};"
            f"border-radius:{theme.RADIUS_CARD}px;color:{theme.TEXT};font-size:{theme.FONT_SIZE}px;"
        )
        self.thumb.setText(f"{frame}\n{self._thumb_loading_message}")

    def _stop_thumb_loading_animation(self):
        self._thumb_loading_active = False
        self._thumb_loading_timer.stop()

    def _pick_thumb(self):
        p, _ = QFileDialog.getOpenFileName(self, "画像を選択", "", "画像 (*.png *.jpg *.jpeg *.webp *.bmp);;すべて (*)")
        if p:
            self._set_thumb(p)

    def _gen_thumb(self):
        if self._thumb_thread and self._thumb_thread.isRunning():
            return
        self._capture_unlisted_input_if_needed()
        # バリエーション名・プロンプトの変更を先に確定させてから生成する
        self._save_detail()
        name = self.inp_name.text().strip()
        if not name:
            QMessageBox.warning(self, "エラー", "ファイル名（ベース名）を入力してください。"); return
        folder = self.inp_folder.currentText().strip()
        if not folder:
            QMessageBox.warning(self, "エラー", "保存先を選択してください。"); return
        row = self.costume_list.currentRow()
        prompt = ""
        target_costume = None
        if 0 <= row < len(self._costumes):
            target_costume = self._costumes[row]
            prompt = target_costume["prompt"].strip()
        if not prompt:
            QMessageBox.warning(self, "エラー", "プロンプトを入力してください。"); return
        if self._before_generation is not None and not self._before_generation():
            return
        lora = self.inp_lora.toPlainText().strip()
        if lora:
            prompt = f"{lora},{prompt}"
        preview_stem = f"{name}_{row:02d}"
        rel = f"{PREVIEW_THUMB_SUBDIR}/{Path(folder).name}/{preview_stem}.txt"
        abs_path = str(Path(folder) / f"{name}.txt")
        base_entry = WildcardEntry(
            rel_path=rel,
            abs_path=abs_path,
            folder=f"{PREVIEW_THUMB_SUBDIR}/{Path(folder).name}",
            name=f"{preview_stem}.txt",
            stem=preview_stem,
            content=prompt,
            lora_names=[m.group(1).strip() for m in LORA_PATTERN.finditer(prompt) if m.group(1).strip()],
        )
        effective_prompt, preset, char_tag, char_source = self._resolve_thumb_generation_params(base_entry, prompt)
        e = WildcardEntry(
            rel_path=rel,
            abs_path=abs_path,
            folder=base_entry.folder,
            name=base_entry.name,
            stem=preview_stem,
            content=effective_prompt,
            lora_names=[m.group(1).strip() for m in LORA_PATTERN.finditer(effective_prompt) if m.group(1).strip()],
        )
        import copy
        worker_settings = copy.copy(self._settings)
        worker_settings.thumbnail_random_wildcard = self.chk_use_random_wc.isChecked()
        self._thumb_gen_row = row
        self._thumb_gen_target = target_costume
        self._btn_gen.setText("生成中...")
        self._btn_gen.setEnabled(False)
        self._btn_gen_all.setEnabled(False)
        self._start_thumb_loading_animation()
        self._thumb_thread = QThread(self)
        weight_names = self._lora_weight_names_provider() if worker_settings.thumbnail_random_wildcard and self._lora_weight_names_provider else None
        self._thumb_worker = SingleThumbnailWorker(
            self._repo.db_path,
            worker_settings,
            e,
            weight_names,
            self._api,
            preview_only=True,
            preset=preset,
            character_tag=char_tag,
            character_source=char_source,
        )
        self._thumb_worker.moveToThread(self._thumb_thread)
        self._thumb_thread.started.connect(self._thumb_worker.run)
        self._thumb_worker.finished.connect(self._thumb_done)
        self._thumb_worker.failed.connect(self._on_thumb_failed)
        self._thumb_thread.start()

    def _gen_all_thumbs(self):
        if self._thumb_thread and self._thumb_thread.isRunning():
            return
        self._capture_unlisted_input_if_needed()
        self._save_detail()
        name = self.inp_name.text().strip()
        if not name:
            QMessageBox.warning(self, "エラー", "ファイル名（ベース名）を入力してください。"); return
        folder = self.inp_folder.currentText().strip()
        if not folder:
            QMessageBox.warning(self, "エラー", "保存先を選択してください。"); return
        self._batch_gen_targets = [c for c in self._costumes if c.get("prompt", "").strip()]
        self._batch_gen_queue = [i for i, c in enumerate(self._costumes) if c.get("prompt", "").strip()]
        self._batch_gen_errors = []
        if not self._batch_gen_targets:
            QMessageBox.warning(self, "エラー", "プロンプトが入力されたカードがありません。"); return
        if self._before_generation is not None and not self._before_generation():
            self._batch_gen_queue = []
            self._batch_gen_targets = []
            return
        self._batch_gen_total = len(self._batch_gen_targets)
        self._batch_gen_active = True
        self._btn_gen.setEnabled(False)
        self._btn_gen_all.setEnabled(False)
        self._start_thumb_loading_animation(f"サムネイル生成中... (0/{self._batch_gen_total})")
        self._process_batch_queue()

    def _process_batch_queue(self):
        # 削除済みの衣装はスキップする
        while self._batch_gen_targets and self._batch_gen_targets[0] not in self._costumes:
            self._batch_gen_targets.pop(0)
        if not self._batch_gen_targets:
            errors = list(self._batch_gen_errors)
            self._batch_gen_errors = []
            self._batch_gen_queue = []
            self._batch_gen_active = False
            self._stop_thumb_loading_animation()
            self._btn_gen.setText("サムネイル生成")
            self._btn_gen.setEnabled(True)
            self._btn_gen_all.setEnabled(True)
            self._cleanup_thumb()
            if errors:
                shown = "\n".join(errors[:10])
                if len(errors) > 10:
                    shown += f"\n... 他 {len(errors) - 10} 件"
                QMessageBox.warning(
                    self,
                    i18n.tr("一部のサムネイル生成に失敗しました"),
                    f"{len(errors)}件の生成に失敗しました:\n\n{shown}",
                )
            if self._after_generation is not None:
                self._after_generation()
            return
        target = self._batch_gen_targets[0]
        row = self._costumes.index(target)
        name = self.inp_name.text().strip()
        folder = self.inp_folder.currentText().strip()
        prompt = target["prompt"].strip()
        lora = self.inp_lora.toPlainText().strip()
        if lora:
            prompt = f"{lora},{prompt}"
        total = max(1, getattr(self, "_batch_gen_total", len(self._batch_gen_targets)))
        done = max(0, total - len(self._batch_gen_targets))
        self._advance_thumb_loading(f"サムネイル生成中... ({done}/{total})")
        preview_stem = f"{name}_{row:02d}"
        rel = f"{PREVIEW_THUMB_SUBDIR}/{Path(folder).name}/{preview_stem}.txt"
        abs_path = str(Path(folder) / f"{name}.txt")
        base_entry = WildcardEntry(
            rel_path=rel,
            abs_path=abs_path,
            folder=f"{PREVIEW_THUMB_SUBDIR}/{Path(folder).name}",
            name=f"{preview_stem}.txt",
            stem=preview_stem,
            content=prompt,
            lora_names=[m.group(1).strip() for m in LORA_PATTERN.finditer(prompt) if m.group(1).strip()],
        )
        effective_prompt, preset, char_tag, char_source = self._resolve_thumb_generation_params(base_entry, prompt)
        e = WildcardEntry(
            rel_path=rel,
            abs_path=abs_path,
            folder=base_entry.folder,
            name=base_entry.name,
            stem=preview_stem,
            content=effective_prompt,
            lora_names=[m.group(1).strip() for m in LORA_PATTERN.finditer(effective_prompt) if m.group(1).strip()],
        )
        import copy
        worker_settings = copy.copy(self._settings)
        worker_settings.thumbnail_random_wildcard = self.chk_use_random_wc.isChecked()
        self._thumb_gen_row = row
        self._thumb_gen_target = target
        self._thumb_thread = QThread(self)
        weight_names = self._lora_weight_names_provider() if worker_settings.thumbnail_random_wildcard and self._lora_weight_names_provider else None
        self._thumb_worker = SingleThumbnailWorker(
            self._repo.db_path,
            worker_settings,
            e,
            weight_names,
            self._api,
            preview_only=True,
            preset=preset,
            character_tag=char_tag,
            character_source=char_source,
        )
        self._thumb_worker.moveToThread(self._thumb_thread)
        self._thumb_thread.started.connect(self._thumb_worker.run)
        self._thumb_worker.finished.connect(self._on_batch_thumb_done)
        self._thumb_worker.failed.connect(self._on_batch_thumb_failed)
        self._thumb_thread.start()

    def _on_batch_thumb_done(self, entry: WildcardEntry, _: str):
        if entry.thumbnail_path and self._thumb_gen_target is not None and self._thumb_gen_target in self._costumes:
            self._thumb_gen_target["thumbnail"] = entry.thumbnail_path
            target_row = self._costumes.index(self._thumb_gen_target)
            if self.costume_list.currentRow() == target_row:
                self._set_thumb(entry.thumbnail_path, persist_to_costume=False)
        self._thumb_gen_row = None
        self._thumb_gen_target = None
        self._cleanup_thumb()
        if self._batch_gen_targets:
            self._batch_gen_targets.pop(0)
        if self._batch_gen_queue:
            self._batch_gen_queue.pop(0)
        self._process_batch_queue()

    def _on_batch_thumb_failed(self, message: str):
        target_name = (
            self._thumb_gen_target.get("name", "") if isinstance(self._thumb_gen_target, dict) else ""
        ) or f"#{self._thumb_gen_row}"
        log.warning("一括サムネイル生成に失敗しました (%s): %s", target_name, message)
        self._batch_gen_errors.append(f"{target_name}: {message}")
        self._thumb_gen_row = None
        self._thumb_gen_target = None
        self._cleanup_thumb()
        if self._batch_gen_targets:
            self._batch_gen_targets.pop(0)
        if self._batch_gen_queue:
            self._batch_gen_queue.pop(0)
        self._process_batch_queue()

    def _on_thumb_failed(self, message: str):
        self._stop_thumb_loading_animation()
        self._btn_gen.setText("サムネイル生成")
        self._btn_gen.setEnabled(True)
        self._btn_gen_all.setEnabled(True)
        self._thumb_gen_row = None
        self._thumb_gen_target = None
        QMessageBox.warning(self, "エラー", message)
        self._cleanup_thumb()
        if self._after_generation is not None:
            self._after_generation()

    def _thumb_done(self, entry: WildcardEntry, _: str):
        self._stop_thumb_loading_animation()
        self._btn_gen.setText("サムネイル生成")
        self._btn_gen.setEnabled(True)
        self._btn_gen_all.setEnabled(True)
        if entry.thumbnail_path:
            target = self._thumb_gen_target
            if target is not None and target in self._costumes:
                target["thumbnail"] = entry.thumbnail_path
                target_row = self._costumes.index(target)
                # 生成中に別の衣装行へ切り替えられていた場合、表示中のサムネは更新しない
                if self.costume_list.currentRow() == target_row:
                    self._set_thumb(entry.thumbnail_path, persist_to_costume=False)
        self._thumb_gen_row = None
        self._thumb_gen_target = None
        self._cleanup_thumb()
        if self._after_generation is not None:
            self._after_generation()

    def _cleanup_thumb(self):
        if self._thumb_thread:
            self._thumb_thread.quit()
            self._thumb_thread.wait(2000)
            self._thumb_thread.deleteLater()
        if self._thumb_worker:
            self._thumb_worker.deleteLater()
        self._thumb_thread = None
        self._thumb_worker = None

    def stop_generation(self, timeout_ms: int = 5000) -> bool:
        """進行中のサムネイル生成スレッドを停止・待機する（タブ削除・ダイアログ終了前）。"""
        self._batch_gen_targets = []
        self._batch_gen_queue = []
        self._batch_gen_active = False
        self._stop_thumb_loading_animation()
        if self._thumb_thread is not None and self._thumb_thread.isRunning():
            self._thumb_thread.quit()
            if not self._thumb_thread.wait(timeout_ms):
                return False
        self._cleanup_thumb()
        return True

    # ── フォーム状態 ────────────────────────────────────────────

    def clear_form(self):
        """フォームをクリア（中身は毎回空でOK）"""
        self.inp_name.clear()
        self.inp_lora.clear()
        self.inp_cname.clear()
        self.inp_prompt.clear()
        self.tag_editor.set_tags([])
        self.btn_delete_mode.setChecked(False)
        self._costumes.clear()
        self.costume_list.clear()
        self._prev_costume_row = -1
        self._thumb_path = None
        self._selected_thumbnail_path = None
        self._clear_thumb_pixmap()
        self._update_expand_merge_state()

    def capture_snapshot(self) -> str:
        """フォームの現在の内容を比較用の文字列にして取得する。"""
        self._save_detail()
        payload = {
            "name": self.inp_name.text().strip(),
            "lora": self.inp_lora.toPlainText().strip(),
            "costumes": [
                {"name": c.get("name", ""), "prompt": c.get("prompt", "")}
                for c in self._costumes
            ],
            "tags": self.tag_editor.tags(),
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def get_save_path(self) -> str:
        """現在の保存先パスを返す"""
        return self.inp_folder.currentText().strip()

    def set_save_path(self, path: str):
        """保存先パスを設定する"""
        if path:
            self.inp_folder.setText(path)

    # ── 作成 ────────────────────────────────────────────────────

    def _confirm_overwrite(self, fname: str) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("確認")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"既に存在します: {fname}\n上書きしますか？")
        btn_overwrite = box.addButton("上書き", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("キャンセル", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()
        return box.clickedButton() is btn_overwrite

    def _next_available_filename(self, folder: str, fname: str) -> str:
        """folder内でfnameが衝突する場合に、空いている連番ファイル名を返す。"""
        stem = Path(fname).stem
        suffix = Path(fname).suffix
        n = 2
        while True:
            candidate = f"{stem}_{n}{suffix}"
            if not (Path(folder) / candidate).exists():
                return candidate
            n += 1

    @staticmethod
    def _is_valid_filename_part(part: str) -> bool:
        if not part or part in (".", ".."):
            return False
        if any(c in part for c in '<>:"/\\|?*'):
            return False
        if any(ord(c) < 32 for c in part):
            return False
        return True

    def _save_thumbnail_to_dest(self, src_path: Path, dest: Path, rel_path: str) -> None:
        """サムネイルを WEBP q82 へアトミック書出（既存があれば退避）。"""
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{dest.stem}.", suffix=".webp.tmp", dir=dest.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            if src_path.suffix.lower() == ".webp":
                import shutil
                shutil.copy2(src_path, temp_path)
            else:
                with Image.open(src_path) as img:
                    img.convert("RGB").save(temp_path, format="WEBP", quality=82, method=4)
            if dest.exists():
                backup_existing_thumbnail(
                    dest,
                    thumbnail_backup_destination(Path(self._settings.thumbnail_root), rel_path),
                )
            safe_replace(temp_path, dest)
        except Exception:
            if temp_path.exists():
                move_to_trash(temp_path)
            raise

    def create_entries(self) -> list[WildcardEntry]:
        """このタブの内容からワイルドカードエントリを作成する。"""
        self._capture_unlisted_input_if_needed()
        name = self.inp_name.text().strip()
        if not name:
            QMessageBox.warning(self, "エラー", "ファイル名（ベース名）を入力してください。"); return []
        if not self._is_valid_filename_part(name):
            QMessageBox.warning(self, "エラー", "ファイル名（ベース名）に使用できない文字が含まれています。"); return []
        folder = self.inp_folder.currentText().strip()
        if not folder:
            QMessageBox.warning(self, "エラー", "保存先を選択してください。"); return []
        library_root = _safe_resolve_path(Path(self._settings.library_root))
        folder_path = _safe_resolve_path(Path(folder))
        if folder_path != library_root and library_root not in folder_path.parents:
            QMessageBox.warning(self, "エラー", f"保存先はライブラリフォルダ配下を選択してください。\n{library_root}")
            return []
        if not self._costumes:
            QMessageBox.warning(self, "エラー", "カードを1件以上追加してください。"); return []
        lora = self.inp_lora.toPlainText().strip()
        created = []
        self._save_detail()
        rel_folder = "" if folder_path == library_root else folder_path.relative_to(library_root).as_posix()
        for i, c in enumerate(self._costumes, 1):
            prompt = c["prompt"].strip()
            if not prompt:
                continue
            cn = c["name"].strip()
            is_default_name = not cn or cn == f"{i}" or cn == f"衣装{i}"
            if is_default_name:
                fname = f"{name}_{i:02d}.txt"
            else:
                if not self._is_valid_filename_part(cn):
                    QMessageBox.warning(self, "エラー", f"バリエーション名に使用できない文字が含まれています: {cn}")
                    return created
                fname = f"{name}_{cn}.txt"
            if lora:
                prompt = f"{lora},{prompt}"
            ap_path = _safe_resolve_path(folder_path / fname)
            if ap_path.exists():
                try:
                    existing_content = self._repo.load_entry_content(ap_path)
                except OSError:
                    existing_content = None
                if existing_content is not None and existing_content.strip() == prompt.strip():
                    # 中身が同じ＝実質的に同一ファイル → 上書きするか確認
                    if not self._confirm_overwrite(fname):
                        continue
                else:
                    # 同名だが中身が違う別物 → 上書きせず連番で新規ファイルとして保存
                    fname = self._next_available_filename(str(folder_path), fname)
                    ap_path = _safe_resolve_path(folder_path / fname)
            rel_path = f"{rel_folder}/{fname}" if rel_folder else fname
            e = WildcardEntry(rel_path=rel_path, abs_path=str(ap_path),
                              folder=rel_folder, name=fname, stem=Path(fname).stem)
            e = self._repo.save_entry(self._settings, e, prompt, [])
            # 事前生成・手動指定サムネイルを WEBP 変換＋アトミック配置して DB も同期する
            pre_thumb = c.get("thumbnail")
            if pre_thumb and Path(pre_thumb).exists():
                from .repository import ensure_thumbnail_destination
                dest = ensure_thumbnail_destination(Path(self._settings.thumbnail_root), e.rel_path)
                self._save_thumbnail_to_dest(Path(pre_thumb), dest, e.rel_path)
                e = self._repo.refresh_entry(self._settings, ap_path)
            created.append(e)
        if not created:
            QMessageBox.warning(self, "エラー", "プロンプトが入力されたカードがありません。")
        else:
            self._cleanup_preview_thumbs(folder, name)
        return created

    def _cleanup_preview_thumbs(self, folder: str, name: str) -> None:
        """作成完了後、このカード用に一時生成したプレビュー用サムネイルをゴミ箱へ移動する。
        他のカード/タブが同じ保存先フォルダを使っていてもファイル名が name_行番号 で
        一意なため、このカード分(name_*)だけを安全に移動できる。"""
        from .repository import move_to_trash

        preview_dir = Path(self._settings.thumbnail_root) / PREVIEW_THUMB_SUBDIR / Path(folder).name
        if not preview_dir.exists():
            return
        for f in preview_dir.glob(f"{name}_*.preview.webp"):
            move_to_trash(f)


# ─── ダイアログ本体 ──────────────────────────────────────────────


class NewWildcardDialog(QDialog):
    def __init__(self, settings: AppSettings, repo: WildcardRepository,
                 api: ThumbnailApiClient, folder_children_map: dict[str, set[str]],
                 unmade_items: list[dict] | None = None,
                 custom_tabs: list[dict] | None = None,
                 parent=None, lora_weight_names_provider=None,
                 before_generation=None, after_generation=None,
                 known_lora_keys: set[str] | None = None,
                 base_map: dict[str, str] | None = None,
                 auto_scan_unmade: bool = False,
                 show_lora_panel: bool = False):
        super().__init__(parent)
        self._settings = settings
        self._repo = repo
        self._api = api
        self._known_lora_keys = known_lora_keys
        self._base_map = base_map
        self._auto_scan_unmade = bool(auto_scan_unmade)
        self._has_lora_panel = bool(unmade_items is not None or self._auto_scan_unmade or show_lora_panel)
        self._lora_weight_names_provider = lora_weight_names_provider
        self._before_generation = before_generation
        self._after_generation = after_generation
        self._generation_active = False
        self._skip_close_confirm = False
        self._folder_map = folder_children_map
        self.created_entries: list[WildcardEntry] = []
        self._unmade_items = unmade_items
        self._costume_forms: list[dict] = []
        self._selected_thumbnail_path: str | None = None
        # JSONインポート後の変更検知用ベーススナップショット
        self._baseline_snapshot: str | None = None
        # タブ参照を保持（findChild廃止）
        self.tabs: QTabWidget | None = None
        # JSONドロップオーバーレイ
        self._json_overlay: QLabel | None = None
        # トースト重複防止用（前回分を即時破棄する）
        self._toast: QLabel | None = None
        # 未作成LoRAグリッド
        self._unmade_grid: UnmadeLoraGridWidget | None = None
        self._current_unmade_item: dict | None = None
        # "+" タブ自動追加トリガーの誤発火防止フラグ
        self._suppress_tab_auto_add = False
        # 永続化されたタブ設定
        self._initial_custom_tabs = custom_tabs or []
        # accept()/reject() 実行時点（self.tabsがまだ生きている間）に
        # get_custom_tabs() の結果をスナップショットしておくためのプレーンな
        # Python属性。WA_DeleteOnClose下では exec() が呼び出し元に戻った時点で
        # 既にQTabWidgetのC++実体が破棄されている場合があり、呼び出し側
        # （main_window.py）が exec() の後から dialog.get_custom_tabs() を
        # 呼ぶと RuntimeError: Internal C++ object already deleted で落ちて
        # しまう。代わりにこの属性（プレーンなlist）を呼び出し側で読む。
        self.custom_tabs_result: list[dict] = list(self._initial_custom_tabs)

        self.setWindowTitle("ワイルドカード新規作成")
        # ダイアログを閉じた際にC++オブジェクトを確実に破棄する。
        # これが無いと reject()/accept() で隠れるだけで実体は残り続け、
        # 開くたびにタブ・イベントフィルタ・シグナル接続が親(MainWindow)に
        # 積み重なっていく（メモリリーク兼クラッシュ要因）。
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        if self._has_lora_panel:
            min_w, min_h = 1160, 640
            init_w, init_h = 1560, 800
        else:
            min_w, min_h = 980, 620
            init_w, init_h = 1280, 760
        screen = (parent.screen() if parent is not None else None) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            init_w = max(min_w, min(init_w, avail.width() - 40))
            init_h = max(min_h, min(init_h, avail.height() - 60))
        self.setMinimumSize(min_w, min_h)
        self.resize(init_w, init_h)
        self.setAcceptDrops(True)
        self._apply_style()
        self._build()

    def _apply_style(self):
        # 基底は app_style()（app.py で適用済み）に任せ、ここでは差分だけ持つ。
        # 全面シートを持たせるとウィンドウ/app のルールより優先されて
        # 部品 styles が打ち消されるため、app_style に無い項目に限定する。
        self.setStyleSheet(f"""
            QListWidget::item {{ padding: 4px 8px; }}
            QTabWidget::pane {{ border: 0; margin: 0; padding: 8px 0 0 0; }}
            QRadioButton {{
                color: {theme.TEXT};
                font-size: {theme.SMALL_SIZE + 1}px;
                spacing: 6px;
            }}
            QRadioButton::indicator {{
                width: {theme.CHECKBOX_SIZE}px;
                height: {theme.CHECKBOX_SIZE}px;
                border: 1px solid {theme.BORDER_STRONG};
                border-radius: {theme.CHECKBOX_SIZE // 2}px;
                background: {theme.PANEL_MAIN};
            }}
            QRadioButton::indicator:checked {{
                width: 8px;
                height: 8px;
                border: 4px solid {theme.ACCENT};
                border-radius: 8px;
                background: {theme.ACCENT_TEXT};
            }}
            QRadioButton::indicator:hover {{ border-color: {theme.ACCENT_HOVER}; }}
        """)

    def _guarded_before_generation(self) -> bool:
        if self._generation_active:
            QMessageBox.information(self, "サムネイル生成", "別のタブでサムネイル生成が実行中です。")
            return False
        if self._before_generation is not None and not self._before_generation():
            return False
        self._generation_active = True
        return True

    def _guarded_after_generation(self) -> None:
        self._generation_active = False
        if self._after_generation is not None:
            self._after_generation()

    def _tab_footer_callbacks(self):
        """各タブ右列下部の [キャンセル][作成] 用コールバック。
        未作成LoRAモードは閉じる(accept)、通常は破棄確認(reject)。"""
        if self._has_lora_panel:
            on_cancel = self._on_close_clicked
        else:
            on_cancel = self._on_cancel_clicked
        return {
            "on_create": self._do_create,
            "on_cancel": on_cancel,
            "before_generation": self._guarded_before_generation,
            "after_generation": self._guarded_after_generation,
        }

    def _resolve_known_lora_keys(self) -> set[str]:
        """起動元から渡された正規化キー集合を再利用し、無ければ軽量 SQL のみで取得する。"""
        if self._known_lora_keys is not None:
            return {lora_name_key(k) for k in self._known_lora_keys if lora_name_key(k)}
        keys: set[str] = set()
        try:
            with self._repo._connect() as con:
                for row in con.execute("SELECT stem, lora_names_json FROM entries"):
                    sk = lora_name_key(row["stem"])
                    if sk:
                        keys.add(sk)
                    for name in json.loads(row["lora_names_json"] or "[]"):
                        lk = lora_name_key(name)
                        if lk:
                            keys.add(lk)
        except Exception:
            log.debug("Failed to load lightweight known lora keys", exc_info=True)
        return keys

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(0)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        # 初期キャラクタータブ (index 0)
        char_tab = CharacterTabContent(
            self._settings, self._repo, self._api, self._folder_map,
            parent=self, lora_weight_names_provider=self._lora_weight_names_provider,
            base_map=self._base_map,
            **self._tab_footer_callbacks(),
        )
        # 保存先変更時に settings.random_character_root も更新
        char_tab.inp_folder._edit.textChanged.connect(self._on_character_folder_changed)
        self.tabs.addTab(char_tab, "キャラクター")

        # 永続化されたカスタムタブを復元
        for tab_cfg in self._initial_custom_tabs:
            name = tab_cfg.get("name", "")
            save_path = tab_cfg.get("save_path", "")
            ct = CharacterTabContent(
                self._settings, self._repo, self._api, self._folder_map,
                default_root=save_path, parent=self,
                lora_weight_names_provider=self._lora_weight_names_provider,
                base_map=self._base_map,
                **self._tab_footer_callbacks(),
            )
            plus_idx = self.tabs.count()
            self.tabs.insertTab(plus_idx, ct, name)

        # "+" タブを最後に追加
        self._add_plus_tab()

        # 未作成LoRAモード（既存一覧渡し or 非同期自動スキャン or LoRAパネル常時表示）
        if self._has_lora_panel:
            splitter = QSplitter(Qt.Horizontal)
            splitter.setChildrenCollapsible(False)
            splitter.setHandleWidth(8)
            splitter.setStyleSheet("QSplitter::handle { background: transparent; }")
            haystack = self._resolve_known_lora_keys()
            self._unmade_grid = UnmadeLoraGridWidget(
                self._unmade_items or [],
                lora_root=self._settings.lora_root,
                search_haystack=haystack,
                sort_mode=self._settings.lora_sort_mode,
                auto_scan=(self._unmade_items is None and self._auto_scan_unmade),
            )
            self._unmade_grid.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self._unmade_grid.setMinimumWidth(292)
            self._unmade_grid.setMaximumWidth(380)
            self._unmade_grid.lora_selected.connect(self._on_unmade_lora_clicked)
            self._unmade_grid.sort_mode_changed.connect(self._on_lora_sort_mode_changed)
            right_wrap = QWidget()
            right_wrap_layout = QVBoxLayout(right_wrap)
            right_wrap_layout.setContentsMargins(6, 0, 0, 0)
            right_wrap_layout.setSpacing(0)
            right_wrap_layout.addWidget(self.tabs)
            splitter.addWidget(self._unmade_grid)
            splitter.addWidget(right_wrap)
            splitter.setSizes([330, 1100])
            root.addWidget(splitter, 1)
        else:
            root.addWidget(self.tabs, 1)

        # [キャンセル][作成] は各タブ右列（サイドバー）最下部に配置するため、
        # ダイアログ下部のボタン行は持たない。タブ領域が下端まで伸びる。
        self.tabs.currentChanged.connect(self._tab_changed)
        self._tab_changed(0)

        # JSONドロップオーバーレイ
        self._json_overlay = QLabel("📄 画像(.png/.jpg/.webp) または JSON(.json) をドロップしてインポート", self)
        self._json_overlay.setAlignment(Qt.AlignCenter)
        self._json_overlay.setStyleSheet(
            f"background:rgba(37,76,124,0.88);color:{theme.ACCENT_HOVER};font-size:18px;"
            f"font-weight:700;border:3px dashed {theme.ACCENT};"
            f"border-radius:{theme.RADIUS_PANEL}px;padding:8px"
        )
        self._json_overlay.hide()

        # 初期スナップショット（変更検知用）
        self._update_baseline_snapshot()

    def _on_character_folder_changed(self, text: str):
        path = text.strip()
        if path:
            self._settings.random_character_root = path

    # ── 現在アクティブなタブの取得 ──────────────────────────────

    def _current_tab_content(self) -> CharacterTabContent | None:
        """現在選択中のタブの CharacterTabContent を返す。+タブの場合は None。"""
        if not self.tabs:
            return None
        idx = self.tabs.currentIndex()
        if idx < 0 or self._is_plus_tab(idx):
            return None
        w = self.tabs.widget(idx)
        if isinstance(w, CharacterTabContent):
            return w
        return None

    # ── 未作成LoRAグリッドクリック ──────────────────────────────

    def _on_unmade_lora_clicked(self, item_data: dict):
        """LoRAサムネイルクリック時: cm-info.jsonを読み込みフォームへ反映"""
        lora_name = item_data["name"]
        lora_path = Path(item_data["path"])
        cm_info = lora_path.parent / f"{lora_name}.cm-info.json"
        if cm_info.exists():
            if not self.import_json_path(str(cm_info)):
                self._show_toast("インポートがキャンセルされました")
                return
            self._current_unmade_item = item_data
        else:
            if not self._confirm_discard_changes():
                self._show_toast("インポートがキャンセルされました")
                return
            self._current_unmade_item = item_data
            tab = self._current_tab_content()
            if not tab:
                self.tabs.setCurrentIndex(0)
                tab = self._current_tab_content()
            if tab:
                tab.clear_form()
                tab.inp_name.setText(lora_name)
                tab.inp_lora.setPlainText(f"<lora:{lora_name}:1>")
                self._update_baseline_snapshot()

    def _on_lora_sort_mode_changed(self, mode: str):
        """LoRAグリッドのソートモード変更時にsettingsに保存"""
        self._settings.lora_sort_mode = mode

    # ── タグコールバック (TagEditorWidgetから) ───────────────────

    def _update_delete_button_state(self):
        tab = self._current_tab_content()
        if tab:
            tab._update_delete_button_state()

    def _set_edit_mode(self, enabled: bool):
        tab = self._current_tab_content()
        if tab:
            tab.btn_delete_mode.setChecked(enabled)

    # ── ダイアログ全体のドラッグ＆ドロップ ───────────────────────

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._json_overlay:
            self._json_overlay.setGeometry(20, 20, self.width() - 40, self.height() - 40)

    def dragEnterEvent(self, ev):
        if not ev.mimeData().hasUrls():
            ev.ignore(); return
        urls = [u.toLocalFile() for u in ev.mimeData().urls()]
        has_image = any(u.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')) for u in urls)
        has_json  = any(u.lower().endswith('.json') for u in urls)
        if has_image or has_json:
            ev.acceptProposedAction()
            if has_json and self._json_overlay:
                self._json_overlay.show()
                self._json_overlay.raise_()
        else:
            ev.ignore()

    def dragLeaveEvent(self, ev):
        if self._json_overlay:
            self._json_overlay.hide()
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        if self._json_overlay:
            self._json_overlay.hide()
        for u in ev.mimeData().urls():
            fp = u.toLocalFile()
            low = fp.lower()
            if low.endswith('.json'):
                self.import_json_path(fp)
                ev.accept(); return
            if low.endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')):
                tab = self._current_tab_content()
                if tab:
                    tab._set_thumb(fp)
                ev.accept(); return
        ev.ignore()

    def _show_toast(self, message: str, duration_ms: int = 1800):
        if self._toast is not None:
            try:
                self._toast.hide()
                self._toast.deleteLater()
            except RuntimeError:
                pass
            self._toast = None
        toast = QLabel(message, self)
        self._toast = toast
        toast.setWordWrap(True)
        toast.setStyleSheet(
            f"background:{theme.PANEL_MAIN};color:{theme.TEXT};border:1px solid {theme.BORDER};"
            f"border-radius:{theme.RADIUS_PANEL}px;padding:10px 16px;font-size:{theme.FONT_SIZE}px;"
        )
        toast.setAlignment(Qt.AlignCenter)
        max_w = max(200, self.width() - 48)
        toast.setMaximumWidth(max_w)
        toast.adjustSize()
        x = max(12, (self.width() - toast.width()) // 2)
        y = max(12, (self.height() - toast.height()) // 2)
        toast.move(x, y)
        toast.show()
        toast.raise_()
        def _cleanup():
            try:
                toast.deleteLater()
            except RuntimeError:
                pass
            if self._toast is toast:
                self._toast = None
        QTimer.singleShot(duration_ms, _cleanup)

    def _on_cancel_clicked(self):
        if self._confirm_discard_changes():
            self._skip_close_confirm = True
            self.reject()

    def _on_close_clicked(self):
        if self._confirm_discard_changes():
            self._skip_close_confirm = True
            self.accept()

    # ── 未保存の変更検知 ────────────────────────────────────────

    def _iter_tab_contents(self) -> list[CharacterTabContent]:
        result: list[CharacterTabContent] = []
        if not self.tabs:
            return result
        for idx in range(self.tabs.count()):
            w = self.tabs.widget(idx)
            if isinstance(w, CharacterTabContent):
                result.append(w)
        return result

    def _capture_form_snapshot(self) -> str:
        snaps = [tab.capture_snapshot() for tab in self._iter_tab_contents()]
        return json.dumps(snaps, ensure_ascii=False)

    def _update_baseline_snapshot(self):
        self._baseline_snapshot = self._capture_form_snapshot()

    def _confirm_discard_changes(self) -> bool:
        if self._baseline_snapshot is None:
            return True
        if self._capture_form_snapshot() == self._baseline_snapshot:
            return True
        reply = QMessageBox.question(
            self, "変更が保存されていません",
            "現在の入力内容に変更があります。\n破棄してよろしいですか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        return reply == QMessageBox.Yes

    def import_json_path(self, path: str) -> bool:
        """cm-info.json / Civitai JSON をインポートして現在のタブへ反映する。"""
        if not self._confirm_discard_changes():
            return False
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("JSON のトップレベルは object である必要があります。")
        except Exception as e:
            QMessageBox.warning(self, "JSONエラー", f"読み込みに失敗しました:\n{e}")
            return False

        # タブが "+" の場合は最初のタブへ切り替え
        tab = self._current_tab_content()
        if not tab:
            if self.tabs:
                self.tabs.setCurrentIndex(0)
            tab = self._current_tab_content()
            if not tab:
                return False

        # キャラ名
        json_stem = Path(path).name
        for suffix in (".cm-info.json", ".json"):
            if json_stem.endswith(suffix):
                json_stem = json_stem[: -len(suffix)]
                break
        char_name = json_stem

        # LoRA stem
        remote_file = data.get("RemoteFileName") or ""
        lora_stem = Path(remote_file).stem if remote_file else json_stem

        if char_name:
            tab.inp_name.setText(str(char_name))

        if lora_stem:
            tab.inp_lora.setPlainText(f"<lora:{lora_stem}:1>")

        # トリガーワード
        trained: list[str] = [str(t).strip() for t in (data.get("TrainedWords") or []) if str(t).strip()]
        tab._costumes.clear()
        tab.costume_list.clear()
        tab._prev_costume_row = -1

        for i, prompt_text in enumerate(trained, 1):
            tab._costumes.append({"name": f"{i}", "prompt": prompt_text, "tags": []})
            tab.costume_list.addItem(f"{i}")

        if trained:
            tab.costume_list.setCurrentRow(0)
            tab._prev_costume_row = 0
            tab._load_detail(0)
        else:
            tab.inp_cname.setText("")
            tab.inp_prompt.blockSignals(True)
            tab.inp_prompt.setPlainText("")
            tab.inp_prompt.blockSignals(False)
            tab._sync_prompt_to_tags()
            tab._clear_thumb_pixmap()
        tab._update_expand_merge_state()

        tags = data.get("Tags", [])

        imported = []
        if char_name:  imported.append(f"キャラ名: {char_name}")
        if lora_stem:  imported.append(f"LoRA: <lora:{lora_stem}:1>")
        if trained:
            imported.append(f"TrainedWords: {len(trained)}件")
        else:
            imported.append("TrainedWords: なし")
        msg = "\n".join(imported) if imported else "インポート可能なデータが見つかりませんでした"
        self._show_toast(f"JSONインポート完了\n{msg}")
        self._update_baseline_snapshot()
        return True

    # ── タブ管理 ────────────────────────────────────────────────

    def _tab_changed(self, idx: int):
        # 全タブが CharacterTabContent なので特別な表示切替は不要
        pass

    def _is_plus_tab(self, idx: int) -> bool:
        return idx == self.tabs.count() - 1

    def _add_plus_tab(self):
        plus_label = QLabel("+")
        plus_label.setAlignment(Qt.AlignCenter)
        plus_label.setStyleSheet(
            f"QLabel{{color:{theme.TEXT_MUTED};font-size:16px;font-weight:700;padding:4px 12px}}"
            f"QLabel:hover{{color:{theme.TEXT}}}"
        )
        plus_label.setFixedWidth(40)
        plus_idx = self.tabs.addTab(plus_label, "+")
        self.tabs.setTabToolTip(plus_idx, "新しいタブを追加")
        self.tabs.tabBar().setTabData(plus_idx, "plus")
        self.tabs.tabBar().tabBarClicked.connect(self._on_tab_bar_clicked)

        class _TabBarFilter(QObject):
            def __init__(self, dialog):
                super().__init__(dialog)
                self._dialog = dialog

            def eventFilter(self, obj, event):
                if event.type() == QEvent.MouseButtonDblClick:
                    bar = self._dialog.tabs.tabBar()
                    if hasattr(event, 'position'):
                        pos = event.position().toPoint()
                    else:
                        pos = event.pos()
                    idx = bar.tabAt(pos)
                    if idx >= 0:
                        self._dialog._on_tab_double_clicked(idx)
                        return True
                if event.type() == QEvent.ContextMenu:
                    bar = self._dialog.tabs.tabBar()
                    pos = event.pos()
                    idx = bar.tabAt(pos)
                    if idx >= 0 and not self._dialog._is_plus_tab(idx):
                        self._dialog._on_tab_context_menu(idx, event.globalPos())
                        return True
                return super().eventFilter(obj, event)

        self._tab_bar_filter = _TabBarFilter(self)
        self.tabs.tabBar().installEventFilter(self._tab_bar_filter)

    def _add_custom_tab(self, name: str = "", save_path: str = ""):
        count = self.tabs.count()
        if not name:
            name = f"タブ{count}"
        tab_widget = CharacterTabContent(
            self._settings, self._repo, self._api, self._folder_map,
            default_root=save_path, parent=self,
            lora_weight_names_provider=self._lora_weight_names_provider,
            base_map=self._base_map,
            **self._tab_footer_callbacks(),
        )
        plus_idx = count - 1
        self.tabs.insertTab(plus_idx, tab_widget, name)
        self.tabs.setCurrentIndex(plus_idx)

    def _on_tab_bar_clicked(self, idx: int):
        if idx < 0:
            return
        if self._suppress_tab_auto_add:
            return
        data = self.tabs.tabBar().tabData(idx)
        if data == "plus":
            # tabBarClicked シグナルの発火中（QTabBar自身のイベント処理中）に
            # 同じQTabBarへ insertTab() を同期実行すると、QTabBarの内部状態
            # （プレス追跡・レイアウトキャッシュ等）を再入的に書き換えてしまい、
            # Qt/PySide6側でC++レベルのクラッシュを引き起こす可能性がある。
            # そのため挿入処理はイベント処理が完全に終わった後（次のイベントループ）
            # まで遅延させる。
            self._suppress_tab_auto_add = True
            QTimer.singleShot(0, self._deferred_add_custom_tab)

    def _deferred_add_custom_tab(self):
        try:
            self._add_custom_tab()
        finally:
            self._suppress_tab_auto_add = False

    def _on_tab_double_clicked(self, idx: int):
        if idx < 0 or self._is_plus_tab(idx):
            return
        from PySide6.QtWidgets import QInputDialog
        current_name = self.tabs.tabText(idx)
        new_name, ok = QInputDialog.getText(self, "タブ名の変更", "タブ名:", text=current_name)
        if ok and new_name.strip():
            self.tabs.setTabText(idx, new_name.strip())

    def _on_tab_context_menu(self, idx: int, global_pos):
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        rename_action = menu.addAction("名前を変更")
        delete_action = menu.addAction("タブを削除")
        action = menu.exec(global_pos)
        if action == rename_action:
            self._on_tab_double_clicked(idx)
        elif action == delete_action:
            self._remove_custom_tab(idx)

    def _remove_custom_tab(self, idx: int):
        if idx < 0 or self._is_plus_tab(idx) or idx == 0:
            return
        tab_name = self.tabs.tabText(idx)
        reply = QMessageBox.question(
            self, "タブの削除",
            f"タブ「{tab_name}」を削除しますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return
        w = self.tabs.widget(idx)
        if isinstance(w, CharacterTabContent):
            if not w.stop_generation(timeout_ms=5000):
                QMessageBox.warning(self, "生成中", "サムネイル生成の終了を待てませんでした。完了後にタブを削除してください。")
                return
        self._suppress_tab_auto_add = True
        try:
            self.tabs.removeTab(idx)
            if w is not None:
                w.deleteLater()
            new_idx = self.tabs.currentIndex()
            if self._is_plus_tab(new_idx):
                self.tabs.setCurrentIndex(max(0, new_idx - 1))
        finally:
            self._suppress_tab_auto_add = False

    # ── タブ設定の永続化 ────────────────────────────────────────

    def get_custom_tabs(self) -> list[dict]:
        """現在のタブ構成から保存すべきタブ設定を返す。

        戻り値: [{"name": "タブ名", "save_path": "/path/to/folder"}, ...]
        index 0 (キャラクター) は常に自動生成されるため含めない。

        注意: このメソッドは self.tabs（QTabWidget）に直接アクセスするため、
        WA_DeleteOnClose によりダイアログのC++実体が既に破棄された後に
        呼び出すと RuntimeError（libshiboken: already deleted）になる。
        ダイアログが閉じた後の値が必要な場合は、このメソッドではなく
        accept()/reject() 実行時にスナップショットされる
        self.custom_tabs_result を参照すること。
        """
        result: list[dict] = []
        if not self.tabs:
            return result
        try:
            for idx in range(self.tabs.count()):
                if idx == 0:  # キャラクタータブはスキップ（毎回自動生成）
                    continue
                if self._is_plus_tab(idx):
                    continue
                w = self.tabs.widget(idx)
                if isinstance(w, CharacterTabContent):
                    result.append({
                        "name": self.tabs.tabText(idx),
                        "save_path": w.get_save_path(),
                    })
        except RuntimeError:
            # C++側が既に破棄されている場合は、直前に取得済みのスナップショット
            # （custom_tabs_result）にフォールバックする。
            return list(self.custom_tabs_result)
        return result

    def _snapshot_custom_tabs(self) -> None:
        """self.tabsがまだ生きている間にタブ設定をプレーンなPython属性へ保存する。"""
        try:
            self.custom_tabs_result = self.get_custom_tabs()
        except RuntimeError:
            pass

    def _stop_all_workers(self, timeout_ms: int = 5000) -> bool:
        if self._unmade_grid is not None:
            if not self._unmade_grid.stop_scan(timeout_ms=timeout_ms):
                return False
        for tab in self._iter_tab_contents():
            if not tab.stop_generation(timeout_ms=timeout_ms):
                return False
        if self._generation_active:
            self._guarded_after_generation()
        return True

    def accept(self) -> None:
        if not self._stop_all_workers(timeout_ms=5000):
            QMessageBox.warning(self, "処理中", "バックグラウンド処理の終了を待てませんでした。完了後に閉じてください。")
            return
        self._skip_close_confirm = True
        # WA_DeleteOnClose により super().accept() の呼び出し後は
        # self.tabs のC++実体が破棄されている可能性があるため、
        # 呼び出す前に必ずスナップショットを取っておく。
        self._snapshot_custom_tabs()
        super().accept()

    def reject(self) -> None:
        if self.isVisible() and not self._skip_close_confirm:
            if not self._confirm_discard_changes():
                return
            self._skip_close_confirm = True
        if not self._stop_all_workers(timeout_ms=5000):
            QMessageBox.warning(self, "処理中", "バックグラウンド処理の終了を待てませんでした。完了後に閉じてください。")
            self._skip_close_confirm = False
            return
        # キャンセルボタン・×ボタン・Escキーは最終的にすべてここを通る。
        self._snapshot_custom_tabs()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.isVisible() and not self._skip_close_confirm:
            if not self._confirm_discard_changes():
                event.ignore()
                return
            self._skip_close_confirm = True
        if not self._stop_all_workers(timeout_ms=5000):
            QMessageBox.warning(self, "処理中", "バックグラウンド処理の終了を待てませんでした。完了後に閉じてください。")
            self._skip_close_confirm = False
            event.ignore()
            return
        self._snapshot_custom_tabs()
        super().closeEvent(event)

    # ── 作成 ────────────────────────────────────────────────────

    def _do_create(self):
        if not self.tabs:
            return
        idx = self.tabs.currentIndex()
        if self._is_plus_tab(idx):
            return
        tab = self._current_tab_content()
        if not tab:
            return
        entries = tab.create_entries()
        if entries:
            self.created_entries.extend(entries)
            if self._unmade_grid is not None:
                had_unmade_item = self._current_unmade_item is not None
                if self._current_unmade_item:
                    self._unmade_grid.remove_by_name(self._current_unmade_item["name"])
                    self._current_unmade_item = None
                tab.clear_form()
                self._update_baseline_snapshot()
                if had_unmade_item and self._unmade_grid.is_empty():
                    QMessageBox.information(self, "完了", "すべての未作成LoRAの処理が完了しました。")
                else:
                    self._show_toast(i18n.tr("作成しました"))
            else:
                self.accept()
