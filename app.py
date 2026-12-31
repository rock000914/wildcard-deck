from pathlib import Path
import sys
import traceback

windll = None
if sys.platform == "win32":
    from ctypes import windll  # type: ignore[assignment]

    # If launched via python.exe, detach and hide the inherited console as early as possible.
    try:
        hwnd = windll.kernel32.GetConsoleWindow()
        if hwnd:
            windll.user32.ShowWindow(hwnd, 0)
            windll.kernel32.FreeConsole()
    except Exception:
        pass

from PySide6.QtGui import QFontDatabase, QIcon, QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from wildcard_deck import theme
from wildcard_deck.main_window import MainWindow

UI_FONT_FAMILIES = ["Yu Gothic UI", "Yu Gothic", "Meiryo UI", "Meiryo", "Segoe UI", "Noto Sans CJK JP", "MS Gothic"]


def _choose_ui_font_family() -> str:
    available = set(QFontDatabase.families())
    for family in UI_FONT_FAMILIES:
        if family in available:
            return family
    return QFontDatabase.systemFont(QFontDatabase.GeneralFont).family()


def main() -> int:
    app_dir = Path(__file__).resolve().parent
    from wildcard_deck.logging_setup import setup_logging
    setup_logging(app_dir)
    import logging
    log = logging.getLogger("wildcard_deck")

    def _excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log.critical("Unhandled exception:\n%s", details)
        try:
            app_inst = QApplication.instance()
            if app_inst is not None:
                QMessageBox.critical(
                    None,
                    "Wildcard Deck - 予期しないエラー",
                    f"予期しないエラーが発生しました。\n\n{exc_value}\n\n詳細は logs フォルダを確認してください。",
                )
        except Exception:
            pass

    sys.excepthook = _excepthook

    app_id = "CompassLab.WildcardManager"
    if windll is not None:
        try:
            windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except Exception:
            log.debug("Failed to set AppUserModelID", exc_info=True)
        try:
            hwnd = windll.kernel32.GetConsoleWindow()
            if hwnd:
                windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            log.debug("Failed to hide console window", exc_info=True)
    app = QApplication(sys.argv)
    # 表示言語は QApplication 生成直後・ウィジェット生成前に確定させる。
    # 個々のウィジェットは表示イベントでカタログ翻訳される（wildcard_deck/i18n.py）。
    from wildcard_deck import i18n
    from wildcard_deck.config import SettingsStore
    i18n.install(app)
    i18n.set_language(SettingsStore(app_dir).load().ui_language)
    app.setApplicationName("Wildcard Deck")
    app.setDesktopFileName(app_id)
    app_font = QFont(_choose_ui_font_family())
    app_font.setPointSize(9)
    app.setFont(app_font)
    # 外観の基底は theme に一本化（各ウィジェットの setStyleSheet は上書きしたい所だけ）
    app.setStyleSheet(theme.app_style())
    icon_path = app_dir / "assets" / "wildcard_manager_icon.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    window = MainWindow(app_dir)
    if icon_path.exists():
        window.setWindowIcon(QIcon(str(icon_path)))
    if window.settings.window_maximized:
        window.showMaximized()
    else:
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
