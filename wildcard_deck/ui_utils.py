"""共有UIヘルパー。

main_window.py と new_wildcard_dialog.py の両方で複製されていた
コンテキストメニュー日本語化処理やパス操作ヘルパーを集約する。
"""
from __future__ import annotations

import logging
import math
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QLineEdit, QMenu, QPlainTextEdit, QTextEdit, QWidget

log = logging.getLogger(__name__)


def parse_int(text: str, default: int) -> int:
    """数値入力欄のテキストを int へ変換する。空欄・変換失敗時は default。"""
    s = (text or "").strip()
    if not s:
        return default
    try:
        return int(s)
    except ValueError:
        return default


def parse_float(text: str, default: float) -> float:
    """数値入力欄のテキストを float へ変換する。空欄・変換失敗・NaN/Inf 時は default。"""
    s = (text or "").strip()
    if not s:
        return default
    try:
        val = float(s)
    except ValueError:
        return default
    if not math.isfinite(val):
        return default
    return val


def add_search_history(history: list[str] | None, query: str, limit: int = 10) -> list[str]:
    """検索履歴へ1件追加する。新規順・重複は先頭へ移動・空欄は無視・上限 limit 件。"""
    q = (query or "").strip()
    if not q:
        return list(history or [])
    result = [item for item in (history or []) if item != q]
    result.insert(0, q)
    return result[:limit]


def _delete_selected_text(widget) -> None:
    """テキストウィジェットの選択範囲を削除する。
    QLineEdit/QTextEdit/QPlainTextEdit いずれでも動作する。
    読取専用ウィジェットでは変更しない。
    """
    is_ro = getattr(widget, "isReadOnly", None)
    if callable(is_ro) and is_ro():
        return
    if hasattr(widget, "textCursor"):
        cursor = widget.textCursor()
        if cursor is not None and cursor.hasSelection():
            cursor.removeSelectedText()
            if hasattr(widget, "setTextCursor"):
                widget.setTextCursor(cursor)
    elif hasattr(widget, "del_"):  # QLineEdit 用
        widget.del_()


def setup_japanese_context_menu(widget: QWidget) -> None:
    """QLineEdit/QTextEdit/QPlainTextEdit のコンテキストメニューを日本語化する。

    以前の実装は「削除」アクションの callback に ``w.deleteLater`` を渡しており、
    右クリック→削除で入力フィールドそのものが消える重大バグがあった。
    ここでは選択テキスト削除に修正し、読取専用時は編集系項目を無効化する。
    """

    def show_menu(w: QWidget, pos) -> None:
        is_ro = getattr(w, "isReadOnly", None)
        read_only = bool(is_ro()) if callable(is_ro) else False
        menu = QMenu(w)
        act_undo = menu.addAction("元に戻す", w.undo)
        act_undo.setShortcut(QKeySequence("Ctrl+Z"))
        act_redo = menu.addAction("やり直し", w.redo)
        act_redo.setShortcut(QKeySequence("Ctrl+Y"))
        menu.addSeparator()
        act_cut = menu.addAction("切り取り", w.cut)
        act_cut.setShortcut(QKeySequence("Ctrl+X"))
        menu.addAction("コピー", w.copy).setShortcut(QKeySequence("Ctrl+C"))
        act_paste = menu.addAction("貼り付け", w.paste)
        act_paste.setShortcut(QKeySequence("Ctrl+V"))
        menu.addSeparator()
        act_del = menu.addAction("削除", lambda w=w: _delete_selected_text(w))
        menu.addSeparator()
        menu.addAction("すべて選択", w.selectAll).setShortcut(QKeySequence("Ctrl+A"))
        if read_only:
            for act in (act_undo, act_redo, act_cut, act_paste, act_del):
                act.setEnabled(False)
        menu.exec(w.mapToGlobal(pos))

    class _ContextMenuFilter(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.ContextMenu:
                show_menu(obj, event.pos())
                return True
            return super().eventFilter(obj, event)

    filt = _ContextMenuFilter(widget)
    widget._context_menu_filter = filt
    widget.installEventFilter(filt)


def open_in_file_manager(path: Path | str, *, select: bool = False) -> bool:
    """クロスプラットフォームでファイル/フォルダをファイラで開く。

    Windows では ``explorer.exe /select,path`` 相当、それ以外では
    ``xdg-open`` (Linux) / ``open`` (macOS) を使う。失敗時は False を返す。
    """
    p = Path(path)
    if sys.platform == "win32":
        import subprocess
        try:
            path_str = str(p)
            if select and p.exists():
                subprocess.Popen(["explorer.exe", f"/select,{path_str}"])
            elif p.exists():
                subprocess.Popen(["explorer.exe", path_str])
            else:
                return False
            return True
        except Exception:
            log.debug("Failed to open file manager (Windows)", exc_info=True)
            return False
    elif sys.platform == "darwin":
        import subprocess
        try:
            args = ["open"]
            if select and p.is_file():
                args += ["-R", str(p)]
            else:
                args.append(str(p.parent if p.is_file() else p))
            subprocess.Popen(
                args,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            log.debug("Failed to open file manager (macOS)", exc_info=True)
            return False
    else:
        import subprocess
        try:
            target = str(p.parent if select and p.is_file() else (p if p.exists() else p.parent))
            subprocess.Popen(
                ["xdg-open", target],
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            log.debug("Failed to open file manager (Linux)", exc_info=True)
            return False


def is_path_within(child: Path, parent: Path) -> bool:
    """``child`` が ``parent`` 配下（同じ場合も含む）かどうかを安全に判定する。

    ``parent in child.parents`` はシンボリックリンク解決後のパスで判定する。
    【WinError 6 対策】resolve() は OSError を投げうるので try/except で保護。
    """
    try:
        child_res = child.resolve(strict=False)
        parent_res = parent.resolve(strict=False)
    except (OSError, ValueError):
        try:
            child_res = child.absolute()
            parent_res = parent.absolute()
        except Exception:
            log.debug("Failed to resolve paths for is_path_within", exc_info=True)
            return False
    return child_res == parent_res or parent_res in child_res.parents
