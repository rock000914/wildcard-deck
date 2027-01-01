from __future__ import annotations

import base64
import copy
import io
import json
import logging
import os
import re
import struct
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
import random
import shutil
import tempfile
import uuid
from threading import Event

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from PySide6.QtCore import QFile, QItemSelection, QItemSelectionModel, QModelIndex, QObject, QPoint, QRect, QRectF, QSignalBlocker, QSize, Qt, QThread, QThreadPool, QTimer, Signal, Slot, QEvent, QFileSystemWatcher
from PySide6.QtGui import QAction, QActionGroup, QClipboard, QCloseEvent, QColor, QFont, QFontMetrics, QIcon, QImage, QImageReader, QKeySequence, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QCheckBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QSpinBox,
    QStatusBar,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .api import ThumbnailApiClient
from .comfyui_client import send_prompt_to_comfyui
from .config import SettingsStore, UIStateStore
from .icons import icon_folder, icon_home, icon_lora, icon_new_card, icon_panel, icon_random, icon_settings, icon_star, icon_text_size
from . import theme
from . import i18n
from .models import AppSettings, WildcardEntry
from .repository import CONFLICT_POLICIES, OperationCancelledError, WildcardRepository, ensure_thumbnail_destination, move_to_trash, next_gallery_slot, sidecar_metadata_path, strip_lora_tags, parse_prompt_tags, extract_lora_names, replace_lora_name, validate_lora_replacement_name, backup_existing_thumbnail, thumbnail_backup_destination, THUMB_BACKUP_SUBDIR, _safe_resolve_path, build_thumbnail_gallery_index, lookup_thumbnail_gallery, thumbnail_folder_listing, atomic_write_text, safe_replace
from .thumbnail_model import ThumbnailListModel, ThumbnailItemDelegate, ThumbnailCardDelegate, CARD_TITLE_HEIGHT, CARD_FRAME_PADDING, lora_name_key, thumbnail_paths_equal, entry_lost_loras
from .thumbnail_workers import ThumbnailLoadSignals, ThumbnailLoadTask, EntryContentLoadSignals, EntryContentLoadTask, PreviewLoadSignals, PreviewLoadTask, cover_crop
from .tag_editor import FlowLayout, TagChip, TagEditorWidget
from .new_wildcard_dialog import NewWildcardDialog, PREVIEW_THUMB_SUBDIR
from .single_thumbnail_worker import SingleThumbnailWorker
from .workers import (
    RandomGenerationRequest,
    RandomGenerationWorker,
    CachedEntriesLoader,
    RescanWorker,
    UnmadeWildcardScanWorker,
    ApiMonitorWorker,
    MissingThumbnailBatchWorker,
    collect_txt_files,
    extract_prompt_line,
)
from .widgets import (
    NoWheelComboBox,
    ApiStatusIndicator,
    ResponsivePixmapLabel,
    SlowWheelListView,
    ToastPopup,
)
from .settings_dialog import SettingsDialog
from .random_generation_dialog import RandomGenerationDialog
from .ui_utils import add_search_history, parse_float, parse_int
from .generation_service import GenerationServiceController
from .integrity import collect_integrity_report, startup_integrity_warnings
from .prompt_modifier import (
    ANGLE_PRESETS,
    ANGLE_PRESET_MAP,
    EXPRESSION_PRESETS,
    EXPRESSION_PRESET_MAP,
    ModifyResult,
    apply_modifiers,
    is_natural_sentence_line,
)
from .search_query import (
    SearchOptions,
    compile_search_query,
    compile_simple_text_query,
)
from .slot_composer import (
    ComposeResult,
    PoseSlot,
    ROLE_PRESETS,
    ROLE_PRESET_MAP,
    apply_role_to_slot,
    compose_prefix_prompt,
    detect_initial_slots,
    make_pose_slot,
    next_role_for_gender,
)


class _ComposeSlotCard(QFrame):
    """クリックでアクティブ枠を切り替えられる合成スロットカード。"""

    clicked = Signal(int)

    def __init__(self, slot_index: int, parent=None):
        super().__init__(parent)
        self.slot_index = slot_index
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.slot_index)
        super().mousePressEvent(event)

log = logging.getLogger(__name__)

SORT_LABELS = {
    "name": "ファイル名",
    "size": "サイズ",
    "created": "作成日順",
    "updated": "更新日順",
    "path": "パス順",
    "folder": "フォルダ順",
}


def _setup_japanese_context_menu(widget):
    """QLineEdit/QTextEdit/QPlainTextEdit のコンテキストメニューを日本語化（イベントフィルター方式）

    以前の実装は「削除」アクションに ``w.deleteLater`` を渡しており、
    右クリック→削除 で入力フィールド自体が消える重大バグがあった。
    ui_utils.setup_japanese_context_menu に処理を委譲する。
    """
    from .ui_utils import setup_japanese_context_menu as _impl
    _impl(widget)

THUMBNAIL_SIZE_MIN = 80
THUMBNAIL_SIZE_MAX = 720
THUMBNAIL_SIZE_STEP = 16
UI_FONT_FAMILIES = ["Yu Gothic UI", "Yu Gothic", "Meiryo UI", "Meiryo", "Segoe UI", "Noto Sans CJK JP", "MS Gothic"]
# 寸法は theme 由来に一本化（仕様: 8pxグリッド / ボタン34〜38 / アイコンボタン32〜36四方 / 入力34〜38）
# スタイルシートの min/max-height は content rect 指定で border(1px*2) が加算される。
# よって setFixedSize 系の外側寸法から2を引いた値が content 用になる。
UI_OUTER_MARGIN = theme.SPACE + theme.SPACE_SM          # 12
UI_SECTION_SPACING = theme.SPACE + theme.SPACE_SM       # 12
UI_CARD_MARGIN_TOP = theme.SPACE + theme.SPACE_SM       # 12
UI_CARD_MARGIN_X = theme.SPACE + theme.SPACE_SM         # 12
UI_CARD_PADDING_X = theme.SPACE + theme.SPACE_SM        # 12
UI_CARD_PADDING_Y = theme.SPACE + theme.SPACE_SM        # 12
UI_RADIUS = theme.RADIUS_CARD                           # 8
UI_CONTROL_HEIGHT = theme.INPUT_HEIGHT - 2              # 34 → 外側36
UI_BUTTON_HEIGHT = theme.BUTTON_HEIGHT - 2              # 34 → 外側36
UI_BUTTON_PADDING_X = theme.BUTTON_PADDING_X            # 12
UI_BUTTON_PADDING_Y = 2
TOOLBAR_BUTTON_SIZE = theme.ICON_BUTTON_SIZE            # 36（= BUTTON_HEIGHT）
TOOLBAR_ICON_SIZE = QSize(theme.ICON_SIZE, theme.ICON_SIZE)
# セグメンテッドピルの内側ボタン: グループ枠(1*2) + layout余白(2*2) を引いた高さ
PILL_SEGMENT_HEIGHT = TOOLBAR_BUTTON_SIZE - 6           # 30
TOOLBAR_HEIGHT = theme.TOOLBAR_HEIGHT                   # 44
# BaseModelフィルタの「LoRAなし」哨兵値。実在モデル名と衝突しないよう __ で囲む
NOLORA_FILTER = "__nolora__"
# 「サムネイルに画像を指定」で取り込む画像の長辺上限。生成APIの出力（〜1216px）
# より大きくても表示は最大720pxなので、それより上に作ってもファイルだけ膨らむ。
THUMBNAIL_ASSIGN_MAX = 1024

# safetensorsヘッダーからBaseModel判定に必要なキーだけを抜き出すパターン。
# ヘッダー全体を json.loads すると（kohyaが ss_tag_frequency 等を膨大に書き込むため）
# 3051ファイルで実測9.4s、該当値の正規表現抽出なら実測0.7s。
LORA_HEADER_PATTERNS: dict[str, re.Pattern[bytes]] = {
    "new_hash": re.compile(rb'"ss_new_sd_model_hash"\s*:\s*"([^"]*)"'),
    "old_hash": re.compile(rb'"ss_sd_model_hash"\s*:\s*"([^"]*)"'),
    "sd_model_name": re.compile(rb'"ss_sd_model_name"\s*:\s*"([^"]*)"'),
    "architecture": re.compile(rb'"modelspec\.architecture"\s*:\s*"([^"]*)"'),
    "base_version": re.compile(rb'"ss_base_model_version"\s*:\s*"([^"]*)"'),
}
LORA_HEADER_MAX_BYTES = 10 * 1024 * 1024
# 学習時ベースのハッシュ→BaseModel投票がこの割合以上で一つに固まる場合だけ採用。
# 実データ例: Illustrious 1668 / Anima 1 → 採用、Illustrious 4 / NoobAI 3 → 却下。
LORA_HASH_REGISTRY_MIN_RATIO = 0.9


def elide(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 3)] + "..."


_NATURAL_SPLIT = re.compile(r"(\d+)")


def natural_sort_key(text: str) -> tuple[object, ...]:
    parts = _NATURAL_SPLIT.split(text.lower())
    key: list[object] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return tuple(key)


class FolderTreeWidget(QTreeWidget):
    """フォルダツリー。ドラッグ&ドロップによるフォルダ移動要求を送出する。"""

    folder_move_requested = Signal(str, str)  # (src_key, dest_parent_key)

    def dropEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.source() is not self:
            event.ignore()
            return
        source = self.currentItem()
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        target = self.itemAt(pos)
        if source is None or target is None or source is target:
            event.ignore()
            return
        src_key = str(source.data(0, Qt.UserRole) or "")
        dest_key = str(target.data(0, Qt.UserRole) or "")
        if not src_key or src_key == "__favorites__" or src_key.startswith("__favorites__/"):
            event.ignore()
            return
        if dest_key == "__favorites__" or dest_key.startswith("__favorites__/"):
            event.ignore()
            return
        if dest_key == src_key or dest_key.startswith(src_key + "/"):
            event.ignore()
            return
        self.folder_move_requested.emit(src_key, dest_key)
        event.acceptProposedAction()


class TreeCountDelegate(QStyledItemDelegate):
    """ツリー2列目の件数。右寄せ・一段小さく淡い色で、行の主役を名前に置く（仕様②）。

    QSS の ::item color は ForegroundRole より優先されるため、色は描画側で確定させる。
    背景（選択/ホバー）はスタイルに描かせて他列と揃える。
    """

    def paint(self, painter, option, index):  # noqa: D102
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        bare = QStyleOptionViewItem(opt)
        bare.text = ""
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, bare, painter, opt.widget)
        painter.save()
        font = QFont(opt.font)
        font.setPointSizeF((theme.SMALL_SIZE + 1) * 0.75)
        painter.setFont(font)
        selected = bool(opt.state & QStyle.State_Selected)
        painter.setPen(QColor(theme.TEXT if selected else theme.TEXT_MUTED))
        rect = opt.rect.adjusted(0, 0, -theme.SPACE_SM, 0)
        painter.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, text)
        painter.restore()


class ImportOptionsDialog(QDialog):
    def __init__(self, title: str, message: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 220)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(message))

        form = QFormLayout()
        self.policy_combo = NoWheelComboBox()
        for key, label in CONFLICT_POLICIES.items():
            self.policy_combo.addItem(label, key)
        form.addRow("Conflict policy", self.policy_combo)
        layout.addLayout(form)

        help_label = QLabel("Choose how to handle conflicts when a file already exists. This applies to both txt and thumbnail files.")
        help_label.setWordWrap(True)
        help_label.setStyleSheet(theme.note())
        layout.addWidget(help_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def conflict_policy(self) -> str:
        return str(self.policy_combo.currentData())


class MainWindow(QMainWindow):
    _api_lamp_signal = Signal(str)
    # ループ外スレッドのベースモデルスキャン完了をメインスレッドに返す。
    # スキャン本体はディスクI/Oだけを行い、Qtオブジェクトには触れない。
    lora_base_scan_done = Signal(object)
    # スキャン途中の部分結果（ill/aniバッジを先に出すため）
    lora_base_scan_progress = Signal(object)
    # 名前走査直後（約0.1〜0.2秒）に確定したLOST集合を最速で返す
    lora_lost_scan_done = Signal(object)
    # ComfyUI キュー送信結果（別スレッド -> メインスレッド通知）
    comfyui_send_done = Signal(bool, str)

    def __init__(self, app_dir: Path):
        super().__init__()
        self.app_dir = app_dir
        self.db_path = app_dir / "wildcard_deck.db"
        self.settings_store = SettingsStore(app_dir)
        self.ui_state_store = UIStateStore(app_dir)
        self.settings = self.ui_state_store.load_into(self.settings_store.load())
        if not isinstance(getattr(self.settings, "search_history", None), list):
            self.settings.search_history = []
        self.repo = WildcardRepository(self.db_path)
        self.api = ThumbnailApiClient()
        self._generation_service = GenerationServiceController(self.api)
        self.setAcceptDrops(True)

        self.entries: list[WildcardEntry] = []
        self.filtered_entries: list[WildcardEntry] = []
        self.current_entry: WildcardEntry | None = None
        self.current_folder_prefix = self.settings.last_folder
        self.entry_by_path: dict[str, WildcardEntry] = {}
        self.search_cache: dict[str, str] = {}
        self.search_options = SearchOptions()
        self._natural_sentence_cache: dict[str, bool] = {}
        self._search_regex_error: str = ""
        self.toast_popup: ToastPopup | None = None
        self.is_edit_mode = False
        self._is_content_loading = False
        self._pinned_pose_entry: WildcardEntry | None = None
        self._compose_slots: list[PoseSlot] = []
        self._compose_active_index: int = 0
        self._compose_slot_widgets: list[dict[str, object]] = []
        self._compose_updating_ui: bool = False
        self._compose_thumb_cache: dict[tuple[str, int, int], QPixmap] = {}
        self._entry_stat_cache: dict[str, tuple[int, float, float]] = {}
        self._scandir_cached_dirs: set[str] = set()
        self.cached_load_thread: QThread | None = None
        self.rescan_thread: QThread | None = None
        self.rescan_worker: RescanWorker | None = None
        self.cached_load_worker: CachedEntriesLoader | None = None
        self.unmade_scan_thread: QThread | None = None
        self.unmade_scan_worker: UnmadeWildcardScanWorker | None = None
        self._unmade_scan_progress: QProgressDialog | None = None
        self._pending_dialog_json_path: str | None = None
        self.reload_after_cached_load = False
        self.last_splitter_sizes: list[int] = []
        self.left_panel_width = max(110, self.settings.splitter_sizes[0] if len(self.settings.splitter_sizes) == 3 else 260)
        self.right_panel_width = max(140, self.settings.splitter_sizes[2] if len(self.settings.splitter_sizes) == 3 else 520)
        self.thumbnail_generation_thread: QThread | None = None
        self.thumbnail_generation_worker: SingleThumbnailWorker | None = None
        self.thumbnail_loading_timer = QTimer(self)
        self.thumbnail_loading_frames = ["[    ]", "[=   ]", "[==  ]", "[=== ]", "[ ===]", "[  ==]", "[   =]"]
        self.thumbnail_loading_frame_index = 0
        self.thumbnail_loading_message = ""
        self._preview_cache_key: tuple[str, int, int] | None = None
        self._preview_cache_pixmap: QPixmap | None = None
        self._preview_request_token = 0
        self._content_request_token = 0
        # LRUキャッシュ。本文テキストを保持する。大規模ライブラリでの
        # メモリ膨張を防ぐため上限を設ける（H10 修正）。
        self._content_load_cache: OrderedDict[str, str] = OrderedDict()
        self._content_load_cache_max = 500
        self._suppress_splitter_tracking = False
        self.folder_children_map: dict[str, set[str]] = {}
        self.fav_folder_children_map: dict[str, set[str]] = {}
        self._folder_tree_populating = False
        self._folder_counts: dict[str, int] = {}
        # お気に入り機能: お気に入りエントリの abs_path を保持するセット
        self.favorites_file = app_dir / "favorites.json"
        self.favorite_paths: set[str] = self._load_favorites()
        # LoRA名(lower) → BaseModel のマップ（cm-info.json由来）。
        # ill/aniバッジ描画とモデルフィルタの判定に使う。
        self._lora_base_model_map: dict[str, str] = {}
        # ワイルドカードから参照されているのにディスクに痕跡が無いLoRA名（lower）。
        # この名前を1つでも参照するカードは LOST 表示（減光＋ピル）になる。
        self._lost_lora_names: set[str] = set()
        # C3: 「LOSTだけを表示」はセッション内の一時表示（永続化しない）。hide_lost_cards とは排他
        self._show_lost_only = False
        # ベースモデルスキャンの多重起動ガード（ワーカースレッド実行中フラグ）
        self._lora_base_scan_running = False
        # LOST判定だけはファイル名走査直後（0.2秒以内）に完了扱いとする
        self._lora_lost_scan_running = False
        self._lora_header_cache_file = app_dir / "lora_header_cache.json"
        self.lora_base_scan_done.connect(self._apply_lora_base_model_result)
        self.lora_base_scan_progress.connect(self._apply_lora_base_model_progress)
        self.lora_lost_scan_done.connect(self._apply_lora_lost_ready)
        self.comfyui_send_done.connect(self._on_comfyui_send_done)
        self._comfyui_sending: bool = False
        self._startup_load_requested = False
        self._startup_integrity_checked = False
        self._startup_rescan_scheduled = False
        self._startup_rescan_timer = QTimer(self)
        self._startup_rescan_timer.setSingleShot(True)
        self._startup_rescan_timer.timeout.connect(lambda: self.rescan_library(automatic=True))
        # rescan_library の完了コールバックで参照されるため、
        # 初期化前に _on_rescan_finished が発火しても AttributeError に
        # ならないよう __init__ で初期化しておく（B4 修正）。
        self._rescan_initial = False
        # A5: 自動再スキャン時はモーダル進捗ダイアログを出さずステータスバー表示にする
        self._rescan_automatic = False
        self._rescan_progress = None
        # generate_missing_thumbnails 用のバッチワーカー（H1 修正）
        self._missing_thumb_thread: QThread | None = None
        self._missing_thumb_worker: "MissingThumbnailBatchWorker | None" = None
        # C7: 不足分バッチ中断時の残キュー（再開用。完了したら空になる）
        self._missing_thumb_remaining: list[WildcardEntry] = []
        self._missing_thumb_done = 0
        self._missing_thumb_total = 0
        # 複数カード選択時のサムネイル生成キュー
        # sd-webui API は単一画像生成しかサポートしないため、アプリ側で
        # キューイングして順次生成する。
        self._thumbnail_batch_queue: list[WildcardEntry] = []
        self._thumbnail_batch_job_map: dict[str, object] = {}
        from .thumbnail_presets import ThumbnailGenerationOptions
        self._last_thumb_gen_options = ThumbnailGenerationOptions.from_dict(
            getattr(self.settings, "thumb_gen_options", None),
            fallback_folder=self.settings.random_character_root or "",
            fallback_include_subfolders=bool(self.settings.random_character_include_subfolders),
        )
        self._thumbnail_batch_total: int = 0
        self._thumbnail_batch_use_random: bool = False
        self._thumbnail_batch_weight_names: set[str] | None = None
        self._thumbnail_batch_api = ThumbnailApiClient()
        self._thumbnail_batch_cancelled: bool = False

        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._on_fs_directory_changed)
        self._fs_refresh_timer = QTimer(self)
        self._fs_refresh_timer.setSingleShot(True)
        self._fs_refresh_timer.setInterval(800)
        self._fs_refresh_timer.timeout.connect(self._do_fs_refresh)
        self._update_fs_watcher()

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(250)
        self.filter_timer.timeout.connect(self.apply_filters)
        self.thumbnail_loading_timer.setInterval(120)
        self.thumbnail_loading_timer.timeout.connect(self._advance_thumbnail_loading_animation)

        self.list_model = ThumbnailListModel(self)
        self.list_model.set_thumbnail_size(self.settings.thumbnail_size)
        self.list_model.favorite_paths = self.favorite_paths  # お気に入り参照を共有
        self.list_model.lora_base_model_map = self._lora_base_model_map  # ill/aniバッジ参照を共有
        self.list_model.lost_lora_names = self._lost_lora_names  # LOST表示参照を共有
        self._sync_gallery_source()
        self.item_delegate = ThumbnailCardDelegate(self)

        self.setWindowTitle("Wildcard Deck")
        self.setMinimumSize(1280, 760)
        self.resize(max(self.settings.window_width, 1280), max(self.settings.window_height, 760))
        self._build_ui()
        self._create_actions()

    def _build_ui(self) -> None:
        # 色・入力欄・ボタン・メニュー・スクロールバーの基底は app.setStyleSheet(theme.app_style())。
        # ここで基底を再宣言するとウィンドウのシートが app のシートより優先されて
        # 部品 styles が消えるので、差分だけ持つ。
        self.setStyleSheet(
            f"""
            QMainWindow {{ background: {theme.APP_BG}; }}
            QWidget#topControls {{
                background: {theme.PANEL_SIDE};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_PANEL}px;
            }}
            /* カードは delegate が自前描画する。Qt標準の選択背景/ホバーを重ねると二重に光る */
            QListView#cardView {{
                background: {theme.APP_BG};
                border: none;
                outline: 0;
                selection-background-color: transparent;
                selection-color: {theme.TEXT};
            }}
            QListView#cardView::item:selected,
            QListView#cardView::item:selected:active,
            QListView#cardView::item:hover {{
                background: transparent;
                color: {theme.TEXT};
            }}
            /* ツリーとリストは標準描画。選択行はアクセントの深い色（仕様②）
               Qt は別のシートに ::item ルールがあると非該当状態を palette Base（白）で塗る
               ため、透過でも明示しておくのが安全（実測: 指定しないと行全体が白くなった）。 */
            QListView::item, QListWidget::item, QTreeView::item, QTreeWidget::item {{
                background: transparent;
                color: {theme.TEXT};
                border-radius: {theme.RADIUS_CHIP}px;
            }}
            QTreeView::item:selected, QTreeView::item:selected:active,
            QTreeView::item:selected:!active,
            QListWidget::item:selected, QListWidget::item:selected:active {{
                background: {theme.SELECTED};
                color: {theme.TEXT};
            }}
            /* ツリーの選択行は角丸ピルにしない。ピルだとインデント帯（選択背景が
               塗られる）と枝葉帯（transparent）が縞模様になって「||」マークに見える
               （ユーザー指摘）。行全体を一枚の帯にして、マークではなく選択と
               読めるようにする。 */
            QTreeView#folderTree::item:selected,
            QTreeView#folderTree::item:selected:active,
            QTreeView#folderTree::item:selected:!active {{
                border-radius: 0;
            }}
            QTreeView::branch {{ background: transparent; }}
            QTreeView::branch:selected, QTreeView::branch:selected:active,
            QTreeView::branch:selected:!active,
            QTreeView::branch:selected:hover,
            QTreeView::branch:selected:hover:active {{ background: {theme.SELECTED}; }}
            /* ホバーも行全体で塗る。::item:hover を書くと Qt は枝葉セル
               （branch）だけ既定の薄い四角を塗り、行本体は無変化になる。
               インデント帯に浮く小さな灰色箱が「変なハイライト」として
               見えていた（ユーザー指摘）ので、branch 側と同じ色で揃える。 */
            QTreeView#folderTree::item:hover {{
                background: {theme.HOVER_BG};
                border-radius: 0;
            }}
            QTreeView::branch:hover:!selected {{ background: {theme.HOVER_BG}; }}
            {theme.tree_branch_style()}
            /* 選択行の上でホバーしても選択色を維持する（薄めて選別不能にしない） */
            QTreeView#folderTree::item:selected:hover,
            QTreeView#folderTree::item:selected:hover:active {{
                background: {theme.SELECTED};
            }}
            /* 行の高さだけ名指しで指定（カード一覧の QListView::item に触れないよう
               objectName で絞る。高さ未指定のプロパティは上の ::item ルールが生き続ける） */
            QTreeView#folderTree::item, QListWidget#loraCloud::item {{
                height: {theme.LIST_ROW_HEIGHT}px;
            }}
            QTreeView#folderTree QHeaderView {{
                background: {theme.PANEL_MAIN};
                border: none;
                border-bottom: 1px solid {theme.BORDER};
                border-top-left-radius: {theme.RADIUS_PANEL - 1}px;
                border-top-right-radius: {theme.RADIUS_PANEL - 1}px;
            }}
            QHeaderView::section {{
                background: transparent;
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE + 1}px;
                font-weight: 600;
                border: none;
                padding: 5px {theme.SPACE}px;
            }}
            """
        )

        root = QWidget()
        root_layout = QVBoxLayout(root)
        # メニューバーとツールバーの間の隙間だけ詰める（左右下は据え置き）
        root_layout.setContentsMargins(UI_OUTER_MARGIN, 4, UI_OUTER_MARGIN, UI_OUTER_MARGIN)
        root_layout.setSpacing(UI_SECTION_SPACING)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(i18n.tr("検索（& / スペース: AND、|: OR、-語: 除外、lora:名前）"))
        self.search_edit.setToolTip(
            i18n.tr(
                "AND検索: & / ＆ / スペース / 大文字 AND\n"
                "OR検索: | / ｜ / 大文字 OR\n"
                "除外: -語 / !語（語中のハイフンは通常文字）\n"
                "フレーズ: \"blue eyes\" / 括弧: (a | b)\n"
                "項目指定: lora: name: tag: folder: body:\n"
                "状態指定: has:thumb has:lora is:fav is:natural is:tags"
            )
        )
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(220)
        self.search_edit.setMaximumWidth(16777215)
        self.search_edit.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        # ツールバー行の高さに揃える（基底の入力欄は36pxなので here で差し替える）
        self.search_edit.setStyleSheet(theme.input_field(content_height=UI_BUTTON_HEIGHT))
        self.search_edit.textChanged.connect(self.schedule_apply_filters)
        # C6: 検索履歴（直近10件）を補完候補として出す。確定時（Enter・フォーカス外れ）に記録する
        self._search_completer = QCompleter(list(self.settings.search_history), self.search_edit)
        self._search_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._search_completer.setCompletionMode(QCompleter.PopupCompletion)
        self.search_edit.setCompleter(self._search_completer)
        self.search_edit.editingFinished.connect(self._record_search_history)

        self.thumbnail_size_slider = QSlider(Qt.Horizontal)
        self.thumbnail_size_slider.setRange(THUMBNAIL_SIZE_MIN, THUMBNAIL_SIZE_MAX)
        self.thumbnail_size_slider.setSingleStep(THUMBNAIL_SIZE_STEP)
        self.thumbnail_size_slider.setPageStep(THUMBNAIL_SIZE_STEP * 4)
        self.thumbnail_size_slider.setTickPosition(QSlider.NoTicks)
        self.thumbnail_size_slider.setValue(self.settings.thumbnail_size)
        self.thumbnail_size_slider.setFixedHeight(theme.CHIP_HEIGHT)
        self.thumbnail_size_slider.setMinimumWidth(140)
        self.thumbnail_size_slider.setMaximumWidth(220)
        self.thumbnail_size_slider.setToolTip("サムネイルサイズ　（Ctrl+- / Ctrl+= でも調整可）")
        self.thumbnail_size_slider.setStyleSheet(f"QSlider {{ background: transparent; }} {theme.slider()}")
        # ドラッグ中は毎ピクセル再レイアウトになると重いので、止まってから適用する
        self._size_apply_timer = QTimer(self)
        self._size_apply_timer.setSingleShot(True)
        self._size_apply_timer.setInterval(90)
        self._size_apply_timer.timeout.connect(
            lambda: self._set_thumbnail_size(self.thumbnail_size_slider.value()))
        self.thumbnail_size_slider.valueChanged.connect(self._on_thumbnail_size_slid)
        self.thumbnail_size_display = QLabel()
        self.thumbnail_size_display.setAlignment(Qt.AlignCenter)
        self.thumbnail_size_display.setFixedSize(62, theme.CHIP_HEIGHT)
        self.thumbnail_size_display.setStyleSheet(f"QLabel {{ {theme.chip()} }}")
        self._update_thumbnail_size_display(self.settings.thumbnail_size)

        self.size_group = QWidget()
        self.size_group.setStyleSheet("QWidget { background: transparent; }")
        self.size_group.setFixedHeight(theme.CHIP_HEIGHT + 4)
        size_layout = QHBoxLayout(self.size_group)
        size_layout.setContentsMargins(0, 0, 6, 0)
        size_layout.setSpacing(theme.GAP_PAIR)
        # ステータスバーがこの群を引き伸ばすと、バーと数値表示の間に隙間が
        # 生まれて「別々の部品」に見える。先頭ストレッチで群を右に固める。
        size_layout.addStretch(1)
        size_layout.addWidget(self.thumbnail_size_slider)
        size_layout.addWidget(self.thumbnail_size_display)

        # ツールバーのボタン階層（仕様①）: Primary=新規作成 / Secondary=ランダム /
        # Ghost=ペイン開閉・設定。行の高さ 34 に揃えるため content_height を明示する。
        primary_button_style = theme.button("primary", content_height=UI_BUTTON_HEIGHT)
        secondary_button_style = theme.button("secondary", content_height=UI_BUTTON_HEIGHT)
        ghost_button_style = theme.icon_button(content_height=UI_BUTTON_HEIGHT)

        self.search_options_button = QPushButton(i18n.tr("検索オプション"))
        self.search_options_button.setObjectName("searchOptionsButton")
        self.search_options_button.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        self.search_options_button.setStyleSheet(secondary_button_style)
        self.search_options_button.clicked.connect(self._open_search_options_menu)
        self._update_search_options_button()

        # 2つのペイン開閉を1つの塊にまとめ、開いている側だけをハイライトする
        # （checkable で状態を表す）。接合部は1つの塊として読めるよう仕切り線だけ入れる。
        self.pane_tab_group = QWidget()
        self.pane_tab_group.setObjectName("paneTabGroup")
        # 高さはグループが持つ。セグメントはレイアウトが内法まで伸ばす
        # （ここで固定すると塗りだけが浮いてピルに収まらない）。
        self.pane_tab_group.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        pane_tab_layout = QHBoxLayout(self.pane_tab_group)
        pane_tab_layout.setContentsMargins(2, 2, 2, 2)
        pane_tab_layout.setSpacing(0)
        pane_tab_style = f"""
            QWidget#paneTabGroup {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
            }}
            QPushButton {{
                background: transparent;
                border: none;
                color: {theme.TEXT_MUTED};
                font-size: {theme.FONT_SIZE}px;
                padding: 0px {theme.BUTTON_PADDING_X}px;
                min-height: {PILL_SEGMENT_HEIGHT}px;
                max-height: {PILL_SEGMENT_HEIGHT}px;
            }}
            QPushButton#folderTab {{
                border-top-left-radius: {theme.RADIUS_CHIP}px;
                border-bottom-left-radius: {theme.RADIUS_CHIP}px;
            }}
            QPushButton#loraTab {{
                border-left: 1px solid {theme.BORDER};
                border-top-right-radius: {theme.RADIUS_CHIP}px;
                border-bottom-right-radius: {theme.RADIUS_CHIP}px;
            }}
            QPushButton:hover {{ color: {theme.TEXT}; background: {theme.GHOST_HOVER}; }}
            QPushButton:checked {{
                background: {theme.SELECTED};
                color: {theme.TEXT};
            }}
        """

        self.folder_tree_button = QPushButton("フォルダ")
        self.folder_tree_button.setObjectName("folderTab")
        self.folder_tree_button.setIcon(icon_folder(text_gap=True))
        self.folder_tree_button.setIconSize(icon_text_size())
        self.folder_tree_button.setCheckable(True)
        self.folder_tree_button.setToolTip("フォルダ一覧を開く/閉じる")
        self.folder_tree_button.clicked.connect(self._switch_to_folder_tab)
        self.folder_tree_button.setStyleSheet(pane_tab_style)
        pane_tab_layout.addWidget(self.folder_tree_button)

        self.lora_button = QPushButton("LoRA")
        self.lora_button.setObjectName("loraTab")
        self.lora_button.setIcon(icon_lora(text_gap=True))
        self.lora_button.setIconSize(icon_text_size())
        self.lora_button.setCheckable(True)
        self.lora_button.setToolTip("LoRA一覧（使用回数）を開く/閉じる")
        self.lora_button.clicked.connect(self._switch_to_lora_tab)
        self.lora_button.setStyleSheet(pane_tab_style)
        pane_tab_layout.addWidget(self.lora_button)

        # パネル開閉は「向き」の矢印ではなく、帯の位置でどちらのパネルか示す
        # sidebarアイコン（VS Code / Figma系）。塗り=表示中、点線枠=隠れている。
        self.left_toggle_button = QPushButton()
        self.left_toggle_button.setIcon(icon_panel("left", True))
        self.left_toggle_button.setIconSize(TOOLBAR_ICON_SIZE)
        self.left_toggle_button.setFixedSize(TOOLBAR_BUTTON_SIZE, TOOLBAR_BUTTON_SIZE)
        self.left_toggle_button.clicked.connect(self.toggle_left_panel)
        self.left_toggle_button.setStyleSheet(ghost_button_style)

        self.right_toggle_button = QPushButton()
        self.right_toggle_button.setIcon(icon_panel("right", True))
        self.right_toggle_button.setIconSize(TOOLBAR_ICON_SIZE)
        self.right_toggle_button.setFixedSize(TOOLBAR_BUTTON_SIZE, TOOLBAR_BUTTON_SIZE)
        self.right_toggle_button.clicked.connect(self.toggle_right_panel)
        self.right_toggle_button.setStyleSheet(ghost_button_style)

        self.new_wildcard_button = QPushButton("ワイルドカード新規作成")
        self.new_wildcard_button.setIcon(icon_new_card(text_gap=True))
        self.new_wildcard_button.setIconSize(icon_text_size())
        self.new_wildcard_button.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        self.new_wildcard_button.setToolTip("ワイルドカード新規作成 (Ctrl+N)")
        self.new_wildcard_button.clicked.connect(lambda checked=False: self.create_wildcard())
        self.new_wildcard_button.setStyleSheet(primary_button_style)

        self.random_generation_button = QPushButton("ランダム生成")
        self.random_generation_button.setIcon(icon_random(text_gap=True))
        self.random_generation_button.setIconSize(icon_text_size())
        self.random_generation_button.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        self.random_generation_button.setToolTip("ランダム生成")
        self.random_generation_button.clicked.connect(lambda checked=False: self.open_random_generation())
        self.random_generation_button.setStyleSheet(secondary_button_style)

        self.settings_button = QPushButton()
        self.settings_button.setIcon(icon_settings())
        self.settings_button.setIconSize(TOOLBAR_ICON_SIZE)
        self.settings_button.setFixedSize(TOOLBAR_BUTTON_SIZE, TOOLBAR_BUTTON_SIZE)
        self.settings_button.setToolTip("設定 (Ctrl+,)")
        self.settings_button.clicked.connect(lambda checked=False: self.open_settings())
        self.settings_button.setStyleSheet(ghost_button_style)

        self.api_lamp = ApiStatusIndicator()
        self.api_lamp.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        self.api_lamp.setToolTip("API: 切断")

        self._api_lamp_signal.connect(self.api_lamp.set_state)

        self._api_monitor = ApiMonitorWorker(self.api, lambda: self.settings, self)
        self._api_monitor.state_changed.connect(self._api_lamp_signal.emit)

        self.top_controls = QWidget()
        self.top_controls.setObjectName("topControls")
        self.top_controls.setFixedHeight(TOOLBAR_HEIGHT + 4)
        self.top_controls.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        toolbar_layout = QHBoxLayout(self.top_controls)
        toolbar_layout.setContentsMargins(8, 5, 8, 5)
        # 間隔は2段組: 同じ役割のペアは GAP_PAIR、役割の違う塊の間は GAP_CLUSTER。
        toolbar_layout.setSpacing(theme.GAP_PAIR)
        cluster_gap = theme.GAP_CLUSTER - theme.GAP_PAIR
        toolbar_layout.addWidget(self.pane_tab_group)
        toolbar_layout.addSpacing(cluster_gap)
        toolbar_layout.addWidget(self.search_edit, 1)
        toolbar_layout.addWidget(self.search_options_button)
        toolbar_layout.addSpacing(cluster_gap)
        toolbar_layout.addWidget(self.random_generation_button)
        toolbar_layout.addWidget(self.new_wildcard_button)
        toolbar_layout.addSpacing(cluster_gap)
        toolbar_layout.addWidget(self.api_lamp)
        toolbar_layout.addSpacing(cluster_gap)
        toolbar_layout.addWidget(self.left_toggle_button)
        toolbar_layout.addWidget(self.right_toggle_button)
        toolbar_layout.addSpacing(cluster_gap)
        toolbar_layout.addWidget(self.settings_button)
        root_layout.addWidget(self.top_controls)
        self._update_top_controls_layout()

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(True)
        root_layout.addWidget(self.splitter, 1)

        self.folder_tree = FolderTreeWidget()
        self.folder_tree.setObjectName("folderTree")
        # 0列=名前 / 1列=件数（右寄せ）。仕様②「各フォルダの件数を右寄せ」
        self.folder_tree.setColumnCount(2)
        self.folder_tree.setHeaderLabels(["フォルダ", ""])
        self.folder_tree.setIconSize(QSize(theme.ICON_SIZE, theme.ICON_SIZE))
        tree_header = self.folder_tree.header()
        tree_header.setStretchLastSection(False)
        tree_header.setHighlightSections(False)
        tree_header.setSectionsClickable(False)
        tree_header.setSectionResizeMode(0, QHeaderView.Stretch)
        tree_header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.folder_tree.setColumnWidth(1, 56)
        self.folder_tree.setItemDelegateForColumn(1, TreeCountDelegate(self.folder_tree))
        self.folder_tree.itemSelectionChanged.connect(self._on_folder_changed)
        self.folder_tree.itemExpanded.connect(self._on_folder_item_expanded)
        self.folder_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.folder_tree.customContextMenuRequested.connect(self._show_folder_context_menu)
        self.folder_tree.folder_move_requested.connect(self._on_folder_tree_move_requested)
        self.folder_tree.setDragDropMode(QAbstractItemView.DragDrop)
        self.folder_tree.setDefaultDropAction(Qt.IgnoreAction)
        self.folder_tree.setDragEnabled(True)
        self.folder_tree.setMinimumWidth(0)
        self.folder_tree.setIndentation(16)
        self.folder_tree.setAnimated(False)
        self.folder_tree.setRootIsDecorated(True)
        self.folder_tree.setExpandsOnDoubleClick(True)

        self.left_panel = QWidget()
        self.left_panel.setMinimumWidth(110)
        self.left_panel.setMaximumWidth(360)
        left_layout = QVBoxLayout(self.left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        # フォルダツリーとLoRAフィルタの縦配分はドラッグで調整し、ui_state.jsonに保存する
        self.left_split = QSplitter(Qt.Vertical)
        self.left_split.setChildrenCollapsible(False)
        self.left_split.setHandleWidth(4)
        self.left_split.setStyleSheet("QSplitter::handle { background: transparent; }")

        self.folder_tree_container = QWidget()
        folder_container_layout = QVBoxLayout(self.folder_tree_container)
        # LoRAコンテナ(左右4px)と幅を揃える
        folder_container_layout.setContentsMargins(4, 0, 4, 0)
        folder_container_layout.setSpacing(0)
        folder_container_layout.addWidget(self.folder_tree, 1)

        self.lora_container = QWidget()
        lora_container_layout = QVBoxLayout(self.lora_container)
        lora_container_layout.setContentsMargins(4, 6, 4, 4)
        lora_container_layout.setSpacing(6)
        lora_header_layout = QHBoxLayout()
        lora_header_layout.setContentsMargins(2, 0, 0, 0)
        lora_title = QLabel("LoRAフィルタ")
        lora_title.setStyleSheet(theme.heading())
        lora_header_layout.addWidget(lora_title)
        lora_header_layout.addStretch(1)
        self.lora_deselect_all = QPushButton("すべて外す")
        self.lora_deselect_all.setStyleSheet(theme.subtle_button(22))
        self.lora_deselect_all.setEnabled(False)
        self.lora_deselect_all.clicked.connect(lambda: self._on_lora_deselect_all(True))
        lora_header_layout.addWidget(self.lora_deselect_all)
        lora_container_layout.addLayout(lora_header_layout)
        self.lora_filter_search = QLineEdit()
        self.lora_filter_search.setObjectName("loraFilterSearch")
        self.lora_filter_search.setPlaceholderText("LoRA名を絞り込み")
        self.lora_filter_search.setClearButtonEnabled(True)
        self.lora_filter_search.textChanged.connect(self._filter_lora_cloud)
        lora_container_layout.addWidget(self.lora_filter_search)
        self.lora_cloud = QListWidget()
        self.lora_cloud.setProperty("i18n_skip_items", True)
        self.lora_cloud.setObjectName("loraCloud")
        self.lora_cloud.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lora_cloud.setTextElideMode(Qt.ElideRight)
        self.lora_cloud.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lora_cloud.customContextMenuRequested.connect(self._show_lora_cloud_context_menu)
        self.lora_cloud.itemChanged.connect(self._on_lora_item_changed)
        lora_container_layout.addWidget(self.lora_cloud, 1)

        # BaseModelフィルタはカード一覧にも効く全体フィルタなので、左パネルの最上部（ツリーより上）に置く
        model_caption = QLabel("BaseModelで絞り込み")
        model_caption.setStyleSheet(theme.heading())
        self.model_filter_combo = NoWheelComboBox()
        self.model_filter_combo.setToolTip("各LoRAのcm-info.jsonのBaseModelでカード一覧を絞り込む")
        self.model_filter_combo.currentIndexChanged.connect(lambda _idx: self.schedule_apply_filters())
        self._repopulate_model_filter_combo()

        model_filter_block = QWidget()
        model_filter_layout = QVBoxLayout(model_filter_block)
        model_filter_layout.setContentsMargins(4, 2, 4, 8)
        model_filter_layout.setSpacing(4)
        model_filter_layout.addWidget(model_caption)
        model_filter_layout.addWidget(self.model_filter_combo)

        left_layout.addWidget(model_filter_block)
        self.left_split.addWidget(self.folder_tree_container)
        self.left_split.addWidget(self.lora_container)
        self.left_split.setSizes(self.settings.left_split_sizes)
        left_layout.addWidget(self.left_split, 1)
        self.splitter.addWidget(self.left_panel)

        center = QWidget()
        center.setMinimumWidth(520)
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(UI_SECTION_SPACING)

        self.card_view = SlowWheelListView(scroll_step=self.settings.scroll_step)
        self.card_view.setObjectName("cardView")
        self.card_view.setModel(self.list_model)
        self.card_view.setItemDelegate(self.item_delegate)
        self.card_view.setViewMode(QListView.IconMode)
        self.card_view.setResizeMode(QListView.Adjust)
        self.card_view.setMovement(QListView.Static)
        self.card_view.setWrapping(True)
        self.card_view.setLayoutMode(QListView.Batched)
        self.card_view.setBatchSize(64)
        self.card_view.setWordWrap(True)
        self.card_view.setSpacing(UI_SECTION_SPACING)
        self.card_view.setUniformItemSizes(False)
        self.card_view.setSelectionMode(QListView.ExtendedSelection)
        self.card_view.setFrameShape(QFrame.NoFrame)
        self.card_view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

        self.card_view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.card_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.card_view.customContextMenuRequested.connect(self._show_card_context_menu)
        self.card_view.clicked.connect(self._on_card_clicked_for_compose)
        self.card_view.doubleClicked.connect(self._on_card_double_clicked)
        self.card_view.setMinimumWidth(0)
        self.card_view.verticalScrollBar().valueChanged.connect(self._prefetch_visible_thumbnails)
        center_layout.addWidget(self.card_view, 1)
        self.splitter.addWidget(center)

        self.right_panel = QFrame()
        self.right_panel.setObjectName("rightDetailPanel")
        self.right_panel.setStyleSheet(theme.panel("rightDetailPanel", theme.PANEL_SIDE))
        self.right_panel.setMinimumWidth(180)
        self.right_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        right_layout = QVBoxLayout(self.right_panel)
        right_layout.setContentsMargins(2, 2, 2, 2)
        right_layout.setSpacing(0)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right_scroll.setStyleSheet(theme.scroll_area())
        right_layout.addWidget(right_scroll, 1)

        right_content = QWidget()
        right_content.setObjectName("rightDetailSurface")
        right_content.setStyleSheet("QWidget#rightDetailSurface { background: transparent; border: none; }")
        right_scroll.setWidget(right_content)
        right_content_layout = QVBoxLayout(right_content)
        right_content_layout.setContentsMargins(10, 10, 10, 10)
        right_content_layout.setSpacing(10)

        def _make_detail_divider() -> QFrame:
            line = QFrame()
            line.setObjectName("detailDivider")
            line.setFrameShape(QFrame.NoFrame)
            line.setFixedHeight(1)
            line.setStyleSheet(f"QFrame#detailDivider {{ background: {theme.BORDER}; border: none; }}")
            return line

        self.detail_title_label = QLabel("カード未選択")
        self.detail_title_label.setMinimumWidth(0)
        self.detail_title_label.setWordWrap(False)
        self.detail_title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.detail_title_label.setStyleSheet(theme.title_label())

        self.path_label = QLabel("")
        self.path_label.setMinimumWidth(0)
        self.path_label.setWordWrap(False)
        self.path_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.path_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.path_label.setStyleSheet(
            f"QLabel {{ background: transparent; color: {theme.TEXT_SUBTLE};"
            f" font-size: {theme.SMALL_SIZE}px; }}"
        )
        self.path_label.hide()
        self._path_label_text = ""

        # ポーズ固定＋サムネイル一覧から直接割当・文頭追加 合成ドック（ピン留め時のみ表示）
        compose_compact_btn = f"""
            QPushButton {{
                background: {theme.SURFACE_RAISED};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT};
                font-size: {theme.SMALL_SIZE}px;
                padding: 0px 6px;
                min-height: 22px;
                max-height: 22px;
            }}
            QPushButton:hover {{ background: {theme.HOVER_BG}; border-color: {theme.BORDER_STRONG}; }}
            QPushButton:pressed {{ background: {theme.PANEL_MAIN}; }}
            QPushButton:disabled {{ color: {theme.TEXT_SUBTLE}; background: {theme.PANEL_SIDE}; border-color: {theme.BORDER}; }}
        """
        compose_icon_btn = f"""
            QPushButton {{
                background: transparent;
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE}px;
                padding: 0px;
                min-height: 20px;
                max-height: 20px;
            }}
            QPushButton:hover {{ background: {theme.GHOST_HOVER}; border-color: {theme.BORDER_STRONG}; color: {theme.TEXT}; }}
            QPushButton:pressed {{ background: {theme.GHOST_PRESSED}; }}
            QPushButton:disabled {{ color: {theme.BORDER_STRONG}; border-color: {theme.BORDER}; }}
        """
        compose_role_combo = f"""
            QComboBox {{
                background: {theme.APP_BG};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT};
                font-size: {theme.SMALL_SIZE}px;
                padding: 0px 4px;
                min-height: 20px;
                max-height: 20px;
            }}
            QComboBox:hover {{ border-color: {theme.BORDER_STRONG}; }}
            QComboBox:focus {{ border-color: {theme.ACCENT}; }}
            QComboBox::drop-down {{ border: none; width: 14px; }}
            QComboBox QAbstractItemView {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.BORDER};
                color: {theme.TEXT};
                selection-background-color: {theme.SELECTED};
            }}
        """
        self._compose_icon_btn_style = compose_icon_btn
        self._compose_role_combo_style = compose_role_combo

        accent_action_btn = f"""
            QPushButton {{
                background: {theme.SELECTED};
                border: 1px solid {theme.ACCENT};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.ACCENT_TEXT};
                font-size: {theme.SMALL_SIZE + 1}px;
                font-weight: 600;
                padding: 0px 10px;
                min-height: 26px;
                max-height: 26px;
            }}
            QPushButton:hover {{ background: {theme.ACCENT}; border-color: {theme.ACCENT_HOVER}; color: {theme.ACCENT_TEXT}; }}
            QPushButton:pressed {{ background: {theme.ACCENT_PRESSED}; border-color: {theme.ACCENT_PRESSED}; }}
            QPushButton:disabled {{ background: {theme.PANEL_SIDE}; border-color: {theme.BORDER}; color: {theme.TEXT_SUBTLE}; font-weight: normal; }}
        """
        step_heading_style = (
            f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; font-weight: 600;"
            " background: transparent; border: none; margin-top: 2px;"
        )
        self.compose_dock = QFrame()
        self.compose_dock.setObjectName("composeDock")
        self.compose_dock.setMinimumWidth(0)
        self.compose_dock.setStyleSheet(f"""
            QFrame#composeDock {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.ACCENT};
                border-radius: {theme.RADIUS_PANEL}px;
            }}
        """)
        dock_layout = QVBoxLayout(self.compose_dock)
        dock_layout.setContentsMargins(8, 8, 8, 8)
        dock_layout.setSpacing(6)

        dock_header = QHBoxLayout()
        dock_header.setContentsMargins(0, 0, 0, 0)
        dock_header.setSpacing(4)
        self.compose_dock_title = QLabel(i18n.tr("キャラ合成モード"))
        self.compose_dock_title.setMinimumWidth(0)
        self.compose_dock_title.setStyleSheet(
            f"color: {theme.ACCENT_TEXT}; font-size: {theme.SMALL_SIZE + 1}px; font-weight: 600; background: transparent; border: none;"
        )
        self.compose_replace_pose_button = QPushButton(i18n.tr("ポーズ変更"))
        self.compose_replace_pose_button.setStyleSheet(compose_compact_btn)
        self.compose_replace_pose_button.setToolTip(i18n.tr("選択中のカードへ固定ポーズを切り替える（割当キャラは維持）"))
        self.compose_replace_pose_button.clicked.connect(self.replace_pinned_pose_with_current)
        self.compose_unpin_button = QPushButton(i18n.tr("終了"))
        self.compose_unpin_button.setStyleSheet(compose_compact_btn)
        self.compose_unpin_button.clicked.connect(self.unpin_compose_pose)
        dock_header.addWidget(self.compose_dock_title, 1)
        dock_header.addWidget(self.compose_replace_pose_button, 0)
        dock_header.addWidget(self.compose_unpin_button, 0)
        dock_layout.addLayout(dock_header)

        pose_heading = QLabel(i18n.tr("① 固定ポーズ"))
        pose_heading.setStyleSheet(step_heading_style)
        dock_layout.addWidget(pose_heading)

        pose_badge = QFrame()
        pose_badge.setObjectName("composePoseBadge")
        pose_badge.setMinimumWidth(0)
        pose_badge.setStyleSheet(f"""
            QFrame#composePoseBadge {{
                background: {theme.APP_BG};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
            }}
        """)
        pose_badge_layout = QHBoxLayout(pose_badge)
        pose_badge_layout.setContentsMargins(4, 4, 6, 4)
        pose_badge_layout.setSpacing(6)
        self.compose_pose_thumb = QLabel()
        self.compose_pose_thumb.setFixedSize(28, 38)
        self.compose_pose_thumb.setAlignment(Qt.AlignCenter)
        self.compose_pose_thumb.setStyleSheet(
            f"background: {theme.PANEL_SIDE}; border: 1px solid {theme.BORDER}; border-radius: 3px; color: {theme.TEXT_SUBTLE}; font-size: 9px;"
        )
        self.compose_pose_name_label = QLabel("")
        self.compose_pose_name_label.setMinimumWidth(0)
        self.compose_pose_name_label.setWordWrap(False)
        self.compose_pose_name_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.compose_pose_name_label.setStyleSheet(
            f"color: {theme.TEXT}; font-size: {theme.SMALL_SIZE}px; background: transparent; border: none;"
        )
        pose_badge_layout.addWidget(self.compose_pose_thumb, 0)
        pose_badge_layout.addWidget(self.compose_pose_name_label, 1)
        dock_layout.addWidget(pose_badge)

        self.compose_slots_heading = QLabel(
            i18n.tr("② キャラクター（{assigned}/{total}人）").format(assigned=0, total=0)
        )
        self.compose_slots_heading.setStyleSheet(step_heading_style)
        dock_layout.addWidget(self.compose_slots_heading)

        self.compose_slots_container = QWidget()
        self.compose_slots_container.setMinimumWidth(0)
        self.compose_slots_container.setStyleSheet("background: transparent; border: none;")
        self.compose_slots_layout = QVBoxLayout(self.compose_slots_container)
        self.compose_slots_layout.setContentsMargins(0, 0, 0, 0)
        self.compose_slots_layout.setSpacing(5)
        dock_layout.addWidget(self.compose_slots_container)

        self.compose_assign_selected_button = QPushButton(i18n.tr("キャラクターをセット"))
        self.compose_assign_selected_button.setMinimumWidth(0)
        self.compose_assign_selected_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.compose_assign_selected_button.setStyleSheet(accent_action_btn)
        self.compose_assign_selected_button.setToolTip(
            i18n.tr("一覧で選んでいるキャラを青枠のスロットにセットします")
        )
        self.compose_assign_selected_button.clicked.connect(self.assign_current_entry_to_active_slot)
        dock_layout.addWidget(self.compose_assign_selected_button)

        self.compose_quick_assign_check = QCheckBox(i18n.tr("一覧クリックで自動セット"))
        self.compose_quick_assign_check.setStyleSheet(
            f"QCheckBox {{ color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; spacing: 4px; background: transparent; }}"
        )
        self.compose_quick_assign_check.setToolTip(
            i18n.tr("ONにすると、一覧のカードをクリックするだけで青枠のスロットへ順番にセットします")
        )
        dock_layout.addWidget(self.compose_quick_assign_check)

        utility_row = QHBoxLayout()
        utility_row.setContentsMargins(0, 0, 0, 0)
        utility_row.setSpacing(4)
        self.compose_random_visible_button = QPushButton(i18n.tr("ランダム割当"))
        self.compose_random_visible_button.setIcon(icon_random(text_gap=False))
        self.compose_random_visible_button.setIconSize(QSize(12, 12))
        self.compose_random_visible_button.setMinimumWidth(0)
        self.compose_random_visible_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.compose_random_visible_button.setStyleSheet(compose_compact_btn)
        self.compose_random_visible_button.setToolTip(
            i18n.tr("表示中の一覧から重複なしで全枠に割り当てます")
        )
        self.compose_random_visible_button.clicked.connect(self.randomize_compose_slots_from_visible)
        self.compose_add_girl_button = QPushButton(i18n.tr("+ 女性"))
        self.compose_add_girl_button.setStyleSheet(compose_compact_btn)
        self.compose_add_girl_button.clicked.connect(lambda: self.add_compose_slot("girl"))
        self.compose_add_man_button = QPushButton(i18n.tr("+ 男性"))
        self.compose_add_man_button.setStyleSheet(compose_compact_btn)
        self.compose_add_man_button.clicked.connect(lambda: self.add_compose_slot("man"))
        utility_row.addWidget(self.compose_random_visible_button, 2)
        utility_row.addWidget(self.compose_add_girl_button, 1)
        utility_row.addWidget(self.compose_add_man_button, 1)
        dock_layout.addLayout(utility_row)

        preview_heading = QLabel(i18n.tr("③ 合成プロンプト"))
        preview_heading.setStyleSheet(step_heading_style)
        dock_layout.addWidget(preview_heading)

        self.compose_preview_status_label = QLabel()
        self.compose_preview_status_label.setWordWrap(True)
        self.compose_preview_status_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; background: transparent; border: none;"
        )
        dock_layout.addWidget(self.compose_preview_status_label)

        self.compose_preview_edit = QPlainTextEdit()
        self.compose_preview_edit.setReadOnly(True)
        self.compose_preview_edit.setFixedHeight(72)
        self.compose_preview_edit.setMinimumWidth(0)
        self.compose_preview_edit.setStyleSheet(f"""
            QPlainTextEdit {{
                background: {theme.APP_BG};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE}px;
                padding: 3px 6px;
            }}
        """)
        dock_layout.addWidget(self.compose_preview_edit)

        compose_copy_row = QHBoxLayout()
        compose_copy_row.setContentsMargins(0, 0, 0, 0)
        compose_copy_row.setSpacing(4)
        self.compose_copy_with_lora_button = QPushButton(i18n.tr("合成プロンプトをコピー"))
        self.compose_copy_with_lora_button.setMinimumWidth(0)
        self.compose_copy_with_lora_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.compose_copy_with_lora_button.setStyleSheet(theme.button("primary", content_height=28, font_size=theme.SMALL_SIZE + 1))
        self.compose_copy_with_lora_button.clicked.connect(lambda: self.copy_composed_prompt(True))
        self.compose_copy_without_lora_button = QPushButton(i18n.tr("LoRAなしで合成コピー"))
        self.compose_copy_without_lora_button.setMinimumWidth(0)
        self.compose_copy_without_lora_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.compose_copy_without_lora_button.setStyleSheet(theme.button("secondary", content_height=28, font_size=theme.SMALL_SIZE + 1))
        self.compose_copy_without_lora_button.clicked.connect(lambda: self.copy_composed_prompt(False))
        compose_copy_row.addWidget(self.compose_copy_with_lora_button, 1)
        compose_copy_row.addWidget(self.compose_copy_without_lora_button, 1)
        dock_layout.addLayout(compose_copy_row)
        self.compose_send_to_comfyui_button = QPushButton(i18n.tr("ComfyUIへ送信"))
        self.compose_send_to_comfyui_button.setMinimumWidth(0)
        self.compose_send_to_comfyui_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.compose_send_to_comfyui_button.setStyleSheet(theme.button("secondary", content_height=28, font_size=theme.SMALL_SIZE + 1))
        self.compose_send_to_comfyui_button.setToolTip(i18n.tr("合成プロンプト（LoRAタグ含む）を ComfyUI へ送信して生成キューに追加"))
        self.compose_send_to_comfyui_button.clicked.connect(self.send_composed_to_comfyui)
        dock_layout.addWidget(self.compose_send_to_comfyui_button)

        self.compose_dock_divider = _make_detail_divider()
        self.compose_dock.hide()
        self.compose_dock_divider.hide()
        right_content_layout.addWidget(self.compose_dock)
        right_content_layout.addWidget(self.compose_dock_divider)

        preview_panel = QFrame()
        preview_panel.setObjectName("detailPreviewPanel")
        preview_panel.setMinimumWidth(0)
        preview_panel.setStyleSheet("QFrame#detailPreviewPanel { background: transparent; border: none; }")
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(6)

        self.thumbnail_label = ResponsivePixmapLabel("サムネイルなし")
        self.thumbnail_label.setAlignment(Qt.AlignCenter)
        self.thumbnail_label.clicked.connect(self._open_thumbnail_zoom)
        # 1280x800 でもコピー・元テキストへスムーズに届く縦サイズバランス
        self.thumbnail_label.setMinimumHeight(200)
        self.thumbnail_label.setMaximumHeight(320)
        self.thumbnail_label.setMinimumWidth(0)
        self.thumbnail_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.thumbnail_label.setStyleSheet(
            f"border: 1px solid {theme.BORDER}; border-radius: {theme.RADIUS_CARD}px;"
            f" background: {theme.APP_BG}; color: {theme.TEXT_SUBTLE};"
        )
        preview_layout.addWidget(self.thumbnail_label)
        preview_layout.addWidget(self.detail_title_label)
        preview_layout.addWidget(self.path_label)

        self.pin_pose_button = QPushButton(i18n.tr("このポーズでキャラ合成"))
        self.pin_pose_button.setMinimumWidth(0)
        self.pin_pose_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.pin_pose_button.setStyleSheet(accent_action_btn)
        self.pin_pose_button.setToolTip(i18n.tr("このカードを固定ポーズにして、中央一覧からキャラを割り当てます"))
        self.pin_pose_button.clicked.connect(self.pin_current_entry_for_compose)
        self.pin_pose_button.setEnabled(False)
        preview_layout.addWidget(self.pin_pose_button)

        lora_section_label = QLabel("LoRA")
        lora_section_label.setStyleSheet(theme.heading("margin-top: 4px;"))
        preview_layout.addWidget(lora_section_label)
        self.lora_list = QListWidget()
        self.lora_list.setProperty("i18n_skip_items", True)
        self._apply_lora_list_height(0)
        self.lora_list.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.lora_list.setMinimumWidth(0)
        self.lora_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lora_list.customContextMenuRequested.connect(self._show_lora_context_menu)
        preview_layout.addWidget(self.lora_list)
        right_content_layout.addWidget(preview_panel)
        right_content_layout.addWidget(_make_detail_divider())

        editor_panel = QFrame()
        editor_panel.setObjectName("detailEditorPanel")
        editor_panel.setMinimumWidth(0)
        editor_panel.setStyleSheet("QFrame#detailEditorPanel { background: transparent; border: none; }")
        editor_layout = QVBoxLayout(editor_panel)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(8)
        copy_buttons_row = QHBoxLayout()
        copy_buttons_row.setSpacing(theme.GAP_PAIR + 2)
        self.copy_all_with_lora_button = QPushButton("LoRAありでコピー")
        self.copy_all_with_lora_button.setToolTip("カード本文を <lora:...> タグ付きのままコピー")
        self.copy_all_with_lora_button.clicked.connect(lambda: self.copy_all_text(True))
        self.copy_all_without_lora_button = QPushButton("LoRAなしでコピー")
        self.copy_all_without_lora_button.setToolTip("<lora:...> タグだけ抜いてコピー（LoRAを削除しても安全）")
        self.copy_all_without_lora_button.clicked.connect(lambda: self.copy_all_text(False))
        self.copy_all_with_lora_button.setMinimumWidth(0)
        self.copy_all_without_lora_button.setMinimumWidth(0)
        self.copy_all_with_lora_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.copy_all_without_lora_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.copy_all_with_lora_button.setStyleSheet(theme.button("primary"))
        self.copy_all_without_lora_button.setStyleSheet(theme.button("secondary"))
        copy_buttons_row.addWidget(self.copy_all_with_lora_button)
        copy_buttons_row.addWidget(self.copy_all_without_lora_button)
        self.custom_tags_edit = TagEditorWidget()
        self.custom_tags_edit.setMinimumWidth(0)
        editor_layout.addWidget(self.custom_tags_edit)
        self.custom_tags_edit.hide()
        prompt_tags_heading = QLabel("プロンプトタグ")
        prompt_tags_heading.setStyleSheet(theme.heading())
        editor_layout.addWidget(prompt_tags_heading)
        self.prompt_tags_edit = TagEditorWidget()
        self.prompt_tags_edit.setMinimumWidth(0)
        self.prompt_tags_edit.tagsChanged.connect(self._sync_editor_from_prompt_tags)
        self.prompt_tags_edit.searchRequested.connect(self._search_by_tag)
        self.prompt_tags_edit.tagCopied.connect(lambda t: self.show_toast(f"コピー: {t}", 4000))
        editor_layout.addWidget(self.prompt_tags_edit)

        compact_combo_style = f"""
            QComboBox {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT};
                font-size: {theme.SMALL_SIZE + 1}px;
                padding: 0px 6px;
                min-height: 24px;
                max-height: 24px;
            }}
            QComboBox:hover {{ border-color: {theme.BORDER_STRONG}; }}
            QComboBox:focus {{ border-color: {theme.ACCENT}; }}
            QComboBox::drop-down {{ border: none; width: 18px; }}
            QComboBox QAbstractItemView {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.BORDER};
                color: {theme.TEXT};
                selection-background-color: {theme.SELECTED};
            }}
        """
        compact_btn_style = f"""
            QPushButton {{
                background: transparent;
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE + 1}px;
                padding: 0px;
                min-height: 22px;
                max-height: 22px;
            }}
            QPushButton:hover {{ background: {theme.GHOST_HOVER}; border-color: {theme.BORDER_STRONG}; color: {theme.TEXT}; }}
            QPushButton:pressed {{ background: {theme.GHOST_PRESSED}; }}
            QPushButton:disabled {{ color: {theme.BORDER_STRONG}; border-color: {theme.BORDER}; }}
        """
        compact_label_style = f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE + 1}px; background: transparent; border: none;"

        # コピー出力時アングル・表情変更パネル（元本文や .txt は一切変更しない）
        modifier_panel = QFrame()
        modifier_panel.setObjectName("detailModifierPanel")
        modifier_panel.setMinimumWidth(0)
        modifier_panel.setStyleSheet("QFrame#detailModifierPanel { background: transparent; border: none; }")
        modifier_layout = QVBoxLayout(modifier_panel)
        modifier_layout.setContentsMargins(0, 0, 0, 0)
        modifier_layout.setSpacing(4)

        def _make_modifier_row(label_text: str, presets, on_random, on_reset):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            lbl = QLabel(label_text)
            lbl.setFixedWidth(48)
            lbl.setStyleSheet(compact_label_style)
            combo = NoWheelComboBox()
            combo.setMinimumWidth(0)
            combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            combo.setStyleSheet(compact_combo_style)
            for preset in presets:
                combo.addItem(preset.label, preset.key)
            combo.currentIndexChanged.connect(self._on_modifier_changed)
            rand_btn = QPushButton()
            rand_btn.setIcon(icon_random(text_gap=False))
            rand_btn.setIconSize(QSize(14, 14))
            rand_btn.setFixedSize(24, 24)
            rand_btn.setToolTip("ランダムに選択")
            rand_btn.setStyleSheet(compact_btn_style)
            rand_btn.clicked.connect(on_random)
            reset_btn = QPushButton("↺")
            reset_btn.setFixedSize(24, 24)
            reset_btn.setToolTip("元のままに戻す")
            reset_btn.setEnabled(False)
            reset_btn.setStyleSheet(compact_btn_style)
            reset_btn.clicked.connect(on_reset)
            row.addWidget(lbl)
            row.addWidget(combo, 1)
            row.addWidget(rand_btn)
            row.addWidget(reset_btn)
            return row, combo, rand_btn, reset_btn

        angle_row, self.angle_combo, self.angle_random_button, self.angle_reset_button = _make_modifier_row(
            "アングル", ANGLE_PRESETS, self._randomize_angle, self._reset_angle
        )
        expr_row, self.expression_combo, self.expression_random_button, self.expression_reset_button = _make_modifier_row(
            "表情", EXPRESSION_PRESETS, self._randomize_expression, self._reset_expression
        )
        modifier_layout.addLayout(angle_row)
        modifier_layout.addLayout(expr_row)

        self.modifier_preview_container = QWidget()
        self.modifier_preview_container.setMinimumWidth(0)
        preview_box_layout = QVBoxLayout(self.modifier_preview_container)
        preview_box_layout.setContentsMargins(0, 2, 0, 0)
        preview_box_layout.setSpacing(2)
        self.modifier_status_label = QLabel()
        self.modifier_status_label.setWordWrap(True)
        self.modifier_status_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; background: transparent;")
        self.modifier_warning_label = QLabel()
        self.modifier_warning_label.setWordWrap(True)
        self.modifier_warning_label.setStyleSheet(f"color: {theme.WARNING}; font-size: {theme.SMALL_SIZE}px; background: transparent;")
        self.modifier_preview_edit = QPlainTextEdit()
        self.modifier_preview_edit.setReadOnly(True)
        self.modifier_preview_edit.setFixedHeight(64)
        self.modifier_preview_edit.setMinimumWidth(0)
        self.modifier_preview_edit.setStyleSheet(f"""
            QPlainTextEdit {{
                background: {theme.APP_BG};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CONTROL}px;
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE}px;
                padding: 3px 6px;
            }}
        """)
        preview_box_layout.addWidget(self.modifier_status_label)
        preview_box_layout.addWidget(self.modifier_warning_label)
        preview_box_layout.addWidget(self.modifier_preview_edit)
        self.modifier_preview_container.hide()
        modifier_layout.addWidget(self.modifier_preview_container)

        editor_layout.addWidget(modifier_panel)
        editor_layout.addLayout(copy_buttons_row)
        self.send_to_comfyui_button = QPushButton(i18n.tr("ComfyUIへ送信"))
        self.send_to_comfyui_button.setMinimumWidth(0)
        self.send_to_comfyui_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.send_to_comfyui_button.setStyleSheet(theme.button("secondary"))
        self.send_to_comfyui_button.setToolTip(i18n.tr("選択中のカード（LoRAタグ含む）を ComfyUI へ送信して生成キューに追加"))
        self.send_to_comfyui_button.clicked.connect(self.send_current_to_comfyui)
        editor_layout.addWidget(self.send_to_comfyui_button)
        right_content_layout.addWidget(editor_panel)
        right_content_layout.addWidget(_make_detail_divider())

        text_panel = QFrame()
        text_panel.setObjectName("detailTextPanel")
        text_panel.setMinimumWidth(0)
        text_panel.setStyleSheet("QFrame#detailTextPanel { background: transparent; border: none; }")
        text_layout = QVBoxLayout(text_panel)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(6)
        editor_header_row = QHBoxLayout()
        editor_header_row.setContentsMargins(0, 0, 0, 0)
        editor_header_row.setSpacing(theme.GAP_PAIR)
        raw_text_heading = QLabel("元テキスト")
        raw_text_heading.setStyleSheet(theme.heading())
        editor_header_row.addWidget(raw_text_heading)
        editor_header_row.addStretch(1)
        self.delete_tags_button = QPushButton("削除")
        self.delete_tags_button.setStyleSheet(theme.danger_button(content_height=26))
        self.delete_tags_button.setEnabled(False)
        self.delete_tags_button.clicked.connect(self._delete_selected_tags)
        self.delete_tags_button.hide()
        editor_header_row.addWidget(self.delete_tags_button)
        self.edit_button = QPushButton("編集")
        self.edit_button.setStyleSheet(theme.button("secondary", content_height=26))
        self.edit_button.clicked.connect(self.toggle_edit_mode)
        editor_header_row.addWidget(self.edit_button)
        text_layout.addLayout(editor_header_row)
        self.editor = QTextEdit()
        self.editor.setMinimumHeight(88)
        self.editor.setMinimumWidth(0)
        self.editor.setReadOnly(True)
        self.editor.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.editor.textChanged.connect(self._sync_tags_from_editor)
        text_layout.addWidget(self.editor, 1)
        right_content_layout.addWidget(text_panel, 1)
        self.splitter.addWidget(self.right_panel)

        self.splitter.setSizes(self._normalized_splitter_sizes(self.settings.splitter_sizes))
        self.splitter.setCollapsible(0, True)
        self.splitter.setCollapsible(1, False)
        self.splitter.setCollapsible(2, True)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.last_splitter_sizes = self.splitter.sizes()
        self.splitter.splitterMoved.connect(self._remember_splitter_sizes)
        self._apply_uniform_control_height()
        self._apply_top_controls_compact_height()
        self._refresh_path_label()
        self._update_panel_toggle_buttons()
        self._on_modifier_changed()
        self._update_copy_buttons_state()

        # コンテキストメニューを日本語化
        _setup_japanese_context_menu(self.search_edit)
        _setup_japanese_context_menu(self.editor)

        self.setCentralWidget(root)
        status_bar = QStatusBar()
        # 仕様⑤: 左=件数などの情報、右=サムネイルサイズのズーム、高さは抑えて常設バーにする
        status_bar.setStyleSheet(f"""
            QStatusBar {{
                background: {theme.PANEL_SIDE};
                border-top: 1px solid {theme.BORDER};
                color: {theme.TEXT_MUTED};
                font-size: {theme.SMALL_SIZE + 1}px;
            }}
            QStatusBar::item {{ border: none; }}
            QStatusBar QLabel {{ color: {theme.TEXT_MUTED}; background: transparent; }}
        """)
        status_bar.setFixedHeight(theme.SPACE + theme.CHIP_HEIGHT)
        self.setStatusBar(status_bar)
        # 一時メッセージ（保存しました等）が消えた直後に件数・LOST状態表示を自動復帰する
        status_bar.messageChanged.connect(self._on_status_message_changed)
        # 参照デザインどおり、サムネイルサイズの操作は下部ステータスバー右に常設する
        status_bar.addPermanentWidget(self.size_group)

        self.card_view.selectionModel().currentChanged.connect(self._on_card_selection_changed)
        self.card_view.selectionModel().selectionChanged.connect(self._update_selection_count)
        self._update_view_sizes()
        self.statusBar().showMessage(i18n.tr("起動準備完了"), 2000)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._startup_load_requested:
            self._startup_load_requested = True
            QTimer.singleShot(150, self.load_cached_entries)
            QTimer.singleShot(500, lambda: self._api_monitor.start())

    def _create_actions(self) -> None:
        menubar = self.menuBar()
        menubar.setNativeMenuBar(False)

        def add_action(label: str, callback, shortcut: str | None = None) -> QAction:
            action = QAction(label, self)
            if callback is not None:
                action.triggered.connect(callback)
            if shortcut:
                action.setShortcut(shortcut)
            return action

        # File menu
        self.action_new_wildcard = add_action("ワイルドカード新規作成", self.create_wildcard, "Ctrl+N")
        self.action_rescan = add_action("ライブラリを再読込", self.rescan_library, "F5")
        self.action_settings = add_action("設定", self.open_settings, "Ctrl+,")
        self.action_exit = add_action("終了", self.close, "Ctrl+Q")

        # Edit menu
        self.action_edit = add_action("編集モード", self.toggle_edit_mode, "Ctrl+E")
        self.action_copy_with_lora = add_action("LoRAありでコピー", lambda: self.copy_all_text(True), "Ctrl+C")
        self.action_copy_with_lora.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.card_view.addAction(self.action_copy_with_lora)
        self.action_copy_without_lora = add_action("LoRAなしでコピー", lambda: self.copy_all_text(False), "Ctrl+Shift+C")
        self.action_delete_card = add_action("カードを削除", self._delete_selected_cards, "Delete")
        self.action_delete_card.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.card_view.addAction(self.action_delete_card)

        # View menu
        self.action_zoom_in = add_action("サムネイルを大きく", lambda: self._step_thumbnail_size(THUMBNAIL_SIZE_STEP), "Ctrl+=")
        self.action_zoom_out = add_action("サムネイルを小さく", lambda: self._step_thumbnail_size(-THUMBNAIL_SIZE_STEP), "Ctrl+-")
        self.action_toggle_left_panel = add_action("左パネルを表示/非表示", self.toggle_left_panel, "Ctrl+1")
        self.action_toggle_right_panel = add_action("右パネルを表示/非表示", self.toggle_right_panel, "Ctrl+2")
        self.action_toggle_folder_tree = add_action("フォルダツリーを表示/非表示", self._toggle_folder_tree_visibility, "Ctrl+3")
        self.action_show_all_cards = add_action("すべてのカードを表示", None, "Ctrl+0")
        self.action_show_all_cards.setCheckable(True)
        self.action_show_all_cards.triggered.connect(lambda _checked=False: self._set_lost_view_mode("all"))
        self.action_hide_lost_cards = add_action("LOSTカードを非表示", None, "Ctrl+4")
        self.action_hide_lost_cards.setCheckable(True)
        self.action_hide_lost_cards.setChecked(bool(self.settings.hide_lost_cards))
        self.action_hide_lost_cards.triggered.connect(self._toggle_hide_lost_cards)
        self.action_show_lost_only = add_action("LOSTカードだけを表示", None, "Ctrl+5")
        self.action_show_lost_only.setCheckable(True)
        self.action_show_lost_only.setChecked(False)
        self.action_show_lost_only.triggered.connect(self._toggle_show_lost_only)
        self._sync_lost_view_controls()
        self.action_replace_lost_lora = add_action("LOST参照LoRA名を置換...", self._replace_lost_lora_name)

        # Sort actions (used in Sort menu with QActionGroup)
        self.action_sort_key_name = add_action("ファイル名", lambda: self._set_sort_key("name"))
        self.action_sort_key_size = add_action("サイズ", lambda: self._set_sort_key("size"))
        self.action_sort_key_created = add_action("作成日順", lambda: self._set_sort_key("created"))
        self.action_sort_key_updated = add_action("更新日順", lambda: self._set_sort_key("updated"))
        self.action_sort_key_path = add_action("パス順", lambda: self._set_sort_key("path"))
        self.action_sort_key_folder = add_action("フォルダ順", lambda: self._set_sort_key("folder"))
        self.action_sort_order_asc = add_action("昇順", lambda: self._set_sort_order("asc"))
        self.action_sort_order_desc = add_action("降順", lambda: self._set_sort_order("desc"))

        for act in (
            self.action_sort_key_name, self.action_sort_key_size,
            self.action_sort_key_created, self.action_sort_key_updated,
            self.action_sort_key_path, self.action_sort_key_folder,
            self.action_sort_order_asc, self.action_sort_order_desc,
        ):
            act.setCheckable(True)

        self._sort_key_group = QActionGroup(self)
        self._sort_key_group.setExclusive(True)
        self._sort_key_group.addAction(self.action_sort_key_name)
        self._sort_key_group.addAction(self.action_sort_key_size)
        self._sort_key_group.addAction(self.action_sort_key_created)
        self._sort_key_group.addAction(self.action_sort_key_updated)
        self._sort_key_group.addAction(self.action_sort_key_path)
        self._sort_key_group.addAction(self.action_sort_key_folder)

        self._sort_order_group = QActionGroup(self)
        self._sort_order_group.setExclusive(True)
        self._sort_order_group.addAction(self.action_sort_order_asc)
        self._sort_order_group.addAction(self.action_sort_order_desc)

        self._update_sort_checkmarks()

        # Tools menu
        self.action_thumbnail_generate = add_action("サムネイルを生成", self.open_thumbnail_generation_dialog, "Ctrl+G")
        self.action_thumbnail_assign = add_action("サムネイルに画像を指定...", self.assign_thumbnail_from_current)
        self.action_thumbnail_add = add_action("サムネイルに画像を追加...", self.add_thumbnail_from_current)
        self.action_thumbnail_delete = add_action("表示中のサムネイルを削除...", self.delete_current_thumbnail)
        self.action_thumbnail_restore = add_action("前回のサムネイルに戻す...", self.restore_thumbnail_from_current)
        self.action_thumbnail_missing = add_action("不足サムネイルを一括生成", self.generate_missing_thumbnails)
        self.action_thumbnail_resume = add_action("サムネイル生成を再開", self.resume_thumbnail_generation)
        self.action_thumbnail_resume.setEnabled(False)
        self.action_thumbnail_batch_cancel = add_action("サムネイル生成を中断", self._cancel_thumbnail_batch_action)
        self.action_thumbnail_batch_cancel.setEnabled(False)
        self.action_random_generation = add_action("ランダム生成", lambda: self.open_random_generation(), "Ctrl+R")
        self.action_integrity_report = add_action("孤児ファイル・整合性レポート", self._show_integrity_report)
        self.action_import = add_action("ワイルドカードを取り込み", lambda: self.run_import("copy"), "Ctrl+I")

        # Help menu
        self.action_about = add_action("このアプリについて", self._show_about)
        self.action_help_shortcuts = add_action("キーボードショートカット", self._show_shortcuts_help, "F1")

        # Build menus
        file_menu = menubar.addMenu("ファイル(F)")
        file_menu.addAction(self.action_rescan)
        file_menu.addSeparator()
        file_menu.addAction(self.action_import)
        file_menu.addSeparator()
        file_menu.addAction(self.action_exit)

        edit_menu = menubar.addMenu("編集(E)")
        edit_menu.addAction(self.action_edit)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_copy_with_lora)
        edit_menu.addAction(self.action_copy_without_lora)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_delete_card)

        view_menu = menubar.addMenu("表示(V)")
        view_menu.addAction(self.action_zoom_in)
        view_menu.addAction(self.action_zoom_out)
        view_menu.addSeparator()
        view_menu.addAction(self.action_toggle_left_panel)
        view_menu.addAction(self.action_toggle_right_panel)
        view_menu.addAction(self.action_toggle_folder_tree)
        view_menu.addSeparator()
        view_menu.addAction(self.action_show_all_cards)
        view_menu.addAction(self.action_hide_lost_cards)
        view_menu.addAction(self.action_show_lost_only)
        view_menu.addAction(self.action_replace_lost_lora)

        sort_menu = menubar.addMenu("並び替え(S)")
        sort_menu.addAction(self.action_sort_key_name)
        sort_menu.addAction(self.action_sort_key_size)
        sort_menu.addAction(self.action_sort_key_created)
        sort_menu.addAction(self.action_sort_key_updated)
        sort_menu.addAction(self.action_sort_key_path)
        sort_menu.addAction(self.action_sort_key_folder)
        sort_menu.addSeparator()
        sort_menu.addAction(self.action_sort_order_asc)
        sort_menu.addAction(self.action_sort_order_desc)

        tools_menu = menubar.addMenu("ツール(T)")
        tools_menu.addAction(self.action_new_wildcard)
        tools_menu.addSeparator()
        tools_menu.addAction(self.action_thumbnail_generate)
        tools_menu.addAction(self.action_thumbnail_assign)
        tools_menu.addAction(self.action_thumbnail_add)
        tools_menu.addAction(self.action_thumbnail_delete)
        tools_menu.addAction(self.action_thumbnail_restore)
        tools_menu.addAction(self.action_thumbnail_missing)
        tools_menu.addAction(self.action_thumbnail_resume)
        tools_menu.addAction(self.action_thumbnail_batch_cancel)
        tools_menu.addSeparator()
        tools_menu.addAction(self.action_random_generation)
        tools_menu.addSeparator()
        tools_menu.addAction(self.action_integrity_report)

        settings_menu = menubar.addMenu("設定")
        settings_menu.addAction(self.action_settings)
        settings_menu.addSeparator()
        self.action_settings_common = add_action("共通設定", lambda: self.open_settings(0))
        self.action_settings_management = add_action("ワイルドカード管理設定", lambda: self.open_settings(1))
        self.action_settings_thumbnail = add_action("サムネイル設定", lambda: self.open_settings(2))
        self.action_settings_random = add_action("ランダム生成の初期値", lambda: self.open_settings(3))
        settings_menu.addAction(self.action_settings_common)
        settings_menu.addAction(self.action_settings_management)
        settings_menu.addAction(self.action_settings_thumbnail)
        settings_menu.addAction(self.action_settings_random)

        help_menu = menubar.addMenu("ヘルプ(H)")
        help_menu.addAction(self.action_help_shortcuts)
        help_menu.addAction(self.action_about)

    def _show_about(self) -> None:
        self._show_info(
            "Wildcard Deck",
            "Wildcard Deck\n\nランダム生成と wildcard 管理用の GUI です。",
        )

    def _show_shortcuts_help(self) -> None:
        shortcuts = """
        <b>キーボードショートカット</b><br><br>
        <b>ファイル</b><br>
        Ctrl+N - ワイルドカード新規作成<br>
        F5 - ライブラリを再読込<br>
        Ctrl+I - ワイルドカードを取り込み<br>
        Ctrl+, - 設定<br>
        Ctrl+Q - 終了<br><br>
        <b>編集</b><br>
        Ctrl+E - 編集モード<br>
        Ctrl+C - LoRAありでコピー<br>
        Ctrl+Shift+C - LoRAなしでコピー<br>
        Del - カードを削除<br><br>
        <b>表示</b><br>
        Ctrl+= - サムネイルを大きく<br>
        Ctrl+- - サムネイルを小さく<br>
        Ctrl+1 - 左パネルを表示/非表示<br>
        Ctrl+2 - 右パネルを表示/非表示<br>
        Ctrl+3 - フォルダツリーを表示/非表示<br>
        Ctrl+0 - すべてのカードを表示<br>
        Ctrl+4 - LOSTカードを非表示<br>
        Ctrl+5 - LOSTカードだけを表示<br><br>
        <b>ツール</b><br>
        Ctrl+G - サムネイルを生成<br>
        Ctrl+R - ランダム生成<br><br>
        <b>メニュー</b><br>
        ファイル - 新規作成・取り込み<br>
        編集 - 編集モード・コピー<br>
        表示 - サムネイル・パネル表示<br>
        並び替え - ソート条件・順序<br>
        設定 - アプリ設定
        """
        self._show_info("キーボードショートカット", shortcuts)

    def _toggle_folder_tree_visibility(self) -> None:
        self._switch_to_folder_tab()

    def _current_lost_view_mode(self) -> str:
        if getattr(self, "_show_lost_only", False):
            return "only"
        if getattr(self.settings, "hide_lost_cards", False):
            return "hide"
        return "all"

    def _sync_lost_view_controls(self) -> None:
        """メニュー3項目（すべて / 非表示 / のみ）のチェック状態を同期する。"""
        mode = self._current_lost_view_mode()
        for attr, target in (
            ("action_show_all_cards", "all"),
            ("action_hide_lost_cards", "hide"),
            ("action_show_lost_only", "only"),
        ):
            action = getattr(self, attr, None)
            if action is not None:
                with QSignalBlocker(action):
                    action.setChecked(mode == target)

    def _set_lost_view_mode(self, mode: str) -> None:
        if mode == "hide":
            self._toggle_hide_lost_cards(True)
        elif mode == "only":
            self._toggle_show_lost_only(True)
        else:
            was_hide = bool(self.settings.hide_lost_cards)
            was_only = bool(getattr(self, "_show_lost_only", False))
            self.settings.hide_lost_cards = False
            self._show_lost_only = False
            self._sync_lost_view_controls()
            if was_hide or was_only:
                self._refresh_folder_counts_in_place()
                self.schedule_apply_filters()
                self.show_toast(i18n.tr("すべてのカードを表示します"))

    def _entry_is_lost(self, entry: WildcardEntry) -> bool:
        """C3: カードがLOST参照を持つか（表示フィルタ共通の述語）。"""
        return bool(entry_lost_loras(entry.lora_names, self._lost_lora_names))

    def _toggle_show_lost_only(self, checked: bool) -> None:
        if checked and self.current_entry is not None and not self._confirm_discard_or_save_if_needed():
            self._sync_lost_view_controls()
            return
        self._show_lost_only = bool(checked)
        if checked and self.settings.hide_lost_cards:
            # C3: 非表示と排他。設定側もOFFへ戻す（次回起動時の食い違いを防ぐ）
            self.settings.hide_lost_cards = False
        self._sync_lost_view_controls()
        self._refresh_folder_counts_in_place()
        self.schedule_apply_filters()
        if checked:
            if getattr(self, "_lora_lost_scan_running", False):
                self.show_toast("LOSTカードだけを表示します（件数未確定）")
            else:
                count = sum(self._entry_is_lost(entry) for entry in self.entries)
                self.show_toast(f"LOSTカード{count}件だけを表示します")
        else:
            self.show_toast("LOSTカードだけの表示を解除しました")

    def _lost_lora_display_names(self) -> list[str]:
        """C3: 現在LOSTな参照名を元の表記のまま重複なく集める。"""
        names: list[str] = []
        for entry in self.entries:
            for name in entry_lost_loras(entry.lora_names, self._lost_lora_names):
                if name not in names:
                    names.append(name)
        return sorted(names)

    def _execute_lora_name_replacement(self, old_name: str, new_name: str) -> dict:
        """C3: LoRA名の一括置換本体（ドライラン確認→カード毎に再読込して置換）。

        全体ロールバックはしない。成功／失敗／スキップを集計して報告する。
        """
        title = "LOST参照LoRA名の置換"
        result: dict = {"status": "skipped", "replaced_cards": 0, "replacements": 0, "failed": [], "skipped": []}
        try:
            cleaned_new = validate_lora_replacement_name(new_name)
        except ValueError as exc:
            self._show_error(title, str(exc))
            result["status"] = "invalid"
            return result
        old_key = lora_name_key(old_name)
        if not old_key or old_key == lora_name_key(cleaned_new):
            self._show_info(title, "置換対象と置換後のLoRA名が同じです。")
            result["status"] = "invalid"
            return result
        index = self._refresh_lora_weight_index()
        if not index:
            self._show_info(title, "LoRAフォルダが未設定か重みが見つからないため、判定不能として置換しません。")
            result["status"] = "unavailable"
            return result
        new_present = self._lora_name_present(lora_name_key(cleaned_new), index)

        plan: list[tuple[WildcardEntry, str, int]] = []
        for entry in list(self.entries):
            if not any(lora_name_key(name) == old_key for name in (entry.lora_names or [])):
                continue
            try:
                content = self.repo.load_entry_content(Path(entry.abs_path))
            except Exception as exc:
                result["failed"].append(f"{entry.rel_path}: {exc}")
                continue
            _new_content, replaced = replace_lora_name(content, old_name, cleaned_new)
            if replaced:
                plan.append((entry, content, replaced))
        if not plan:
            self._show_info(title, "置換対象のカードがありませんでした。")
            result["status"] = "no_target"
            return result

        total_replacements = sum(replaced for _entry, _content, replaced in plan)
        lines = [
            f"{entry.rel_path}: <lora:{old_name}> → <lora:{cleaned_new}> (×{replaced})"
            for entry, _content, replaced in plan[:20]
        ]
        text = (
            f"<lora:{old_name}> を <lora:{cleaned_new}> へ置換します。\n"
            f"対象カード {len(plan)} 件 / 置換 {total_replacements} 件\n"
            "変更予定（先頭20件）:\n" + "\n".join(lines)
        )
        if len(plan) > len(lines):
            text += f"\n... 他 {len(plan) - len(lines)} 件"
        if not new_present:
            text += "\n※置換後のLoRAは重み索引にありません。このまま置換するとLOSTのままになります。"
        if result["failed"]:
            text += f"\n※読込に失敗したカード {len(result['failed'])} 件は対象外です。"
        if self._ask_yes_no(title, text, default_button=QMessageBox.No) != QMessageBox.Yes:
            self.statusBar().showMessage("LoRA名の置換をキャンセルしました", 4000)
            result["status"] = "cancelled"
            return result

        updated_by_path: dict[str, WildcardEntry] = {}
        for entry, _planned_content, planned_count in plan:
            try:
                current_content = self.repo.load_entry_content(Path(entry.abs_path))
                new_content, replaced_now = replace_lora_name(current_content, old_name, cleaned_new)
                if replaced_now != planned_count:
                    result["skipped"].append(entry.rel_path)
                    continue
                updated = self.repo.save_entry(
                    self.settings, entry, new_content, list(entry.custom_tags or [])
                )
                updated_by_path[entry.abs_path] = updated
                self._content_load_cache.pop(entry.abs_path, None)
                result["replaced_cards"] += 1
                result["replacements"] += replaced_now
            except Exception as exc:
                result["failed"].append(f"{entry.rel_path}: {exc}")

        if updated_by_path:
            self.entries = [
                updated_by_path.get(entry.abs_path, entry) for entry in self.entries
            ]
            if self.current_entry is not None and self.current_entry.abs_path in updated_by_path:
                self.current_entry = updated_by_path[self.current_entry.abs_path]
                if not (self.is_edit_mode and self.editor.document().isModified()):
                    self._show_entry(self.current_entry)
            self._rebuild_entry_indexes()
            checked_loras = {
                str(item.data(Qt.UserRole))
                for i in range(self.lora_cloud.count())
                if (item := self.lora_cloud.item(i)) is not None and item.checkState() == Qt.Checked
            }
            self._refresh_lora_weight_index()
            self._populate_lora_cloud()
            for i in range(self.lora_cloud.count()):
                item = self.lora_cloud.item(i)
                if item is not None and str(item.data(Qt.UserRole) or "") in checked_loras:
                    item.setCheckState(Qt.Checked)
            self._refresh_folder_counts_in_place()
            self.apply_filters()
        result["status"] = "done"
        message = (
            f"LoRA名の置換が完了しました: カード {result['replaced_cards']} 件 / "
            f"置換 {result['replacements']} 件"
        )
        if result["failed"]:
            message += f" / 失敗 {len(result['failed'])} 件"
        if result["skipped"]:
            message += f" / スキップ {len(result['skipped'])} 件"
        self.statusBar().showMessage(message, 8000)
        if result["failed"]:
            self._show_error(title, "置換に失敗したカード:\n" + "\n".join(result["failed"][:20]))
        return result

    def _replace_lost_lora_name(self) -> None:
        """C3: LOST参照LoRA名の一括置換（旧名選択→新名入力→ドライラン確認→実行）。"""
        title = "LOST参照LoRA名の置換"
        if self.current_entry is not None and not self._confirm_discard_or_save_if_needed():
            return
        candidates = self._lost_lora_display_names()
        if not candidates:
            self._show_info(title, "現在LOSTとして判定されている参照はありません。")
            return
        old_name, ok = QInputDialog.getItem(
            self, title, "置換するLoRA名:", candidates, 0, False
        )
        if not ok or not old_name:
            return
        new_name, ok = QInputDialog.getText(self, title, "置換後のLoRA名:", QLineEdit.Normal, "")
        if not ok:
            return
        self._execute_lora_name_replacement(old_name, new_name)

    def _toggle_hide_lost_cards(self, checked: bool) -> None:
        if checked and self.current_entry is not None and not self._confirm_discard_or_save_if_needed():
            self._sync_lost_view_controls()
            return
        if checked and getattr(self, "_show_lost_only", False):
            # C3: LOSTだけ表示とは排他
            self._show_lost_only = False
        self.settings.hide_lost_cards = bool(checked)
        self._sync_lost_view_controls()
        self._refresh_folder_counts_in_place()
        self.schedule_apply_filters()
        if checked:
            if getattr(self, "_lora_lost_scan_running", False):
                self.show_toast(i18n.tr("LOSTカードの非表示を有効にしました（件数未確定）"))
            else:
                count = sum(bool(entry_lost_loras(e.lora_names, self._lost_lora_names)) for e in self.entries)
                self.show_toast(i18n.tr("LOSTカード{count}件を非表示にしました").format(count=count))
        else:
            self.show_toast(i18n.tr("LOSTカードを表示に戻しました"))

    def _refresh_folder_counts_in_place(self) -> None:
        self._folder_counts = self._build_folder_counts()
        def visit(item: QTreeWidgetItem) -> None:
            self._set_folder_item_count(item)
            for index in range(item.childCount()):
                visit(item.child(index))
        for index in range(self.folder_tree.topLevelItemCount()):
            visit(self.folder_tree.topLevelItem(index))

    def _switch_to_folder_tab(self) -> None:
        # isVisible() だとウィンドウ表示前は常にFalseで「閉じる」が効かない。
        # isHidden()（明示的なhideフラグ）で反転させる。
        self.folder_tree_container.setVisible(self.folder_tree_container.isHidden())
        self._update_panel_toggle_buttons()

    def _switch_to_lora_tab(self) -> None:
        self.lora_container.setVisible(self.lora_container.isHidden())
        self._update_panel_toggle_buttons()

    def _invalidate_entry_stat_cache(self, abs_path: str | None = None) -> None:
        if abs_path is None:
            self._entry_stat_cache.clear()
            self._scandir_cached_dirs.clear()
        else:
            self._entry_stat_cache.pop(abs_path, None)

    def _get_entry_stat(self, abs_path: str) -> tuple[int, float, float]:
        """``(size, ctime, mtime)`` を親フォルダ一括 scandir キャッシュ経由で返す。

        Google Drive 上で 1 ファイルずつ ``Path.stat()`` すると 1,800 件で約 1.1 秒かかるが、
        ``os.scandir`` なら 1 フォルダ 0.03 秒で取得でき、2 回目以降はメモリ参照のみ。
        """
        cached = self._entry_stat_cache.get(abs_path)
        if cached is not None:
            return cached
        norm_key = os.path.normcase(os.path.normpath(abs_path))
        cached = self._entry_stat_cache.get(norm_key)
        if cached is not None:
            return cached
        parent = os.path.dirname(abs_path)
        parent_key = os.path.normcase(os.path.normpath(parent))
        if parent and parent_key not in self._scandir_cached_dirs:
            self._scandir_cached_dirs.add(parent_key)
            try:
                with os.scandir(parent) as it:
                    for dir_entry in it:
                        try:
                            if not dir_entry.name.lower().endswith(".txt"):
                                continue
                            st = dir_entry.stat(follow_symlinks=False)
                            val = (st.st_size, st.st_ctime, st.st_mtime)
                            self._entry_stat_cache[dir_entry.path] = val
                            self._entry_stat_cache[os.path.normcase(os.path.normpath(dir_entry.path))] = val
                        except OSError:
                            continue
            except OSError:
                pass
            cached = self._entry_stat_cache.get(abs_path) or self._entry_stat_cache.get(norm_key)
            if cached is not None:
                return cached
        try:
            st = os.stat(abs_path)
            val = (st.st_size, st.st_ctime, st.st_mtime)
        except OSError:
            val = (0, 0.0, 0.0)
        self._entry_stat_cache[abs_path] = val
        self._entry_stat_cache[norm_key] = val
        return val

    def _sort_entries(self, entries: list[WildcardEntry]) -> list[WildcardEntry]:
        sort_key = getattr(self.settings, "sort_key", "name")
        sort_order = getattr(self.settings, "sort_order", "asc")
        reverse = sort_order == "desc"

        if sort_key == "size":
            def sort_func(entry: WildcardEntry) -> tuple:
                return (self._get_entry_stat(entry.abs_path)[0],)
        elif sort_key == "created":
            def sort_func(entry: WildcardEntry) -> tuple:
                return (self._get_entry_stat(entry.abs_path)[1],)
        elif sort_key == "updated":
            def sort_func(entry: WildcardEntry) -> tuple:
                return (self._get_entry_stat(entry.abs_path)[2],)
        elif sort_key == "path":
            def sort_func(entry: WildcardEntry) -> tuple:
                return (natural_sort_key(entry.rel_path),)
        elif sort_key == "folder":
            def sort_func(entry: WildcardEntry) -> tuple:
                return (natural_sort_key(entry.folder), natural_sort_key(entry.name))
        else:
            def sort_func(entry: WildcardEntry) -> tuple:
                return (natural_sort_key(entry.name),)

        return sorted(entries, key=sort_func, reverse=reverse)

    def _set_sort_key(self, key: str) -> None:
        self.settings.sort_key = key
        self._update_sort_checkmarks()
        self.apply_filters()

    def _set_sort_order(self, order: str) -> None:
        self.settings.sort_order = order
        self._update_sort_checkmarks()
        self.apply_filters()

    def _update_sort_checkmarks(self) -> None:
        sort_key = getattr(self.settings, "sort_key", "name")
        sort_order = getattr(self.settings, "sort_order", "asc")

        self.action_sort_key_name.setChecked(sort_key == "name")
        self.action_sort_key_size.setChecked(sort_key == "size")
        self.action_sort_key_created.setChecked(sort_key == "created")
        self.action_sort_key_updated.setChecked(sort_key == "updated")
        self.action_sort_key_path.setChecked(sort_key == "path")
        self.action_sort_key_folder.setChecked(sort_key == "folder")

        self.action_sort_order_asc.setChecked(sort_order == "asc")
        self.action_sort_order_desc.setChecked(sort_order == "desc")

    def _set_thumbnail_size(self, value: int) -> None:
        clamped = max(THUMBNAIL_SIZE_MIN, min(THUMBNAIL_SIZE_MAX, int(value)))
        if self.settings.thumbnail_size == clamped:
            self._update_thumbnail_size_display(clamped)
            return
        self.settings.thumbnail_size = clamped
        self._update_thumbnail_size_display(clamped)
        self.list_model.set_thumbnail_size(clamped)
        self._update_view_sizes()

    def _step_thumbnail_size(self, delta: int) -> None:
        self._set_thumbnail_size(self.settings.thumbnail_size + delta)

    def _update_thumbnail_size_display(self, value: int) -> None:
        self.thumbnail_size_display.setText(f"{value} px")
        # キーボード/設定からの変更もスライダーに反映する（valueChangedのループは防止）
        slider = getattr(self, "thumbnail_size_slider", None)
        if slider is not None and slider.value() != value:
            with QSignalBlocker(slider):
                slider.setValue(value)

    def _on_thumbnail_size_slid(self, value: int) -> None:
        """ドラッグ中は数値表示だけ動かし、止まってからカード再レイアウトを適用する。
        毎シグナル適用だと全サムネイルの読み直しが入って重くなる。
        値は THUMBNAIL_SIZE_STEP 刻みに寄せる（PySide6 の QSlider に setSnapToTicks は無い）。"""
        steps = round((value - THUMBNAIL_SIZE_MIN) / THUMBNAIL_SIZE_STEP)
        snapped = max(THUMBNAIL_SIZE_MIN, min(THUMBNAIL_SIZE_MAX, THUMBNAIL_SIZE_MIN + steps * THUMBNAIL_SIZE_STEP))
        if snapped != value:
            with QSignalBlocker(self.thumbnail_size_slider):
                self.thumbnail_size_slider.setValue(snapped)
        self.thumbnail_size_display.setText(f"{snapped} px")
        self._size_apply_timer.start()

    def _apply_uniform_control_height(self, height: int = UI_CONTROL_HEIGHT) -> None:
        widgets = [
            self.search_edit,
        ]
        for widget in widgets:
            widget.setFixedHeight(height)

        button_widgets = [
            self.copy_all_with_lora_button,
            self.copy_all_without_lora_button,
        ]
        for widget in button_widgets:
            # app_style の既定ボタンは content 34px + border 2px = 外側36px。
            # styleSheet の max-height が setFixedHeight より優先されるので同じ値に揃える。
            widget.setFixedHeight(theme.BUTTON_HEIGHT)

    def _apply_top_controls_compact_height(self) -> None:
        # サムネイルサイズ操作はステータスバー側へ移したのでここでは固定しない
        for widget in (
            self.search_edit,
            self.random_generation_button,
            self.new_wildcard_button,
            self.pane_tab_group,
            self.left_toggle_button,
            self.right_toggle_button,
            self.settings_button,
        ):
            widget.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        self.top_controls.setFixedHeight(TOOLBAR_HEIGHT + 4)

    def _on_status_message_changed(self, message: str) -> None:
        """一時メッセージがタイムアウトして消えた後、件数・LOST状態表示を自動復帰させる。"""
        if not message and self.entries:
            self._set_result_count_label(len(self.filtered_entries))

    def _set_result_count_label(self, count: int) -> None:
        if self.current_folder_prefix == "__favorites__":
            folder_info = "お気に入り"
        elif self.current_folder_prefix.startswith("__favorites__/"):
            folder_info = "お気に入り/" + self.current_folder_prefix[len("__favorites__/"):]
        else:
            folder_info = self.current_folder_prefix or "すべて"
        thumb_count = sum(1 for e in self.filtered_entries if e.has_thumbnail)
        selected_unique = len(set(
            self.list_model.entry_at(idx).abs_path
            for idx in self.card_view.selectionModel().selectedIndexes()
            if self.list_model.entry_at(idx) is not None
        )) if self.card_view.selectionModel() else 0
        selection_str = f" | 選択: {selected_unique}" if selected_unique > 0 else ""
        lost_hidden_str = ""
        if self.settings.hide_lost_cards:
            if getattr(self, "_lora_lost_scan_running", False):
                lost_hidden_str = " | LOST非表示:走査中"
            else:
                lost_hidden = sum(
                    1 for entry in self.entries
                    if entry_lost_loras(entry.lora_names, self._lost_lora_names)
                )
                lost_hidden_str = f" | LOST非表示:{lost_hidden}件"
        elif getattr(self, "_show_lost_only", False):
            lost_hidden_str = " | LOSTのみ表示中"
        self.statusBar().showMessage(
            f"{count}件表示中{selection_str}{lost_hidden_str} | フォルダ: {folder_info} | サムネ: {thumb_count}/{count}",
            0
        )

    def _update_selection_count(self) -> None:
        """選択数が変わった時にステータスバーの選択表示を更新する。"""
        self._set_result_count_label(len(self.filtered_entries))

    def _refresh_path_label(self) -> None:
        if self.current_entry is None:
            self.detail_title_label.setText("カード未選択")
            self.detail_title_label.setToolTip("")
            self.path_label.setText("")
            self.path_label.setToolTip("")
            self.path_label.hide()
            return
        self.path_label.show()
        raw_text = self._path_label_text or self.current_entry.rel_path
        available_width = max(80, self.path_label.width() - 4)
        text = self.path_label.fontMetrics().elidedText(raw_text, Qt.ElideMiddle, available_width)
        self.path_label.setText(text)
        self.path_label.setToolTip(raw_text)
        title_raw = self.current_entry.stem
        title_width = max(80, self.detail_title_label.width() - 4)
        self.detail_title_label.setText(
            self.detail_title_label.fontMetrics().elidedText(title_raw, Qt.ElideRight, title_width)
        )
        self.detail_title_label.setToolTip(title_raw)

    def _update_view_sizes(self) -> None:
        width = max(80, self.settings.thumbnail_size)
        height = int(width * theme.CARD_ICON_RATIO)
        # setGridSize/setIconSizeは値が変化しないと内部レイアウトの再計算を
        # スキップすることがあるため、一度リセットしてから設定し直す。
        self.card_view.setGridSize(QSize())
        self.card_view.setIconSize(QSize(width, height))
        self.card_view.setGridSize(QSize(width + CARD_FRAME_PADDING, height + CARD_TITLE_HEIGHT + CARD_FRAME_PADDING))
        self.card_view.updateGeometries()
        self.card_view.scheduleDelayedItemsLayout()
        self.card_view.viewport().update()
        QTimer.singleShot(0, self.card_view.doItemsLayout)

    def _lora_list_height(self, rows: int) -> int:
        metrics = QFontMetrics(self.lora_list.font())
        row_height = metrics.lineSpacing() + 8
        frame_padding = 12
        return rows * row_height + frame_padding

    def _apply_lora_list_height(self, rows: int) -> None:
        # 件数が少ないときに4行分の空白を残さないよう、表示行数に応じて高さを変える
        self.lora_list.setFixedHeight(self._lora_list_height(min(max(rows, 1), 4)))

    def _update_preview_pixmap(self) -> None:
        if self.current_entry is None:
            self._preview_cache_key = None
            self._preview_cache_pixmap = None
            self.thumbnail_label.setPixmap(QPixmap())
            self.thumbnail_label.setText("サムネイルなし")
            self.thumbnail_label.setToolTip("")
            return
        if self.thumbnail_loading_message:
            return
        # めくった枚数を右パネルにも反映する（カードと同じ画像を見たい）
        preview_path = self.list_model.display_path_for(self.current_entry)
        if preview_path and Path(preview_path).exists():
            target_size = self.thumbnail_label.contentsRect().size()
            if target_size.width() > 0 and target_size.height() > 0:
                cache_key = (preview_path, target_size.width(), target_size.height())
                if self._preview_cache_key == cache_key and self._preview_cache_pixmap is not None:
                    self.thumbnail_label.setPixmap(self._preview_cache_pixmap)
                    self.thumbnail_label.setText("")
                    return
                self.thumbnail_label.setPixmap(QPixmap())
                self.thumbnail_label.setText("読み込み中...")
                self._preview_request_token += 1
                token = self._preview_request_token
                self._queue_preview_load(self.current_entry.abs_path, preview_path, target_size.width(), target_size.height(), token)
                return
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("サムネイルなし")
        self.thumbnail_label.setToolTip("")

    def _queue_preview_load(self, abs_path: str, thumbnail_path: str, width: int, height: int, token: int) -> None:
        if not thumbnail_path or not Path(thumbnail_path).exists():
            return
        if not hasattr(self, "_preview_load_signals"):
            self._preview_load_signals = PreviewLoadSignals(self)
            self._preview_load_signals.loaded.connect(self._on_preview_loaded)
            self._preview_load_signals.failed.connect(self._on_preview_failed)
            self._preview_load_pool = QThreadPool.globalInstance()
        # M9 修正: _pending_preview_request は書き込まれるだけで読み出されない
        # デッド状態変数だったため削除。トークンベースの破棄で十分機能する。
        self._preview_load_pool.start(PreviewLoadTask(abs_path, thumbnail_path, width, height, token, self._preview_load_signals), 0)

    @Slot(str, str, int, int, int, object)
    def _on_preview_loaded(self, abs_path: str, thumbnail_path: str, width: int, height: int, token: int, image: QImage) -> None:
        if self.current_entry is None or self.current_entry.abs_path != abs_path:
            return
        if token != self._preview_request_token:
            return
        cache_key = (thumbnail_path, width, height)
        pixmap = QPixmap.fromImage(image)
        self._preview_cache_key = cache_key
        self._preview_cache_pixmap = pixmap
        self.thumbnail_label.setPixmap(pixmap)
        self.thumbnail_label.setText("")
        self.thumbnail_label.setToolTip("クリックして拡大表示")

    def _open_thumbnail_zoom(self) -> None:
        if self.current_entry is None or self.thumbnail_loading_message:
            return
        shown = self.list_model.display_path_for(self.current_entry)
        gallery = self.list_model.gallery_paths(self.current_entry)
        paths = [p for p in gallery if p and Path(p).exists()]
        if not paths and shown and Path(shown).exists():
            paths = [shown]
        if not paths:
            return
        start_index = 0
        if shown:
            for idx, candidate in enumerate(paths):
                if thumbnail_paths_equal(candidate, shown):
                    start_index = idx
                    break
        from .widgets import ThumbnailZoomDialog
        dlg = ThumbnailZoomDialog(
            paths,
            current_index=start_index,
            title=self.current_entry.stem,
            parent=self,
        )
        QTimer.singleShot(0, lambda: self._center_window(dlg))
        dlg.exec()

    @Slot(str, str, int, int, int)
    def _on_preview_failed(self, abs_path: str, thumbnail_path: str, width: int, height: int, token: int) -> None:
        if self.current_entry is None or self.current_entry.abs_path != abs_path:
            return
        if token != self._preview_request_token:
            return
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("サムネイルなし")
        self.thumbnail_label.setToolTip("")

    def _update_top_controls_layout(self) -> None:
        pass

    def _normalized_splitter_sizes(self, sizes: list[int] | None) -> list[int]:
        default_sizes = [260, 980, 420]
        if not sizes or len(sizes) != 3:
            return default_sizes
        normalized = [max(0, int(size)) for size in sizes]
        if normalized[1] <= 0:
            normalized[1] = default_sizes[1]
        if normalized[0] < 180 or normalized[2] < 320 or normalized[1] < 480:
            return default_sizes
        if sum(normalized) <= 0:
            return default_sizes
        return normalized

    def _restore_splitter_sizes(self, previous_sizes: list[int]) -> None:
        target_sizes = self.last_splitter_sizes if len(self.last_splitter_sizes) == 3 else previous_sizes
        if len(target_sizes) != 3:
            return
        QTimer.singleShot(0, lambda sizes=list(target_sizes): self._apply_splitter_sizes(sizes))

    def _apply_splitter_sizes(self, sizes: list[int]) -> None:
        if len(sizes) != 3:
            return
        total = sum(self.splitter.sizes())
        if total <= 0:
            return
        left = sizes[0]
        right = sizes[2]
        center = max(0, total - left - right)
        if left > 0:
            left = max(180, left)
        if right > 0:
            right = max(320, right)
        if center < 480:
            center = 480
            remaining = max(0, total - center)
            if left > 0:
                left = max(180, min(left, remaining // 2))
            if right > 0:
                right = max(320, remaining - left)
        self._suppress_splitter_tracking = True
        try:
            self.splitter.setSizes([left, center, right])
        finally:
            self._suppress_splitter_tracking = False

    def _remember_splitter_sizes(self) -> None:
        if self._suppress_splitter_tracking:
            return
        sizes = self.splitter.sizes()
        if len(sizes) == 3:
            self.last_splitter_sizes = list(sizes)
            if sizes[0] > 0:
                self.left_panel_width = sizes[0]
            if sizes[2] > 0:
                self.right_panel_width = sizes[2]
            self._update_panel_toggle_buttons()

    def _prefetch_visible_thumbnails(self) -> None:
        if not self.filtered_entries:
            return
        top_index = self.card_view.indexAt(QPoint(12, 12))
        bottom_point = QPoint(max(12, self.card_view.viewport().width() - 12), max(12, self.card_view.viewport().height() - 12))
        bottom_index = self.card_view.indexAt(bottom_point)
        start = top_index.row() if top_index.isValid() else 0
        end = bottom_index.row() if bottom_index.isValid() else min(len(self.filtered_entries) - 1, start + 30)
        self.list_model.preload_rows(max(0, start - 1), min(len(self.filtered_entries) - 1, end + 3), priority=1)

    def _update_panel_toggle_buttons(self) -> None:
        # アイコンの帯が「塗り=表示中 / 点線枠=隠れている」。向き矢印はどちらの
        # パネルを指しているのか読めないので使わない（ユーザー指摘）。
        sizes = self.splitter.sizes()
        left_visible = len(sizes) == 3 and sizes[0] > 0
        right_visible = len(sizes) == 3 and sizes[2] > 0
        self.left_toggle_button.setIcon(icon_panel("left", left_visible))
        self.left_toggle_button.setToolTip("フォルダパネルを隠す" if left_visible else "フォルダパネルを表示")
        self.right_toggle_button.setIcon(icon_panel("right", right_visible))
        self.right_toggle_button.setToolTip("詳細パネルを隠す" if right_visible else "詳細パネルを表示")
        # isHidden() は親の表示状態に依存しない明示フラグなので、ウィンドウ表示前でも
        # 「開いている方」が正しく光る（isVisible() だと起動時に両方消灯する）
        self.folder_tree_button.setChecked(not self.folder_tree_container.isHidden())
        self.lora_button.setChecked(not self.lora_container.isHidden())

    def toggle_left_panel(self) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        if sizes[0] > 0:
            self.left_panel_width = sizes[0]
            self._apply_splitter_sizes([0, sizes[1] + sizes[0], sizes[2]])
        else:
            self._apply_splitter_sizes([self.left_panel_width, max(0, sizes[1] - self.left_panel_width), sizes[2]])
        self._update_panel_toggle_buttons()

    def toggle_right_panel(self) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        if sizes[2] > 0:
            self.right_panel_width = sizes[2]
            self._apply_splitter_sizes([sizes[0], sizes[1] + sizes[2], 0])
        else:
            self._apply_splitter_sizes([sizes[0], max(0, sizes[1] - self.right_panel_width), self.right_panel_width])
        self._update_panel_toggle_buttons()

    def _center_window(self, widget: QWidget) -> None:
        target = self.frameGeometry().center()
        geometry = widget.frameGeometry()
        geometry.moveCenter(target)
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if geometry.right() > avail.right():
                geometry.moveRight(avail.right())
            if geometry.bottom() > avail.bottom():
                geometry.moveBottom(avail.bottom())
            if geometry.left() < avail.left():
                geometry.moveLeft(avail.left())
            if geometry.top() < avail.top():
                geometry.moveTop(avail.top())
        widget.move(geometry.topLeft())

    def _exec_message_box(
        self,
        icon: QMessageBox.Icon,
        title: str,
        text: str,
        buttons: QMessageBox.StandardButtons = QMessageBox.Ok,
        default_button: QMessageBox.StandardButton | None = None,
    ) -> QMessageBox.StandardButton:
        box = QMessageBox(self)
        box.setIcon(icon)
        box.setWindowTitle(title)
        box.setText(text)
        box.setStandardButtons(buttons)
        if default_button is not None:
            box.setDefaultButton(default_button)
        box.setWindowModality(Qt.WindowModal)
        box.setMinimumWidth(520)
        QTimer.singleShot(0, lambda: self._center_window(box))
        return QMessageBox.StandardButton(box.exec())

    def _show_info(self, title: str, text: str) -> None:
        self._exec_message_box(QMessageBox.Information, title, text)

    def _show_warning(self, title: str, text: str) -> None:
        self._exec_message_box(QMessageBox.Warning, title, text)

    def _show_error(self, title: str, text: str) -> None:
        self._exec_message_box(QMessageBox.Critical, title, text)

    def _ask_yes_no(
        self,
        title: str,
        text: str,
        *,
        default_button: QMessageBox.StandardButton = QMessageBox.Yes,
    ) -> QMessageBox.StandardButton:
        return self._exec_message_box(
            QMessageBox.Question,
            title,
            text,
            QMessageBox.Yes | QMessageBox.No,
            default_button,
        )

    def _ask_yes_no_cancel(
        self,
        title: str,
        text: str,
        *,
        default_button: QMessageBox.StandardButton = QMessageBox.Yes,
    ) -> QMessageBox.StandardButton:
        return self._exec_message_box(
            QMessageBox.Question,
            title,
            text,
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            default_button,
        )

    def _create_progress_dialog(
        self,
        title: str,
        label: str,
        *,
        maximum: int = 0,
        can_cancel: bool = True,
    ) -> QProgressDialog:
        progress = QProgressDialog(label, "キャンセル" if can_cancel else "", 0, maximum, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumWidth(560)
        progress.setMaximumWidth(560)
        if not can_cancel:
            progress.setCancelButton(None)
        QTimer.singleShot(0, lambda: self._center_window(progress))
        progress.show()
        QApplication.processEvents()
        return progress

    def open_settings(self, tab_index: int = -1) -> None:
        dialog = SettingsDialog(self.settings, self.repo, self.api, self)
        if tab_index >= 0:
            dialog.set_current_tab(tab_index)
        QTimer.singleShot(0, lambda: self._center_window(dialog))
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            self.settings = dialog.build_settings(self.settings)
            self.settings_store.save(self.settings)
            self.ui_state_store.save(self.settings)
            # 表示言語の変更は再起動なしで即時反映する
            applied_language = i18n.set_language(self.settings.ui_language)
            self.settings.ui_language = applied_language
            i18n.retranslate_all(QApplication.instance())
            self._update_thumbnail_size_display(self.settings.thumbnail_size)
            self.list_model.set_thumbnail_size(self.settings.thumbnail_size)
            self._sync_gallery_source()
            self._update_view_sizes()
            self._update_fs_watcher()
            self.statusBar().showMessage(i18n.tr("設定を保存しました"), 4000)
            self.load_cached_entries()
        except Exception as exc:
            self._show_error("設定保存エラー", str(exc))

    def open_random_generation(self, wildcard_entry: WildcardEntry | None = None) -> None:
        roots = [root for root in self._lora_search_roots() if root.is_dir()]
        weight_index = self._refresh_lora_weight_index()
        weight_names = set(weight_index) if roots else None
        preset_prompt_text = ""
        if wildcard_entry is not None:
            preset_prompt_text = wildcard_entry.first_line.strip()
            if not preset_prompt_text and wildcard_entry.content:
                preset_prompt_text = extract_prompt_line(wildcard_entry.content)
            if not preset_prompt_text:
                try:
                    preset_prompt_text = extract_prompt_line(self.repo.load_entry_content(Path(wildcard_entry.abs_path)))
                except Exception:
                    preset_prompt_text = ""

        dialog = RandomGenerationDialog(
            self.settings,
            self.repo,
            self.api,
            self,
            preset_prompt_text=preset_prompt_text,
            lora_weight_names=weight_names,
            before_generation=self._ensure_generation_service_ready,
            after_generation=lambda: self._generation_service.finish_generation(self.settings),
        )
        QTimer.singleShot(0, lambda: self._center_window(dialog))
        dialog.exec()
        try:
            self.settings = dialog.build_settings(self.settings)
            self.settings_store.save(self.settings)
        except Exception as exc:
            self._show_error("ランダム生成設定の保存エラー", str(exc))

    def create_wildcard(self) -> None:
        self._start_unmade_wildcard_scan(json_path=None)

    def _import_cm_info_json(self, json_path: str) -> None:
        self.statusBar().showMessage(f"JSON読み込み中: {Path(json_path).name}", 2000)
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                cm_data = json.load(f)
        except Exception as exc:
            self._show_error("JSON読み込みエラー", str(exc))
            return

        self._start_unmade_wildcard_scan(json_path=json_path)

    def _start_unmade_wildcard_scan(self, *, json_path: str | None) -> None:
        """新規作成ダイアログを即座に開き、未作成LoRA検索はダイアログ内で非同期実行する。

        以前はモーダル進捗ダイアログで全 LoRA 走査完了を待っていたため起動が非常に重かった。
        また LoRA 未設定・0件時や応答の遅いドライブでも UI が固まらないようにする。
        """
        self._launch_new_wildcard_dialog(None, json_path)

    def _on_unmade_scan_finished(self, items: list[dict]) -> None:
        json_path = self._pending_dialog_json_path
        self._launch_new_wildcard_dialog(items, json_path)

    def _on_unmade_scan_failed(self, message: str) -> None:
        self._show_error("未作成LoRA検索エラー", message)
        json_path = self._pending_dialog_json_path
        self._launch_new_wildcard_dialog(None, json_path)

    def _cleanup_unmade_scan_worker(self) -> None:
        dlg = self._unmade_scan_progress
        if dlg is not None:
            dlg.close()
            self._unmade_scan_progress = None
        if self.unmade_scan_thread is not None:
            self.unmade_scan_thread.quit()
            self.unmade_scan_thread.wait(2000)
            self.unmade_scan_thread.deleteLater()
        if self.unmade_scan_worker is not None:
            self.unmade_scan_worker.deleteLater()
        self.unmade_scan_thread = None
        self.unmade_scan_worker = None
        self._pending_dialog_json_path = None

    def _latest_lora_weight_names(self) -> set[str] | None:
        roots = [root for root in self._lora_search_roots() if root.is_dir()]
        if not roots:
            self._refresh_lora_weight_index()
            return None
        index = self._refresh_lora_weight_index()
        # F-09: ルートはあるが重み0件なら判定不能（None）。空集合を返すと全候補がLOST扱いになる
        return set(index) if index else None

    def _launch_new_wildcard_dialog(self, unmade: list[dict] | None, json_path: str | None) -> None:
        lora_root = (self.settings.lora_root or "").strip()
        auto_scan = bool(unmade is None and lora_root and Path(lora_root).is_dir())
        dialog = NewWildcardDialog(
            self.settings, self.repo, self.api, self.folder_children_map,
            unmade_items=unmade, custom_tabs=self.settings.new_wildcard_custom_tabs,
            parent=self, lora_weight_names_provider=self._latest_lora_weight_names,
            before_generation=self._ensure_generation_service_ready,
            after_generation=lambda: self._generation_service.finish_generation(self.settings),
            known_lora_keys=self._build_known_lora_keys(),
            base_map=self._lora_base_model_map,
            auto_scan_unmade=auto_scan,
            show_lora_panel=True,
        )
        QTimer.singleShot(0, lambda: self._center_window(dialog))
        if json_path:
            dialog.import_json_path(json_path)
        dialog.exec()
        # WA_DeleteOnClose下では、exec()がここへ戻ってきた時点で既に
        # ダイアログ（とself.tabsなどのC++実体）が破棄されている場合がある。
        # そのため exec() の後から dialog.get_custom_tabs() を呼ぶと
        # 「RuntimeError: Internal C++ object already deleted」になり得る。
        # 代わりに、ダイアログ自身が accept()/reject() の時点（まだ生きている間）
        # にスナップショットしておいた custom_tabs_result（プレーンなlist属性）を読む。
        self.settings.new_wildcard_custom_tabs = dialog.custom_tabs_result
        try:
            self.settings_store.save(self.settings)
        except Exception as exc:
            log.warning("カスタムタブ設定の保存に失敗しました: %s", exc)
            self.statusBar().showMessage(f"設定の保存に失敗しました: {exc}", 6000)
        if not dialog.created_entries:
            return
        index_by_abs = {e.abs_path: i for i, e in enumerate(self.entries)}
        index_by_rel = {e.rel_path: i for i, e in enumerate(self.entries)}
        for entry in dialog.created_entries:
            refreshed = self.repo.refresh_entry(self.settings, Path(entry.abs_path))
            self._invalidate_entry_stat_cache(refreshed.abs_path)
            existing_idx = index_by_abs.get(refreshed.abs_path)
            if existing_idx is None:
                existing_idx = index_by_rel.get(refreshed.rel_path)
            if existing_idx is not None:
                self.entries[existing_idx] = refreshed
            else:
                new_idx = len(self.entries)
                self.entries.append(refreshed)
                index_by_abs[refreshed.abs_path] = new_idx
                index_by_rel[refreshed.rel_path] = new_idx
        self._rebuild_entry_indexes()
        self.apply_filters()
        self.statusBar().showMessage(f"{len(dialog.created_entries)} 件のワイルドカードを作成しました", 4000)

    def _build_known_lora_keys(self) -> set[str]:
        """既存ワイルドカードから正規化 LoRA キーおよびカード stem 集合を構築する。"""
        keys: set[str] = set()
        for entry in self.entries:
            stem_key = lora_name_key(entry.stem)
            if stem_key:
                keys.add(stem_key)
            for name in entry.lora_names or []:
                lora_key = lora_name_key(name)
                if lora_key:
                    keys.add(lora_key)
        return keys

    def _build_lora_reference_haystack(self) -> str:
        """全エントリのsearch_textを結合した小文字検索ブロブを構築する（LoRA重複チェック用）。

        以前は _has_wildcard_for_lora() が LoRA 1件ごとに self.entries 全件を
        ループして entry.search_text.lower() を再計算しており、
        計算量が O(LoRA数 × エントリ数) になっていた（ダイアログを開く際のプチフリーズの主因）。
        ここで1回だけ結合・小文字化しておき、以降は単純な部分文字列検索で済ませる。
        """
        # search_cache は abs_path -> search_text の辞書（_rebuild_entry_indexes 等で同期済み）
        return "\n".join(text.lower() for text in self.search_cache.values())

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                filepath = url.toLocalFile()
                if filepath.endswith(".cm-info.json"):
                    event.acceptProposedAction()
                    event.accept()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                filepath = url.toLocalFile()
                if filepath.endswith(".cm-info.json"):
                    try:
                        self._import_cm_info_json(filepath)
                    except Exception as exc:
                        self._show_error("インポートエラー", str(exc))
            event.accept()
        else:
            event.ignore()

    def load_cached_entries(self) -> None:
        if self.cached_load_thread is not None and self.cached_load_thread.isRunning():
            self.reload_after_cached_load = True
            return
        self.reload_after_cached_load = False
        self.statusBar().showMessage("キャッシュを読み込み中...", 0)

        self.cached_load_thread = QThread(self)
        self.cached_load_worker = CachedEntriesLoader(self.db_path, self.settings)
        self.cached_load_worker.moveToThread(self.cached_load_thread)
        self.cached_load_thread.started.connect(self.cached_load_worker.run)
        self.cached_load_worker.finished.connect(self._on_cached_entries_loaded)
        self.cached_load_worker.failed.connect(self._on_cached_entries_failed)
        self.cached_load_worker.finished.connect(self._cleanup_cached_entries_loader)
        self.cached_load_worker.failed.connect(self._cleanup_cached_entries_loader)
        self.cached_load_thread.start()

    def _on_cached_entries_loaded(self, cached_entries: list[WildcardEntry]) -> None:
        try:
            seen_paths: set[str] = set()
            deduped: list[WildcardEntry] = []
            for entry in cached_entries:
                if entry.rel_path in seen_paths:
                    continue
                seen_paths.add(entry.rel_path)
                deduped.append(entry)
            self.entries = deduped
            self.filtered_entries = []
            self.entry_by_path = {entry.abs_path: entry for entry in self.entries}
            self.search_cache = {entry.abs_path: entry.search_text for entry in self.entries}
            # 再読込時は本文キャッシュを破棄し、外部編集されたプロンプトが古いまま残らないようにする
            self._content_load_cache.clear()
            self._compose_thumb_cache.clear()
            self._natural_sentence_cache.clear()
            self._invalidate_entry_stat_cache()

            self._rebuild_folder_maps()
            self._rebuild_folder_tree()
            current_item = self.folder_tree.currentItem()
            self.current_folder_prefix = current_item.data(0, Qt.UserRole) if current_item else ""
            self._refresh_lora_base_model_map()
            self.apply_filters()
            # 現在選択中カードが同じ行番号のまま残っていると currentChanged が発火しないため、
            # 編集中でなければ最新エントリへ差し替えて右パネル（プロンプト・タグ・LoRA・サムネ）を再表示する
            if self.current_entry is not None and not self.is_edit_mode:
                refreshed_current = self.entry_by_path.get(self.current_entry.abs_path)
                if refreshed_current is not None:
                    self.current_entry = refreshed_current
                    self._show_entry(refreshed_current)
            self._refresh_compose_dock_after_reload()
            # 【F5修正】再スキャン後に全サムネイルキャッシュをクリアして
            # 強制再描画。サムネイルファイルが同じパスに上書き保存された場合、
            # set_entries の fields_changed チェックでは検出できないため。
            self.list_model.force_reload_all()
            self._populate_lora_cloud()
            # The initial async load can arrive after the first layout pass, so
            # force one more geometry refresh once real items are in the model.
            QTimer.singleShot(0, self._update_view_sizes)
            count = len(self.entries)
            if count == 0:
                # DBが空 = 一度もスキャンされていない。自動でスキャンを開始する。
                self._startup_rescan_scheduled = True
                self.statusBar().showMessage("ライブラリが空です。初回スキャンを開始します...", 0)
                QTimer.singleShot(200, lambda: self.rescan_library(initial=True))
            else:
                self.statusBar().showMessage(f"キャッシュ {count} 件を読み込みました。", 6000)
                if not self._startup_rescan_scheduled:
                    # 再起動時に前回終了中・外部追加された差分だけを裏で自動スキャンする
                    self._startup_rescan_scheduled = True
                    self._startup_rescan_timer.start(300)
                elif not self._startup_integrity_checked:
                    QTimer.singleShot(0, self._run_startup_integrity_check)
        except Exception as exc:
            self._show_error("キャッシュ再構築エラー", str(exc))

    def _run_startup_integrity_check(self) -> None:
        if self._startup_integrity_checked:
            return
        self._startup_integrity_checked = True
        try:
            warnings = startup_integrity_warnings(
                self.app_dir, Path(self.settings.library_root), self.entries, self.favorite_paths
            )
        except Exception as exc:
            log.warning("起動時の整合性確認に失敗しました: %s", exc)
            self.statusBar().showMessage(f"起動時の整合性確認に失敗しました: {exc}", 8000)
            return
        if warnings:
            self.statusBar().showMessage("起動時確認: " + " / ".join(warnings), 10000)
        else:
            self.statusBar().showMessage("起動時の整合性確認: 問題ありません", 4000)

    def _show_integrity_report(self) -> None:
        try:
            report = collect_integrity_report(
                Path(self.settings.library_root), Path(self.settings.thumbnail_root),
                self.repo.load_entries_summary(self.settings), self.favorite_paths,
            )
        except Exception as exc:
            log.exception("整合性レポートの作成に失敗しました")
            self._show_error("整合性レポート", str(exc))
            return
        sections = [
            f"カード: ファイル {report['disk_card_count']} 件 / DB {report['db_card_count']} 件",
            "",
        ]
        for title, key in (
            ("DBに登録済みで見つからないカード", "missing_db_cards"),
            ("DB未登録のカードファイル", "unindexed_cards"),
            ("対応カードがないサムネイル", "orphan_thumbnails"),
            ("sidecarがないカード", "missing_sidecars"),
            ("存在しないお気に入り", "missing_favorites"),
        ):
            values = report[key]
            sections.append(f"{title}: {len(values)} 件")
            shown_values = values[:200] if key == "missing_sidecars" else values
            sections.extend(shown_values or ["  なし"])
            if len(shown_values) < len(values):
                sections.append(f"  ... 残り {len(values) - len(shown_values)} 件")
            sections.append("")

        dialog = QDialog(self)
        dialog.setWindowTitle("孤児ファイル・整合性レポート（読み取り専用）")
        dialog.resize(800, 600)
        layout = QVBoxLayout(dialog)
        output = QPlainTextEdit(dialog)
        output.setReadOnly(True)
        output.setPlainText("\n".join(sections))
        layout.addWidget(output)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()

    def _on_cached_entries_failed(self, message: str) -> None:
        self._show_error("キャッシュ読み込みエラー", message)

    def _cleanup_cached_entries_loader(self) -> None:
        thread = self.cached_load_thread
        worker = self.cached_load_worker
        self.cached_load_thread = None
        self.cached_load_worker = None
        if thread is not None:
            thread.quit()
            thread.wait(2000)
            thread.deleteLater()
        if worker is not None:
            worker.deleteLater()
        if self.reload_after_cached_load:
            self.reload_after_cached_load = False
            QTimer.singleShot(0, self.load_cached_entries)

    def rescan_library(self, initial: bool = False, automatic: bool = False) -> None:
        if self.rescan_thread is not None and self.rescan_thread.isRunning():
            return
        self._rescan_initial = initial
        self._rescan_automatic = automatic
        self.action_rescan.setEnabled(False)

        if automatic:
            # A5: ファイル監視による自動再スキャンはステータスバー表示のみ（モーダルにしない）
            self._rescan_progress = None
            self.statusBar().showMessage("自動再読込中...", 0)
        else:
            self._rescan_progress = self._create_progress_dialog("再読込", "ライブラリを再読込中...", can_cancel=True)
            self._rescan_progress.canceled.connect(self._cancel_rescan)
            self._rescan_progress.show()

        self.rescan_thread = QThread(self)
        self.rescan_worker = RescanWorker(self.db_path, self.settings)
        self.rescan_worker.moveToThread(self.rescan_thread)
        self.rescan_thread.started.connect(self.rescan_worker.run)
        self.rescan_worker.progress.connect(self._on_rescan_progress)
        self.rescan_worker.finished.connect(self._on_rescan_finished)
        self.rescan_worker.failed.connect(self._on_rescan_failed)
        self.rescan_worker.finished.connect(self._cleanup_rescan_worker)
        self.rescan_worker.failed.connect(self._cleanup_rescan_worker)
        self.rescan_thread.start()

    def _on_rescan_progress(self, current: int, total: int, name: str) -> None:
        dlg = getattr(self, "_rescan_progress", None)
        if dlg is None:
            # A5: 自動再スキャン時はステータスバーへ進捗を表示する
            if total > 0:
                pct = int(current / total * 100)
                self.statusBar().showMessage(f"自動再読込中 {current} / {total} ({pct}%) {elide(name, 60)}", 0)
            else:
                self.statusBar().showMessage(f"自動再読込中 {current} {elide(name, 60)}", 0)
            return
        if total > 0:
            dlg.setMaximum(total)
            dlg.setValue(current)
            pct = int(current / total * 100)
            dlg.setLabelText(f"スキャン中 {current} / {total} ({pct}%)\n{elide(name, 60)}")
        else:
            dlg.setLabelText(f"スキャン中 {current}\n{elide(name, 60)}")

    def _cancel_rescan(self) -> None:
        if self.rescan_worker is not None:
            self.rescan_worker.cancel()

    def _on_rescan_finished(self, stats: dict) -> None:
        if stats.get("cancelled"):
            self.statusBar().showMessage("再読込をキャンセルしました", 4000)
            return
        updated = stats.get("updated", 0)
        deleted = stats.get("deleted", 0)
        if self._rescan_automatic:
            if updated == 0 and deleted == 0:
                if not self._startup_integrity_checked:
                    QTimer.singleShot(0, self._run_startup_integrity_check)
                else:
                    self._set_result_count_label(len(self.filtered_entries))
                return
            self.statusBar().showMessage(
                f"自動再読込完了: 更新{updated}件 / 削除{deleted}件",
                6000,
            )
            QTimer.singleShot(0, self.load_cached_entries)
            return
        self.statusBar().showMessage(
            f"再読込完了: スキャン{stats['scanned']}件 / 更新{updated}件 / 削除{deleted}件",
            6000,
        )
        if updated == 0 and deleted == 0:
            # 手動 F5 では DB 差分ゼロでも本文キャッシュ・選択中プロンプト・サムネイル表示を強制再読込する
            self._content_load_cache.clear()
            self.list_model.force_reload_all()
            if self.current_entry is not None and not self.is_edit_mode:
                self._show_entry(self.current_entry)
            if not self._startup_integrity_checked and stats.get("scanned", 0) == 0:
                QTimer.singleShot(0, self._run_startup_integrity_check)
            return
        QTimer.singleShot(0, self.load_cached_entries)
        if self._rescan_initial and stats.get("scanned", 0) == 0:
            self.statusBar().showMessage(
                "ライブラリは空です。設定と取り込み元パスを確認してください。", 8000
            )

    def _on_rescan_failed(self, message: str) -> None:
        self._show_error("再読込エラー", message)

    def _cleanup_rescan_worker(self) -> None:
        dlg = getattr(self, "_rescan_progress", None)
        if dlg is not None:
            dlg.close()
            self._rescan_progress = None
        self._rescan_automatic = False
        self.action_rescan.setEnabled(True)
        if self.rescan_thread is not None:
            self.rescan_thread.quit()
            self.rescan_thread.wait(2000)
            self.rescan_thread.deleteLater()
        if self.rescan_worker is not None:
            self.rescan_worker.deleteLater()
        self.rescan_thread = None
        self.rescan_worker = None

    def _on_fs_directory_changed(self, path: str) -> None:
        self._fs_refresh_timer.start()

    def _do_fs_refresh(self) -> None:
        if self.rescan_thread is not None and self.rescan_thread.isRunning():
            return
        if self.cached_load_thread is not None and self.cached_load_thread.isRunning():
            return
        self.rescan_library(initial=False, automatic=True)

    def _update_fs_watcher(self) -> None:
        watched = self._fs_watcher.directories()
        if watched:
            self._fs_watcher.removePaths(watched)
        if self.settings.library_root and Path(self.settings.library_root).exists():
            self._fs_watcher.addPath(self.settings.library_root)

    def _step_progress(self, dialog: QProgressDialog, value: int, maximum: int, name: str) -> bool:
        if dialog.wasCanceled():
            return False
        if dialog.maximum() != maximum:
            dialog.setMaximum(maximum)
        dialog.setValue(value)
        dialog.setLabelText(f"{value}/{maximum} {elide(name, 64)}")
        QApplication.processEvents()
        return not dialog.wasCanceled()

    def _rebuild_entry_indexes(self) -> None:
        self.entry_by_path = {entry.abs_path: entry for entry in self.entries}
        self.search_cache = {entry.abs_path: entry.search_text for entry in self.entries}
        self._natural_sentence_cache.clear()

    def _find_all_item(self) -> QTreeWidgetItem | None:
        for i in range(self.folder_tree.topLevelItemCount()):
            item = self.folder_tree.topLevelItem(i)
            if item and item.data(0, Qt.UserRole) == "":
                return item
        return None

    def _find_favorites_item(self) -> QTreeWidgetItem | None:
        for i in range(self.folder_tree.topLevelItemCount()):
            item = self.folder_tree.topLevelItem(i)
            if item and item.data(0, Qt.UserRole) == "__favorites__":
                return item
        return None

    def _rebuild_folder_maps(self) -> None:
        """エントリ由来のフォルダツリー + ディスク上の空フォルダ + お気に入り階層を再構築する。"""
        folder_children: dict[str, set[str]] = {}
        for entry in self.entries:
            if not entry.folder:
                continue
            chain = ""
            for part in entry.folder.split("/"):
                parent_key = chain
                chain = part if not chain else f"{chain}/{part}"
                folder_children.setdefault(parent_key, set()).add(part)
        # 空フォルダ（wildcard が1件も無いディレクトリ）もツリーに表示するため、
        # ディスク上の実ディレクトリを走査してマージする。
        root = Path(self.settings.library_root) if self.settings.library_root else None
        if root is not None and root.exists():
            try:
                for disk_dir in root.rglob("*"):
                    if not disk_dir.is_dir():
                        continue
                    try:
                        rel = disk_dir.relative_to(root).as_posix()
                    except ValueError:
                        continue
                    chain = ""
                    for part in rel.split("/"):
                        parent_key = chain
                        chain = part if not chain else f"{chain}/{part}"
                        folder_children.setdefault(parent_key, set()).add(part)
            except OSError:
                log.debug("Failed to scan disk folders for tree", exc_info=True)
        self.folder_children_map = folder_children
        self._rebuild_fav_children_map()

    def _rebuild_fav_children_map(self) -> None:
        """お気に入り登録済みエントリの元フォルダ階層をマップ化する。"""
        fav_children: dict[str, set[str]] = {}
        for entry in self.entries:
            if entry.abs_path not in self.favorite_paths or not entry.folder:
                continue
            chain = ""
            for part in entry.folder.split("/"):
                parent_key = chain
                chain = part if not chain else f"{chain}/{part}"
                fav_children.setdefault(parent_key, set()).add(part)
        self.fav_folder_children_map = fav_children

    def _refresh_favorites_tree(self) -> None:
        """お気に入りのトグル後にお気に入り配下の子だけを再構築する（件数も更新）。"""
        self._rebuild_fav_children_map()
        fav_item = self._find_favorites_item()
        if fav_item is None:
            return
        self._folder_counts = self._build_folder_counts()
        self._set_folder_item_count(fav_item)
        if self.fav_folder_children_map.get(""):
            fav_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        if not self._is_folder_item_populated(fav_item):
            return
        self._folder_tree_populating = True
        try:
            fav_item.takeChildren()
            fav_item.setData(0, Qt.UserRole + 1, False)
            self._populate_folder_children(fav_item)
        finally:
            self._folder_tree_populating = False

    def _rebuild_folder_tree(self) -> None:
        self._folder_tree_populating = True
        self._folder_counts = self._build_folder_counts()
        try:
            self.folder_tree.clear()
            self.folder_tree.setUpdatesEnabled(False)
            self.folder_tree.blockSignals(True)

            fav_item = QTreeWidgetItem(["お気に入り", ""])
            fav_item.setData(0, Qt.UserRole, "__favorites__")
            fav_item.setIcon(0, icon_star())
            fav_item.setData(0, Qt.UserRole + 1, False)
            self._set_folder_item_count(fav_item)
            if self.fav_folder_children_map.get(""):
                fav_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            self.folder_tree.addTopLevelItem(fav_item)

            root = QTreeWidgetItem(["(all)", ""])
            root.setData(0, Qt.UserRole, "")
            root.setIcon(0, icon_home())
            root.setData(0, Qt.UserRole + 1, False)
            self._set_folder_item_count(root)
            self.folder_tree.addTopLevelItem(root)

            self._populate_folder_children(root)
            self.folder_tree.expandItem(root)
            self._ensure_folder_path(self.current_folder_prefix, root)
            target_item = self._find_folder_item(self.current_folder_prefix) or root
            self.folder_tree.setCurrentItem(target_item)
        finally:
            self.folder_tree.blockSignals(False)
            self.folder_tree.setUpdatesEnabled(True)
            self._folder_tree_populating = False

    def _folder_item_key(self, item: QTreeWidgetItem) -> str:
        return str(item.data(0, Qt.UserRole) or "")

    def _build_folder_counts(self) -> dict[str, int]:
        """ツリー各ノードの件数。表示フィルタと同じ「自分＋子孫」の再帰カウント。
        お気に入りノードは favorite_paths との積だけで数える（クリック時の結果と一致させる）。"""
        counts: dict[str, int] = {}
        for entry in self.entries:
            if self.settings.hide_lost_cards and entry_lost_loras(entry.lora_names, self._lost_lora_names):
                continue
            if getattr(self, "_show_lost_only", False) and not entry_lost_loras(entry.lora_names, self._lost_lora_names):
                continue
            parts = entry.folder.split("/") if entry.folder else []
            ancestors = [""] + ["/".join(parts[: i + 1]) for i in range(len(parts))]
            for key in ancestors:
                counts[key] = counts.get(key, 0) + 1
            if entry.abs_path in self.favorite_paths:
                for key in ancestors:
                    fav_key = "__favorites__" if not key else f"__favorites__/{key}"
                    counts[fav_key] = counts.get(fav_key, 0) + 1
        return counts

    def _set_folder_item_count(self, item: QTreeWidgetItem) -> None:
        item.setText(1, str(self._folder_counts.get(self._folder_item_key(item), 0)))

    def _is_folder_item_populated(self, item: QTreeWidgetItem) -> bool:
        return bool(item.data(0, Qt.UserRole + 1))

    def _mark_folder_item_populated(self, item: QTreeWidgetItem) -> None:
        item.setData(0, Qt.UserRole + 1, True)

    def _populate_folder_children(self, item: QTreeWidgetItem) -> None:
        if self._is_folder_item_populated(item):
            return
        folder_key = self._folder_item_key(item)
        if folder_key == "__favorites__" or folder_key.startswith("__favorites__/"):
            # お気に入りツリー: 元フォルダ構造を ★ お気に入り 配下にミラーする
            sub_key = folder_key[len("__favorites__/"):] if folder_key.startswith("__favorites__/") else ""
            children_map = self.fav_folder_children_map
            key_prefix = folder_key
        else:
            sub_key = folder_key
            children_map = self.folder_children_map
            key_prefix = folder_key
        for child_name in sorted(children_map.get(sub_key, set()), key=natural_sort_key):
            child_rel = child_name if not sub_key else f"{sub_key}/{child_name}"
            child_key = f"{key_prefix}/{child_name}" if key_prefix else child_name
            child = QTreeWidgetItem([child_name, ""])
            child.setData(0, Qt.UserRole, child_key)
            child.setData(0, Qt.UserRole + 1, False)
            child.setIcon(0, icon_folder())
            self._set_folder_item_count(child)
            if children_map.get(child_rel):
                child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            item.addChild(child)
        self._mark_folder_item_populated(item)

    def _find_folder_item(self, folder_key: str) -> QTreeWidgetItem | None:
        if folder_key == "__favorites__" or folder_key.startswith("__favorites__/"):
            fav_item = self._find_favorites_item()
            if fav_item is None:
                return None
            if folder_key == "__favorites__":
                return fav_item
            parts = folder_key[len("__favorites__/"):].split("/")
            item = fav_item
            for part in parts:
                self._populate_folder_children(item)
                next_item = None
                for i in range(item.childCount()):
                    child = item.child(i)
                    if child.text(0) == part:
                        next_item = child
                        break
                if next_item is None:
                    return None
                item = next_item
            return item
        all_item = self._find_all_item()
        if not folder_key:
            return all_item
        if all_item is None:
            return None
        parts = folder_key.split("/")
        item = all_item
        for part in parts:
            self._populate_folder_children(item)
            next_item = None
            for i in range(item.childCount()):
                child = item.child(i)
                if child.text(0) == part:
                    next_item = child
                    break
            if next_item is None:
                return None
            item = next_item
        return item

    def _ensure_folder_path(self, folder_key: str, root: QTreeWidgetItem | None = None) -> None:
        if not folder_key:
            return
        if folder_key == "__favorites__" or folder_key.startswith("__favorites__/"):
            fav_item = self._find_favorites_item()
            if fav_item is None:
                return
            if folder_key == "__favorites__":
                fav_item.setExpanded(True)
                return
            item = fav_item
            parts = folder_key[len("__favorites__/"):].split("/")
        else:
            item = root or self._find_all_item()
            if item is None:
                return
            parts = folder_key.split("/")
        for part in parts:
            self._populate_folder_children(item)
            next_item = None
            for i in range(item.childCount()):
                child = item.child(i)
                if child.text(0) == part:
                    next_item = child
                    break
            if next_item is None:
                return
            item.setExpanded(True)
            item = next_item

    def _on_folder_item_expanded(self, item: QTreeWidgetItem) -> None:
        if self._folder_tree_populating:
            return
        self._populate_folder_children(item)

    def _on_folder_changed(self) -> None:
        if self._folder_tree_populating:
            return
        item = self.folder_tree.currentItem()
        self.current_folder_prefix = item.data(0, Qt.UserRole) if item else ""
        # フォルダ切替は離散操作なので 250ms デバウンスを待たず即時反映する
        self.filter_timer.stop()
        self.apply_filters()
        self.card_view.scrollToTop()
        QTimer.singleShot(0, self._prefetch_visible_thumbnails)

    @staticmethod
    def _base_model_from_name(text: str) -> str:
        """LoRA名／ベース名から 'Anima' / 'Illustrious' / '' を名前言依りで判定する。

        'anime' と 'anima' を取り違えないよう、照合はセパレータ区切りの
        トークン完全一致に限る。'il' も単独トークンまたは il+バージョン
        （ilv5 等）のみ有効で、'detail' / 'file' / 'wild' 等の単語内 'il' は
        反応しない。
        """
        tokens = [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]
        if "anima" in tokens:
            return "Anima"
        if any("illustrious" in t for t in tokens):
            return "Illustrious"
        if any(re.fullmatch(r"il(v\d\w*)?", t) for t in tokens):
            return "Illustrious"
        return ""

    @staticmethod
    def _classify_safetensor_header(path: Path) -> str:
        """safetensorsヘッダーのみで 'Anima' / 'Illustrious' / '' を返す。

        cm-info.json が無い・BaseModel が Unknown の場合のフォールバック。
        実測に基づく根拠:
        - anima はヘッダーで確定できる (modelspec.architecture='anima*/lora',
          ss_base_model_version='anima', テンソルキーが diffusion_model.blocks.*
          または lora_unet_blocks_* でSDXL系の lora_te1_* と重ならない)。
        - illustrious はヘッダー単体ではSDXL系までしか言えない
          (architecture='stable-diffusion-xl-v1-base/lora',
          ss_base_model_version='sdxl_*' はPony等と共通) ため、
          学習時ベース名・LoRA名のトークンに 'illustrious' または
          '_il' 系（'il', 'ilv5' 等）を含む場合のみ 'Illustrious' とする
          （ファイル名依存のヒューリスティック）。
        - 'anime' と 'anima' を取り違えないよう、名前の照合は
          セパレータ区切りのトークン完全一致で行う。素朴な部分一致は禁止
         （'pornmasterAnime_ilV5' を anima と誤判定する等の事故を防ぐ）。
          'il' も単独トークンまたは il+バージョンのみ有効とし、
          'detail' / 'file' / 'wild' 等の単語内 'il' には反応しない。
        """
        try:
            with path.open("rb") as handle:
                (size,) = struct.unpack("<Q", handle.read(8))
                if size > 10 * 1024 * 1024:
                    return ""
                header = json.loads(handle.read(size))
        except Exception:
            return ""
        try:
            md = header.get("__metadata__", {}) or {}
            arch = str(md.get("modelspec.architecture", "") or "").lower()
            ver = str(md.get("ss_base_model_version", "") or "").lower()
            sdm = str(md.get("ss_sd_model_name", "") or "")
            tokens: list[str] = []
            for text in (sdm, path.stem):
                tokens.extend(
                    t for t in re.split(r"[^a-z0-9]+", text.lower()) if t
                )
            if arch.startswith("anima") or ver == "anima" or "anima" in tokens:
                return "Anima"
            names = [k for k in header.keys() if k != "__metadata__"][:400]
            fingerprint = " ".join(names).lower()
            if "diffusion_model.blocks" in fingerprint or "lora_unet_blocks" in fingerprint:
                return "Anima"
            if any("illustrious" in t for t in tokens):
                return "Illustrious"
            if any(re.fullmatch(r"il(v\d\w*)?", t) for t in tokens):
                return "Illustrious"
        except Exception:
            return ""
        return ""

    def _lora_search_roots(self) -> list[Path]:
        """LoRA重みとメタデータが置かれ得るフォルダ一覧を返す。

        Neo/Forge は `<lora:x>` を Lora/ だけでなく LyCORIS/ からも読むため、
        cm-info.json は兄弟の LyCORIS にも存在する
        （例: LyCORIS/bunny girl_illustrious_V1.0.cm-info.json）。
        """
        lora_root = (self.settings.lora_root or "").strip()
        if not lora_root:
            return []
        primary = Path(lora_root)
        if not primary.is_dir():
            return []
        roots = [primary]
        sibling = primary.parent / "LyCORIS"
        if sibling.is_dir():
            roots.append(sibling)
        return roots

    @staticmethod
    def _walk_lora_files(roots: list[Path]) -> tuple[dict[str, Path], list[Path], list[Path]]:
        """LoRAフォルダ群を1回だけ歩き、重みとsidecarに振り分ける。

        返すのは ①重みパス索引 `{stem.lower(): Path}` ②cm-info.json 一覧
        ③civitai.info 一覧。ファイル内容は読まず、名前の拡張子だけで分類する。
        LOST 判定は ① の実在性だけで行う：sidecar（cm-info / civitai.info /
        metadata.json / preview画像）は重み削除後も残るため、sidecarの有無は
        「LoRAが読み込めるか」を意味しない。
        """
        weights: dict[str, Path] = {}
        cm_infos: list[Path] = []
        civitai_infos: list[Path] = []
        for root in roots:
            try:
                paths = list(root.rglob("*"))
            except Exception:
                # F-09: 一部ルートの走査失敗を黙って部分索引で判定すると誤ってLOSTになる。
                # 失敗した場合は索引を空にして判定不能として扱う（呼び出し側は空索引を判定不能とみなす）。
                log.warning("LoRAフォルダの走査に失敗したためLOST判定を保留します: %s", root, exc_info=True)
                return {}, [], []
            for path in paths:
                low = path.name.lower()
                if low.endswith(".cm-info.json"):
                    cm_infos.append(path)
                elif low.endswith(".civitai.info"):
                    civitai_infos.append(path)
                elif low.endswith(".safetensors"):
                    weights.setdefault(lora_name_key(path.stem), path)
        return weights, cm_infos, civitai_infos

    @staticmethod
    def _lora_tail_name(key: str) -> str:
        """`<lora:sub/name>` 形式の参照を末尾名でも拾えるようにする。"""
        return key.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]

    @classmethod
    def _lora_name_present(cls, key: str, index: dict[str, Path]) -> bool:
        """索引上で重みファイルが実在するか。フォルダ付き参照は末尾名でも見る。"""
        return key in index or cls._lora_tail_name(key) in index

    @classmethod
    def _compute_lost_lora_names(cls, referenced: set[str], index: dict[str, Path]) -> set[str]:
        return {key for key in referenced if not cls._lora_name_present(key, index)}

    def _refresh_lora_weight_index(self) -> dict[str, Path]:
        """名前walkだけで重み索引を作り直し、LOST集合にも反映する（実測 93ms）。

        baseモデル判定（sidecar読込＋ヘッダー抽出で1.5s）は行わないので、
        ill/aniバッジの鮮度は `_refresh_lora_base_model_map`（手動再スキャン）側で
        更新されるまで据え置きになる。
        `_lost_lora_names` は中身その入れ替えにする（list_model と同じオブジェクトを
        共有しているため、差し替えると表示側が古い集合を参照し続ける）。
        """
        roots = [root for root in self._lora_search_roots() if root.is_dir()]
        index, _cm_infos, _civitai_infos = self._walk_lora_files(roots)
        referenced: set[str] = set()
        for entry in self.entries:
            for name in entry.lora_names or []:
                key = lora_name_key(name)
                if key:
                    referenced.add(key)
        # 設定済みの探索先が空のときは未検出を欠損と断定できない。
        lost = self._compute_lost_lora_names(referenced, index) if roots and index else set()
        changed = lost != self._lost_lora_names
        self._lost_lora_names.clear()
        self._lost_lora_names.update(lost)
        if changed:
            self.card_view.viewport().update()
            if hasattr(self, "folder_tree"):
                self._refresh_folder_counts_in_place()
            if getattr(getattr(self, "settings", None), "hide_lost_cards", False) or getattr(self, "_show_lost_only", False):
                self.schedule_apply_filters()
        return index

    def _missing_copy_lora_names(self, text: str) -> list[str]:
        """コピーするテキスト中の `<lora:x>` で、ディスク上に重みが無い物を元の表記で返す。

        QFileSystemWatcher が張っているのはワイルドカードライブラリ側だけで、
        LoRAフォルダの削除は追従しない。そのため索引を信じずコピー時に必ず
        名前walkをやり直す（実測 93〜130ms。ヘッダー解析1.5sは伴わない）。
        LoRAフォルダが未設定・未存在なら実在性そのものが判定不能なので、
        全LoRAを欠陥品として警告せずそのまま通す。
        """
        names = extract_lora_names(text)
        if not names:
            return []
        if not any(root.is_dir() for root in self._lora_search_roots()):
            return []
        index = self._refresh_lora_weight_index()
        # F-09: フォルダは存在するが重み索引が空なら判定不能。全件を欠損品として警告しない
        if not index:
            return []
        return [name for name in names
                if not self._lora_name_present(lora_name_key(name), index)]

    @staticmethod
    def _load_lora_header_cache(cache_path: Path | None) -> dict[str, dict[str, object]]:
        if cache_path is None or not cache_path.exists():
            return {}
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("files"), dict):
                return data["files"]
        except Exception:
            log.debug("Failed to load lora header cache: %s", cache_path, exc_info=True)
        return {}

    @staticmethod
    def _save_lora_header_cache(cache_path: Path | None, files_cache: dict[str, dict[str, object]]) -> None:
        if cache_path is None:
            return
        try:
            payload = json.dumps({"version": 1, "files": files_cache}, ensure_ascii=False)
            atomic_write_text(cache_path, payload)
        except Exception:
            log.debug("Failed to save lora header cache: %s", cache_path, exc_info=True)

    @classmethod
    def _scan_lora_weight_headers(
        cls,
        weights: dict[str, Path],
        cache_path: Path | None = None,
        cancel_event: Event | None = None,
    ) -> dict[str, tuple[Path, dict[str, str]]]:
        """重みファイルのヘッダーからBaseModel判定に使う値だけを抽出する。

        (mtime_ns, size) をキーにローカルキャッシュを再利用し、2回目以降の起動で
        数千ファイルの safetensors を毎回開き直す 60 秒待ちを解消する。
        """
        cached_files = cls._load_lora_header_cache(cache_path)
        next_cache: dict[str, dict[str, object]] = {}
        dirty = False
        found: dict[str, tuple[Path, dict[str, str]]] = {}
        for key, path in weights.items():
            if cancel_event is not None and cancel_event.is_set():
                return found
            norm = os.path.normcase(str(path))
            stat_sig: tuple[int, int] | None = None
            try:
                st = path.stat()
                stat_sig = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                stat_sig = None

            if stat_sig is not None:
                entry = cached_files.get(norm)
                if (
                    isinstance(entry, dict)
                    and entry.get("mtime_ns") == stat_sig[0]
                    and entry.get("size") == stat_sig[1]
                    and isinstance(entry.get("fields"), dict)
                ):
                    cached_fields = {
                        str(k): str(v) for k, v in entry["fields"].items()
                    }
                    found[key] = (path, cached_fields)
                    next_cache[norm] = entry
                    continue

            fields: dict[str, str] = {}
            dirty = True
            read_ok = False
            try:
                with path.open("rb") as handle:
                    (size,) = struct.unpack("<Q", handle.read(8))
                    if size > LORA_HEADER_MAX_BYTES:
                        found[key] = (path, fields)
                    else:
                        blob = handle.read(size)
                        for name, pattern in LORA_HEADER_PATTERNS.items():
                            match = pattern.search(blob)
                            if match:
                                fields[name] = match.group(1).decode("utf-8", "replace").strip().lower()
                        found[key] = (path, fields)
                    read_ok = True
            except Exception:
                found[key] = (path, fields)
            if read_ok and stat_sig is not None:
                next_cache[norm] = {
                    "mtime_ns": stat_sig[0],
                    "size": stat_sig[1],
                    "fields": fields,
                }

        if cache_path is not None and (dirty or len(next_cache) != len(cached_files)):
            cls._save_lora_header_cache(cache_path, next_cache)
        return found

    @staticmethod
    def _build_base_hash_registry(
        headers: dict[str, tuple[Path, dict[str, str]]],
        mapping: dict[str, str],
    ) -> dict[str, str]:
        """BaseModel確定済みLoRAの「学習時ベースチェックポイントのハッシュ」を集計する。

        kohyaはヘッダーに `ss_new_sd_model_hash`（ベース実体のSHA256）と
        `ss_sd_model_hash`（同レガシーハッシュ）を書き込む。これは学習に使った
        ベースモデルそのものの識別子なので、BaseModelが確定しているLoRAと同じ
        ハッシュなら、そのLoRAも同じBaseModelで学習されていることになる。
        `ss_sd_model_name` が `889818.safetensors` のようにCivitaiの数値IDだけの
        場合、名从前手が全く効かないが、このハッシュ経路なら確定できる。

        投票が割れているハッシュ（Illustrious/NoobAI 混在など）は除外する。
        """
        votes: dict[str, Counter[str]] = {}
        display: dict[str, str] = {}
        for name, (_path, fields) in headers.items():
            raw = str(mapping.get(name) or "").strip()
            base = raw.lower()
            if not base or base in ("unknown", "none", "other"):
                continue
            display.setdefault(base, raw)
            for key in ("new_hash", "old_hash"):
                digest = fields.get(key) or ""
                if digest:
                    votes.setdefault(digest, Counter())[base] += 1
        registry: dict[str, str] = {}
        for digest, counter in votes.items():
            base, top = counter.most_common(1)[0]
            if top / sum(counter.values()) >= LORA_HASH_REGISTRY_MIN_RATIO:
                registry[digest] = display.get(base, base)
        return registry

    def _refresh_lora_base_model_map(self) -> None:
        """ベースモデルスキャンをスレッドプールで開始する（メインスレッドを塞がない）。

        LOST 判定だけはファイル名走査直後（0.1〜0.2 秒）に `lora_lost_scan_done` で
        即座に先行反映し、数十秒かかる safetensors ヘッダー解析を待たせない。
        """
        if self._lora_base_scan_running:
            self._lora_base_scan_pending = True
            return
        self._lora_base_scan_pending = False
        roots = self._lora_search_roots()
        referenced: set[str] = set()
        for entry in self.entries:
            for name in entry.lora_names or []:
                key = lora_name_key(name)
                if key:
                    referenced.add(key)
        self._lora_base_scan_running = True
        self._lora_lost_scan_running = True
        cancel_event = Event()
        self._lora_base_scan_cancel = cancel_event
        cache_path = getattr(self, "_lora_header_cache_file", None)

        def lost_ready(lost: set[str]) -> None:
            if not cancel_event.is_set():
                self.lora_lost_scan_done.emit(set(lost))

        def progress(partial: dict[str, str]) -> None:
            if not cancel_event.is_set():
                self.lora_base_scan_progress.emit(dict(partial))

        def work() -> None:
            try:
                result = MainWindow._scan_lora_base_model_snapshot(
                    roots, referenced, progress, lost_ready=lost_ready, cache_path=cache_path,
                    cancel_event=cancel_event,
                )
            except Exception:
                log.exception("LoRAベースモデルスキャン失敗")
                result = None
            if not cancel_event.is_set():
                self.lora_base_scan_done.emit(result)

        QThreadPool.globalInstance().start(work)

    def _apply_lora_lost_ready(self, lost: object) -> None:
        """名前走査直後に確定した LOST 集合を UI へ最速反映する（メインスレッド）。"""
        self._lora_lost_scan_running = False
        if not isinstance(lost, set):
            return
        changed = lost != self._lost_lora_names
        self._lost_lora_names.clear()
        self._lost_lora_names.update(lost)
        if changed or self.settings.hide_lost_cards or getattr(self, "_show_lost_only", False):
            self._refresh_folder_counts_in_place()
            self.card_view.viewport().update()
            self.apply_filters()
        else:
            self._set_result_count_label(len(self.filtered_entries))

    def _apply_lora_base_model_progress(self, partial: object) -> None:
        """スキャン途中の部分結果をバッジ描画・BaseModelフィルタへ先行反映する（メインスレッド）。"""
        if not isinstance(partial, dict) or not partial:
            return
        self._lora_base_model_map.update(partial)
        self._repopulate_model_filter_combo()
        self.card_view.viewport().update()

    def _apply_lora_base_model_result(self, result: object) -> None:
        """ワーカースレッドの走査結果をメインスレッドでUIへ反映する。"""
        self._lora_base_scan_running = False
        self._lora_lost_scan_running = False
        if not isinstance(result, tuple):
            self._set_result_count_label(len(self.filtered_entries))
            return
        mapping, lost = result
        log.info("LoRAベースモデル走査完了 map=%d lost=%d", len(mapping), len(lost))
        # list_model と同じオブジェクトを共有し続けるため中身その入れ替えにする
        self._lora_base_model_map.clear()
        self._lora_base_model_map.update(mapping)
        # 非同期走査中にカードが編集・追加される可能性があるため、現在のカード一覧で
        # 重み索引と突き合わせて最終同期する。
        self._refresh_lora_weight_index()
        self._repopulate_model_filter_combo()
        self._refresh_folder_counts_in_place()
        self.card_view.viewport().update()
        self.schedule_apply_filters()
        self._set_result_count_label(len(self.filtered_entries))
        if getattr(self, "_lora_base_scan_pending", False):
            self._lora_base_scan_pending = False
            QTimer.singleShot(0, self._refresh_lora_base_model_map)

    @classmethod
    def _scan_lora_base_model_snapshot(
        cls,
        roots: "list[Path]",
        referenced: "set[str]",
        progress=None,
        *,
        lost_ready=None,
        cache_path: "Path | None" = None,
        cancel_event: "Event | None" = None,
    ) -> "tuple[dict[str, str], set[str]]":
        """{lora名.lower(): BaseModel} と LOST 集合を作る（ワーカースレッド実行）。

        根拠の強い順に埋める。
        ①`{lora名}.cm-info.json` の BaseModel（一次情報。Civitai Model Converterが書く）
        ②`{lora名}.civitai.info` の baseModel
        ③ベースチェックポイントのハッシュ registry（`_build_base_hash_registry`）
        ④safetensorsヘッダー自身（architecture / ss_base_model_version / 学習時ベース名）
        ⑤LoRA名自身のトークン（illustrious / anima / il系）
        LOST 判定は冒頭のファイル名走査直後に確定するため、`lost_ready` で最速通知する。
        """
        mapping: dict[str, str] = {}
        # 未設定・不存在の探索先は判定不能。参照名をすべてLOSTにしない。
        if not any(root.is_dir() for root in roots):
            if lost_ready is not None:
                try:
                    lost_ready(set())
                except Exception:
                    pass
            return mapping, set()

        def record(name: str, base_model: str, *, overwrite: bool) -> None:
            key = lora_name_key(name)
            base_model = str(base_model or "").strip()
            if not key or not base_model:
                return
            if not overwrite:
                known = (mapping.get(key) or "").strip().lower()
                if known and known != "unknown":
                    return
            mapping[key] = base_model

        weight_index, cm_infos, civitai_infos = cls._walk_lora_files(roots)
        # 名前走査だけで LOST 集合が確定するため、重いヘッダー解析の前に即座に反映させる
        lost = cls._compute_lost_lora_names(referenced, weight_index) if weight_index else set()
        if lost_ready is not None:
            try:
                lost_ready(lost)
            except Exception:
                pass
        for cm_info in cm_infos:
            try:
                stem = cm_info.stem  # "{name}.cm-info"
                lora_name = stem[:-len(".cm-info")] if stem.endswith(".cm-info") else stem
                with cm_info.open("r", encoding="utf-8") as handle:
                    cm_data = json.load(handle)
                record(lora_name, cm_data.get("BaseModel", ""), overwrite=True)
            except Exception:
                continue
        for info in civitai_infos:
            try:
                with info.open("r", encoding="utf-8-sig") as handle:
                    info_data = json.load(handle)
                record(info.name[: -len(".civitai.info")],
                       info_data.get("baseModel", ""), overwrite=False)
            except Exception:
                continue
        if progress is not None:
            # sidecar（cm-info / civitai.info）だけで決まる分を先に反映する。
            try:
                progress(mapping)
            except Exception:
                pass
        if cancel_event is not None and cancel_event.is_set():
            return mapping, lost
        if cancel_event is not None:
            headers = cls._scan_lora_weight_headers(
                weight_index, cache_path=cache_path, cancel_event=cancel_event
            )
        else:
            headers = cls._scan_lora_weight_headers(weight_index, cache_path=cache_path)
        if cancel_event is not None and cancel_event.is_set():
            return mapping, lost
        if headers:
            try:
                registry = cls._build_base_hash_registry(headers, mapping)
                for name, (_path, fields) in headers.items():
                    base = registry.get(fields.get("new_hash") or "") or \
                        registry.get(fields.get("old_hash") or "")
                    if base:
                        record(name, base, overwrite=False)
            except Exception:
                pass
        if progress is not None:
            try:
                progress(mapping)
            except Exception:
                pass
        try:
            needed = {key for key in referenced
                      if not (mapping.get(key) or "").strip().lower()
                      or (mapping.get(key) or "").strip().lower() == "unknown"}
            for key in needed:
                target = weight_index.get(key)
                guessed = ""
                if target is not None:
                    guessed = cls._classify_safetensor_header(target)
                if not guessed:
                    guessed = cls._base_model_from_name(key)
                if guessed:
                    mapping[key] = guessed
        except Exception:
            pass
        return mapping, lost

    def _repopulate_model_filter_combo(self) -> None:
        """固定リストにせず、LoRAフォルダに実在するBaseModelだけを列挙する。"""
        combo = self.model_filter_combo
        previous = combo.currentData() if combo.count() else None
        display: dict[str, str] = {}
        for base_model in self._lora_base_model_map.values():
            text = str(base_model or "").strip()
            if not text or text.lower() == "unknown":
                continue
            display.setdefault(text.lower(), text)
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem("すべて", "")
            for key in sorted(display):
                combo.addItem(display[key], key)
            combo.addItem("LoRAなし", NOLORA_FILTER)
            combo.setCurrentIndex(max(combo.findData(previous or ""), 0))
        finally:
            combo.blockSignals(False)

    def _entry_base_models(self, entry: WildcardEntry) -> set[str]:
        """エントリが使うLoRAのBaseModel集合（cm-info.jsonの値を小文字化）。Unknownは除外。"""
        models: set[str] = set()
        for name in entry.lora_names or []:
            base_model = (self._lora_base_model_map.get(lora_name_key(name)) or "").strip().lower()
            if base_model and base_model != "unknown":
                models.add(base_model)
        return models

    def _populate_lora_cloud(self) -> None:
        previously_checked = {
            str(item.data(Qt.UserRole) or "")
            for i in range(self.lora_cloud.count())
            if (item := self.lora_cloud.item(i)) is not None and item.checkState() == Qt.Checked
        }
        self.lora_cloud.blockSignals(True)
        try:
            self.lora_cloud.clear()
            all_lora: dict[str, int] = {}
            for entry in self.entries:
                for name in entry.lora_names:
                    all_lora[name] = all_lora.get(name, 0) + 1
            any_checked = False
            for name, count in sorted(all_lora.items(), key=lambda x: -x[1]):
                label = f"{name} ({count})"
                item = QListWidgetItem(label)
                item.setToolTip(label)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                checked = name in previously_checked
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                if checked:
                    any_checked = True
                item.setData(Qt.UserRole, name)
                self.lora_cloud.addItem(item)
            self.lora_deselect_all.setEnabled(any_checked)
        finally:
            self.lora_cloud.blockSignals(False)
        self._filter_lora_cloud(self.lora_filter_search.text())

    def _filter_lora_cloud(self, text: str) -> None:
        compiled = compile_simple_text_query(text)
        for index in range(self.lora_cloud.count()):
            item = self.lora_cloud.item(index)
            name = str(item.data(Qt.UserRole) or "")
            item.setHidden(not compiled.is_empty and not compiled.matches(name))

    def _on_lora_deselect_all(self, checked: bool = True) -> None:
        self.lora_cloud.blockSignals(True)
        for i in range(self.lora_cloud.count()):
            self.lora_cloud.item(i).setCheckState(Qt.Unchecked)
        self.lora_cloud.blockSignals(False)
        self.lora_deselect_all.setEnabled(False)
        self.schedule_apply_filters()

    def _on_lora_item_changed(self, item: QListWidgetItem) -> None:
        any_checked = any(
            self.lora_cloud.item(i).checkState() == Qt.Checked
            for i in range(self.lora_cloud.count())
        )
        self.lora_deselect_all.setEnabled(any_checked)
        self.schedule_apply_filters()

    def _show_lora_cloud_context_menu(self, pos) -> None:
        item = self.lora_cloud.itemAt(pos)
        if not item:
            return
        menu = QMenu(self)
        toggle_action = menu.addAction("チェック切替")
        action = menu.exec(self.lora_cloud.viewport().mapToGlobal(pos))
        if action == toggle_action:
            current = item.checkState()
            item.setCheckState(Qt.Unchecked if current == Qt.Checked else Qt.Checked)

    def _check_lora_in_cloud(self, name: str) -> None:
        for i in range(self.lora_cloud.count()):
            item = self.lora_cloud.item(i)
            if item.data(Qt.UserRole) == name:
                item.setCheckState(Qt.Checked)
                self.lora_cloud.scrollToItem(item)
                return

    def _show_folder_context_menu(self, pos) -> None:
        item = self.folder_tree.itemAt(pos)
        if item is None:
            return
        self.folder_tree.setCurrentItem(item)
        folder_key = self._folder_item_key(item)
        is_fav_node = folder_key == "__favorites__" or folder_key.startswith("__favorites__/")
        menu = QMenu(self)
        open_action = menu.addAction("エクスプローラーで開く")
        new_action = None
        rename_action = None
        move_action = None
        delete_action = None
        if not is_fav_node:
            menu.addSeparator()
            new_action = menu.addAction("新規フォルダ...")
            if folder_key:
                rename_action = menu.addAction("名前を変更...")
                move_action = menu.addAction("移動...")
                delete_action = menu.addAction("このフォルダを削除")
        chosen = menu.exec(self.folder_tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == new_action:
            self._create_folder_from_tree(folder_key)
            return
        if chosen == rename_action:
            self._rename_folder_from_tree(folder_key)
            return
        if chosen == move_action:
            self._show_move_folder_dialog_for_folder(folder_key)
            return
        if chosen == delete_action:
            self._delete_folder_from_tree(folder_key)
            return
        if chosen != open_action:
            return
        base = Path(self.settings.library_root)
        # folder_key は POSIX 区切り（"/"）なので OS 非依存に合成する。
        # 以前は folder_key.replace("/", "\\") を使って Windows 専用になっていた。
        if folder_key == "__favorites__":
            target = base
        elif is_fav_node:
            sub = folder_key[len("__favorites__/"):]
            target = base / Path(*sub.split("/"))
        else:
            target = base if not folder_key else base / Path(*folder_key.split("/"))
        from .ui_utils import open_in_file_manager
        if target.exists():
            open_in_file_manager(target)
        else:
            self._show_info("フォルダ", f"フォルダが見つかりません:\n{target}")

    def _create_folder_from_tree(self, parent_key: str) -> None:
        name, ok = QInputDialog.getText(self, "新規フォルダ", "フォルダ名:")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        try:
            new_key = self.repo.create_folder(self.settings, parent_key, name)
        except Exception as exc:
            self._show_error("フォルダ作成エラー", str(exc))
            return
        self._rebuild_folder_maps()
        self.current_folder_prefix = new_key
        self._rebuild_folder_tree()
        self.apply_filters()
        self.statusBar().showMessage(f"フォルダを作成しました: {new_key}", 4000)

    def _rename_folder_from_tree(self, folder_key: str) -> None:
        if not folder_key:
            return
        old_name = folder_key.split("/")[-1]
        new_name, ok = QInputDialog.getText(self, "フォルダ名の変更", "新しい名前:", text=old_name)
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name or new_name == old_name:
            return
        parent = "/".join(folder_key.split("/")[:-1])
        new_key = f"{parent}/{new_name}" if parent else new_name
        try:
            self.repo.rename_folder(self.settings, folder_key, new_name)
        except Exception as exc:
            self._show_error("フォルダ名の変更エラー", str(exc))
            return
        self._rewrite_paths_after_folder_op(folder_key, new_key)
        if self.current_folder_prefix == folder_key:
            self.current_folder_prefix = new_key
        elif self.current_folder_prefix.startswith(folder_key + "/"):
            self.current_folder_prefix = new_key + self.current_folder_prefix[len(folder_key):]
        self._rebuild_folder_maps()
        self._rebuild_folder_tree()
        self.apply_filters()
        self.statusBar().showMessage(f"フォルダ名を変更しました: {folder_key} → {new_key}", 5000)

    def _show_move_folder_dialog_for_folder(self, src_key: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("移動先のフォルダを選択")
        dialog.setMinimumSize(350, 450)
        dialog.setStyleSheet(self.styleSheet())

        layout = QVBoxLayout(dialog)

        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setRootIsDecorated(True)
        tree.setIndentation(12)
        tree.setAnimated(False)
        tree.setExpandsOnDoubleClick(True)

        root = QTreeWidgetItem(["(all)"])
        root.setData(0, Qt.UserRole, "")
        root.setIcon(0, self.style().standardIcon(QStyle.SP_DirHomeIcon))
        tree.addTopLevelItem(root)

        self._populate_folder_tree_items(root, "", exclude_key=src_key)
        tree.expandItem(root)

        layout.addWidget(tree)

        button_layout = QHBoxLayout()
        move_btn = QPushButton("移動")
        cancel_btn = QPushButton("キャンセル")
        move_btn.setDefault(True)
        button_layout.addStretch()
        button_layout.addWidget(move_btn)
        button_layout.addWidget(cancel_btn)
        layout.addLayout(button_layout)

        cancel_btn.clicked.connect(dialog.reject)
        move_btn.clicked.connect(dialog.accept)

        tree.setCurrentItem(root)

        if dialog.exec() != QDialog.Accepted:
            return

        selected = tree.currentItem()
        if not selected:
            return
        dest_folder = str(selected.data(0, Qt.UserRole) or "")
        self._move_folder_to(src_key, dest_folder)

    def _on_folder_tree_move_requested(self, src_key: str, dest_parent_key: str) -> None:
        self._move_folder_to(src_key, dest_parent_key)

    def _move_folder_to(self, src_key: str, dest_parent_key: str) -> None:
        if not src_key or src_key == "__favorites__" or src_key.startswith("__favorites__/"):
            return
        if dest_parent_key == "__favorites__" or dest_parent_key.startswith("__favorites__/"):
            self._show_info("フォルダ移動", "お気に入りツリーへは移動できません。")
            return
        if dest_parent_key == src_key or dest_parent_key.startswith(src_key + "/"):
            self._show_info("フォルダ移動", "自分自身または子フォルダへは移動できません。")
            return
        name = src_key.split("/")[-1]
        new_key = f"{dest_parent_key}/{name}" if dest_parent_key else name
        if new_key == src_key:
            return
        result = self._ask_yes_no(
            "フォルダ移動",
            f"以下のフォルダを移動しますか？\n\n{src_key}\n→ {new_key}\n\n配下の wildcard とサムネイルも一緒に移動されます。",
            default_button=QMessageBox.Yes,
        )
        if result != QMessageBox.Yes:
            return
        try:
            self.repo.move_folder(self.settings, src_key, dest_parent_key)
        except Exception as exc:
            self._show_error("フォルダ移動エラー", str(exc))
            return
        self._rewrite_paths_after_folder_op(src_key, new_key)
        if self.current_folder_prefix == src_key:
            self.current_folder_prefix = new_key
        elif self.current_folder_prefix.startswith(src_key + "/"):
            self.current_folder_prefix = new_key + self.current_folder_prefix[len(src_key):]
        self._rebuild_folder_maps()
        self._rebuild_folder_tree()
        self.apply_filters()
        self.statusBar().showMessage(f"フォルダを移動しました: {src_key} → {new_key}", 5000)

    def _rewrite_paths_after_folder_op(self, old_key: str, new_key: str) -> None:
        """フォルダ rename/move 後に、メモリ上のお気に入りとエントリのパスを書き換える。"""
        library_root = _safe_resolve_path(Path(self.settings.library_root))
        thumbnail_root = _safe_resolve_path(Path(self.settings.thumbnail_root))

        def _abs(root: Path, key: str) -> str:
            if not key:
                return str(root)
            return str(_safe_resolve_path(root / Path(*key.split("/"))))

        old_abs = _abs(library_root, old_key)
        new_abs = _abs(library_root, new_key)
        old_rel_prefix = old_key + "/" if old_key else ""

        # お気に入り(abs_path)のプレフィックスを書き換える
        # ※ list_model.favorite_paths と同一オブジェクトを共有しているため、
        # セットを差し替えず in-place で更新する。
        rewritten_favs: set[str] = set()
        for path in self.favorite_paths:
            if path == old_abs or path.startswith(old_abs + os.sep):
                rewritten_favs.add(new_abs + path[len(old_abs):])
            else:
                rewritten_favs.add(path)
        if rewritten_favs != self.favorite_paths:
            self.favorite_paths.clear()
            self.favorite_paths.update(rewritten_favs)
            self._save_favorites()

        # 本文キャッシュのキーも追随させる
        if hasattr(self, "_content_load_cache"):
            updated_cache: OrderedDict[str, str] = OrderedDict()
            for cached_abs, cached_text in self._content_load_cache.items():
                if cached_abs == old_abs or cached_abs.startswith(old_abs + os.sep):
                    updated_cache[new_abs + cached_abs[len(old_abs):]] = cached_text
                else:
                    updated_cache[cached_abs] = cached_text
            self._content_load_cache = updated_cache

        new_entries: list[WildcardEntry] = []
        current_old_abs = self.current_entry.abs_path if self.current_entry is not None else None
        for entry in self.entries:
            if entry.folder != old_key and not (old_rel_prefix and entry.folder.startswith(old_rel_prefix)):
                new_entries.append(entry)
                continue
            rest = entry.rel_path[len(old_rel_prefix):] if old_rel_prefix else entry.rel_path
            new_rel = f"{new_key}/{rest}" if new_key else rest
            old_rel = entry.rel_path
            rel_parent = Path(new_rel).parent
            posix_parent = rel_parent.as_posix()
            new_folder = "" if posix_parent == "." else posix_parent
            new_abs_path = str(_safe_resolve_path(Path(new_abs) / Path(*rest.split("/"))))
            new_thumb = entry.thumbnail_path
            if entry.thumbnail_path:
                thumb_dir = thumbnail_root if posix_parent == "." else (thumbnail_root / rel_parent)
                new_thumb = str(_safe_resolve_path(thumb_dir / Path(entry.thumbnail_path).name))
            new_search = entry.search_text.replace(old_rel.lower(), new_rel.lower(), 1)
            # インプレース変更せず新インスタンスを生成し、list_model.set_entries が差分検知できるようにする
            updated = replace(
                entry,
                rel_path=new_rel,
                abs_path=new_abs_path,
                folder=new_folder,
                thumbnail_path=new_thumb,
                search_text=new_search,
            )
            new_entries.append(updated)
            if current_old_abs is not None and entry.abs_path == current_old_abs:
                self.current_entry = updated
        self.entries = new_entries
        self._rebuild_entry_indexes()

    def _delete_folder_from_tree(self, folder_key: str) -> None:
        if not folder_key:
            self._show_info("フォルダ削除", "保存先ルートは削除できません。")
            return
        result = self._ask_yes_no(
            "フォルダ削除",
            f"以下のフォルダをゴミ箱に移動しますか？\n\n{folder_key}\n\n配下の wildcard と thumbnail もフォルダごとゴミ箱に移動されます。",
            default_button=QMessageBox.No,
        )
        if result != QMessageBox.Yes:
            return
        try:
            stats = self.repo.delete_folder(self.settings, folder_key)
            library_root = _safe_resolve_path(Path(self.settings.library_root))
            deleted_abs = str(_safe_resolve_path(library_root / Path(*folder_key.strip().replace("\\", "/").strip("/").split("/"))))
            deleted_prefix = os.path.normcase(deleted_abs + os.sep)
            deleted_exact = os.path.normcase(deleted_abs)
            remaining_favs = {
                path for path in self.favorite_paths
                if os.path.normcase(path) != deleted_exact
                and not os.path.normcase(path).startswith(deleted_prefix)
            }
            if remaining_favs != self.favorite_paths:
                self.favorite_paths.clear()
                self.favorite_paths.update(remaining_favs)
                self._save_favorites()
            # メモリ上のエントリとツリーを即時更新（空フォルダ削除時もツリーに残らない）
            clean_key = folder_key.strip().replace("\\", "/").strip("/")
            prefix = clean_key + "/"
            self.entries = [
                e for e in self.entries
                if e.folder != clean_key and not e.folder.startswith(prefix)
            ]
            if self.current_entry is not None and (
                self.current_entry.folder == clean_key or self.current_entry.folder.startswith(prefix)
            ):
                self.current_entry = None
            self.current_folder_prefix = ""
            self._rebuild_entry_indexes()
            self._rebuild_folder_maps()
            self._rebuild_folder_tree()
            self.apply_filters()
            self.rescan_library()
            self.statusBar().showMessage(
                f"フォルダをゴミ箱に移動しました: wildcard={stats['wildcards']} thumbnail={stats['thumbnails']}",
                6000,
            )
        except Exception as exc:
            self._show_error("フォルダ削除エラー", str(exc))

    def _collect_card_trash_paths(self, entry: WildcardEntry) -> list[Path]:
        """カード本体・sidecar・全サムネイル頁・退避ファイルを重複なしで列挙する。"""
        txt_path = Path(entry.abs_path)
        sidecar_path = sidecar_metadata_path(txt_path)
        thumb_path = Path(entry.thumbnail_path) if entry.thumbnail_path else None
        paths: list[Path] = [txt_path, sidecar_path]
        seen_keys: set[str] = {os.path.normcase(str(p)) for p in paths}
        thumb_root = Path(self.settings.thumbnail_root)
        gallery_names = lookup_thumbnail_gallery(
            build_thumbnail_gallery_index(
                thumbnail_folder_listing(thumb_root, entry.rel_path)
            ),
            entry.stem,
        )
        thumb_dir = thumb_root / Path(entry.rel_path).parent
        extra_paths: list[Path] = [thumb_dir / name for name in gallery_names]
        if thumb_path is not None:
            extra_paths.append(thumb_path)
        # C4: サムネイル退避もカードと一緒にゴミ箱へ移す（取り残すと同じ名前の再作成時に誤復元する）
        extra_paths.append(thumbnail_backup_destination(thumb_root, entry.rel_path))
        for candidate in extra_paths:
            key = os.path.normcase(str(candidate))
            if key not in seen_keys:
                seen_keys.add(key)
                paths.append(candidate)
        return paths

    def _rename_card(self, entry: WildcardEntry) -> None:
        if self.current_entry is not None and self.current_entry.abs_path == entry.abs_path:
            if not self._confirm_discard_or_save_if_needed():
                return
        old_name = entry.stem
        new_name, ok = QInputDialog.getText(
            self, "名前を変更", "新しい名前:", text=old_name
        )
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        new_name = new_name.strip()
        if (
            new_name in (".", "..")
            or any(c in new_name for c in '<>:"/\\|?*')
            or any(ord(c) < 32 for c in new_name)
        ):
            QMessageBox.warning(self, "名前変更エラー", "ファイル名に使用できない文字が含まれています。")
            return
        try:
            src_txt = Path(entry.abs_path)
            src_sidecar = sidecar_metadata_path(src_txt)
            src_thumb = Path(entry.thumbnail_path) if entry.thumbnail_path else None
            thumb_root = _safe_resolve_path(Path(self.settings.thumbnail_root))
            rel_parent = Path(entry.rel_path).parent
            thumb_dir = src_thumb.parent if src_thumb is not None else (
                thumb_root if rel_parent == Path(".") else (thumb_root / rel_parent)
            )
            gallery_names = lookup_thumbnail_gallery(
                build_thumbnail_gallery_index(
                    thumbnail_folder_listing(thumb_root, entry.rel_path)
                ),
                old_name,
            )
            gallery_sources = [thumb_dir / name for name in gallery_names]
            if src_thumb is not None and src_thumb.exists() and not any(
                os.path.normcase(str(p)) == os.path.normcase(str(src_thumb)) for p in gallery_sources
            ):
                gallery_sources.insert(0, src_thumb)

            new_txt = src_txt.with_stem(new_name)
            new_sidecar = sidecar_metadata_path(new_txt)
            gallery_targets = [path.with_name(new_name + path.name[len(old_name):]) for path in gallery_sources]

            if new_txt.exists() and os.path.normcase(str(new_txt)) != os.path.normcase(str(src_txt)):
                QMessageBox.warning(self, "名前変更エラー", f"同名のファイルが既に存在します:\n{new_txt.name}")
                return
            if new_sidecar.exists() and os.path.normcase(str(new_sidecar)) != os.path.normcase(str(src_sidecar)):
                QMessageBox.warning(self, "名前変更エラー", f"同名のsidecarが既に存在します:\n{new_sidecar.name}")
                return
            source_norm_set = {os.path.normcase(str(p)) for p in gallery_sources}
            collisions = [target for target in gallery_targets if target.exists() and os.path.normcase(str(target)) not in source_norm_set]
            if collisions:
                QMessageBox.warning(self, "名前変更エラー", f"同名のサムネイルが既に存在します:\n{collisions[0].name}")
                return

            # C4: サムネイル退避も新しい名前に追随させる
            backup_source = thumbnail_backup_destination(thumb_root, entry.rel_path)
            new_rel_path = f"{rel_parent.as_posix()}/{new_name}.txt" if rel_parent != Path(".") else f"{new_name}.txt"
            backup_target = thumbnail_backup_destination(thumb_root, new_rel_path)
            if backup_target.exists() and os.path.normcase(str(backup_target)) != os.path.normcase(str(backup_source)):
                QMessageBox.warning(self, "名前変更エラー", f"同名のサムネイル退避が既に存在します:\n{backup_target.name}")
                return

            src_txt.rename(new_txt)
            if src_sidecar.exists():
                src_sidecar.rename(new_sidecar)
            for source, target in zip(gallery_sources, gallery_targets):
                if source.exists():
                    source.rename(target)
            if backup_source.exists():
                backup_target.parent.mkdir(parents=True, exist_ok=True)
                backup_source.rename(backup_target)

            if hasattr(self, "_content_load_cache"):
                self._content_load_cache.pop(entry.abs_path, None)
            if entry.abs_path in self.favorite_paths:
                self.favorite_paths.discard(entry.abs_path)
                self.favorite_paths.add(str(_safe_resolve_path(new_txt)))
                self._save_favorites()

            self.repo.delete_entry(entry.abs_path)
            updated = self.repo.refresh_entry(self.settings, new_txt)
            if self.current_entry is not None and self.current_entry.abs_path == entry.abs_path:
                self.current_entry = updated

            self.load_cached_entries()
            self.statusBar().showMessage(f"名前を '{new_name}' に変更しました。", 6000)
        except Exception as exc:
            QMessageBox.critical(self, "名前変更エラー", str(exc))

    def _move_to_trash(self, path: Path) -> bool:
        return move_to_trash(path)

    def _delete_selected_cards(self, entries: list[WildcardEntry] | None = None) -> None:
        # QAction.triggered は checked(bool) を渡してくるため、list 以外は無視する
        if not isinstance(entries, list):
            entries = None
        if entries is None:
            entries = self._selected_card_entries(self.current_entry)
        entries = [e for e in entries if e is not None]
        if not entries:
            return

        count = len(entries)
        names = "\n".join(f"  {e.rel_path}" for e in entries[:10])
        if count > 10:
            names += f"\n  ... 他 {count - 10} 件"
        result = self._ask_yes_no(
            "カード削除",
            f"以下の {count} 件をゴミ箱に移動しますか？\n\n{names}\n\n関連するサムネイルと sidecar もゴミ箱に移動されます。",
            default_button=QMessageBox.No,
        )
        if result != QMessageBox.Yes:
            return

        # Yes を押した瞬間に一覧から消す（体感速度優先）。実ファイルのゴミ箱移動と
        # DB削除はこの直後のイベントループで行う。失敗したカードは再読込で戻る。
        removed_paths = {e.abs_path for e in entries}
        self.entries = [e for e in self.entries if e.abs_path not in removed_paths]
        for path in removed_paths:
            self.entry_by_path.pop(path, None)
            self.search_cache.pop(path, None)
        if self.current_entry is not None and self.current_entry.abs_path in removed_paths:
            self.current_entry = None
            self._clear_detail()
        self.apply_filters()
        # 実ファイル削除（ゴミ箱移動）より先に、消えた状態を確実に描画する
        self.card_view.viewport().repaint()
        self.statusBar().showMessage(f"{count} 件をゴミ箱に移動しています...", 0)
        QTimer.singleShot(0, lambda: self._delete_card_files(entries))

    def _delete_card_files(self, entries: list[WildcardEntry]) -> None:
        """一覧から消したカードの実ファイルをゴミ箱へ移し、DB から削除する。

        ゴミ箱移動に失敗したエントリは DB 行を消さない（次回読込でカードが
        戻り、削除できなかったことが分かる）。完全消去はせずゴミ箱行きのみ。
        """
        errors: list[str] = []
        deleted_count = 0
        favorites_changed = False
        for entry in entries:
            entry_errors: list[str] = []
            for path in self._collect_card_trash_paths(entry):
                if not path.exists():
                    continue
                if not self._move_to_trash(path):
                    entry_errors.append(str(path))
            if entry_errors:
                errors.extend(entry_errors)
                # 実ファイルが残っている以上 DB 行も残す（再読込でカードが戻る）
                continue
            try:
                self.repo.delete_entry(entry.abs_path)
                if entry.abs_path in self.favorite_paths:
                    self.favorite_paths.discard(entry.abs_path)
                    favorites_changed = True
                deleted_count += 1
            except Exception as exc:
                errors.append(f"{entry.rel_path}: {exc}")

        if favorites_changed:
            self._save_favorites()

        if errors:
            self._show_error(
                "削除エラー",
                f"次のファイルをゴミ箱に移動できませんでした:\n\n{chr(10).join(errors[:20])}"
                + (f"\n... 他 {len(errors) - 20} 件" if len(errors) > 20 else ""),
            )
        self.statusBar().showMessage(f"{deleted_count} 件のカードをゴミ箱に移動しました。", 6000)

        self.load_cached_entries()

    def _choose_move_conflict_policy(
        self, conflicts: list[WildcardEntry], folder_display: str
    ) -> str | None:
        """C2: 移動先に同名カードがある場合の扱いを選ぶ。既定はスキップ（既存保護）。"""
        names = "\n".join(f"  {entry.name}" for entry in conflicts[:10])
        if len(conflicts) > 10:
            names += f"\n  ... 他 {len(conflicts) - 10} 件"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("カード移動の重複確認")
        box.setText(
            f"移動先「{folder_display}」に同名カードが {len(conflicts)} 件あります。\n\n"
            f"{names}\n\n"
            "重複するファイルの扱いを選んでください。"
        )
        btn_skip = box.addButton("スキップ（既存を残す）", QMessageBox.AcceptRole)
        btn_rename = box.addButton("別名で移動", QMessageBox.ActionRole)
        btn_overwrite = box.addButton("上書き（既存をゴミ箱へ）", QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("キャンセル", QMessageBox.RejectRole)
        box.setDefaultButton(btn_skip)
        box.setEscapeButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_skip:
            return "skip"
        if clicked is btn_rename:
            return "rename"
        if clicked is btn_overwrite:
            return "overwrite"
        return None

    def _move_entries_to_folder(self, entries: list[WildcardEntry], dest_folder: str) -> None:
        if not entries:
            return

        # 既に移動先にあるカードは対象から除く（混在選択でも残りを正しく動かす）
        entries = [e for e in entries if e.folder != dest_folder]
        if not entries:
            self.statusBar().showMessage("選択したカードは既にそのフォルダにあります。", 4000)
            return

        count = len(entries)
        folder_display = dest_folder or "(all)"
        result = self._ask_yes_no(
            "カード移動",
            f"以下の {count} 件を「{folder_display}」に移動しますか？\n\n"
            + "\n".join(f"  {e.rel_path}" for e in entries[:10])
            + (f"\n  ... 他 {count - 10} 件" if count > 10 else ""),
        )
        if result != QMessageBox.Yes:
            return

        conflict_policy = "error"
        try:
            conflicts = self.repo.find_move_conflicts(self.settings, entries, dest_folder)
        except Exception as exc:
            self._show_error("移動エラー", str(exc))
            return
        if conflicts:
            chosen = self._choose_move_conflict_policy(conflicts, folder_display)
            if chosen is None:
                return
            conflict_policy = chosen

        errors: list[str] = []
        moved = 0
        skipped = 0
        moved_entries: dict[str, WildcardEntry] = {}
        for entry in entries:
            try:
                old_abs = entry.abs_path
                new_entry = self.repo.move_entry(
                    self.settings, entry, dest_folder, conflict_policy=conflict_policy
                )
                if new_entry is None:
                    skipped += 1
                    continue
                moved_entries[old_abs] = new_entry
                if hasattr(self, "_content_load_cache"):
                    self._content_load_cache.pop(old_abs, None)
                    self._content_load_cache.pop(new_entry.abs_path, None)
                # お気に入りは abs_path で管理しているため、移動後も追従させる。
                # 上書き移動で移動元がお気に入りでない場合は、上書きされた旧カードのお気に入り登録を外す。
                if old_abs in self.favorite_paths:
                    self.favorite_paths.discard(old_abs)
                    self.favorite_paths.add(new_entry.abs_path)
                elif conflict_policy == "overwrite":
                    self.favorite_paths.discard(new_entry.abs_path)
                moved += 1
            except Exception as exc:
                errors.append(f"{entry.name}: {exc}")

        if errors:
            self._show_error("移動エラー", f"次のファイルの移動に失敗しました:\n\n{chr(10).join(errors)}")
        if moved:
            self._save_favorites()
            # 詳細ペインが移動したカードを表示していた場合、移動先へ追従させる
            if self.current_entry is not None and self.current_entry.abs_path in moved_entries:
                self.current_entry = moved_entries[self.current_entry.abs_path]
        if skipped:
            self.statusBar().showMessage(
                f"{moved} 件を「{folder_display}」に移動しました（スキップ {skipped} 件）。", 6000
            )
        else:
            self.statusBar().showMessage(f"{moved} 件のカードを「{folder_display}」に移動しました。", 6000)
        self.load_cached_entries()

    def schedule_apply_filters(self) -> None:
        self.filter_timer.start()

    def _record_search_history(self, query: str | None = None) -> None:
        """C6: 確定した検索語を履歴（直近10件）へ保存し、ui_state へ永続化する。"""
        text = self.search_edit.text() if query is None else query
        updated = add_search_history(list(self.settings.search_history), text, limit=10)
        if updated == list(self.settings.search_history):
            return
        self.settings.search_history = updated
        completer = getattr(self, "_search_completer", None)
        if completer is not None:
            completer.model().setStringList(updated)
        try:
            self.ui_state_store.save(self.settings)
        except Exception:
            log.debug("検索履歴の保存に失敗しました", exc_info=True)

    def _search_by_tag(self, tag: str) -> None:
        """タグ右クリックメニュー「検索」: 検索欄に語を入れてカード一覧を絞り込む"""
        self.search_edit.setText(tag)  # 変化があれば textChanged 経由で schedule される
        self._record_search_history(tag)
        self.search_edit.setFocus()
        self.schedule_apply_filters()

    def _is_entry_natural_sentence(self, entry: WildcardEntry) -> bool:
        cached = self._natural_sentence_cache.get(entry.abs_path)
        if cached is not None:
            return cached
        line = entry.first_line or ""
        if not line and entry.content:
            line = extract_prompt_line(entry.content)
        result = bool(is_natural_sentence_line(line))
        self._natural_sentence_cache[entry.abs_path] = result
        return result

    def _clear_search_history(self) -> None:
        self.settings.search_history = []
        completer = getattr(self, "_search_completer", None)
        if completer is not None:
            completer.model().setStringList([])
        try:
            self.ui_state_store.save(self.settings)
        except Exception:
            log.debug("検索履歴のクリア保存に失敗しました", exc_info=True)

    def _apply_search_option_change(self) -> None:
        self._update_search_options_button()
        self.apply_filters()

    def _reset_search_options(self) -> None:
        self.search_options.reset()
        self._apply_search_option_change()

    def _update_search_options_button(self) -> None:
        btn = getattr(self, "search_options_button", None)
        if btn is None:
            return
        opts = self.search_options
        count = opts.active_count()
        if count <= 0:
            btn.setText(i18n.tr("検索オプション"))
            btn.setStyleSheet(theme.button("secondary", content_height=UI_BUTTON_HEIGHT))
            btn.setToolTip(i18n.tr("検索対象・一致方法・サムネイル有無・形式・検索履歴"))
            return
        btn.setText(i18n.tr("検索オプション ({count})").format(count=count))
        btn.setStyleSheet(
            f"QPushButton {{"
            f"background: {theme.SELECTED};"
            f"color: {theme.TEXT};"
            f"border: 1px solid {theme.ACCENT};"
            f"border-radius: {theme.RADIUS_CONTROL}px;"
            f"padding: 0px {theme.BUTTON_PADDING_X}px;"
            f"font-size: {theme.FONT_SIZE}px;"
            f"font-weight: 600;"
            f"min-height: {UI_BUTTON_HEIGHT}px;"
            f"max-height: {UI_BUTTON_HEIGHT}px;"
            f"}}"
            f"QPushButton:hover {{ background: {theme.HOVER_BG}; }}"
        )
        scope_labels = {
            "all": i18n.tr("すべて（既定）"),
            "name": i18n.tr("ファイル名のみ"),
            "body": i18n.tr("本文のみ"),
            "tag": i18n.tr("カスタムタグのみ"),
            "lora": i18n.tr("LoRA名のみ"),
        }
        mode_labels = {
            "and": i18n.tr("AND / 演算子検索（既定）"),
            "or": i18n.tr("OR 検索（いずれかに一致）"),
            "regex": i18n.tr("正規表現 (Regex)"),
        }
        thumb_labels = {
            "with": i18n.tr("サムネありのみ"),
            "without": i18n.tr("サムネなしのみ"),
        }
        format_labels = {
            "natural": i18n.tr("自然文のみ"),
            "tags": i18n.tr("タグ形式のみ"),
        }
        lines: list[str] = []
        if opts.scope != "all":
            lines.append(f"{i18n.tr('検索対象')}: {scope_labels[opts.scope]}")
        if opts.mode != "and":
            lines.append(f"{i18n.tr('一致方法')}: {mode_labels[opts.mode]}")
        if opts.whole_word:
            lines.append(i18n.tr("単語単位で一致（英単語）"))
        if opts.search_all_folders:
            lines.append(i18n.tr("検索時は全フォルダを対象"))
        if opts.favorites_only:
            lines.append(i18n.tr("お気に入りのみ"))
        if opts.thumbnail_filter in thumb_labels:
            lines.append(f"{i18n.tr('サムネイル')}: {thumb_labels[opts.thumbnail_filter]}")
        if opts.format_filter in format_labels:
            lines.append(f"{i18n.tr('プロンプト形式')}: {format_labels[opts.format_filter]}")
        btn.setToolTip("\n".join(lines))

    def _build_search_options_menu(self) -> QMenu:
        opts = self.search_options
        menu = QMenu(self)

        def _make_submenu(title: str) -> QMenu:
            sub = QMenu(title, menu)
            menu.addMenu(sub)
            return sub

        scope_menu = _make_submenu(i18n.tr("検索対象"))
        scope_group = QActionGroup(scope_menu)
        scope_group.setExclusive(True)
        for value, label in (
            ("all", "すべて（既定）"),
            ("name", "ファイル名のみ"),
            ("body", "本文のみ"),
            ("tag", "カスタムタグのみ"),
            ("lora", "LoRA名のみ"),
        ):
            act = scope_menu.addAction(i18n.tr(label))
            act.setCheckable(True)
            act.setChecked(opts.scope == value)
            scope_group.addAction(act)
            act.triggered.connect(lambda checked=False, v=value: (setattr(self.search_options, "scope", v), self._apply_search_option_change()))

        mode_menu = _make_submenu(i18n.tr("一致方法"))
        mode_group = QActionGroup(mode_menu)
        mode_group.setExclusive(True)
        for value, label in (
            ("and", "AND / 演算子検索（既定）"),
            ("or", "OR 検索（いずれかに一致）"),
            ("regex", "正規表現 (Regex)"),
        ):
            act = mode_menu.addAction(i18n.tr(label))
            act.setCheckable(True)
            act.setChecked(opts.mode == value)
            mode_group.addAction(act)
            act.triggered.connect(lambda checked=False, v=value: (setattr(self.search_options, "mode", v), self._apply_search_option_change()))

        act_word = menu.addAction(i18n.tr("単語単位で一致（英単語）"))
        act_word.setCheckable(True)
        act_word.setChecked(opts.whole_word)
        act_word.triggered.connect(lambda checked=False: (setattr(self.search_options, "whole_word", bool(checked)), self._apply_search_option_change()))

        menu.addSeparator()

        act_all_folders = menu.addAction(i18n.tr("検索時は全フォルダを対象"))
        act_all_folders.setCheckable(True)
        act_all_folders.setChecked(opts.search_all_folders)
        act_all_folders.triggered.connect(lambda checked=False: (setattr(self.search_options, "search_all_folders", bool(checked)), self._apply_search_option_change()))

        act_fav = menu.addAction(i18n.tr("お気に入りのみ"))
        act_fav.setCheckable(True)
        act_fav.setChecked(opts.favorites_only)
        act_fav.triggered.connect(lambda checked=False: (setattr(self.search_options, "favorites_only", bool(checked)), self._apply_search_option_change()))

        thumb_menu = _make_submenu(i18n.tr("サムネイル"))
        thumb_group = QActionGroup(thumb_menu)
        thumb_group.setExclusive(True)
        for value, label in (
            ("all", "すべて"),
            ("with", "サムネありのみ"),
            ("without", "サムネなしのみ"),
        ):
            act = thumb_menu.addAction(i18n.tr(label))
            act.setCheckable(True)
            act.setChecked(opts.thumbnail_filter == value)
            thumb_group.addAction(act)
            act.triggered.connect(lambda checked=False, v=value: (setattr(self.search_options, "thumbnail_filter", v), self._apply_search_option_change()))

        format_menu = _make_submenu(i18n.tr("プロンプト形式"))
        format_group = QActionGroup(format_menu)
        format_group.setExclusive(True)
        for value, label in (
            ("all", "すべて"),
            ("natural", "自然文のみ"),
            ("tags", "タグ形式のみ"),
        ):
            act = format_menu.addAction(i18n.tr(label))
            act.setCheckable(True)
            act.setChecked(opts.format_filter == value)
            format_group.addAction(act)
            act.triggered.connect(lambda checked=False, v=value: (setattr(self.search_options, "format_filter", v), self._apply_search_option_change()))

        menu.addSeparator()

        history_menu = _make_submenu(i18n.tr("検索履歴"))
        history = list(self.settings.search_history or [])
        if history:
            for item_text in history:
                act_hist = history_menu.addAction(item_text.replace("&", "&&"))
                act_hist.setProperty("i18n_skip", True)
                act_hist.triggered.connect(lambda checked=False, q=item_text: self._search_by_tag(q))
            history_menu.addSeparator()
            act_clear_hist = history_menu.addAction(i18n.tr("履歴をクリア"))
            act_clear_hist.triggered.connect(self._clear_search_history)
        else:
            act_empty = history_menu.addAction(i18n.tr("履歴なし"))
            act_empty.setEnabled(False)

        act_reset = menu.addAction(i18n.tr("検索オプションをリセット"))
        act_reset.setEnabled(opts.active_count() > 0)
        act_reset.triggered.connect(self._reset_search_options)
        return menu

    def _open_search_options_menu(self) -> None:
        menu = self._build_search_options_menu()
        btn = self.search_options_button
        menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _update_search_regex_error_ui(self, error: str) -> None:
        if error == self._search_regex_error:
            return
        self._search_regex_error = error
        if error:
            self.search_edit.setStyleSheet(
                theme.input_field(content_height=UI_BUTTON_HEIGHT)
                + f"\nQLineEdit {{ border: 1px solid {theme.DANGER}; }}"
            )
            self.statusBar().showMessage(i18n.tr("正規表現エラー: {error}").format(error=error), 5000)
        else:
            self.search_edit.setStyleSheet(theme.input_field(content_height=UI_BUTTON_HEIGHT))

    def apply_filters(self) -> None:
        raw_query = self.search_edit.text().strip()
        opts = self.search_options
        compiled = compile_search_query(raw_query, opts)
        self._update_search_regex_error_ui(compiled.error)
        bypass_folder = bool(opts.search_all_folders and raw_query)
        selected_abs = self.current_entry.abs_path if self.current_entry else None
        if not self.entries:
            self.filtered_entries = []
            self.list_model.set_entries([])
            self._set_result_count_label(0)
            self._clear_detail()
            return

        selected_loras: set[str] = set()
        for i in range(self.lora_cloud.count()):
            item = self.lora_cloud.item(i)
            if item.checkState() == Qt.Checked:
                name = item.data(Qt.UserRole)
                if name:
                    selected_loras.add(name)

        model_filter = ""
        combo = getattr(self, "model_filter_combo", None)
        if combo is not None:
            try:
                model_filter = str(combo.currentData() or "")
            except Exception:
                model_filter = ""

        def matches(entry: WildcardEntry) -> bool:
            if self.settings.hide_lost_cards and entry_lost_loras(entry.lora_names, self._lost_lora_names):
                return False
            if getattr(self, "_show_lost_only", False) and not entry_lost_loras(entry.lora_names, self._lost_lora_names):
                return False
            is_fav = entry.abs_path in self.favorite_paths
            if opts.favorites_only and not is_fav:
                return False
            if opts.thumbnail_filter == "with" and not entry.has_thumbnail:
                return False
            if opts.thumbnail_filter == "without" and entry.has_thumbnail:
                return False
            if opts.format_filter == "natural" and not self._is_entry_natural_sentence(entry):
                return False
            if opts.format_filter == "tags" and self._is_entry_natural_sentence(entry):
                return False
            if not bypass_folder:
                if self.current_folder_prefix == "__favorites__":
                    # お気に入りフォルダ：お気に入り登録済みのエントリのみ表示
                    if not is_fav:
                        return False
                elif self.current_folder_prefix.startswith("__favorites__/"):
                    # お気に入りツリー配下のサブフォルダ：お気に入り かつ 元フォルダ一致
                    if not is_fav:
                        return False
                    fav_sub = self.current_folder_prefix[len("__favorites__/"):]
                    if entry.folder != fav_sub and not entry.folder.startswith(f"{fav_sub}/"):
                        return False
                elif self.current_folder_prefix:
                    if entry.folder != self.current_folder_prefix and not entry.folder.startswith(f"{self.current_folder_prefix}/"):
                        return False
            if selected_loras:
                if not selected_loras.issubset(set(entry.lora_names)):
                    return False
            if model_filter == NOLORA_FILTER:
                if entry.lora_names:
                    return False
            elif model_filter:
                # 単一BaseModel一致。混在エントリはどのモデルにも含まれない
                if self._entry_base_models(entry) != {model_filter}:
                    return False
            if compiled.is_empty:
                return True
            return compiled.matches(
                entry,
                self.search_cache.get(entry.abs_path, entry.search_text),
                is_favorite=is_fav,
                is_natural_fn=lambda e=entry: self._is_entry_natural_sentence(e),
            )

        filtered = self._sort_entries([entry for entry in self.entries if matches(entry)])
        self.filtered_entries = filtered
        self.list_model.set_entries(self.filtered_entries)
        self._set_result_count_label(len(self.filtered_entries))

        if self.filtered_entries:
            if selected_abs:
                target_index = None
                for pos, entry in enumerate(self.filtered_entries):
                    if entry.abs_path == selected_abs:
                        target_index = pos
                        break
                if target_index is not None:
                    self.card_view.setCurrentIndex(self.list_model.index(target_index, 0))
                else:
                    if self.is_edit_mode and self.editor.document().isModified():
                        return
                    selection = self.card_view.selectionModel()
                    if selection is not None:
                        with QSignalBlocker(selection):
                            selection.clear()
                            self.card_view.setCurrentIndex(QModelIndex())
                    self._clear_detail()
        else:
            selection = self.card_view.selectionModel()
            if selection is not None:
                with QSignalBlocker(selection):
                    selection.clear()
                    self.card_view.setCurrentIndex(QModelIndex())
            self._clear_detail()

    def _clear_detail(self) -> None:
        self.current_entry = None
        self._set_edit_mode(False)
        self._is_content_loading = False
        self._path_label_text = "ファイル未選択"
        self._refresh_path_label()
        self._update_preview_pixmap()
        self.lora_list.clear()
        self._apply_lora_list_height(0)
        self.prompt_tags_edit.set_tags([])
        self.editor.clear()
        self._update_pin_controls_state()
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    def _on_card_selection_changed(self, current: QModelIndex, previous: QModelIndex) -> None:
        entry = self.list_model.entry_at(current)
        if entry is None:
            return
        if not self._confirm_discard_or_save_if_needed():
            if previous.isValid():
                with QSignalBlocker(self.card_view.selectionModel()):
                    self.card_view.setCurrentIndex(previous)
            return
        self.current_entry = entry
        self._show_entry(entry)

    def _on_card_double_clicked(self, index: QModelIndex) -> None:
        entry = self.list_model.entry_at(index)
        if entry is None:
            return
        self.current_entry = entry
        self._show_entry(entry)
        # 合成モード中はダブルクリックで青枠スロットへ直接セットする（Ctrl+ダブルクリックは従来通りコピー）
        if (
            self._pinned_pose_entry is not None
            and not (QApplication.queryKeyboardModifiers() & Qt.ControlModifier)
        ):
            if (
                not self.compose_quick_assign_check.isChecked()
                and entry.abs_path != self._pinned_pose_entry.abs_path
            ):
                self.assign_entry_to_compose_slot(self._compose_active_index, entry, advance=True)
            return
        # 2枚以上持つカードは「めくる」方に使い、1枚だけのカードは従来通りコピー。
        # コピー手順を失わないよう、多画像カードでも Ctrl+ダブルクリック＝コピー。
        if not (QApplication.queryKeyboardModifiers() & Qt.ControlModifier):
            page = self.list_model.flip_to_next(entry)
            if page is not None:
                self._update_preview_pixmap()
                total = self.list_model.variant_count(entry)
                self.show_toast(f"{page}/{total}枚目を表示")
                return
        # 初回ダブルクリックで未キャッシュの場合、非同期読込完了前だと editor が「読み込み中...」
        # のままコピーされてしまうため、コピー前に同期読込して本文を確定させる。
        if entry.abs_path not in self._content_load_cache:
            try:
                loaded = self.repo.load_entry_content(Path(entry.abs_path))
                self._on_entry_content_loaded(entry.abs_path, loaded)
            except Exception as exc:
                self._on_entry_content_failed(entry.abs_path, str(exc))
                return
        # トーストは copy_all_text 側が出す（LoRA欠損時は警告に差し替わる）
        self.copy_all_text(True)

    def _show_entry(self, entry: WildcardEntry) -> None:
        self._set_edit_mode(False)
        self._path_label_text = entry.rel_path
        self._refresh_path_label()
        self.lora_list.clear()
        for name in entry.lora_names:
            self.lora_list.addItem(name)
        self._apply_lora_list_height(len(entry.lora_names))
        cached_content = self._content_load_cache.get(entry.abs_path)
        if cached_content is not None:
            # H10 修正: 参照されたエントリを最新としてマーク
            self._is_content_loading = False
            self._content_load_cache.move_to_end(entry.abs_path)
            with QSignalBlocker(self.prompt_tags_edit):
                self.prompt_tags_edit.set_tags(parse_prompt_tags(cached_content))
            with QSignalBlocker(self.editor):
                self.editor.setPlainText(cached_content)
        else:
            self._is_content_loading = True
            with QSignalBlocker(self.prompt_tags_edit):
                self.prompt_tags_edit.set_tags([])
            with QSignalBlocker(self.editor):
                self.editor.setPlainText("読み込み中...")
            self._queue_entry_content_load(entry.abs_path)
        self._preview_cache_key = None
        self._update_preview_pixmap()
        self._update_pin_controls_state()
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    def _queue_entry_content_load(self, abs_path: str) -> None:
        if not hasattr(self, "_content_load_signals"):
            self._content_load_signals = EntryContentLoadSignals(self)
            self._content_load_signals.loaded.connect(self._on_entry_content_loaded)
            self._content_load_signals.failed.connect(self._on_entry_content_failed)
            self._content_load_pool = QThreadPool.globalInstance()
        self._content_request_token += 1
        # M9 修正: _pending_content_abs_path は書き込まれるだけで読み出されない
        # デッド状態変数だったため削除。token だけで十分。
        self._content_load_pool.start(EntryContentLoadTask(abs_path, self.repo, self._content_load_signals), 0)

    @Slot(str, str)
    def _on_entry_content_loaded(self, abs_path: str, content: str) -> None:
        # H10 修正: LRU キャッシュ。上限超過時は最も古いエントリを破棄。
        self._content_load_cache[abs_path] = content
        self._content_load_cache.move_to_end(abs_path)
        while len(self._content_load_cache) > self._content_load_cache_max:
            self._content_load_cache.popitem(last=False)
        # 既存エントリを更新する際も LRU 順序を更新する
        cached = self._content_load_cache.get(abs_path)
        if cached is not None:
            self._content_load_cache.move_to_end(abs_path)
        if self.current_entry is None or self.current_entry.abs_path != abs_path:
            return
        self.current_entry.content = content
        self._is_content_loading = False
        if self.editor.toPlainText() != content:
            with QSignalBlocker(self.editor):
                self.editor.setPlainText(content)
        with QSignalBlocker(self.prompt_tags_edit):
            self.prompt_tags_edit.set_tags(parse_prompt_tags(content))
        self._update_pin_controls_state()
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    @Slot(str, str)
    def _on_entry_content_failed(self, abs_path: str, message: str) -> None:
        if self.current_entry is None or self.current_entry.abs_path != abs_path:
            return
        self._is_content_loading = False
        if self.editor.toPlainText() != "":
            with QSignalBlocker(self.editor):
                self.editor.setPlainText("")
        self.editor.setPlaceholderText(f"本文の読み込みに失敗しました: {message}")
        self._update_pin_controls_state()
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    def _set_edit_mode(self, enabled: bool) -> None:
        self.is_edit_mode = enabled and self.current_entry is not None
        self.prompt_tags_edit.set_editable(self.is_edit_mode)
        self.editor.setReadOnly(not self.is_edit_mode)
        self.edit_button.setText("保存" if self.is_edit_mode else "編集")
        if self.is_edit_mode:
            self.delete_tags_button.show()
        else:
            self.delete_tags_button.hide()
            self.delete_tags_button.setEnabled(False)

    def _delete_selected_tags(self) -> None:
        if self.prompt_tags_edit.has_selected_tags():
            self.prompt_tags_edit.delete_selected_tags()
            self.delete_tags_button.setEnabled(False)

    def _update_delete_button_state(self) -> None:
        if self.is_edit_mode:
            self.delete_tags_button.setEnabled(self.prompt_tags_edit.has_selected_tags())

    def toggle_edit_mode(self) -> None:
        if not self.current_entry:
            self._show_info("編集", "先に wildcard を選択してください。")
            return
        if self.is_edit_mode:
            if self.save_current_entry():
                self._set_edit_mode(False)
            return
        if self._is_content_loading:
            self._ensure_entry_loaded_for_copy(self.current_entry)
        self._set_edit_mode(True)
        self.editor.setFocus()

    def _confirm_discard_or_save_if_needed(self) -> bool:
        if not self.is_edit_mode:
            return True
        result = self._ask_yes_no_cancel("内容編集", "保存していない変更があります。保存しますか？")
        if result == QMessageBox.Cancel:
            return False
        if result == QMessageBox.Yes:
            return self.save_current_entry()
        self._set_edit_mode(False)
        return True

    def _selected_card_entries(self, fallback: WildcardEntry | None = None) -> list[WildcardEntry]:
        """選択中のカードを重複なしで返す。選択が無ければ fallback 単体を返す。"""
        entries: list[WildcardEntry] = []
        seen_paths: set[str] = set()
        for idx in self.card_view.selectionModel().selectedIndexes():
            e = self.list_model.entry_at(idx)
            if e is not None and e.abs_path not in seen_paths:
                seen_paths.add(e.abs_path)
                entries.append(e)
        if not entries and fallback is not None:
            entries = [fallback]
        return entries

    def _show_card_context_menu(self, pos) -> None:
        index = self.card_view.indexAt(pos)
        if not index.isValid():
            return
        entry = self.list_model.entry_at(index)
        if not entry:
            return
        if not self.card_view.selectionModel().isSelected(index):
            # 右クリックしたカードが選択外なら、そのカードだけを対象にする
            # （選択済みカードへの右クリックは複数選択を保持する）
            self.card_view.setCurrentIndex(index)

        # 複数選択時は サムネイル生成 / 削除 / 移動 / お気に入り を選択した全カードへ適用する
        selected_entries = self._selected_card_entries(entry)
        if not selected_entries:
            selected_entries = [entry]
        count = len(selected_entries)
        is_multi = count > 1

        # お気に入りトグル（メニュー最上部）: 全件登録済みなら解除、そうでなければ全件追加
        all_fav = all(e.abs_path in self.favorite_paths for e in selected_entries)
        if is_multi:
            fav_label = f"★ お気に入りを解除 ({count}件)" if all_fav else f"☆ お気に入りに追加 ({count}件)"
        else:
            fav_label = "★ お気に入りを解除" if all_fav else "☆ お気に入りに追加"

        menu = QMenu(self)
        if (
            self._pinned_pose_entry is not None
            and not is_multi
            and entry.abs_path != self._pinned_pose_entry.abs_path
        ):
            slot_menu = menu.addMenu(i18n.tr("キャラ合成の枠にセット"))
            for slot_idx, slot in enumerate(self._compose_slots):
                role_label = i18n.tr(slot.label)
                suffix = f" ({slot.char_label})" if slot.char_label else ""
                slot_action = slot_menu.addAction(f"{slot_idx + 1}. {role_label}{suffix}")
                slot_action.triggered.connect(
                    lambda checked=False, idx=slot_idx, e=entry: self.assign_entry_to_compose_slot(idx, e)
                )
            menu.addSeparator()
        fav_action = menu.addAction(fav_label)
        menu.addSeparator()
        thumb_action = menu.addAction(f"サムネイル生成 ({count}件)" if is_multi else "サムネイル生成")
        assign_thumb_action = menu.addAction("サムネイルに画像を指定...")
        add_thumb_action = menu.addAction("サムネイルに画像を追加...")
        # 複数枚カードは「どの枚を消すか」を menu 上で直接選べるようにする。
        # 表示中1枚だけを消す方式だと、目的の枚へめくり当てる手順が隠れる。
        gallery_pages = self.list_model.gallery_paths(entry)
        del_thumb_action = None
        if len(gallery_pages) >= 2:
            delete_menu = menu.addMenu("サムネイルを削除...")
            shown_path = self.list_model.display_path_for(entry)
            for page_pos, page_path in enumerate(gallery_pages):
                mark = "（表示中）" if thumbnail_paths_equal(page_path, shown_path) else ""
                page_action = delete_menu.addAction(f"{page_pos + 1}枚目: {Path(page_path).name}{mark}")
                page_action.triggered.connect(
                    lambda checked=False, pos=page_pos: self.delete_thumbnail_image(entry, page_index=pos))
        else:
            del_thumb_action = menu.addAction("このサムネイルを削除...")
        del_all_thumb_action = menu.addAction("サムネイルをすべて削除...")
        restore_thumb_action = menu.addAction("前回のサムネイルに戻す...")
        random_action = menu.addAction("固定プロンプトに入れる")
        menu.addSeparator()
        copy_all_without_action = None
        if entry.lora_names:
            copy_all_action = menu.addAction("LoRAありでコピー")
            copy_all_without_action = menu.addAction("LoRAなしでコピー")
        else:
            copy_all_action = menu.addAction("コピー")
        if entry.lora_names:
            search_menu = menu.addMenu("LoRAで絞り込み")
            for name in entry.lora_names:
                action = search_menu.addAction(name)
                action.triggered.connect(lambda checked=False, n=name: self._check_lora_in_cloud(n))
        menu.addSeparator()
        explorer_action = menu.addAction("エクスプローラーで開く")
        thumb_folder_action = menu.addAction("サムネフォルダを開く")
        menu.addSeparator()
        rename_action = menu.addAction("名前を変更...")
        move_action = menu.addAction(f"移動... ({count}件)" if is_multi else "移動...")
        menu.addSeparator()
        delete_action = menu.addAction(f"削除 ({count}件)" if is_multi else "削除")
        action = menu.exec(self.card_view.viewport().mapToGlobal(pos))
        if action == fav_action:
            self._toggle_favorites(selected_entries, remove=all_fav)
        elif action == thumb_action:
            self.open_thumbnail_generation_dialog(selected_entries)
        elif action == assign_thumb_action:
            self.assign_thumbnail_from_image(entry)
        elif action == add_thumb_action:
            self.add_thumbnail_image(entry)
        elif del_thumb_action is not None and action == del_thumb_action:
            self.delete_thumbnail_image(entry)
        elif action == del_all_thumb_action:
            self.delete_thumbnail_image(entry, all_pages=True)
        elif action == restore_thumb_action:
            self.restore_previous_thumbnail(entry)
        elif action == random_action:
            self.open_random_generation(entry)
        elif action == copy_all_action:
            self._ensure_entry_loaded_for_copy(entry)
            self.copy_all_text(True)
        elif copy_all_without_action is not None and action == copy_all_without_action:
            self._ensure_entry_loaded_for_copy(entry)
            self.copy_all_text(False)
        elif action == explorer_action:
            self._open_in_explorer(entry)
        elif action == thumb_folder_action:
            self._open_thumbnail_folder(entry)
        elif action == rename_action:
            self._rename_card(entry)
        elif action == move_action:
            self._show_move_folder_dialog(selected_entries)
        elif action == delete_action:
            self._delete_selected_cards(selected_entries)

    def _show_move_folder_dialog(self, entries: list[WildcardEntry] | None = None) -> None:
        if entries is None:
            indexes = self.card_view.selectionModel().selectedIndexes()
            if not indexes:
                if self.current_entry:
                    idx = self.filtered_entries.index(self.current_entry)
                    indexes = [self.list_model.index(idx, 0)]
                else:
                    return

            entries = [self.list_model.entry_at(idx) for idx in indexes]
            entries = [e for e in entries if e is not None]
        if not entries:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("移動先のフォルダを選択")
        dialog.setMinimumSize(350, 450)
        dialog.setStyleSheet(self.styleSheet())

        layout = QVBoxLayout(dialog)

        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setRootIsDecorated(True)
        tree.setIndentation(12)
        tree.setAnimated(False)
        tree.setExpandsOnDoubleClick(True)

        root = QTreeWidgetItem(["(all)"])
        root.setData(0, Qt.UserRole, "")
        root.setIcon(0, self.style().standardIcon(QStyle.SP_DirHomeIcon))
        tree.addTopLevelItem(root)

        self._populate_folder_tree_items(root, "")
        tree.expandItem(root)

        layout.addWidget(tree)

        button_layout = QHBoxLayout()
        move_btn = QPushButton("移動")
        cancel_btn = QPushButton("キャンセル")
        move_btn.setDefault(True)
        button_layout.addStretch()
        button_layout.addWidget(move_btn)
        button_layout.addWidget(cancel_btn)
        layout.addLayout(button_layout)

        cancel_btn.clicked.connect(dialog.reject)
        move_btn.clicked.connect(dialog.accept)

        tree.setCurrentItem(root)

        if dialog.exec() != QDialog.Accepted:
            return

        selected = tree.currentItem()
        if not selected:
            return
        dest_folder = selected.data(0, Qt.UserRole) or ""

        self._move_entries_to_folder(entries, dest_folder)

    def _populate_folder_tree_items(self, item: QTreeWidgetItem, parent_key: str, exclude_key: str | None = None) -> None:
        children = self.folder_children_map.get(parent_key, set())
        for child_name in sorted(children, key=natural_sort_key):
            child_key = child_name if not parent_key else f"{parent_key}/{child_name}"
            # 移動元サブツリーは移動先候補から除外する（自分自身・子へは移動不可のため）
            if exclude_key and (child_key == exclude_key or child_key.startswith(exclude_key + "/")):
                continue
            child_item = QTreeWidgetItem([child_name])
            child_item.setData(0, Qt.UserRole, child_key)
            child_item.setIcon(0, self.style().standardIcon(QStyle.SP_DirIcon))
            if self.folder_children_map.get(child_key):
                child_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            item.addChild(child_item)
            self._populate_folder_tree_items(child_item, child_key, exclude_key=exclude_key)

    def _show_lora_context_menu(self, pos) -> None:
        item = self.lora_list.itemAt(pos)
        if not item:
            return
        menu = QMenu(self)
        copy_action = menu.addAction("LoRA名をコピー")
        copy_action.triggered.connect(lambda _checked=False, name=item.text(): self._copy_lora_name(name))
        filter_action = menu.addAction("この LoRA で検索")
        action = menu.exec(self.lora_list.viewport().mapToGlobal(pos))
        if action == filter_action:
            self._check_lora_in_cloud(item.text())

    def _copy_lora_name(self, name: str) -> None:
        QApplication.clipboard().setText(name, QClipboard.Clipboard)

    def _open_in_explorer(self, entry: WildcardEntry) -> None:
        from .ui_utils import open_in_file_manager
        path = Path(entry.abs_path)
        if path.exists():
            open_in_file_manager(path, select=True)
        else:
            self._show_info("エクスプローラー", f"ファイルが見つかりません:\n{path}")

    def _open_thumbnail_folder(self, entry: WildcardEntry) -> None:
        from .ui_utils import open_in_file_manager
        if not entry.thumbnail_path:
            self._show_info("サムネフォルダ", "サムネイルがありません。")
            return
        thumb_path = Path(entry.thumbnail_path)
        if thumb_path.exists():
            ok = open_in_file_manager(thumb_path, select=True)
            if not ok:
                self._show_info("サムネフォルダ", f"エクスプローラーの起動に失敗しました:\n{thumb_path}")
        else:
            parent = thumb_path.parent
            if parent.exists():
                ok = open_in_file_manager(parent)
                if not ok:
                    self._show_info("サムネフォルダ", f"エクスプローラーの起動に失敗しました:\n{parent}")
            else:
                self._show_info("サムネフォルダ", f"サムネイルフォルダが見つかりません:\n{thumb_path}\n\n親フォルダも存在しません:\n{parent}")

    def _sync_editor_from_prompt_tags(self) -> None:
        if not self.is_edit_mode:
            return
        text = ", ".join(self.prompt_tags_edit.tags())
        if self.editor.toPlainText() != text:
            with QSignalBlocker(self.editor):
                self.editor.setPlainText(text)
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    def _sync_tags_from_editor(self) -> None:
        if not self.is_edit_mode:
            return
        text = self.editor.toPlainText().strip()
        tags = [t.strip() for t in text.split(",") if t.strip()]
        deduped_tags = list(dict.fromkeys(tags))[:self.prompt_tags_edit.MAX_CHIPS]
        current = self.prompt_tags_edit.tags()
        if deduped_tags != current:
            with QSignalBlocker(self.prompt_tags_edit):
                self.prompt_tags_edit.set_tags(deduped_tags)
        self._update_copy_buttons_state()
        self._refresh_modifier_preview()

    def save_current_entry(self) -> bool:
        if not self.current_entry:
            self._show_info("保存", "先に wildcard を選択してください。")
            return False
        try:
            content = self.editor.toPlainText().strip()
            updated = self.repo.save_entry(
                self.settings, self.current_entry, content, list(self.current_entry.custom_tags or [])
            )
            self._content_load_cache.pop(updated.abs_path, None)
            self._replace_entry(updated)
            self.statusBar().showMessage("保存しました", 4000)
            return True
        except Exception as exc:
            self._show_error("保存エラー", str(exc))
            return False

    def _replace_entry(self, updated: WildcardEntry) -> None:
        """エントリを更新して UI に反映する。サムネイル生成後に左カードが即座に更新される。

        【方針B】パス正規化の不一致で row_by_path が miss する問題を解消するため、
        list_model 側は rel_path をキーに持つ。ここでも updated.rel_path を使って
        行を検索・キャッシュ更新・set_icon_directly を呼ぶ。
        """
        # 1) 自前で持っている entries / filtered_entries を更新
        for index, entry in enumerate(self.entries):
            if entry.abs_path == updated.abs_path or entry.rel_path == updated.rel_path:
                self.entries[index] = updated
                break
        self.current_entry = updated
        self._set_edit_mode(False)
        self._rebuild_entry_indexes()
        self._invalidate_entry_stat_cache(updated.abs_path)
        self._refresh_lora_weight_index()

        self.filter_timer.stop()

        # 2) list_model 側のエントリを更新（rel_path で検索）
        row_pre = self.list_model.row_by_path.get(updated.rel_path)
        if row_pre is not None and row_pre < len(self.list_model.entries):
            self.list_model.entries[row_pre] = updated

        # 3) キャッシュをクリア（保護パス機構により直前の set_icon_directly は保護される）
        self.list_model.clear_cache_for_path(updated.rel_path)
        self.list_model.reset_variant(updated.rel_path)

        # 4) 生成直後のサムネイルを同期的に読み込んでキャッシュへ格納。
        #    非同期パイプラインを待たず即座にカードが新しい画像を表示する。
        icon_loaded = False
        if updated.thumbnail_path and updated.has_thumbnail:
            try:
                thumb_file = Path(updated.thumbnail_path)
                if thumb_file.exists():
                    raw_bytes = thumb_file.read_bytes()
                    raw_image = QImage()
                    raw_image.loadFromData(raw_bytes)
                    if not raw_image.isNull():
                        thumb_size = max(80, self.list_model.thumbnail_size)
                        scaled = cover_crop(raw_image, thumb_size,
                                            int(thumb_size * theme.CARD_ICON_RATIO))
                        if not scaled.isNull():
                            # 【方針B】rel_path を渡す
                            self.list_model.set_icon_directly(updated.rel_path, scaled)
                            icon_loaded = True
            except Exception:
                log.debug("Failed to load thumbnail for %s", updated.rel_path, exc_info=True)

        self.apply_filters()
        if not icon_loaded:
            row = self.list_model.row_by_path.get(updated.rel_path)
            if row is not None and row < len(self.list_model.entries):
                idx = self.list_model.index(row, 0)
                self.list_model.dataChanged.emit(idx, idx, [Qt.DecorationRole, Qt.DisplayRole, Qt.SizeHintRole])

        self.card_view.viewport().update()
        self._show_entry(updated)

    def _current_angle_key(self) -> str:
        combo = getattr(self, "angle_combo", None)
        if combo is None:
            return "original"
        return str(combo.currentData() or "original")

    def _current_expression_key(self) -> str:
        combo = getattr(self, "expression_combo", None)
        if combo is None:
            return "original"
        return str(combo.currentData() or "original")

    def _randomize_combo_non_original(self, combo: QComboBox) -> None:
        candidates = [i for i in range(combo.count()) if str(combo.itemData(i) or "original") != "original"]
        if not candidates:
            return
        current = combo.currentIndex()
        pool = [i for i in candidates if i != current] or candidates
        combo.setCurrentIndex(random.choice(pool))

    def _randomize_angle(self) -> None:
        self._randomize_combo_non_original(self.angle_combo)

    def _randomize_expression(self) -> None:
        self._randomize_combo_non_original(self.expression_combo)

    def _reset_angle(self) -> None:
        self.angle_combo.setCurrentIndex(0)

    def _reset_expression(self) -> None:
        self.expression_combo.setCurrentIndex(0)

    def _on_modifier_changed(self) -> None:
        angle_key = self._current_angle_key()
        expr_key = self._current_expression_key()
        angle_preset = ANGLE_PRESET_MAP.get(angle_key) or ANGLE_PRESET_MAP["original"]
        expr_preset = EXPRESSION_PRESET_MAP.get(expr_key) or EXPRESSION_PRESET_MAP["original"]
        if angle_preset.phrase:
            self.angle_combo.setToolTip(f"{i18n.tr(angle_preset.label)}: {angle_preset.phrase}")
        else:
            self.angle_combo.setToolTip(i18n.tr("元のまま"))
        if expr_preset.phrase:
            self.expression_combo.setToolTip(f"{i18n.tr(expr_preset.label)}: {expr_preset.phrase}")
        else:
            self.expression_combo.setToolTip(i18n.tr("元のまま"))
        self.angle_reset_button.setEnabled(angle_key != "original")
        self.expression_reset_button.setEnabled(expr_key != "original")
        self._refresh_modifier_preview()
        self._refresh_compose_preview()

    # -------------------------------------------------------------------------
    # ポーズ固定＋サムネイル一覧から直接割当・文頭追加 合成ドック
    # -------------------------------------------------------------------------

    def _update_pin_controls_state(self) -> None:
        has_entry = self.current_entry is not None
        is_pinned_current = (
            has_entry
            and self._pinned_pose_entry is not None
            and self.current_entry.abs_path == self._pinned_pose_entry.abs_path
        )
        pin_btn = getattr(self, "pin_pose_button", None)
        if pin_btn is not None:
            if self._pinned_pose_entry is not None:
                # 合成モード中は誤ってキャラでポーズを上書きしないよう非表示にする（切替はヘッダの「ポーズ変更」に一本化）
                pin_btn.hide()
            else:
                pin_btn.setText(i18n.tr("このポーズでキャラ合成"))
                pin_btn.setEnabled(has_entry)
                pin_btn.show()
        assign_btn = getattr(self, "compose_assign_selected_button", None)
        if assign_btn is not None:
            can_assign = (
                has_entry
                and self._pinned_pose_entry is not None
                and not is_pinned_current
            )
            assign_btn.setEnabled(can_assign)
        replace_btn = getattr(self, "compose_replace_pose_button", None)
        if replace_btn is not None:
            can_replace = (
                has_entry
                and self._pinned_pose_entry is not None
                and not is_pinned_current
            )
            replace_btn.setEnabled(can_replace)

    def _get_entry_text_for_compose(self, entry: WildcardEntry | None) -> str:
        if entry is None:
            return ""
        cached = self._content_load_cache.get(entry.abs_path)
        if cached is not None:
            self._content_load_cache.move_to_end(entry.abs_path)
            return cached
        if entry.content:
            return entry.content
        try:
            loaded = self.repo.load_entry_content(Path(entry.abs_path))
            self._content_load_cache[entry.abs_path] = loaded
            self._content_load_cache.move_to_end(entry.abs_path)
            while len(self._content_load_cache) > self._content_load_cache_max:
                self._content_load_cache.popitem(last=False)
            return loaded
        except Exception:
            log.debug("Failed to load compose entry text: %s", entry.abs_path, exc_info=True)
            return entry.first_line or ""

    def _load_small_thumb_pixmap(self, thumb_path: str | None, width: int, height: int) -> QPixmap | None:
        if not thumb_path:
            return None
        key = (thumb_path, width, height)
        cached = self._compose_thumb_cache.get(key)
        if cached is not None:
            return cached
        try:
            path = Path(thumb_path)
            if not path.is_file():
                return None
            raw_image = QImage()
            if not raw_image.loadFromData(path.read_bytes()):
                return None
            scaled = cover_crop(raw_image, width, height)
            if scaled.isNull():
                return None
            pm = QPixmap.fromImage(scaled)
            self._compose_thumb_cache[key] = pm
            return pm
        except Exception:
            log.debug("Failed to load compose thumbnail: %s", thumb_path, exc_info=True)
            return None

    def _update_compose_pose_badge(self) -> None:
        entry = self._pinned_pose_entry
        if entry is None:
            return
        self.compose_pose_name_label.setText(entry.stem)
        self.compose_pose_name_label.setToolTip(entry.rel_path)
        pm = self._load_small_thumb_pixmap(entry.thumbnail_path, 28, 38)
        if pm is not None:
            self.compose_pose_thumb.setPixmap(pm)
            self.compose_pose_thumb.setText("")
        else:
            self.compose_pose_thumb.clear()
            self.compose_pose_thumb.setText("—")

    def pin_current_entry_for_compose(self) -> bool:
        if self.current_entry is None:
            return False
        entry = self.current_entry
        pose_text = self._get_entry_text_for_compose(entry)
        self._pinned_pose_entry = entry
        self._compose_slots = detect_initial_slots(pose_text)
        self._compose_active_index = 0
        self._update_compose_pose_badge()
        self._rebuild_compose_slot_cards()
        self.compose_dock.show()
        self.compose_dock_divider.show()
        self._update_pin_controls_state()
        self._refresh_compose_preview()
        self.show_toast(
            i18n.tr("ポーズを固定しました: {card}（{count}枠）").format(
                card=entry.stem,
                count=len(self._compose_slots),
            )
        )
        return True

    def replace_pinned_pose_with_current(self) -> bool:
        if self.current_entry is None or self._pinned_pose_entry is None:
            return False
        self._pinned_pose_entry = self.current_entry
        self._update_compose_pose_badge()
        self._update_pin_controls_state()
        self._refresh_compose_preview()
        self.show_toast(
            i18n.tr("固定ポーズを差し替えました: {card}").format(
                card=self.current_entry.stem,
            )
        )
        return True

    def unpin_compose_pose(self) -> None:
        self._pinned_pose_entry = None
        self._compose_slots = []
        self._compose_active_index = 0
        self._clear_compose_slot_widgets()
        self.compose_dock.hide()
        self.compose_dock_divider.hide()
        self._update_pin_controls_state()
        self._update_copy_buttons_state()

    def _refresh_compose_dock_after_reload(self) -> None:
        if self._pinned_pose_entry is None:
            return
        refreshed_pose = self.entry_by_path.get(self._pinned_pose_entry.abs_path)
        if refreshed_pose is not None:
            self._pinned_pose_entry = refreshed_pose
        self._update_compose_pose_badge()
        for slot in self._compose_slots:
            if not slot.char_abs_path:
                continue
            refreshed_char = self.entry_by_path.get(slot.char_abs_path)
            if refreshed_char is not None:
                slot.char_label = refreshed_char.stem
                slot.char_thumb_path = refreshed_char.thumbnail_path or ""
                slot.char_text = self._get_entry_text_for_compose(refreshed_char)
        self._rebuild_compose_slot_cards()
        self._update_pin_controls_state()
        self._refresh_compose_preview()

    def _clear_compose_slot_widgets(self) -> None:
        layout = getattr(self, "compose_slots_layout", None)
        if layout is not None:
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
        self._compose_slot_widgets.clear()

    def _apply_compose_slot_card_style(self, card: QFrame, active: bool) -> None:
        if active:
            card.setStyleSheet(f"""
                _ComposeSlotCard {{
                    background: {theme.SELECTED};
                    border: 1.5px solid {theme.ACCENT};
                    border-radius: {theme.RADIUS_CONTROL}px;
                }}
            """)
        else:
            card.setStyleSheet(f"""
                _ComposeSlotCard {{
                    background: {theme.APP_BG};
                    border: 1px solid {theme.BORDER};
                    border-radius: {theme.RADIUS_CONTROL}px;
                }}
                _ComposeSlotCard:hover {{
                    border-color: {theme.BORDER_STRONG};
                }}
            """)

    def _update_active_slot_highlight(self) -> None:
        for idx, widgets in enumerate(self._compose_slot_widgets):
            is_active = idx == self._compose_active_index
            self._apply_compose_slot_card_style(widgets["card"], is_active)
            badge = widgets.get("active_badge")
            if badge is not None:
                badge.setVisible(is_active)

    def _update_compose_slots_heading(self) -> None:
        heading = getattr(self, "compose_slots_heading", None)
        if heading is None:
            return
        total = len(self._compose_slots)
        assigned = sum(1 for slot in self._compose_slots if slot.char_abs_path)
        heading.setText(
            i18n.tr("② キャラクター（{assigned}/{total}人）").format(
                assigned=assigned,
                total=total,
            )
        )

    def _select_compose_slot(self, index: int) -> None:
        if 0 <= index < len(self._compose_slots):
            self._compose_active_index = index
            self._update_active_slot_highlight()

    def _rebuild_compose_slot_cards(self) -> None:
        self._clear_compose_slot_widgets()
        if not self._compose_slots:
            return
        if self._compose_active_index >= len(self._compose_slots):
            self._compose_active_index = max(0, len(self._compose_slots) - 1)

        self._compose_updating_ui = True
        try:
            for idx, slot in enumerate(self._compose_slots):
                card = _ComposeSlotCard(idx)
                card.setMinimumWidth(0)
                card.clicked.connect(self._select_compose_slot)
                card_layout = QHBoxLayout(card)
                card_layout.setContentsMargins(5, 5, 5, 5)
                card_layout.setSpacing(6)

                thumb_label = QLabel()
                thumb_label.setFixedSize(36, 48)
                thumb_label.setAlignment(Qt.AlignCenter)
                thumb_label.setStyleSheet(
                    f"background: {theme.PANEL_SIDE}; border: 1px solid {theme.BORDER};"
                    f" border-radius: 3px; color: {theme.TEXT_SUBTLE}; font-size: {theme.SMALL_SIZE - 1}px;"
                )
                pm = self._load_small_thumb_pixmap(slot.char_thumb_path, 36, 48) if slot.char_abs_path else None
                if pm is not None:
                    thumb_label.setPixmap(pm)
                    thumb_label.setText("")
                else:
                    thumb_label.setText(i18n.tr("未設定"))
                card_layout.addWidget(thumb_label, 0)

                right_col = QVBoxLayout()
                right_col.setContentsMargins(0, 0, 0, 0)
                right_col.setSpacing(2)

                top_row = QHBoxLayout()
                top_row.setContentsMargins(0, 0, 0, 0)
                top_row.setSpacing(3)
                role_combo = NoWheelComboBox()
                role_combo.setProperty("i18n_skip", True)
                role_combo.setMinimumWidth(0)
                role_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                role_combo.setStyleSheet(self._compose_role_combo_style)
                for preset in ROLE_PRESETS:
                    role_combo.addItem(i18n.tr(preset.label), preset.key)
                if role_combo.findData(slot.role) < 0:
                    role_combo.addItem(i18n.tr(slot.label), slot.role)
                r_idx = role_combo.findData(slot.role)
                role_combo.setCurrentIndex(r_idx if r_idx >= 0 else 0)
                role_combo.currentIndexChanged.connect(
                    lambda c_idx, s_idx=idx, c=role_combo: self._on_compose_slot_role_changed(s_idx, c, c_idx)
                )

                active_badge = QLabel(i18n.tr("◀ セット先"))
                active_badge.setStyleSheet(
                    f"color: {theme.ACCENT_TEXT}; font-size: {theme.SMALL_SIZE - 1}px; font-weight: 600;"
                    " background: transparent; border: none;"
                )
                active_badge.setVisible(idx == self._compose_active_index)

                clear_btn = QPushButton("✕")
                clear_btn.setFixedSize(20, 20)
                clear_btn.setStyleSheet(self._compose_icon_btn_style)
                clear_btn.setToolTip(i18n.tr("割当を解除（未割当のときは枠を削除）"))
                clear_btn.clicked.connect(
                    lambda _checked=False, s_idx=idx: self._clear_or_remove_compose_slot(s_idx)
                )
                top_row.addWidget(role_combo, 1)
                top_row.addWidget(active_badge, 0)
                top_row.addWidget(clear_btn, 0)
                right_col.addLayout(top_row)

                char_label = QLabel(
                    slot.char_label if slot.char_label else i18n.tr("未設定（一覧でダブルクリック）")
                )
                char_label.setMinimumWidth(0)
                char_label.setWordWrap(False)
                char_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                char_label.setToolTip(slot.char_label or i18n.tr("未設定（一覧でダブルクリック）"))
                char_color = theme.TEXT if slot.char_label else theme.TEXT_SUBTLE
                char_label.setStyleSheet(
                    f"color: {char_color}; font-size: {theme.SMALL_SIZE}px; background: transparent; border: none;"
                )
                right_col.addWidget(char_label)

                appear_check = QCheckBox(i18n.tr("外見のみ"))
                appear_check.setChecked(bool(slot.appearance_only))
                appear_check.setToolTip(i18n.tr("キャラ側の衣装記述を外して外見だけ差し込む"))
                appear_check.setStyleSheet(
                    f"QCheckBox {{ color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE}px; spacing: 3px; background: transparent; }}"
                )
                appear_check.toggled.connect(
                    lambda checked, s_idx=idx: self._on_compose_slot_appearance_toggled(s_idx, checked)
                )
                right_col.addWidget(appear_check)

                card_layout.addLayout(right_col, 1)
                self._apply_compose_slot_card_style(card, idx == self._compose_active_index)
                self.compose_slots_layout.addWidget(card)
                self._compose_slot_widgets.append(
                    {
                        "card": card,
                        "thumb": thumb_label,
                        "role_combo": role_combo,
                        "active_badge": active_badge,
                        "char_label": char_label,
                        "appearance_check": appear_check,
                        "clear_button": clear_btn,
                    }
                )
        finally:
            self._compose_updating_ui = False
        self._update_compose_slots_heading()

    def _on_compose_slot_role_changed(self, slot_index: int, combo: QComboBox, combo_index: int) -> None:
        if self._compose_updating_ui or not (0 <= slot_index < len(self._compose_slots)):
            return
        role_key = str(combo.itemData(combo_index) or "")
        if not role_key:
            return
        self._compose_slots[slot_index] = apply_role_to_slot(self._compose_slots[slot_index], role_key)
        self._refresh_compose_preview()

    def _on_compose_slot_appearance_toggled(self, slot_index: int, checked: bool) -> None:
        if self._compose_updating_ui or not (0 <= slot_index < len(self._compose_slots)):
            return
        self._compose_slots[slot_index].appearance_only = bool(checked)
        self._refresh_compose_preview()

    def _clear_or_remove_compose_slot(self, slot_index: int) -> None:
        if not (0 <= slot_index < len(self._compose_slots)):
            return
        slot = self._compose_slots[slot_index]
        if slot.char_abs_path:
            slot.char_abs_path = ""
            slot.char_label = ""
            slot.char_text = ""
            slot.char_thumb_path = ""
            slot.appearance_only = False
            self._compose_active_index = slot_index
        elif len(self._compose_slots) > 1:
            self._compose_slots.pop(slot_index)
            self._compose_active_index = min(self._compose_active_index, len(self._compose_slots) - 1)
        self._rebuild_compose_slot_cards()
        self._refresh_compose_preview()

    def add_compose_slot(self, gender: str) -> None:
        if self._pinned_pose_entry is None:
            return
        role_key = next_role_for_gender(self._compose_slots, gender)
        self._compose_slots.append(make_pose_slot(role_key))
        self._compose_active_index = len(self._compose_slots) - 1
        self._rebuild_compose_slot_cards()
        self._refresh_compose_preview()

    def _advance_active_compose_slot(self, just_filled_index: int) -> None:
        total = len(self._compose_slots)
        if total == 0:
            self._compose_active_index = 0
            return
        # 次以降の空き枠を優先してフォーカス移動
        for offset in range(1, total + 1):
            candidate = (just_filled_index + offset) % total
            if not self._compose_slots[candidate].char_abs_path:
                self._compose_active_index = candidate
                return
        self._compose_active_index = (just_filled_index + 1) % total

    def assign_entry_to_compose_slot(self, slot_index: int, entry: WildcardEntry, *, advance: bool = False) -> bool:
        if self._pinned_pose_entry is None or not (0 <= slot_index < len(self._compose_slots)):
            return False
        if entry.abs_path == self._pinned_pose_entry.abs_path:
            return False
        slot = self._compose_slots[slot_index]
        slot.char_abs_path = entry.abs_path
        slot.char_label = entry.stem
        slot.char_text = self._get_entry_text_for_compose(entry)
        slot.char_thumb_path = entry.thumbnail_path or ""
        if advance:
            self._advance_active_compose_slot(slot_index)
        else:
            self._compose_active_index = slot_index
        self._rebuild_compose_slot_cards()
        self._refresh_compose_preview()
        self.show_toast(
            i18n.tr("{slot} に {card} をセットしました").format(
                slot=i18n.tr(slot.label),
                card=entry.stem,
            )
        )
        return True

    def assign_current_entry_to_active_slot(self) -> bool:
        if self.current_entry is None or self._pinned_pose_entry is None:
            return False
        return self.assign_entry_to_compose_slot(
            self._compose_active_index,
            self.current_entry,
            advance=True,
        )

    def _on_card_clicked_for_compose(self, index: QModelIndex) -> None:
        if self._pinned_pose_entry is None or not self.compose_quick_assign_check.isChecked():
            return
        # 複数選択操作（Ctrl/Shift/複数選択状態）を妨げない
        if QApplication.queryKeyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
            return
        selection_model = self.card_view.selectionModel()
        if selection_model is not None and len(selection_model.selectedIndexes()) > 1:
            return
        entry = self.list_model.entry_at(index)
        if entry is None or entry.abs_path == self._pinned_pose_entry.abs_path:
            return
        self.assign_entry_to_compose_slot(self._compose_active_index, entry, advance=True)

    def randomize_compose_slots_from_visible(self) -> int:
        if self._pinned_pose_entry is None or not self._compose_slots:
            return 0
        pinned_path = self._pinned_pose_entry.abs_path
        pool = [
            entry
            for entry in self.filtered_entries
            if entry.abs_path != pinned_path
            and not entry_lost_loras(entry.lora_names, self._lost_lora_names)
        ]
        if not pool:
            self.show_toast(i18n.tr("抽選できる表示中カードがありません"))
            return 0
        pick_count = min(len(pool), len(self._compose_slots))
        picked = random.sample(pool, pick_count)
        for idx, slot in enumerate(self._compose_slots):
            if idx < len(picked):
                entry = picked[idx]
                slot.char_abs_path = entry.abs_path
                slot.char_label = entry.stem
                slot.char_text = self._get_entry_text_for_compose(entry)
                slot.char_thumb_path = entry.thumbnail_path or ""
            else:
                slot.char_abs_path = ""
                slot.char_label = ""
                slot.char_text = ""
                slot.char_thumb_path = ""
        self._rebuild_compose_slot_cards()
        self._refresh_compose_preview()
        self.show_toast(
            i18n.tr("表示中一覧から {count} 件を割り当てました").format(count=pick_count)
        )
        return pick_count

    def _build_compose_result(self) -> ComposeResult | None:
        if self._pinned_pose_entry is None:
            return None
        pose_text = self._get_entry_text_for_compose(self._pinned_pose_entry)
        angle = self._current_angle_key()
        expression = self._current_expression_key()
        mod_result = apply_modifiers(pose_text, angle=angle, expression=expression)
        return compose_prefix_prompt(mod_result.text, self._compose_slots)

    def _refresh_compose_preview(self) -> None:
        dock = getattr(self, "compose_dock", None)
        if dock is None or self._pinned_pose_entry is None:
            return
        result = self._build_compose_result()
        if result is None:
            return
        if result.assigned_count == 0:
            self.compose_preview_status_label.setText(
                i18n.tr("一覧でキャラをダブルクリック（または「キャラクターをセット」）すると文頭へ合成されます")
            )
        else:
            status_parts = [
                i18n.tr("キャラ {assigned}/{total}人").format(
                    assigned=result.assigned_count,
                    total=result.total_slots,
                )
            ]
            if result.merged_loras:
                status_parts.append(
                    i18n.tr("LoRA {count}件").format(count=len(result.merged_loras))
                )
            self.compose_preview_status_label.setText(" ・ ".join(status_parts))
        self.compose_preview_edit.setPlainText(result.text)

        if result.merged_loras:
            self.compose_copy_with_lora_button.setText(i18n.tr("LoRAありで合成コピー"))
            self.compose_copy_without_lora_button.setText(i18n.tr("LoRAなしで合成コピー"))
            self.compose_copy_with_lora_button.show()
            self.compose_copy_without_lora_button.show()
        else:
            self.compose_copy_with_lora_button.setText(i18n.tr("合成プロンプトをコピー"))
            self.compose_copy_with_lora_button.show()
            self.compose_copy_without_lora_button.hide()

    def copy_composed_prompt(self, include_lora: bool = True) -> list[str]:
        if self._pinned_pose_entry is None:
            return []
        result = self._build_compose_result()
        if result is None:
            return []
        has_lora = bool(result.merged_loras)
        out_text = result.text if include_lora else result.text_without_lora
        QApplication.clipboard().setText(out_text, QClipboard.Clipboard)
        missing = self._missing_copy_lora_names(out_text) if (include_lora and has_lora) else []

        count_label = i18n.tr("キャラ {assigned}/{total}").format(
            assigned=result.assigned_count,
            total=result.total_slots,
        )
        if missing:
            shown = "、".join(missing[:3]) + ("…" if len(missing) > 3 else "")
            self.statusBar().showMessage(
                f"合成コピーしました（LoRAあり）／実在しないLoRA {len(missing)}件: {shown}"
                f"　※「LoRAなし」でコピーすると安全です（{count_label}）",
                8000,
            )
            self.show_toast(f"LoRAが見つかりません（削除済み）\n{shown}", 5000)
        elif has_lora:
            lora_tag = "LoRAあり" if include_lora else "LoRAなし"
            self.statusBar().showMessage(f"合成コピーしました（{lora_tag} / {count_label}）", 3000)
            self.show_toast(f"合成コピーしました（{lora_tag} / {count_label}）")
        else:
            msg = f"合成コピーしました（{count_label}）"
            self.statusBar().showMessage(msg, 3000)
            self.show_toast(msg)
        return missing

    def _refresh_modifier_preview(self) -> None:
        container = getattr(self, "modifier_preview_container", None)
        if container is None:
            return
        angle = self._current_angle_key()
        expression = self._current_expression_key()
        if angle == "original" and expression == "original":
            container.hide()
            return
        container.show()
        if self.current_entry is None or self._is_content_loading:
            self.modifier_status_label.hide()
            self.modifier_warning_label.hide()
            self.modifier_preview_edit.clear()
            self.modifier_preview_edit.hide()
            return
        raw_text = self.editor.toPlainText()
        res = apply_modifiers(raw_text, angle=angle, expression=expression)
        if res.applied_lines == 0:
            self.modifier_status_label.setText(i18n.tr("タグ形式のため適用対象外（そのままコピー）"))
            self.modifier_status_label.show()
            self.modifier_warning_label.hide()
            self.modifier_preview_edit.hide()
            return
        if res.skipped_non_natural > 0:
            self.modifier_status_label.setText(
                i18n.tr("{total}行中{applied}行に適用").format(
                    total=res.total_nonempty_lines, applied=res.applied_lines
                )
            )
            self.modifier_status_label.show()
        else:
            self.modifier_status_label.hide()
        if res.warnings:
            self.modifier_warning_label.setText(" / ".join(i18n.tr(w) for w in res.warnings))
            self.modifier_warning_label.show()
        else:
            self.modifier_warning_label.hide()
        self.modifier_preview_edit.setPlainText(res.text)
        self.modifier_preview_edit.show()

    def _current_entry_has_lora(self) -> bool:
        if self.current_entry is None:
            return False
        if self._is_content_loading:
            return bool(self.current_entry.lora_names)
        return bool(extract_lora_names(self.editor.toPlainText()))

    def _update_copy_buttons_state(self) -> None:
        with_btn = getattr(self, "copy_all_with_lora_button", None)
        without_btn = getattr(self, "copy_all_without_lora_button", None)
        if with_btn is None or without_btn is None:
            return
        has_entry = self.current_entry is not None
        has_lora = self._current_entry_has_lora()
        if has_lora:
            with_btn.setText(i18n.tr("LoRAありでコピー"))
            with_btn.setToolTip(i18n.tr("カード本文を <lora:...> タグ付きのままコピー"))
            with_btn.show()
            with_btn.setEnabled(has_entry)
            without_btn.setText(i18n.tr("LoRAなしでコピー"))
            without_btn.show()
            without_btn.setEnabled(has_entry)
        else:
            with_btn.setText(i18n.tr("コピー"))
            with_btn.setToolTip(i18n.tr("カード本文をコピー"))
            with_btn.show()
            with_btn.setEnabled(has_entry)
            without_btn.hide()
        send_btn = getattr(self, "send_to_comfyui_button", None)
        if send_btn is not None:
            send_btn.setEnabled(has_entry and not getattr(self, "_comfyui_sending", False))

    def _set_comfyui_buttons_busy(self, busy: bool) -> None:
        self._comfyui_sending = busy
        label = i18n.tr("送信中...") if busy else i18n.tr("ComfyUIへ送信")
        send_btn = getattr(self, "send_to_comfyui_button", None)
        if send_btn is not None:
            send_btn.setText(label)
            if busy:
                send_btn.setEnabled(False)
        compose_btn = getattr(self, "compose_send_to_comfyui_button", None)
        if compose_btn is not None:
            compose_btn.setText(label)
            compose_btn.setEnabled(not busy)
        if not busy:
            self._update_copy_buttons_state()

    def _on_comfyui_send_done(self, ok: bool, message: str) -> None:
        self._set_comfyui_buttons_busy(False)
        self.statusBar().showMessage(message, 8000 if ok else 10000)
        self.show_toast(message, 4500 if ok else 6500)

    def _dispatch_to_comfyui(self, prompt_text: str, label: str) -> None:
        import threading

        if getattr(self, "_comfyui_sending", False):
            self.show_toast("ComfyUI へ送信処理中です", 2500)
            return

        base_url = str(getattr(self.settings, "comfyui_base_url", "") or "").strip()
        wf_path = str(getattr(self.settings, "comfyui_workflow_path", "") or "").strip()
        if not wf_path:
            msg = "ComfyUI ワークフローJSONが未設定です。設定 → 共通設定 → ComfyUIワークフロー を指定してください。"
            self.statusBar().showMessage(msg, 8000)
            self.show_toast(msg, 6000)
            return
        if not (prompt_text or "").strip():
            msg = "送信するプロンプトが空です。"
            self.statusBar().showMessage(msg, 4000)
            self.show_toast(msg, 4000)
            return

        self._set_comfyui_buttons_busy(True)
        sending_msg = f"ComfyUI へ送信中... ({label})"
        self.statusBar().showMessage(sending_msg, 5000)
        self.show_toast(sending_msg, 2500)

        def _worker() -> None:
            try:
                res = send_prompt_to_comfyui(
                    base_url, wf_path, prompt_text, randomize_seed=True
                )
                lora_count = res.get("lora_count", 0)
                seed = res.get("seed")
                parts = [f"ComfyUI キュー追加完了 ({label})"]
                if lora_count:
                    parts.append(f"LoRA {lora_count}件")
                if seed is not None:
                    parts.append(f"Seed: {seed}")
                if lora_count > 0 and not res.get("supports_lora_tags", True):
                    parts.append("※LoRA自動読込未対応WF")
                self.comfyui_send_done.emit(True, " / ".join(parts))
            except Exception as exc:
                self.comfyui_send_done.emit(False, f"ComfyUI 送信失敗: {exc}")

        threading.Thread(target=_worker, daemon=True, name="comfyui-send").start()

    def send_current_to_comfyui(self) -> None:
        if not self.current_entry:
            return
        out_text, _ = self._build_copy_output(self.editor.toPlainText(), include_lora=True)
        self._dispatch_to_comfyui(out_text, self.current_entry.stem or self.current_entry.name)

    def send_composed_to_comfyui(self) -> None:
        if self._pinned_pose_entry is None:
            return
        result = self._build_compose_result()
        if result is None:
            return
        self._dispatch_to_comfyui(result.text, "合成プロンプト")

    def _ensure_entry_loaded_for_copy(self, entry: WildcardEntry) -> None:
        if self.current_entry is not entry:
            self.current_entry = entry
            self._show_entry(entry)
        if entry.abs_path not in self._content_load_cache:
            try:
                loaded = self.repo.load_entry_content(Path(entry.abs_path))
                self._on_entry_content_loaded(entry.abs_path, loaded)
            except Exception as exc:
                self._on_entry_content_failed(entry.abs_path, str(exc))

    def _build_copy_output(self, raw_text: str, include_lora: bool) -> tuple[str, ModifyResult]:
        angle = self._current_angle_key()
        expression = self._current_expression_key()
        mod_result = apply_modifiers(raw_text, angle=angle, expression=expression)
        if include_lora:
            out_text = mod_result.text.strip()
        else:
            out_text = strip_lora_tags(mod_result.text).lstrip(", ").strip()
        return out_text, mod_result

    def _prepare_copy_text(self, text: str, include_lora: bool) -> str:
        return self._build_copy_output(text, include_lora)[0]

    def copy_all_text(self, include_lora: bool | None = None) -> list[str]:
        """全文をクリップボードへコピーし、実在しないLoRA名の一覧を返す。

        戻り値は `include_lora` が実効 True のときだけ中身が入る（LoRAなしコピーでは
        `<lora:...>` を書く必要が無いので判定しない）。コピー自体は実行済みで、
        見つからない名前があっても止めない ―― 生ファイルはNeo/Forge側で
        無視されるだけなので、警告して判断はユーザーに残す。
        """
        if not self.current_entry:
            return []
        raw_text = self.editor.toPlainText()
        has_lora = bool(extract_lora_names(raw_text))
        include = self.settings.include_lora_on_copy if include_lora is None else include_lora
        text, mod_result = self._build_copy_output(raw_text, include)
        QApplication.clipboard().setText(text, QClipboard.Clipboard)
        missing = self._missing_copy_lora_names(text) if (include and has_lora) else []

        angle = self._current_angle_key()
        expression = self._current_expression_key()
        mod_summary = ""
        if angle != "original" or expression != "original":
            if mod_result.applied_lines == 0:
                mod_summary = i18n.tr("タグ形式のため未適用")
            else:
                parts: list[str] = []
                if angle != "original":
                    angle_label = i18n.tr(ANGLE_PRESET_MAP[angle].label)
                    parts.append(f"{i18n.tr('アングル')}: {angle_label}")
                if expression != "original":
                    expr_label = i18n.tr(EXPRESSION_PRESET_MAP[expression].label)
                    parts.append(f"{i18n.tr('表情')}: {expr_label}")
                mod_summary = " / ".join(parts)

        if missing:
            shown = "、".join(missing[:3]) + ("…" if len(missing) > 3 else "")
            suffix = f"（{mod_summary}）" if mod_summary else ""
            self.statusBar().showMessage(
                f"コピーしました（LoRAあり）／実在しないLoRA {len(missing)}件: {shown}"
                f"　※「LoRAなし」でコピーすると安全です{suffix}", 8000)
            # 名前を自力で読む時間が必要なので、確認トーストより長めに出す
            self.show_toast(f"LoRAが見つかりません（削除済み）\n{shown}", 5000)
        elif has_lora:
            lora_tag = "LoRAあり" if include else "LoRAなし"
            status_detail = f"{lora_tag} / {mod_summary}" if mod_summary else lora_tag
            self.statusBar().showMessage(f"全文をコピーしました（{status_detail}）", 3000)
            if mod_summary:
                toast_prefix = "" if include else "LoRAなし / "
                self.show_toast(f"コピーしました（{toast_prefix}{mod_summary}）")
            else:
                self.show_toast("コピーしました" if include else "コピーしました（LoRAなし）")
        else:
            msg = f"コピーしました（{mod_summary}）" if mod_summary else "コピーしました"
            self.statusBar().showMessage(msg, 3000)
            self.show_toast(msg)
        return missing
    # -------------------------------------------------------------------------
    # お気に入り機能
    # -------------------------------------------------------------------------

    def _load_favorites(self) -> set[str]:
        """favorites.json からお気に入りパスのセットを読み込む。"""
        try:
            if self.favorites_file.exists():
                with self.favorites_file.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return set(data)
        except Exception as e:
            log.warning("お気に入りの読み込みに失敗しました: %s", e)
        return set()

    def _save_favorites(self) -> None:
        """お気に入りパスのセットを favorites.json に保存する。"""
        try:
            self.favorites_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.favorites_file, json.dumps(sorted(self.favorite_paths), ensure_ascii=False, indent=2))
        except Exception as e:
            log.warning("お気に入りの保存に失敗しました: %s", e)

    def _toggle_favorite(self, entry: WildcardEntry) -> None:
        """エントリのお気に入り状態をトグルし、ビューを更新する。"""
        self._toggle_favorites([entry])

    def _toggle_favorites(self, entries: list[WildcardEntry], remove: bool | None = None) -> None:
        """複数エントリのお気に入り状態をまとめて更新する。

        ``remove`` を省略した場合は「全件お気に入り済みなら解除、そうでなければ全件追加」
        として扱う（混在選択では足りない分を追加する）。
        """
        targets = [e for e in entries if e is not None]
        if not targets:
            return
        if remove is None:
            remove = all(e.abs_path in self.favorite_paths for e in targets)

        changed = 0
        for e in targets:
            if remove:
                if e.abs_path in self.favorite_paths:
                    self.favorite_paths.discard(e.abs_path)
                    changed += 1
            else:
                if e.abs_path not in self.favorite_paths:
                    self.favorite_paths.add(e.abs_path)
                    changed += 1
        if changed:
            self._save_favorites()

        # カードの星バッジを即座に再描画
        target_paths = {e.abs_path for e in targets}
        for row, e in enumerate(self.list_model.entries):
            if e.abs_path in target_paths:
                idx = self.list_model.index(row, 0)
                self.list_model.dataChanged.emit(idx, idx, [Qt.DecorationRole])
        # お気に入りフォルダ（配下サブフォルダ含む）を表示中の場合はフィルターを再適用してカードを更新
        if self.current_folder_prefix == "__favorites__" or self.current_folder_prefix.startswith("__favorites__/"):
            self.apply_filters()
        # ★ お気に入り 配下の階層（元フォルダのミラー）を更新
        self._refresh_favorites_tree()

        if len(targets) > 1:
            msg = (f"{len(targets)}件のお気に入りを解除しました" if remove
                   else f"{len(targets)}件をお気に入りに追加しました")
        else:
            msg = (f"お気に入りを解除しました: {targets[0].stem}" if remove
                   else f"お気に入りに追加しました: {targets[0].stem}")
        self.statusBar().showMessage(msg, 3000)

    def show_toast(self, message: str, ms: int | None = None) -> None:
        """トースト表示。既定時間は ToastPopup.show_for の既定（2.6秒）に従う。

        読む量が要る警告（削除済みLoRA名の一覧など）だけ、呼び出し側で ms を
        明示して延ばす。
        """
        if self.toast_popup is not None:
            try:
                self.toast_popup.close()
            except RuntimeError:
                pass
            self.toast_popup = None
        toast = ToastPopup(self, message)
        self.toast_popup = toast
        toast.destroyed.connect(lambda _obj=None, t=toast: setattr(self, "toast_popup", None) if self.toast_popup is t else None)
        if ms is None:
            toast.show_for()
        else:
            toast.show_for(ms)

    def _advance_thumbnail_loading_animation(self) -> None:
        if not self.thumbnail_loading_message:
            return
        frame = self.thumbnail_loading_frames[self.thumbnail_loading_frame_index % len(self.thumbnail_loading_frames)]
        self.thumbnail_loading_frame_index += 1
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText(f"{frame}\n{self.thumbnail_loading_message}")

    def _start_thumbnail_loading_feedback(self, message: str) -> None:
        self.thumbnail_loading_message = message
        self.thumbnail_loading_frame_index = 0
        self.thumbnail_loading_timer.start()
        self._advance_thumbnail_loading_animation()

    def _stop_thumbnail_loading_feedback(self) -> None:
        self.thumbnail_loading_timer.stop()
        self.thumbnail_loading_message = ""

    def _cleanup_thumbnail_generation_worker(self) -> None:
        if self.thumbnail_generation_thread is not None:
            self.thumbnail_generation_thread.quit()
            self.thumbnail_generation_thread.wait(2000)
            self.thumbnail_generation_thread.deleteLater()
        if self.thumbnail_generation_worker is not None:
            self.thumbnail_generation_worker.deleteLater()
        self.thumbnail_generation_thread = None
        self.thumbnail_generation_worker = None

    def _on_thumbnail_generation_finished(self, updated: WildcardEntry, filename: str) -> None:
        self._stop_thumbnail_loading_feedback()
        # 現在のカードのサムネイルを即時更新
        self._replace_entry(updated)
        done = self._thumbnail_batch_total - len(self._thumbnail_batch_queue)
        if self._thumbnail_batch_total > 1:
            self.statusBar().showMessage(
                f"サムネイル生成中... ({done}/{self._thumbnail_batch_total}) 完了: {filename}",
                3000,
            )
        else:
            self.statusBar().showMessage(f"サムネイルを生成しました: {filename}", 5000)
        self._cleanup_thumbnail_generation_worker()
        # バッチキューに残りがあれば次を開始
        if self._thumbnail_batch_queue and not self._thumbnail_batch_cancelled:
            QTimer.singleShot(100, self._start_next_thumbnail_in_batch)
        elif self._thumbnail_batch_total >= 1 or self._thumbnail_batch_cancelled:
            self._finish_thumbnail_batch()

    def _on_thumbnail_generation_failed(self, message: str) -> None:
        self._stop_thumbnail_loading_feedback()
        # バッチ中はエラーダイアログをスキップして次へ進む（連続ダイアログ防止）
        if self._thumbnail_batch_total > 1:
            done = self._thumbnail_batch_total - len(self._thumbnail_batch_queue) - 1
            # 複数行の詳細はステータスバーでは読みにくいので1行目だけ出す
            short = (message or "").splitlines()[0]
            self.statusBar().showMessage(
                f"サムネイル生成失敗 ({done+1}/{self._thumbnail_batch_total}): {short}",
                5000,
            )
        else:
            self._show_error("サムネイル生成エラー", message)
            if self.current_entry is not None:
                self._show_entry(self.current_entry)
        self._cleanup_thumbnail_generation_worker()
        # バッチキューに残りがあれば次を開始（キャンセル時は停止）
        if self._thumbnail_batch_queue and not self._thumbnail_batch_cancelled:
            QTimer.singleShot(100, self._start_next_thumbnail_in_batch)
        elif self._thumbnail_batch_total >= 1 or self._thumbnail_batch_cancelled:
            self._finish_thumbnail_batch()

    def _choose_import_conflict_policy(self, title: str, message: str) -> str | None:
        dialog = ImportOptionsDialog(title, message, self)
        QTimer.singleShot(0, lambda: self._center_window(dialog))
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog.conflict_policy

    def run_import(self, mode: str) -> None:
        title = "移動取り込み" if mode == "move" else "コピー取り込み"
        message = "選択した wildcard ファイルをライブラリへ移動します。" if mode == "move" else "選択した wildcard ファイルをライブラリへコピーします。"
        conflict_policy = self._choose_import_conflict_policy(title, "一括取り込み時の重複ファイルの扱いを選んでください。")
        if not conflict_policy:
            return
        inspection = self.repo.inspect_source_thumbnail_roots(self.settings)
        if not inspection["configured_exists"] and not inspection["existing_roots"]:
            self._show_warning(
                title,
                "設定されたサムネイル取込元ルートが見つかりません。\n"
                "wildcard 本体は取り込みできますが、サムネイルは取り込まれません。\n\n"
                f"設定値:\n{inspection['configured_root']}",
            )
        elif not inspection["configured_exists"] and inspection["existing_roots"]:
            self._show_info(
                title,
                "設定されたサムネイル取込元ルートは見つかりませんでしたが、\n"
                "代わりに使えそうな場所があります。\n\n"
                f"設定値:\n{inspection['configured_root']}\n\n"
                f"使用候補:\n{inspection['existing_roots'][0]}",
            )
        if self._ask_yes_no(title, message) != QMessageBox.Yes:
            return

        progress = self._create_progress_dialog(title, f"{title}中...", can_cancel=True)
        try:
            stats = self.repo.import_from_sources(
                self.settings,
                mode=mode,
                conflict_policy=conflict_policy,
                progress=lambda i, total, name: self._step_progress(progress, i, total, name),
            )
            self.rescan_library()
            self.statusBar().showMessage(
                f"{title}完了: ワイルドカード{stats['imported']}件 / サムネイル{stats['thumbnails']}件 / スキップ{stats['skipped']}件",
                6000,
            )
            if stats["thumbnail_source_roots"] == 0:
                self._show_warning(
                    title,
                    "設定されたサムネイル取込元パスが見つかりません。\n"
                    "サムネイルは 0 件でした。取込元パスを確認してください。",
                )
        except OperationCancelledError:
            self.statusBar().showMessage(f"{title} をキャンセルしました", 5000)
        except Exception as exc:
            self._show_error("取り込みエラー", str(exc))
        finally:
            progress.close()

    def run_single_import(self, mode: str) -> None:
        if not self.current_entry:
            self._show_info("個別取り込み", "先に wildcard を選択してください。")
            return
        title = "移動取り込み" if mode == "move" else "コピー取り込み"
        conflict_policy = self._choose_import_conflict_policy(
            title,
            f"この項目だけを取り込みますか？\n\n{self.current_entry.rel_path}\n\n既存ファイルの扱いを選んでください。",
        )
        if not conflict_policy:
            return
        try:
            stats = self.repo.import_single_from_sources(
                self.settings,
                Path(self.current_entry.rel_path),
                mode=mode,
                conflict_policy=conflict_policy,
            )
            self.rescan_library()
            self.statusBar().showMessage(
                f"{title}完了: ワイルドカード{stats['imported']}件 / サムネイル{stats['thumbnails']}件 / スキップ{stats['skipped']}件",
                6000,
            )
        except Exception as exc:
            self._show_error("取り込みエラー", str(exc))

    def _sync_gallery_source(self) -> None:
        """list_model に「2枚目以降」の走査元を配線する（設定変更でも再呼び出し）。"""
        root = _safe_resolve_path(Path(self.settings.thumbnail_root))
        self.list_model.thumbnail_root = root

        def listing(folder: str) -> list[str]:
            target = root / folder if folder else root
            try:
                with os.scandir(target) as entries:
                    return [de.name for de in entries if de.is_file()]
            except OSError:
                return []

        self.list_model.gallery_listing_provider = listing

    def _thumbnail_source_root(self) -> Path:
        return _safe_resolve_path(Path(self.settings.thumbnail_root))

    def _pick_image_path(self, title: str, entry: WildcardEntry) -> str:
        shown = self.list_model.display_path_for(entry)
        start_dir = str(Path(shown).parent) if shown else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            title,
            start_dir,
            "画像 (*.png *.jpg *.jpeg *.webp *.bmp);;すべて (*)",
        )
        return path

    def _write_thumbnail_image(self, source: str, dest: Path) -> bool:
        """画像をサムネイル保存先（WEBP q82）へアトミックに書き出す。生成時と同じ形式・同じ上限。"""
        temp_path: Path | None = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(source) as src:
                image = src.convert("RGB")
            longest = max(image.size)
            if longest > THUMBNAIL_ASSIGN_MAX:
                scale = THUMBNAIL_ASSIGN_MAX / longest
                image = image.resize(
                    (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                    Image.LANCZOS,
                )
            fd, temp_name = tempfile.mkstemp(prefix=f".{dest.stem}.", suffix=".webp.tmp", dir=dest.parent)
            os.close(fd)
            temp_path = Path(temp_name)
            image.save(temp_path, "WEBP", quality=82, method=6)
            # C4: 1枚目への上書き時は生成経路と同じく前世代を退避する（.gN 追加時は対象外）
            thumb_root = _safe_resolve_path(Path(self.settings.thumbnail_root))
            try:
                rel = _safe_resolve_path(dest).relative_to(thumb_root)
            except ValueError:
                rel = None
            if rel is not None and rel.name.endswith(".preview.webp") and "_preview_thumbs" not in rel.parts:
                card_stem = rel.name.removesuffix(".preview.webp")
                backup_dest = thumb_root / THUMB_BACKUP_SUBDIR / rel.parent / f"{card_stem}.preview.webp.bak"
                # 既存の1枚目が .preview.webp 以外の拡張子（.png/.jpg 等）で存在していた場合も退避対象にする
                alt_first: Path | None = None
                if not dest.exists():
                    for ext in (".png", ".jpg", ".jpeg", ".webp"):
                        for cand_name in (f"{card_stem}.preview{ext}", f"{card_stem}{ext}"):
                            cand = dest.parent / cand_name
                            if cand.exists() and os.path.normcase(str(cand)) != os.path.normcase(str(dest)):
                                alt_first = cand
                                break
                        if alt_first is not None:
                            break
                if dest.exists():
                    backup_existing_thumbnail(dest, backup_dest)
                elif alt_first is not None:
                    backup_existing_thumbnail(alt_first, backup_dest)
                    move_to_trash(alt_first)
            safe_replace(temp_path, dest)
            temp_path = None
            return True
        except Exception as exc:
            if temp_path is not None and temp_path.exists():
                move_to_trash(temp_path)
            self._show_error("サムネイル登録エラー", f"{source}\n\n{exc}")
            return False

    def _refresh_entry_after_thumb_change(self, entry: WildcardEntry) -> WildcardEntry | None:
        try:
            updated = self.repo.refresh_entry(self.settings, Path(entry.abs_path))
        except Exception as exc:
            self._show_error("サムネイル反映エラー", f"ファイル操作は完了しましたが、DB反映に失敗しました。\n{exc}")
            return None
        self._replace_entry(updated)
        return updated

    def assign_thumbnail_from_current(self) -> None:
        self.assign_thumbnail_from_image(self.current_entry)

    def add_thumbnail_from_current(self) -> None:
        self.add_thumbnail_image(self.current_entry)

    def delete_current_thumbnail(self) -> None:
        self.delete_thumbnail_image(self.current_entry)

    def restore_previous_thumbnail(self, entry: WildcardEntry | None = None) -> bool:
        """C4: 直前のサムネイル（退避）を1段階だけ戻す。復元後は退避をゴミ箱へ移す。"""
        entry = entry if entry is not None else self.current_entry
        if entry is None:
            self._show_info("サムネイルの復元", "カードを選択してください。")
            return False
        thumb_root = Path(self.settings.thumbnail_root)
        backup = thumbnail_backup_destination(thumb_root, entry.rel_path)
        if not backup.exists():
            self._show_info("サムネイルの復元", "このカードには復元できる前回のサムネイルがありません。")
            return False
        if self._ask_yes_no(
            "サムネイルの復元",
            f"現在のサムネイルを、前回生成時の画像に戻します。\n\n{entry.rel_path}\n\n"
            "復元は1段階だけです（退避は復元後にゴミ箱へ移動します）。",
            default_button=QMessageBox.No,
        ) != QMessageBox.Yes:
            return False
        dest = ensure_thumbnail_destination(self._thumbnail_source_root(), entry.rel_path)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=f".{dest.stem}.", suffix=".webp.tmp", dir=dest.parent)
            os.close(fd)
            try:
                shutil.copy2(backup, temp_name)
                safe_replace(temp_name, dest)
            except Exception:
                move_to_trash(temp_name)
                raise
        except Exception as exc:
            self._show_error("サムネイルの復元", f"復元に失敗しました:\n{exc}")
            return False
        if not self._move_to_trash(backup):
            log.warning("復元後の退避ファイルをゴミ箱へ移せませんでした: %s", backup)
            self.statusBar().showMessage("復元しました（退避ファイルは残っています）", 6000)
        updated = self._refresh_entry_after_thumb_change(entry)
        if updated is not None:
            self.list_model.reset_variant(updated.rel_path)
            self.statusBar().showMessage(f"前回のサムネイルを復元しました: {dest.name}", 5000)
            return True
        return False

    def restore_thumbnail_from_current(self) -> None:
        self.restore_previous_thumbnail(self.current_entry)

    def assign_thumbnail_from_image(self, entry: WildcardEntry | None) -> None:
        """既存画像をそのカードの1枚目のサムネイルとして登録する（API生成を使わない差し替え）。

        保存先は生成と同じ ``{thumbnail_root}/{rel.parent}/{stem}.preview.webp``
        （`ensure_thumbnail_destination`）。ここが最優先候補になるので、
        生成済み画像を後から差し替えた場合も表示が負けない。
        """
        if entry is None:
            self._show_info("サムネイル登録", "カードを選択してください。")
            return
        path = self._pick_image_path("サムネイルに使う画像を選択", entry)
        if not path:
            return
        dest = ensure_thumbnail_destination(self._thumbnail_source_root(), entry.rel_path)
        if dest.exists() and self._ask_yes_no(
            "サムネイル登録",
            f"既存の1枚目を上書きします。\n\n{dest.name}",
            default_button=QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        if not self._write_thumbnail_image(path, dest):
            return
        self.list_model.reset_variant(entry.rel_path)
        if self._refresh_entry_after_thumb_change(entry) is not None:
            self.statusBar().showMessage(f"1枚目を登録しました: {dest.name}", 5000)

    def add_thumbnail_image(self, entry: WildcardEntry | None) -> None:
        """2枚目以降の画像を追加する（ダブルクリックでめくれるカードになる）。"""
        if entry is None:
            self._show_info("サムネイル追加", "カードを選択してください。")
            return
        pages = self.list_model.gallery_paths(entry)
        path = self._pick_image_path("追加する画像を選択", entry)
        if not path:
            return
        if not pages:
            # 1枚目すら無いカードでは、g2 に置いても「2枚目のない1枚目」になる。
            # そのまま1枚目として登録する（枚数の穴を埋めない）。
            dest = ensure_thumbnail_destination(self._thumbnail_source_root(), entry.rel_path)
        else:
            dest = next_gallery_slot(self._thumbnail_source_root(), entry.rel_path)
        if not self._write_thumbnail_image(path, dest):
            return
        self.list_model.invalidate_gallery(entry.rel_path)
        updated = self._refresh_entry_after_thumb_change(entry)
        if updated is not None:
            shown = self.list_model.variant_count(updated)
            self.show_toast(f"{shown}枚目を追加しました（ダブルクリックでめくれます）")
            self.statusBar().showMessage(f"サムネイルを追加しました: {dest.name}", 5000)

    def delete_thumbnail_image(self, entry: WildcardEntry | None, *, all_pages: bool = False,
                              page_index: int | None = None) -> None:
        """カードは消さずにサムネイル画像だけゴミ箱へ移動する。

        既定は「表示中の1枚」。複数枚あるカードで目的の枚を消したいときは
        `page_index`（0起点）で枚を直接指定する — めくって合わせなくても
        右クリックから選べるほうが意図とズレない（消す対象を間違えると
        手元に戻すのにごみ箱を開けなければならない）。
        """
        if entry is None:
            self._show_info("サムネイル削除", "カードを選択してください。")
            return
        pages = self.list_model.gallery_paths(entry)
        if not pages:
            self._show_info("サムネイル削除", "このカードにサムネイルはありません。")
            return
        if all_pages:
            picked = list(enumerate(pages))
        elif page_index is not None:
            if not 0 <= page_index < len(pages):
                self._show_info("サムネイル削除",
                                f"{page_index + 1}枚目は存在しません（現在 {len(pages)} 枚）。")
                return
            picked = [(page_index, pages[page_index])]
        else:
            # 表示中パスは DB 由来（`H:\`）で pages（`h:\`）と大小文字がズレるため、
            # 枚目索引は `pages.index()` ではなく実パス同一性で引き当てる。
            shown = self.list_model.display_path_for(entry) or pages[0]
            pos = next((i for i, p in enumerate(pages) if thumbnail_paths_equal(p, shown)), 0)
            picked = [(pos, pages[pos])]
        targets = [Path(p) for _i, p in picked]
        names = "\n".join(f"  {i + 1}枚目: {Path(p).name}" for i, p in picked[:6])
        if len(picked) > 6:
            names += f"\n  ... 他 {len(picked) - 6} 件"
        if self._ask_yes_no(
            "サムネイル削除",
            f"カードは残し、サムネイル画像だけをゴミ箱に移動します。\n\n{names}",
            default_button=QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        moved = [p for p in targets if self._move_to_trash(p)]
        if not moved:
            self._show_error("サムネイル削除", "ゴミ箱に移動できませんでした。パス権限をご確認ください。")
            return
        # 削除で枚番号がずれる（g3 が残って g2 が消える等）ので、
        # カード側の表示枚目は 1枚目へ戻して組み直す
        self.list_model.forget_thumbnail(entry.rel_path)
        updated = self._refresh_entry_after_thumb_change(entry)
        if updated is not None:
            rest = self.list_model.gallery_paths(updated)
            self.show_toast(f"{len(moved)}枚のサムネイルを削除しました" + (f"（残り {len(rest)} 枚）" if rest else ""))

    def _build_thumbnail_dry_run_lines(self, entries: list[WildcardEntry], limit: int = 20) -> list[str]:
        """C8: 送信予定プロンプトのドライラン行を作る（API は呼ばない）。

        本文が空のエントリはリポジトリから読み直す。生成プロンプト接頭辞は合成するが、
        ランダムワイルドカード合成分（生成時に1行選ばれる）は含めない。
        """
        lines: list[str] = []
        for entry in list(entries)[:limit]:
            content = entry.content or ""
            if not content.strip():
                try:
                    content = self.repo.load_entry_content(Path(entry.abs_path))
                except Exception:
                    content = ""
            body = ThumbnailApiClient._pick_prompt(content)
            prompt = ThumbnailApiClient._compose_prompt(self.settings.generation_prompt_prefix, body)
            lines.append(f"{entry.rel_path}: {prompt or '(本文なし)'}")
        return lines

    def _confirm_thumbnail_dry_run(self, entries: list[WildcardEntry], title: str = "サムネイル生成") -> bool:
        """C8: 先頭20件の送信予定プロンプトを表示して実行可否を確認する。既定ボタンは「いいえ」。"""
        lines = self._build_thumbnail_dry_run_lines(entries, limit=20)
        text = (
            f"{len(entries)} 件のサムネイルを生成します。\n"
            f"送信予定プロンプト（先頭 {len(lines)} 件）:\n" + "\n".join(lines)
        )
        if len(entries) > len(lines):
            text += f"\n... 他 {len(entries) - len(lines)} 件"
        if self.settings.thumbnail_random_wildcard and self.settings.thumbnail_random_wildcard_root:
            text += "\n※ランダムワイルドカード合成分は含まれません（生成時に1行合成されます）"
        return self._ask_yes_no(title, text, default_button=QMessageBox.No) == QMessageBox.Yes

    def open_thumbnail_generation_dialog(self, entries: list[WildcardEntry] | None = None) -> None:
        """右クリック／ツールメニューから毎回サムネイル生成オプションダイアログを開く。"""
        from .thumbnail_generation_dialog import ThumbnailGenerationDialog

        if (
            (self.thumbnail_generation_thread is not None and self.thumbnail_generation_thread.isRunning())
            or (self._missing_thumb_thread is not None and self._missing_thumb_thread.isRunning())
        ):
            self._show_info("サムネイル生成", "別のサムネイル生成が実行中です。")
            return

        # QAction.triggered は checked(bool) を渡してくる場合があるため list 以外は無視
        selected_entries: list[WildcardEntry] = []
        if isinstance(entries, list) and entries:
            seen_paths: set[str] = set()
            for e in entries:
                if e is not None and e.abs_path not in seen_paths:
                    seen_paths.add(e.abs_path)
                    selected_entries.append(e)
        else:
            selected_entries = self._selected_card_entries(self.current_entry)

        if not selected_entries:
            self._show_info("サムネイル生成", "先に wildcard を選択してください。")
            return

        roots = [root for root in self._lora_search_roots() if root.is_dir()]
        index = self._refresh_lora_weight_index() if roots else {}
        weight_names = set(index) if roots else None

        dialog = ThumbnailGenerationDialog(
            selected_entries,
            self.settings,
            base_map=self._lora_base_model_map,
            lora_weight_names=weight_names,
            initial_options=self._last_thumb_gen_options,
            parent=self,
        )
        QTimer.singleShot(0, lambda: self._center_window(dialog))
        if dialog.exec() != QDialog.Accepted:
            return
        self._last_thumb_gen_options = dialog.build_options()
        self.settings.thumb_gen_options = self._last_thumb_gen_options.to_dict()
        try:
            self.ui_state_store.save(self.settings)
        except Exception as exc:
            log.warning("サムネイル生成オプションの保存に失敗しました: %s", exc)
        jobs = dialog.planned_jobs()
        if not jobs:
            return
        if not self._ensure_generation_service_ready():
            return

        self._thumbnail_batch_weight_names = weight_names
        self._thumbnail_batch_api = ThumbnailApiClient()
        self._thumbnail_batch_queue = [job.entry for job in jobs]
        self._thumbnail_batch_job_map = {job.entry.abs_path: job for job in jobs}
        self._thumbnail_batch_total = len(jobs)
        self._thumbnail_batch_use_random = False
        self._thumbnail_batch_cancelled = False
        self._start_next_thumbnail_in_batch()

    def generate_thumbnail_for_current(self, entries: list[WildcardEntry] | None = None) -> None:
        """選択中のカード（単数または複数）のサムネイルを生成する。

        複数カードが選択されている場合はキューに積んで順次生成する。
        sd-webui API は単一画像生成しかサポートしないため、アプリ側で
        キューイングして1枚ずつ処理する。
        """
        if (
            (self.thumbnail_generation_thread is not None and self.thumbnail_generation_thread.isRunning())
            or (self._missing_thumb_thread is not None and self._missing_thumb_thread.isRunning())
        ):
            self._show_info("サムネイル生成", "別のサムネイル生成が実行中です。")
            return

        # 対象エントリ（引数優先。未指定なら現在の選択）
        selected_entries: list[WildcardEntry] = []
        if isinstance(entries, list) and entries:
            seen_paths: set[str] = set()
            for e in entries:
                if e is not None and e.abs_path not in seen_paths:
                    seen_paths.add(e.abs_path)
                    selected_entries.append(e)
        else:
            selected_entries = self._selected_card_entries(self.current_entry)

        if not selected_entries:
            self._show_info("サムネイル生成", "先に wildcard を選択してください。")
            return

        # C8: 複数選択の一括生成では、送信予定プロンプトの先頭20件を確認してから実行する
        if len(selected_entries) > 1 and not self._confirm_thumbnail_dry_run(selected_entries):
            return

        if not self._ensure_generation_service_ready():
            return

        # A4: ランダム合成の可否は設定（thumbnail_random_wildcard）のみで決める。生成ごとの確認はしない
        use_random = bool(self.settings.thumbnail_random_wildcard)
        roots = [root for root in self._lora_search_roots() if root.is_dir()]
        index = self._refresh_lora_weight_index() if use_random else {}
        self._thumbnail_batch_weight_names = set(index) if use_random and roots else None
        self._thumbnail_batch_api = ThumbnailApiClient()

        # バッチ状態を初期化
        self._thumbnail_batch_queue = list(selected_entries)
        self._thumbnail_batch_job_map = {}
        self._thumbnail_batch_total = len(selected_entries)
        self._thumbnail_batch_use_random = use_random
        self._thumbnail_batch_cancelled = False

        # 最初の1枚を開始
        self._start_next_thumbnail_in_batch()

    def _ensure_generation_service_ready(self) -> bool:
        """生成前に接続を1回確認し、必要なら設定コマンドで起動して待つ。"""
        cancelled = Event()
        timeout = max(5, int(self.settings.generation_start_timeout_sec))
        dialog = QProgressDialog("生成サービスのAPI応答を待っています…", "キャンセル", 0, timeout, self)
        dialog.setWindowTitle("生成サービス起動")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(cancelled.set)

        def update(remaining: int, message: str) -> None:
            dialog.setLabelText(message)
            dialog.setValue(max(0, timeout - remaining))
            QApplication.processEvents()

        dialog.show()
        QApplication.processEvents()
        try:
            ok, error = self._generation_service.ensure_available(self.settings, cancelled, update)
        except Exception as exc:
            log.exception("生成サービスの接続確認に失敗しました")
            ok, error = False, f"生成サービスの接続確認に失敗しました: {exc}"
        finally:
            dialog.close()
        if not ok:
            log.error("生成を開始しませんでした: %s", error)
            self._show_error("生成サービス", error)
        return ok

    def _start_next_thumbnail_in_batch(self) -> None:
        """バッチキューから次の1枚を取り出してサムネイル生成を開始する。"""
        # キャンセルチェック
        if self._thumbnail_batch_cancelled:
            self._finish_thumbnail_batch()
            return

        # キューが空ならバッチ終了
        if not self._thumbnail_batch_queue:
            self._finish_thumbnail_batch()
            return

        # まだ生成スレッドが動いている場合は何もしない（二重起動防止）
        if self.thumbnail_generation_thread is not None and self.thumbnail_generation_thread.isRunning():
            return

        # 次のエントリを取り出す
        entry = self._thumbnail_batch_queue.pop(0)
        # 既に current_entry になっているエントリでなくても生成可能
        # （右パネルの表示は現在の選択を維持するため、current_entry は更新しない）

        # 進捗表示
        job = self._thumbnail_batch_job_map.get(entry.abs_path)
        preset = getattr(job, "preset", None) if job is not None else None
        preset_tag = f"[{preset.label}] " if preset is not None else ""
        done = self._thumbnail_batch_total - len(self._thumbnail_batch_queue)
        if self._thumbnail_batch_total > 1:
            msg = f"サムネイルを生成中... ({done}/{self._thumbnail_batch_total})\n{preset_tag}{entry.stem}"
        else:
            msg = f"サムネイルを生成中...\n{preset_tag}画像を準備しています..."
        self._start_thumbnail_loading_feedback(msg)
        self.statusBar().showMessage(
            f"{preset_tag}サムネイルを生成中... ({done}/{self._thumbnail_batch_total})"
            if self._thumbnail_batch_total > 1
            else f"{preset_tag}サムネイルを生成中...",
            0,
        )

        worker_settings = copy.copy(self.settings)
        worker_settings.thumbnail_random_wildcard = self._thumbnail_batch_use_random
        self.thumbnail_generation_thread = QThread(self)
        manifest_path = (self.app_dir / "logs" / "thumbnail_manifest.jsonl") if job is not None else None
        self.thumbnail_generation_worker = SingleThumbnailWorker(
            self.db_path,
            worker_settings,
            entry,
            self._thumbnail_batch_weight_names,
            self._thumbnail_batch_api,
            preset=preset,
            character_tag=getattr(job, "character_tag", None) if job is not None else None,
            character_source=getattr(job, "character_source", "") if job is not None else "",
            manifest_path=manifest_path,
        )
        self.thumbnail_generation_worker.moveToThread(self.thumbnail_generation_thread)
        self.thumbnail_generation_thread.started.connect(self.thumbnail_generation_worker.run)
        self.thumbnail_generation_worker.finished.connect(self._on_thumbnail_generation_finished)
        self.thumbnail_generation_worker.failed.connect(self._on_thumbnail_generation_failed)
        self.thumbnail_generation_thread.start()
        self._update_thumbnail_batch_actions()

    def _update_thumbnail_batch_actions(self) -> None:
        """C7: 再開／中断アクションの有効状態を現在の残キューに合わせる。"""
        resume_action = getattr(self, "action_thumbnail_resume", None)
        if resume_action is not None:
            resume_action.setEnabled(
                bool(getattr(self, "_missing_thumb_remaining", []))
                or bool(getattr(self, "_thumbnail_batch_queue", []))
            )
        cancel_action = getattr(self, "action_thumbnail_batch_cancel", None)
        if cancel_action is not None:
            thread = getattr(self, "thumbnail_generation_thread", None)
            cancel_action.setEnabled(bool(thread is not None and thread.isRunning()))

    def _cancel_thumbnail_batch_action(self) -> None:
        """ツールメニューからの複数選択バッチ中断（現在の1枚の完了後に停止し、残りは再開可能）。"""
        self._cancel_thumbnail_batch()
        self.statusBar().showMessage("現在の生成が終わり次第、中断します（残りは再開できます）", 4000)

    def _finish_thumbnail_batch(self) -> None:
        """バッチ生成の終了処理。中断時は残キューを保持して再開できるようにする。"""
        self._stop_thumbnail_loading_feedback()
        total = self._thumbnail_batch_total
        cancelled = self._thumbnail_batch_cancelled
        remaining = list(self._thumbnail_batch_queue) if cancelled else []
        self._generation_service.finish_generation(self.settings)
        if cancelled and remaining:
            # C7: キューと実行条件（ランダム合成・重み集合・API）を保持する
            self._thumbnail_batch_cancelled = False
        else:
            self._thumbnail_batch_queue = []
            self._thumbnail_batch_job_map = {}
            self._thumbnail_batch_total = 0
            self._thumbnail_batch_use_random = False
            self._thumbnail_batch_weight_names = None
            self._thumbnail_batch_cancelled = False
        self._update_thumbnail_batch_actions()
        if total > 1:
            if cancelled and remaining:
                self.statusBar().showMessage(
                    f"サムネイル生成を中断しました（残り {len(remaining)} 件は再開できます）", 6000
                )
            elif cancelled:
                self.statusBar().showMessage("サムネイル生成を中断しました", 5000)
            else:
                self.statusBar().showMessage(f"{total} 件のサムネイルを生成しました", 5000)

    def _cancel_thumbnail_batch(self) -> None:
        """バッチ生成をキャンセルする（現在の生成の完了後に停止。残キューは再利用のため保持）。"""
        self._thumbnail_batch_cancelled = True

    def resume_thumbnail_generation(self) -> None:
        """C7: 中断した生成バッチを再開する。不足分バッチを優先し、次に複数選択バッチを再開する。"""
        if getattr(self, "_missing_thumb_remaining", []):
            self._resume_missing_thumbnails()
            return
        if getattr(self, "_thumbnail_batch_queue", []):
            self._resume_thumbnail_batch_selection()
            return
        self._show_info("サムネイル生成の再開", "再開できる生成はありません。")

    def _resume_thumbnail_batch_selection(self) -> None:
        thread = getattr(self, "thumbnail_generation_thread", None)
        if thread is not None and thread.isRunning():
            self._show_info("サムネイル生成の再開", "別のサムネイル生成が実行中です。")
            return
        remaining = [entry for entry in self._thumbnail_batch_queue if Path(entry.abs_path).exists()]
        self._thumbnail_batch_queue = remaining
        if not remaining:
            self._thumbnail_batch_job_map = {}
            self._thumbnail_batch_total = 0
            self._thumbnail_batch_use_random = False
            self._thumbnail_batch_weight_names = None
            self._update_thumbnail_batch_actions()
            self._show_info("サムネイル生成の再開", "再開できる生成はありません。")
            return
        if len(remaining) > 1 and not self._confirm_thumbnail_dry_run(remaining):
            return
        if not self._ensure_generation_service_ready():
            return
        self._thumbnail_batch_cancelled = False
        self._update_thumbnail_batch_actions()
        self._start_next_thumbnail_in_batch()

    def generate_missing_thumbnails(self) -> None:
        """不足分サムネイルをバックグラウンドワーカーで生成する（H1 修正）。

        以前は UI スレッド上で QApplication.processEvents() を呼びながら
        同期ループを回していたが、QThread + MissingThumbnailBatchWorker に
        置き換えてフリーズとリエントラントバグを解消した。
        """
        if (
            (self._missing_thumb_thread is not None and self._missing_thumb_thread.isRunning())
            or (self.thumbnail_generation_thread is not None and self.thumbnail_generation_thread.isRunning())
        ):
            self._show_info("不足サムネイル一括生成", "別のサムネイル生成が実行中です。")
            return
        targets = [entry for entry in self.filtered_entries if not entry.has_thumbnail]
        if not targets:
            self._show_info("不足サムネイル一括生成", "不足しているサムネイルはありません。")
            return
        # C8: ドライランで送信予定プロンプトの先頭20件を確認してから実行する
        if not self._confirm_thumbnail_dry_run(targets, title="不足サムネイル一括生成"):
            return
        use_random = bool(self.settings.thumbnail_random_wildcard)
        if not self._ensure_generation_service_ready():
            return

        # 新規の一括生成を始めたら、以前の残キューは破棄する
        self._missing_thumb_remaining = []
        self._update_thumbnail_batch_actions()
        self._launch_missing_thumbnail_batch(targets, use_random)

    def _launch_missing_thumbnail_batch(self, targets: list[WildcardEntry], use_random: bool) -> None:
        """C7: 不足分バッチのワーカー起動（新規開始と再開で共通）。"""
        self._missing_thumb_progress = self._create_progress_dialog(
            "不足サムネイル一括生成", "サムネイルを生成中...", maximum=len(targets), can_cancel=True
        )
        self._missing_thumb_progress.canceled.connect(self._cancel_missing_thumbnail_batch)
        self.statusBar().showMessage("サムネイルを生成中...", 0)
        self._missing_thumb_done = 0
        self._missing_thumb_total = len(targets)

        self._missing_thumb_thread = QThread(self)
        self._missing_thumb_worker = MissingThumbnailBatchWorker(
            self.db_path, self.settings, self.api, targets, use_random,
            (set(self._refresh_lora_weight_index())
             if use_random and any(root.is_dir() for root in self._lora_search_roots()) else None),
        )
        self._missing_thumb_worker.moveToThread(self._missing_thumb_thread)
        self._missing_thumb_thread.started.connect(self._missing_thumb_worker.run)
        self._missing_thumb_worker.progress.connect(self._on_missing_thumb_progress)
        self._missing_thumb_worker.item_finished.connect(self._on_missing_thumb_item_finished)
        self._missing_thumb_worker.item_failed.connect(self._on_missing_thumb_item_failed)
        self._missing_thumb_worker.finished.connect(self._on_missing_thumb_finished)
        self._missing_thumb_worker.cancelled.connect(self._on_missing_thumb_cancelled)
        # ワーカー終了時に必ずスレッド後始末を行う
        for sig in (self._missing_thumb_worker.finished, self._missing_thumb_worker.cancelled):
            sig.connect(self._cleanup_missing_thumbnail_worker)
        self._missing_thumb_thread.start()

    def _resume_missing_thumbnails(self) -> None:
        """C7: 中断した不足分バッチの残件だけを再開する。"""
        if (
            (self._missing_thumb_thread is not None and self._missing_thumb_thread.isRunning())
            or (self.thumbnail_generation_thread is not None and self.thumbnail_generation_thread.isRunning())
        ):
            self._show_info("不足サムネイル一括生成", "別のサムネイル生成が実行中です。")
            return
        remaining: list[WildcardEntry] = []
        seen: set[str] = set()
        for entry in self._missing_thumb_remaining:
            current = self.entry_by_path.get(entry.abs_path, entry)
            if current.abs_path in seen or current.has_thumbnail or not Path(current.abs_path).exists():
                continue
            seen.add(current.abs_path)
            remaining.append(current)
        self._missing_thumb_remaining = remaining
        self._update_thumbnail_batch_actions()
        if not remaining:
            self._show_info("不足サムネイル一括生成", "再開できる生成はありません。")
            return
        if not self._confirm_thumbnail_dry_run(remaining, title="不足サムネイル一括生成"):
            return
        use_random = bool(self.settings.thumbnail_random_wildcard)
        if not self._ensure_generation_service_ready():
            return
        self._missing_thumb_remaining = []
        self._update_thumbnail_batch_actions()
        self._launch_missing_thumbnail_batch(remaining, use_random)

    def _cancel_missing_thumbnail_batch(self) -> None:
        if self._missing_thumb_worker is not None:
            self._missing_thumb_worker.cancel()

    def _on_missing_thumb_progress(self, current: int, total: int, name: str) -> None:
        dlg = getattr(self, "_missing_thumb_progress", None)
        if dlg is None:
            return
        dlg.setMaximum(total)
        dlg.setValue(current)
        dlg.setLabelText(f"[{(current % 4) * '=':<3}] 生成中 {current}/{total} {elide(name, 64)}")

    def _on_missing_thumb_item_finished(self, updated: WildcardEntry) -> None:
        for pos, existing in enumerate(self.entries):
            if existing.abs_path == updated.abs_path or existing.rel_path == updated.rel_path:
                self.entries[pos] = updated
                break
        for pos, existing in enumerate(self.filtered_entries):
            if existing.abs_path == updated.abs_path or existing.rel_path == updated.rel_path:
                self.filtered_entries[pos] = updated
                break
        # 【方針B】rel_path をキーにキャッシュ操作
        self.list_model.clear_cache_for_path(updated.rel_path)
        row = self.list_model.row_by_path.get(updated.rel_path)
        if row is not None and row < len(self.list_model.entries):
            self.list_model.entries[row] = updated
            idx = self.list_model.index(row, 0)
            self.list_model.dataChanged.emit(idx, idx, [Qt.DecorationRole, Qt.DisplayRole, Qt.SizeHintRole])
            if updated.thumbnail_path:
                try:
                    thumb_file = Path(updated.thumbnail_path)
                    if thumb_file.exists():
                        raw_bytes = thumb_file.read_bytes()
                        raw_image = QImage()
                        raw_image.loadFromData(raw_bytes)
                        if not raw_image.isNull():
                            thumb_size = max(80, self.list_model.thumbnail_size)
                            scaled = cover_crop(raw_image, thumb_size,
                                                int(thumb_size * theme.CARD_ICON_RATIO))
                            if not scaled.isNull():
                                # 【方針B】rel_path を渡す
                                self.list_model.set_icon_directly(updated.rel_path, scaled)
                except Exception:
                    log.debug("Failed to load thumbnail for %s", updated.rel_path, exc_info=True)
        self.card_view.viewport().update()
        self._missing_thumb_done += 1

    def _on_missing_thumb_item_failed(self, abs_path: str, message: str) -> None:
        # 個別失敗はステータスバーに記録するだけ（バッチは継続）
        self.statusBar().showMessage(f"失敗: {Path(abs_path).name} - {message}", 3000)

    def _on_missing_thumb_finished(self, done: int, total: int) -> None:
        self._generation_service.finish_generation(self.settings)
        self._missing_thumb_remaining = []
        self._rebuild_entry_indexes()
        self.apply_filters()
        self._update_thumbnail_batch_actions()
        self.statusBar().showMessage(f"{done} 件のサムネイルを生成しました", 6000)

    def _on_missing_thumb_cancelled(self, remaining: list | None = None) -> None:
        self._generation_service.finish_generation(self.settings)
        self._rebuild_entry_indexes()
        # C7: 未着手分を保持し、ツールメニューから再開できるようにする
        kept: list[WildcardEntry] = []
        seen: set[str] = set()
        for entry in (remaining or []):
            current = self.entry_by_path.get(entry.abs_path, entry)
            if current.abs_path in seen or current.has_thumbnail or not Path(current.abs_path).exists():
                continue
            seen.add(current.abs_path)
            kept.append(current)
        self._missing_thumb_remaining = kept
        self.apply_filters()
        self._update_thumbnail_batch_actions()
        message = f"サムネイル生成をキャンセルしました。完了 {self._missing_thumb_done} 件"
        if kept:
            message += f" / 残り {len(kept)} 件は再開できます"
        self.statusBar().showMessage(message, 6000)

    def _cleanup_missing_thumbnail_worker(self, *args) -> None:
        dlg = getattr(self, "_missing_thumb_progress", None)
        if dlg is not None:
            dlg.close()
            self._missing_thumb_progress = None
        if self._missing_thumb_thread is not None:
            self._missing_thumb_thread.quit()
            self._missing_thumb_thread.wait(2000)
            self._missing_thumb_thread.deleteLater()
        if self._missing_thumb_worker is not None:
            self._missing_thumb_worker.deleteLater()
        self._missing_thumb_thread = None
        self._missing_thumb_worker = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_top_controls_layout()
        self._refresh_path_label()
        if self.current_entry is not None:
            self._update_preview_pixmap()

    def _cleanup_wildcard_preview_thumbnails(self) -> None:
        """新規ワイルドカードダイアログの「サムネイル生成」で作られた一時プレビュー画像を削除する。

        これらはダイアログで衣装ごとに生成された時点ではまだ実体のワイルドカードファイルが
        存在しないプレビュー扱いのファイルで（thumbnail_root/_preview_tmp/ 配下）、
        ワイルドカード作成時に本来の保存先へコピーされた後は不要になる。
        作成せずダイアログを閉じた分も含めて、アプリ終了時にまとめて削除する。
        """
        if not self.settings.thumbnail_root:
            return
        try:
            preview_dir = Path(self.settings.thumbnail_root) / PREVIEW_THUMB_SUBDIR
            if preview_dir.exists():
                move_to_trash(preview_dir)
        except Exception:
            log.debug("Failed to cleanup preview thumbnails", exc_info=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._confirm_discard_or_save_if_needed():
            event.ignore()
            return
        # サムネイルバッチ生成・起動差分スキャン予約・LoRA ベースモデルスキャンをキャンセル
        self._startup_rescan_timer.stop()
        self._cancel_thumbnail_batch()
        cancel_ev = getattr(self, "_lora_base_scan_cancel", None)
        if cancel_ev is not None:
            cancel_ev.set()
        worker_threads = (
            (self.rescan_worker, self.rescan_thread),
            (self._missing_thumb_worker, self._missing_thumb_thread),
            (self.unmade_scan_worker, self.unmade_scan_thread),
        )
        for worker, thread in worker_threads:
            if not self._cancel_and_wait_worker(worker, thread, timeout_ms=5000):
                self._show_error("終了待ち", "ワーカーの終了を5秒以内に確認できませんでした。処理完了後にもう一度閉じてください。")
                event.ignore()
                return
        # Let outstanding thumbnail/content jobs finish cleanly so they do not
        # emit into deleted QObject signal sources during shutdown.
        if not QThreadPool.globalInstance().waitForDone(5000):
            self._show_error("終了待ち", "バックグラウンド処理の終了を5秒以内に確認できませんでした。処理完了後にもう一度閉じてください。")
            event.ignore()
            return
        if not self.list_model.thread_pool.waitForDone(5000):
            self._show_error("終了待ち", "サムネイル読込の終了を5秒以内に確認できませんでした。処理完了後にもう一度閉じてください。")
            event.ignore()
            return
        for thread in (self.cached_load_thread, self.thumbnail_generation_thread):
            if not self._cancel_and_wait_worker(None, thread, timeout_ms=5000):
                self._show_error("終了待ち", "サムネイル処理の終了を5秒以内に確認できませんでした。処理完了後にもう一度閉じてください。")
                event.ignore()
                return
        self._api_monitor.stop()
        if not self._api_monitor.wait(5000):
            self._show_error("終了待ち", "API監視の終了を5秒以内に確認できませんでした。処理完了後にもう一度閉じてください。")
            event.ignore()
            return
        self._generation_service.finish_generation(self.settings)
        self._stop_thumbnail_loading_feedback()
        self._cleanup_wildcard_preview_thumbnails()
        normal = self.normalGeometry()
        self.settings.window_maximized = self.isMaximized()
        if normal.isValid():
            self.settings.window_width = normal.width()
            self.settings.window_height = normal.height()
        else:
            self.settings.window_width = self.width()
            self.settings.window_height = self.height()
        self.settings.splitter_sizes = self.splitter.sizes()
        self.settings.left_split_sizes = self.left_split.sizes()
        # "__favorites__" 系は仮想フォルダなので保存しない（再起動時に復元不能）
        self.settings.last_folder = "" if self.current_folder_prefix.startswith("__favorites__") else self.current_folder_prefix
        self.ui_state_store.save(self.settings)
        super().closeEvent(event)

    @staticmethod
    def _cancel_and_wait_worker(worker, thread, timeout_ms: int = 5000) -> bool:
        if worker is not None and callable(getattr(worker, "cancel", None)):
            worker.cancel()
        if thread is not None and thread.isRunning():
            thread.quit()
            if not thread.wait(timeout_ms):
                return False
        return True

