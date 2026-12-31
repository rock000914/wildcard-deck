"""Widget classes extracted from main_window.py."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import (
    Qt,
    QRectF,
    QTimer,
    QPoint,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPropertyAnimation,
    QEasingCurve,
    Signal,
)
from PySide6.QtGui import QImageReader, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QGraphicsOpacityEffect,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListView,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme

# main_window の寸法と必ず揃える（別々に持つとツールバー行の高さがずれる）
TOOLBAR_BUTTON_SIZE = theme.ICON_BUTTON_SIZE


class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class ApiStatusIndicator(QWidget):
    """API接続状態を示すミニマルインジケーター。「API ●」形式。"""

    _LAMP_COLORS = {
        "off":        theme.DANGER_TEXT,
        "connected":  theme.OK,
        "generating": theme.WARNING,
    }
    _STATE_TOOLTIPS = {
        "off":        "API: 切断",
        "connected":  "API: 接続済",
        "generating": "API: 生成中",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state = "off"
        self.setStyleSheet(f"""
            QFrame#apiIndicator {{
                background: {theme.PANEL_MAIN};
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_CHIP}px;
            }}
        """)
        container = QFrame()
        container.setObjectName("apiIndicator")
        container.setFixedHeight(TOOLBAR_BUTTON_SIZE)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(6)

        self._label = QLabel("API")
        # アプリ全体の QWidget{background} 指定がラベルに効いて pill 色とずれるため、透過で抜く
        self._label.setStyleSheet(
            f"background: transparent; color: {theme.TEXT_MUTED};"
            f" font: 600 {theme.SMALL_SIZE + 1}px 'Segoe UI';"
        )
        layout.addWidget(self._label)

        self._lamp = QLabel()
        self._lamp.setFixedSize(10, 10)
        self._lamp.setStyleSheet(f"background: {self._LAMP_COLORS['off']}; border-radius: 5px;")
        layout.addWidget(self._lamp)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(container)
        self.setToolTip(self._STATE_TOOLTIPS["off"])

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(500)
        self._blink_timer.timeout.connect(self._blink)
        self._blink_on = True

    def set_state(self, state: str) -> None:
        if self._state == state:
            return
        self._state = state
        self.setToolTip(self._STATE_TOOLTIPS.get(state, state))
        if state == "generating":
            self._blink_on = True
            self._lamp.setStyleSheet(f"background: {self._LAMP_COLORS['generating']}; border-radius: 5px;")
            self._blink_timer.start()
        else:
            self._blink_timer.stop()
            color = self._LAMP_COLORS.get(state, self._LAMP_COLORS["off"])
            self._lamp.setStyleSheet(f"background: {color}; border-radius: 5px;")

    def _blink(self) -> None:
        self._blink_on = not self._blink_on
        if self._blink_on:
            self._lamp.setStyleSheet(f"background: {self._LAMP_COLORS['generating']}; border-radius: 5px;")
        else:
            self._lamp.setStyleSheet(f"background: {theme.APP_BG}; border-radius: 5px;")


class ResponsivePixmapLabel(QLabel):
    """リサイズ対応・角丸表示のサムネイルラベル。左クリックで clicked シグナルを送出。"""

    clicked = Signal()
    _CORNER_RADIUS = theme.RADIUS_CARD

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._base_pixmap: QPixmap | None = None

    def setPixmap(self, pixmap: QPixmap | None) -> None:  # type: ignore[override]
        self._base_pixmap = pixmap
        has_img = pixmap is not None and not pixmap.isNull()
        self.setCursor(Qt.PointingHandCursor if has_img else Qt.ArrowCursor)
        self.update()

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.LeftButton
            and self._base_pixmap is not None
            and not self._base_pixmap.isNull()
        ):
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            super().paintEvent(event)
            return
        cr = self.contentsRect()
        if cr.width() <= 0 or cr.height() <= 0:
            return
        scaled = self._base_pixmap.scaled(cr.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x = cr.x() + (cr.width() - scaled.width()) // 2
        y = cr.y() + (cr.height() - scaled.height()) // 2
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(x, y, scaled.width(), scaled.height()), self._CORNER_RADIUS, self._CORNER_RADIUS)
        painter.setClipPath(path)
        painter.drawPixmap(x, y, scaled)
        painter.end()


class ThumbnailZoomDialog(QDialog):
    """サムネイル拡大表示ダイアログ（原寸読込・フィット/ズーム切替・複数枚ページ送り）。"""

    _ZOOM_STEPS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0)

    def __init__(
        self,
        image_paths: list[str],
        *,
        current_index: int = 0,
        title: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._paths = [str(p) for p in image_paths if p]
        self._index = max(0, min(current_index, len(self._paths) - 1)) if self._paths else 0
        self._base_title = title or "サムネイル"
        self._pixmap = QPixmap()
        self._fit_mode = True
        self._zoom = 1.0

        self.setWindowTitle(self._base_title)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setStyleSheet(f"QDialog {{ background: {theme.APP_BG}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # 上部情報バー
        header = QHBoxLayout()
        header.setSpacing(8)
        self.info_label = QLabel()
        self.info_label.setStyleSheet(
            f"color: {theme.TEXT}; font-size: {theme.FONT_SIZE}px; background: transparent;"
        )
        header.addWidget(self.info_label, 1)
        self.zoom_label = QLabel()
        self.zoom_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.SMALL_SIZE + 1}px; background: transparent;"
        )
        header.addWidget(self.zoom_label)
        root.addLayout(header)

        # スクロール可能画像エリア
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(False)
        self.scroll_area.setAlignment(Qt.AlignCenter)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setStyleSheet(
            f"QScrollArea {{ background: {theme.PANEL_MAIN}; border: 1px solid {theme.BORDER};"
            f" border-radius: {theme.RADIUS_PANEL}px; }}"
        )
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setStyleSheet("background: transparent;")
        self.image_label.setCursor(Qt.PointingHandCursor)
        self.image_label.mousePressEvent = self._on_image_clicked  # type: ignore[method-assign]
        self.scroll_area.setWidget(self.image_label)
        root.addWidget(self.scroll_area, 1)

        # 下部操作バー
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.prev_btn = QPushButton("◀ 前へ")
        self.prev_btn.setFixedHeight(theme.BUTTON_HEIGHT - 4)
        self.prev_btn.clicked.connect(lambda: self._step_page(-1))
        self.page_label = QLabel()
        self.page_label.setAlignment(Qt.AlignCenter)
        self.page_label.setMinimumWidth(64)
        self.page_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; background: transparent;")
        self.next_btn = QPushButton("次へ ▶")
        self.next_btn.setFixedHeight(theme.BUTTON_HEIGHT - 4)
        self.next_btn.clicked.connect(lambda: self._step_page(1))

        footer.addWidget(self.prev_btn)
        footer.addWidget(self.page_label)
        footer.addWidget(self.next_btn)
        footer.addStretch(1)

        self.zoom_out_btn = QPushButton("−")
        self.zoom_out_btn.setFixedSize(36, theme.BUTTON_HEIGHT - 4)
        self.zoom_out_btn.clicked.connect(lambda: self._step_zoom(-1))
        self.fit_btn = QPushButton("フィット")
        self.fit_btn.setFixedHeight(theme.BUTTON_HEIGHT - 4)
        self.fit_btn.clicked.connect(self._toggle_fit_or_actual)
        self.zoom_in_btn = QPushButton("＋")
        self.zoom_in_btn.setFixedSize(36, theme.BUTTON_HEIGHT - 4)
        self.zoom_in_btn.clicked.connect(lambda: self._step_zoom(1))
        self.close_btn = QPushButton("閉じる")
        self.close_btn.setFixedHeight(theme.BUTTON_HEIGHT - 4)
        self.close_btn.setMinimumWidth(88)
        self.close_btn.setStyleSheet(theme.button("secondary"))
        self.close_btn.clicked.connect(self.accept)

        footer.addWidget(self.zoom_out_btn)
        footer.addWidget(self.fit_btn)
        footer.addWidget(self.zoom_in_btn)
        footer.addSpacing(8)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

        has_multi = len(self._paths) >= 2
        self.prev_btn.setVisible(has_multi)
        self.page_label.setVisible(has_multi)
        self.next_btn.setVisible(has_multi)

        # 画面サイズに収まる初期サイズを決定
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        max_w = int(avail.width() * 0.85) if avail else 1200
        max_h = int(avail.height() * 0.88) if avail else 900
        self.resize(min(960, max_w), min(900, max_h))
        self.setMinimumSize(420, 420)
        self._load_current_image()

    def _load_current_image(self) -> None:
        if not self._paths:
            self._pixmap = QPixmap()
            self.image_label.setText("画像がありません")
            self.image_label.adjustSize()
            self.info_label.setText(self._base_title)
            self.zoom_label.setText("")
            return
        path = Path(self._paths[self._index])
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        reader.setAutoTransform(True)
        img = reader.read()
        self._pixmap = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
        if self._pixmap.isNull():
            self.image_label.setPixmap(QPixmap())
            self.image_label.setText(f"画像を読み込めませんでした:\n{path.name}")
            self.image_label.adjustSize()
            self.info_label.setText(f"{self._base_title}  —  {path.name}")
            self.zoom_label.setText("")
        else:
            self.info_label.setText(
                f"{self._base_title}  —  {path.name} ({self._pixmap.width()}×{self._pixmap.height()})"
            )
            self._apply_display_size()
        self.page_label.setText(f"{self._index + 1} / {len(self._paths)}")

    def _apply_display_size(self) -> None:
        if self._pixmap.isNull():
            return
        if self._fit_mode:
            vp = self.scroll_area.viewport().size()
            avail_w = max(64, vp.width() - 8)
            avail_h = max(64, vp.height() - 8)
            scaled = self._pixmap.scaled(avail_w, avail_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            ratio = scaled.width() / max(1, self._pixmap.width())
            self.zoom_label.setText(f"フィット ({int(round(ratio * 100))}%)")
            self.fit_btn.setText("100%")
        else:
            tw = max(1, int(round(self._pixmap.width() * self._zoom)))
            th = max(1, int(round(self._pixmap.height() * self._zoom)))
            scaled = self._pixmap.scaled(tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.zoom_label.setText(f"{int(round(self._zoom * 100))}%")
            self.fit_btn.setText("フィット")
        self.image_label.setPixmap(scaled)
        self.image_label.resize(scaled.size())

    def _toggle_fit_or_actual(self) -> None:
        if self._fit_mode:
            self._fit_mode = False
            self._zoom = 1.0
        else:
            self._fit_mode = True
        self._apply_display_size()

    def _on_image_clicked(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._pixmap.isNull():
            self._toggle_fit_or_actual()
            event.accept()

    def _step_zoom(self, direction: int) -> None:
        if self._pixmap.isNull():
            return
        if self._fit_mode:
            vp = self.scroll_area.viewport().size()
            current_ratio = min(
                max(64, vp.width() - 8) / max(1, self._pixmap.width()),
                max(64, vp.height() - 8) / max(1, self._pixmap.height()),
            )
            self._fit_mode = False
            self._zoom = current_ratio
        if direction > 0:
            nxt = next((z for z in self._ZOOM_STEPS if z > self._zoom + 0.01), self._ZOOM_STEPS[-1])
        else:
            nxt = next((z for z in reversed(self._ZOOM_STEPS) if z < self._zoom - 0.01), self._ZOOM_STEPS[0])
        self._zoom = nxt
        self._apply_display_size()

    def _step_page(self, delta: int) -> None:
        if len(self._paths) < 2:
            return
        self._index = (self._index + delta) % len(self._paths)
        self._load_current_image()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_mode and not self._pixmap.isNull():
            self._apply_display_size()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._fit_mode and not self._pixmap.isNull():
            self._apply_display_size()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.ControlModifier:
            delta = event.angleDelta().y()
            if delta > 0:
                self._step_zoom(1)
            elif delta < 0:
                self._step_zoom(-1)
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Left:
            self._step_page(-1)
            event.accept()
            return
        if key == Qt.Key_Right:
            self._step_page(1)
            event.accept()
            return
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            self._step_zoom(1)
            event.accept()
            return
        if key == Qt.Key_Minus:
            self._step_zoom(-1)
            event.accept()
            return
        if key == Qt.Key_0:
            self._fit_mode = True
            self._apply_display_size()
            event.accept()
            return
        super().keyPressEvent(event)


class SlowWheelListView(QListView):
    """QListView whose mouse-wheel scroll step is reduced for finer scrolling."""

    def __init__(self, scroll_step: int = 30, parent=None):
        super().__init__(parent)
        self.scroll_step = scroll_step
        self._anchor_row: int | None = None
        self._suppress_native_mouse: bool = False

    def setModel(self, model) -> None:
        super().setModel(model)
        self._anchor_row = None

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        bar = self.verticalScrollBar()
        notches = delta / 120.0
        bar.setValue(bar.value() - int(notches * self.scroll_step))
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            index = self.indexAt(event.pos())
            if index.isValid():
                if event.modifiers() & Qt.ShiftModifier:
                    if self._anchor_row is not None:
                        self._select_range(index)
                        self._suppress_native_mouse = True
                        event.accept()
                        return
                elif not (event.modifiers() & Qt.ControlModifier):
                    self._anchor_row = index.row()
        self._suppress_native_mouse = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._suppress_native_mouse:
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._suppress_native_mouse:
            self._suppress_native_mouse = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _select_range(self, target: QModelIndex) -> None:
        anchor_row = self._anchor_row
        if anchor_row is None:
            return
        model = self.model()
        if model is None:
            return
        row_count = model.rowCount()
        if row_count <= 0:
            self._anchor_row = None
            return
        target_row = target.row()
        if target_row < 0 or target_row >= row_count:
            return
        if anchor_row < 0 or anchor_row >= row_count:
            anchor_row = min(max(0, anchor_row), row_count - 1)
            self._anchor_row = anchor_row

        start_row = min(anchor_row, target_row)
        end_row = max(anchor_row, target_row)

        selection = QItemSelection(model.index(start_row, 0), model.index(end_row, 0))
        sel_model = self.selectionModel()
        sel_model.select(selection, QItemSelectionModel.ClearAndSelect)
        sel_model.setCurrentIndex(target, QItemSelectionModel.NoUpdate)


class ToastPopup(QFrame):
    # 出現はフェードイン＋下からの短いスライド、消えるときはフェードアウト。
    # 子ウィジェットなので windowOpacity は使えず、QGraphicsOpacityEffect で操作する
    _FADE_IN_MS = 140
    _FADE_OUT_MS = 240
    _SLIDE_PX = 12

    def __init__(self, parent: QWidget, message: str):
        super().__init__(parent)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.SubWindow)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setObjectName("toastPopup")
        self.setStyleSheet(
            f"""
            QFrame#toastPopup {{
                background: rgba(27, 37, 51, 235);
                border: 1px solid {theme.BORDER};
                border-radius: {theme.RADIUS_PANEL}px;
            }}
            QLabel {{
                color: {theme.TEXT};
                font-size: {theme.FONT_SIZE}px;
                padding: 10px 14px;
            }}
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(message)
        layout.addWidget(label)
        self.adjustSize()
        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)
        self._anims: list[QPropertyAnimation] = []
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_connected = False

    def show_for(self, ms: int = 2600) -> None:
        self._dismiss_timer.stop()
        if self._dismiss_connected:
            try:
                self._dismiss_timer.timeout.disconnect()
            except Exception:
                pass
            self._dismiss_connected = False
        parent = self.parentWidget()
        if parent is None:
            self.show()
            self._dismiss_timer.timeout.connect(self.close)
            self._dismiss_connected = True
            self._dismiss_timer.start(ms)
            return
        x = max(12, (parent.width() - self.width()) // 2)
        y = max(12, parent.height() - self.height() - 36)
        self.move(x, y + self._SLIDE_PX)
        self.raise_()
        self.show()
        fade_in = self._start(self._opacity, b"opacity", 0.0, 1.0, self._FADE_IN_MS, QEasingCurve.Type.OutCubic)
        slide = QPropertyAnimation(self, b"pos", self)
        slide.setDuration(self._FADE_IN_MS)
        slide.setStartValue(self.pos())
        slide.setEndValue(QPoint(x, y))
        slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anims.append(slide)
        slide.start()
        self._dismiss_timer.timeout.connect(lambda: self._fade_out((fade_in, slide)))
        self._dismiss_connected = True
        self._dismiss_timer.start(ms)

    def closeEvent(self, event) -> None:
        self._dismiss_timer.stop()
        for anim in self._anims:
            anim.stop()
        super().closeEvent(event)

    def _fade_out(self, running) -> None:
        for a in running:
            a.stop()
        # フェードイン途中の割込みでは現在値から減衰させる（1.0へ戻すとカクつく）
        fade_out = self._start(self._opacity, b"opacity", self._opacity.opacity(), 0.0,
                               self._FADE_OUT_MS, QEasingCurve.Type.InQuad)
        fade_out.finished.connect(self.close)

    def _start(self, target, prop, start: float, end: float, duration: int, easing: QEasingCurve.Type) -> QPropertyAnimation:
        anim = QPropertyAnimation(target, prop, self)
        anim.setDuration(duration)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.setEasingCurve(easing)
        self._anims.append(anim)
        anim.start()
        return anim
