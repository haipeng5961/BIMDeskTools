"""单一系统托盘图标与右键菜单."""

from __future__ import annotations

import os

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from bimdesk import APP_NAME
from bimdesk.core.autostart import is_autostart_enabled, set_autostart
from bimdesk.core.config import ConfigManager
from bimdesk.core.hotkey import HotkeyManager
from bimdesk.core.icons import app_icon
from bimdesk.modules.contrast import ContrastController
from bimdesk.modules.dialog_sync import DialogSyncController


class AppTray(QObject):
    """统一托盘控制器，动态同步三个模块的开关状态与热键文案。"""

    def __init__(
        self,
        config: ConfigManager,
        contrast: ContrastController,
        dialog_sync: DialogSyncController,
        hotkeys: HotkeyManager,
        on_screenshot,
        on_show_panel,
        on_exit,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = config
        self._contrast = contrast
        self._dsync = dialog_sync
        self._hotkeys = hotkeys
        self._on_screenshot = on_screenshot
        self._on_show_panel = on_show_panel
        self._on_exit = on_exit

        self._tray = QSystemTrayIcon(app_icon(), self)
        self._tray.setToolTip(APP_NAME)
        self._menu = QMenu()

        self._act_shot = QAction("截图", self._menu)
        self._act_shot.triggered.connect(self._on_screenshot)
        self._menu.addAction(self._act_shot)

        self._act_contrast = QAction("护眼舒适档", self._menu)
        self._act_contrast.setCheckable(True)
        self._act_contrast.triggered.connect(self._on_toggle_contrast)
        self._menu.addAction(self._act_contrast)

        self._act_dsync = QAction("目录跟随", self._menu)
        self._act_dsync.setCheckable(True)
        self._act_dsync.triggered.connect(self._dsync.set_enabled)
        self._menu.addAction(self._act_dsync)

        self._act_folder = QAction("当前目标：暂无", self._menu)
        self._act_folder.setEnabled(False)
        self._menu.addAction(self._act_folder)

        self._act_sync_now = QAction("立即同步当前对话框", self._menu)
        self._act_sync_now.triggered.connect(lambda: self._dsync.manual_sync(via_tray_or_ui=True))
        self._menu.addAction(self._act_sync_now)

        self._menu.addSeparator()

        act_panel = QAction("打开主面板", self._menu)
        act_panel.triggered.connect(lambda: self._on_show_panel(None))
        self._menu.addAction(act_panel)

        self._act_autostart = QAction("开机自动启动", self._menu)
        self._act_autostart.setCheckable(True)
        self._act_autostart.triggered.connect(self._on_toggle_autostart)
        self._menu.addAction(self._act_autostart)

        self._menu.addSeparator()

        act_exit = QAction("退出", self._menu)
        act_exit.triggered.connect(self._on_exit)
        self._menu.addAction(act_exit)

        self._menu.aboutToShow.connect(self.refresh)
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_activated)

        self._contrast.state_changed.connect(lambda _a, _m: self.refresh())
        self._dsync.folder_changed.connect(lambda _p, _s: self.refresh())

    def show(self) -> None:
        self.refresh()
        self._tray.show()

    def hide(self) -> None:
        self._tray.hide()

    def notify(self, title: str, message: str, ms: int = 3000) -> None:
        try:
            self._tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, ms)
        except Exception:
            pass

    def refresh(self) -> None:
        hk = self._cfg.section("hotkeys")
        self._act_shot.setText(f"截图 ({hk.get('screenshot', '未设置')})")
        self._act_contrast.setText(f"护眼舒适档 ({hk.get('contrast_toggle', '未设置')})")
        self._act_contrast.setChecked(self._contrast.applied)
        self._act_dsync.setChecked(self._dsync.enabled)
        self._act_sync_now.setText(f"立即同步当前对话框 ({hk.get('dialog_sync_now', '未设置')})")
        folder = self._dsync.last_folder
        if folder:
            base = os.path.basename(folder.rstrip("\\/")) or folder
            self._act_folder.setText(f"当前目标：{base[:32]}")
        else:
            self._act_folder.setText("当前目标：暂无")
        self._act_autostart.setChecked(is_autostart_enabled())

    def _on_toggle_contrast(self, checked: bool) -> None:
        if checked:
            self._contrast.apply(save=True)
        else:
            self._contrast.restore()

    def _on_toggle_autostart(self, checked: bool) -> None:
        ok = set_autostart(checked)
        if ok:
            self._cfg.data["autostart"] = bool(checked)
            self._cfg.save(emit_section="autostart")
        self._act_autostart.setChecked(is_autostart_enabled())

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Trigger,
        ):
            self._on_show_panel(None)
