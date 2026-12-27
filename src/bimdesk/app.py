"""SolerTools 主应用编排（单实例锁 + 二次启动唤起 + 热键路由 + 托盘 + 自检模式）."""

from __future__ import annotations

import sys

import win32api
import win32event
import win32gui
from PySide6.QtCore import QObject, QPoint, QTimer
from PySide6.QtGui import QColor, QPalette, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from bimdesk import APP_ID, APP_NAME
from bimdesk.core.autostart import sync_autostart_path_if_enabled
from bimdesk.core.config import ConfigManager
from bimdesk.core.hotkey import HotkeyManager
from bimdesk.core.icons import app_icon
from bimdesk.core.logger import close_loggers, install_loggers, log
from bimdesk.modules.contrast import ContrastController
from bimdesk.modules.dialog_sync import DialogSyncController
from bimdesk.ui.annotate_window import AnnotateWindow
from bimdesk.ui.main_window import MainWindow
from bimdesk.ui.select_overlay import SelectOverlay
from bimdesk.ui.tray import AppTray

_MUTEX_NAME = f"{APP_ID}_SingleInstance_v1"
_IPC_NAME = f"{APP_ID}_SingleInstance_Pipe_v1"


def apply_light_palette(app: QApplication) -> None:
    """强制使用统一的浅色 Fusion 调色板，避免跟随 Windows 深色模式出现白底白字。"""
    app.setStyle("Fusion")
    pal = QPalette()
    c_window = QColor("#F5F6F8")
    c_text = QColor("#1F2937")
    c_base = QColor("#FFFFFF")
    c_alt = QColor("#F9FAFB")
    c_placeholder = QColor("#9CA3AF")
    c_accent = QColor("#A97650")
    c_link = QColor("#2563EB")
    c_disabled = QColor("#94A3B8")

    pal.setColor(QPalette.ColorRole.Window, c_window)
    pal.setColor(QPalette.ColorRole.WindowText, c_text)
    pal.setColor(QPalette.ColorRole.Base, c_base)
    pal.setColor(QPalette.ColorRole.AlternateBase, c_alt)
    pal.setColor(QPalette.ColorRole.ToolTipBase, c_base)
    pal.setColor(QPalette.ColorRole.ToolTipText, c_text)
    pal.setColor(QPalette.ColorRole.Text, c_text)
    pal.setColor(QPalette.ColorRole.PlaceholderText, c_placeholder)
    pal.setColor(QPalette.ColorRole.Button, c_base)
    pal.setColor(QPalette.ColorRole.ButtonText, c_text)
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Link, c_link)
    pal.setColor(QPalette.ColorRole.Highlight, c_accent)
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))

    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c_disabled)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c_disabled)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c_disabled)
    app.setPalette(pal)


def _notify_existing_instance() -> bool:
    sock = QLocalSocket()
    sock.connectToServer(_IPC_NAME)
    if sock.waitForConnected(400):
        sock.write(b"SHOW")
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


class BIMDeskApp(QObject):
    """三合一工具核心生命周期管理器。"""

    def __init__(self, qt_app: QApplication, self_test: bool = False) -> None:
        super().__init__()
        self._app = qt_app
        self._self_test = self_test
        self._app.setApplicationName(APP_ID)
        self._app.setWindowIcon(app_icon())
        self._app.setQuitOnLastWindowClosed(False)

        self._config = ConfigManager()
        self._hotkeys = HotkeyManager(self)
        self._contrast = ContrastController(self._config, self)
        self._dsync = DialogSyncController(self._config, self)

        self._overlay: SelectOverlay | None = None
        self._annotate_wins: list[AnnotateWindow] = []
        self._ipc_server: QLocalServer | None = None

        self._window = MainWindow(
            config=self._config,
            contrast=self._contrast,
            dialog_sync=self._dsync,
            hotkeys=self._hotkeys,
            on_trigger_screenshot=self.start_screenshot,
            on_request_exit=self.quit,
        )
        self._tray = AppTray(
            config=self._config,
            contrast=self._contrast,
            dialog_sync=self._dsync,
            hotkeys=self._hotkeys,
            on_screenshot=self.start_screenshot,
            on_show_panel=self._window.show_and_focus,
            on_exit=self.quit,
        )

        self._hotkeys.triggered.connect(self._on_hotkey)
        if not self._self_test:
            self._hotkeys.install_filter(self._app)
            self._contrast.install_filter(self._app)
            self._setup_ipc()
            sync_autostart_path_if_enabled()

    def _setup_ipc(self) -> None:
        QLocalServer.removeServer(_IPC_NAME)
        server = QLocalServer(self)
        if server.listen(_IPC_NAME):
            server.newConnection.connect(self._on_ipc_connection)
            self._ipc_server = server
        else:
            log(f"单实例 IPC 监听失败: {server.errorString()}")

    def _on_ipc_connection(self) -> None:
        if self._ipc_server is None:
            return
        sock = self._ipc_server.nextPendingConnection()
        if sock is None:
            return
        sock.readyRead.connect(lambda: self._handle_ipc_data(sock))
        sock.disconnected.connect(sock.deleteLater)

    def _handle_ipc_data(self, sock: QLocalSocket) -> None:
        data = bytes(sock.readAll()).decode("utf-8", "ignore").strip()
        if data == "SHOW":
            self._window.show_and_focus()
        sock.disconnectFromServer()

    def start(self, minimized: bool = False) -> None:
        if self._self_test:
            try:
                import ssl

                ctx = ssl.create_default_context()
                assert ctx is not None
                log(f"自检 SSL 正常: {ssl.OPENSSL_VERSION}")
            except Exception as exc:
                log(f"[自检失败] SSL 模块不可用: {exc}")
                self._self_test_failed = True
                QTimer.singleShot(80, lambda: self._exit_with_code(2))
                return
            log("自检模式：已成功初始化配置、核心模块、主面板与托盘（不修改本机 Gamma）")
            QTimer.singleShot(150, self.quit)
            return

        statuses = self._hotkeys.register_batch(dict(self._config.section("hotkeys")))
        self._window._refresh_hotkey_labels()
        failed_hks = [s for s in statuses.values() if not s.registered]

        self._tray.show()

        if self._config.get_nested("contrast", "apply_on_start", default=False):
            self._contrast.apply(save=False)

        if not minimized:
            self._window.show_and_focus()

        if failed_hks:
            names_map = {
                "screenshot": "截图",
                "contrast_toggle": "护眼切换",
                "dialog_sync_now": "手动同步",
            }
            detail = "；".join(
                f"{names_map.get(s.name, s.name)}({s.hotkey}): {s.error}" for s in failed_hks
            )
            self._tray.notify(APP_NAME, f"部分热键未生效：{detail}", 5000)

    def _on_hotkey(self, name: str) -> None:
        if name == "screenshot":
            self.start_screenshot()
        elif name == "contrast_toggle":
            applied = self._contrast.toggle()
            self._tray.notify(
                APP_NAME, "已切换为护眼舒适档" if applied else "已还原精确色彩", 1800
            )
        elif name == "dialog_sync_now":
            ok = self._dsync.manual_sync(via_tray_or_ui=False)
            if ok:
                self._tray.notify(APP_NAME, f"已同步到：{self._dsync.last_folder}", 1800)

    def start_screenshot(self) -> None:
        # 防重入：若已有选区遮罩打开，直接激活，避免叠层泄漏
        if self._overlay is not None:
            try:
                if self._overlay.isVisible():
                    self._overlay.activateWindow()
                    self._overlay.raise_()
                    return
            except RuntimeError:
                self._overlay = None

        overlay = SelectOverlay()
        self._overlay = overlay
        overlay.captured.connect(self._on_captured)
        overlay.cancelled.connect(self._on_overlay_closed)
        overlay.destroyed.connect(self._on_overlay_destroyed)
        overlay.show()
        overlay.activateWindow()
        overlay.raise_()
        overlay.setFocus()

    def _on_overlay_closed(self) -> None:
        self._overlay = None

    def _on_overlay_destroyed(self) -> None:
        self._overlay = None

    def _on_captured(self, pix: QPixmap, global_pos: QPoint) -> None:
        self._overlay = None
        if pix.isNull():
            return
        win = AnnotateWindow(pix, self._config, global_pos=global_pos)
        self._annotate_wins.append(win)
        win.open_settings_requested.connect(self._on_open_settings_from_annotate)
        win.destroyed.connect(lambda _o=None, w=win: self._on_annotate_destroyed(w))
        win.show()
        win.activateWindow()
        win.raise_()

    def _on_open_settings_from_annotate(self, tab_index: int, reason: str) -> None:
        self._tray.notify(APP_NAME, f"{reason}（点击托盘图标可打开主面板配置）", 4500)
        log(f"标注窗提示未配置密钥: {reason}")

    def _on_annotate_destroyed(self, win: AnnotateWindow) -> None:
        if win in self._annotate_wins:
            self._annotate_wins.remove(win)

    def _exit_with_code(self, code: int) -> None:
        self.quit()
        self._app.exit(code)

    def quit(self) -> None:
        log("正在退出 SolerTools…")
        for w in list(self._annotate_wins):
            try:
                w.close()
            except Exception:
                pass
        if self._overlay is not None:
            try:
                self._overlay.close()
            except Exception:
                pass
        self._hotkeys.close()
        self._dsync.shutdown()
        if not self._self_test:
            self._contrast.shutdown()
        self._tray.hide()
        self._window.prepare_exit()
        self._window.close()
        if self._ipc_server is not None:
            self._ipc_server.close()
        self._app.quit()


def run(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    self_test = "--self-test" in args
    minimized = "--minimized" in args

    install_loggers()
    qt_app = QApplication(sys.argv)
    apply_light_palette(qt_app)

    mutex = None
    if not self_test:
        mutex = win32event.CreateMutex(None, True, _MUTEX_NAME)
        if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            if not _notify_existing_instance():
                QMessageBox.information(None, APP_NAME, f"{APP_NAME} 已在运行中，请在右下角托盘查看。")
            close_loggers()
            return 0

    try:
        app = BIMDeskApp(qt_app, self_test=self_test)
        app.start(minimized=minimized)
        code = qt_app.exec()
        return int(code)
    finally:
        if mutex is not None:
            try:
                win32api.CloseHandle(mutex)
            except Exception:
                pass
        close_loggers()
