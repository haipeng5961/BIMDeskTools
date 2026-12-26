"""文件对话框目录跟随模块（修复 Win11 多标签识别、误击普通弹窗、阻塞主循环、托盘抢焦点、慢跳转冲掉路径）."""

from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes
from typing import Any

import pythoncom
import win32com.client
import win32con
import win32gui
from PySide6.QtCore import QObject, QTimer, Signal

from bimdesk.core.config import ConfigManager
from bimdesk.core.logger import log

DEFAULT_DIALOG_RE = re.compile(
    r"(打开|另存为|选择文件|选择文件夹|选择目录|浏览|导入|导出|加载|插入|保存文件|打开文件|保存|发布|附着|参照)"
    r"|(open|save\s+as|save\s+file|select\s+(?:a\s+)?file|select\s+folder|"
    r"choose\s+(?:a\s+)?file|choose\s+folder|browse|import|export|load|attach|publish)",
    re.IGNORECASE,
)

# SendInput 结构体（地址栏导航使用）
_INPUT_KEYBOARD = 1
_KEYEVENTF_UNICODE = 4
_KEYEVENTF_KEYUP = 2


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _send_unicode(text: str) -> None:
    u32 = ctypes.windll.user32
    raw = text.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        code = raw[i] | (raw[i + 1] << 8)
        for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
            inp = _INPUT()
            inp.type = _INPUT_KEYBOARD
            inp.u.ki.wVk = 0
            inp.u.ki.wScan = code
            inp.u.ki.dwFlags = flags
            u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _tap_vk(vk: int) -> None:
    u32 = ctypes.windll.user32
    u32.keybd_event(vk, 0, 0, 0)
    u32.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)


def _ctrl_l() -> None:
    u32 = ctypes.windll.user32
    u32.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    _tap_vk(ord("L"))
    u32.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)


def find_child_controls(
    hwnd: int, ctrl_id: int | None = None, cls_name: str | None = None
) -> list[int]:
    out: list[int] = []

    def _cb(h: int, _extra: Any) -> bool:
        try:
            if ctrl_id is not None and win32gui.GetDlgCtrlID(h) != ctrl_id:
                return True
            if cls_name is not None and win32gui.GetClassName(h) != cls_name:
                return True
            out.append(h)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _cb, None)
    except Exception:
        pass
    return out


def has_file_dialog_signature(hwnd: int) -> bool:
    """校验子控件特征，防止误击普通 #32770 确认弹窗（例如标题含“导入失败”的报错框）。"""
    found_shell_view = False
    found_filename_edit = False

    def _cb(h: int, _extra: Any) -> bool:
        nonlocal found_shell_view, found_filename_edit
        try:
            c = win32gui.GetClassName(h)
            if c in ("DUIViewWndClassName", "SHELLDLL_DefView", "ComboBoxEx32"):
                found_shell_view = True
            if c == "Edit" and win32gui.GetDlgCtrlID(h) == 1148:
                found_filename_edit = True
        except Exception:
            pass
        return not (found_shell_view and found_filename_edit)

    try:
        win32gui.EnumChildWindows(hwnd, _cb, None)
    except Exception:
        return False
    return found_shell_view and found_filename_edit


def _find_active_explorer_tab(fg_hwnd: int) -> int:
    """查找 Win11 资源管理器当前激活的 ShellTabWindowClass 子窗口句柄。"""
    try:
        tab = win32gui.FindWindowEx(fg_hwnd, 0, "ShellTabWindowClass", None)
        return int(tab or 0)
    except Exception:
        return 0


def _get_browser_tab_hwnd(com_window: Any) -> int:
    """通过 IServiceProvider -> SID_STopLevelBrowser -> IShellBrowser.GetWindow 获取标签句柄。"""
    try:
        from win32com.shell import shell as com_shell  # type: ignore

        iid_sp = pythoncom.IID_IServiceProvider
        sid_top_browser = com_shell.SID_STopLevelBrowser
        iid_browser = com_shell.IID_IShellBrowser
        sp = com_window._oleobj_.QueryInterface(iid_sp)
        sb = sp.QueryService(sid_top_browser, iid_browser)
        return int(sb.GetWindow())
    except Exception:
        return 0


def should_restore_filename(previous: str, target_folder: str) -> bool:
    """判断是否应当在跳转后恢复原文件名（防止把路径或未完成跳转误写回）。"""
    prev = (previous or "").strip()
    if not prev:
        return False
    if "\\" in prev or "/" in prev:
        return False
    norm_prev = os.path.normcase(prev.rstrip("\\/"))
    norm_target = os.path.normcase(target_folder.rstrip("\\/"))
    return norm_prev != norm_target


def match_dialog_title(title: str, extra_patterns: list[str] | None = None) -> bool:
    if not title:
        return False
    if DEFAULT_DIALOG_RE.search(title):
        return True
    for pat in extra_patterns or []:
        if not pat:
            continue
        try:
            if re.search(pat, title, re.IGNORECASE):
                return True
        except re.error:
            pass
    return False


class DialogSyncController(QObject):
    """非阻塞文件对话框目录跟随控制器。"""

    folder_changed = Signal(str, str)  # (path, source)
    status_message = Signal(str)

    def __init__(self, config: ConfigManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = config
        self._shell: Any = None
        self._recent_ns: Any = None
        self._recent_dir: str = os.path.join(
            os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Recent"
        )
        self._recent_dir_mtime: float = 0.0
        self._recent_lnk_mtime: float = 0.0
        self._last_folder: str = ""
        self._last_source: str = ""
        self._last_fg: int = 0
        self._last_dialog_hwnd: int = 0
        self._last_nav_ts: float = 0.0
        self._my_pid: int = os.getpid()
        self._pending_hwnd: int = 0
        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._on_settle_timeout)

        self._init_com()
        self._check_recent(force=True)
        self.apply_config()

    def _init_com(self) -> None:
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        try:
            self._shell = win32com.client.Dispatch("Shell.Application")
        except Exception as exc:
            log(f"DialogSync 初始化 Shell.Application 失败: {exc}")
            self._shell = None

    @property
    def enabled(self) -> bool:
        return bool(self._cfg.get_nested("dialog_sync", "enabled", default=True))

    @property
    def last_folder(self) -> str:
        return self._last_folder

    @property
    def last_source(self) -> str:
        return self._last_source

    def apply_config(self) -> None:
        poll_ms = max(100, int(self._cfg.get_nested("dialog_sync", "poll_ms", default=300)))
        self._poll_timer.setInterval(poll_ms)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def set_enabled(self, enabled: bool) -> None:
        self._cfg.set_nested(bool(enabled), "dialog_sync", "enabled", save=True)
        self.status_message.emit("目录跟随已启用" if enabled else "目录跟随已暂停")

    def _set_folder(self, path: str, source: str) -> None:
        if not path or not os.path.isdir(path):
            return
        if os.path.normcase(path) == os.path.normcase(self._last_folder):
            return
        self._last_folder = path
        self._last_source = source
        log(f"目录跟随目标 <- [{source}] {path}")
        self.folder_changed.emit(path, source)

    def _check_recent(self, force: bool = False) -> None:
        if not self._recent_dir or not os.path.isdir(self._recent_dir):
            return
        try:
            dir_mtime = os.stat(self._recent_dir).st_mtime
            if not force and dir_mtime == self._recent_dir_mtime:
                return
            self._recent_dir_mtime = dir_mtime

            newest_mtime = self._recent_lnk_mtime
            newest_name = ""
            with os.scandir(self._recent_dir) as it:
                for entry in it:
                    if not entry.name.lower().endswith(".lnk"):
                        continue
                    try:
                        mt = entry.stat().st_mtime
                    except OSError:
                        continue
                    if mt > newest_mtime:
                        newest_mtime = mt
                        newest_name = entry.name

            if not newest_name or self._shell is None:
                return
            self._recent_lnk_mtime = newest_mtime
            if self._recent_ns is None:
                self._recent_ns = self._shell.NameSpace(self._recent_dir)
            item = self._recent_ns.ParseName(newest_name)
            if item is None:
                return
            target = item.GetLink.Path
            if not target or not os.path.exists(target):
                return
            folder = target if os.path.isdir(target) else os.path.dirname(target)
            self._set_folder(folder, "recent")
        except Exception as exc:
            log(f"检查 Recent 目录异常: {exc}")

    def _check_explorer(self, fg_hwnd: int) -> None:
        if self._shell is None:
            return
        try:
            windows = self._shell.Windows()
            if windows is None:
                return
            active_tab = _find_active_explorer_tab(fg_hwnd)
            fallback_path = ""
            for w in windows:
                try:
                    w_hwnd = int(getattr(w, "HWND", 0) or 0)
                    if w_hwnd != fg_hwnd:
                        continue
                    path = w.Document.Folder.Self.Path
                    if not path or not os.path.isdir(path):
                        continue
                    if active_tab:
                        tab_hwnd = _get_browser_tab_hwnd(w)
                        if tab_hwnd == active_tab:
                            self._set_folder(path, "explorer")
                            return
                    if not fallback_path:
                        fallback_path = path
                except Exception:
                    continue
            if fallback_path:
                self._set_folder(fallback_path, "explorer")
        except Exception as exc:
            log(f"检查资源管理器目录异常: {exc}")

    def _update_target(self, fg_hwnd: int, cls_name: str) -> None:
        src = str(self._cfg.get_nested("dialog_sync", "source", default="auto"))
        if src in ("auto", "explorer") and cls_name in ("CabinetWClass", "ExploreWClass"):
            self._check_explorer(fg_hwnd)
        if src in ("auto", "recent"):
            self._check_recent()

    def is_file_dialog(self, hwnd: int, cls_name: str = "") -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        try:
            cls = cls_name or win32gui.GetClassName(hwnd)
        except Exception:
            return False
        if cls != "#32770":
            return False
        try:
            title = win32gui.GetWindowText(hwnd)
        except Exception:
            return False
        extra = self._cfg.get_nested("dialog_sync", "extra_title_patterns", default=[])
        if not match_dialog_title(title, extra):
            return False
        return has_file_dialog_signature(hwnd)

    def _hwnd_pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD(0)
        try:
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        except Exception:
            return 0
        return int(pid.value)

    def _poll(self) -> None:
        try:
            fg = int(win32gui.GetForegroundWindow() or 0)
            if not fg:
                return
            try:
                cls = win32gui.GetClassName(fg)
            except Exception:
                cls = ""
            # 持续更新目标目录（即使当前在暂停态，恢复时也立即可用）
            self._update_target(fg, cls)

            if self.is_file_dialog(fg, cls):
                self._last_dialog_hwnd = fg

            if not self.enabled:
                self._last_fg = fg
                return

            if fg == self._last_fg:
                return
            self._last_fg = fg

            if not self.is_file_dialog(fg, cls):
                return

            now = time.time()
            min_iv = int(self._cfg.get_nested("dialog_sync", "min_interval_ms", default=800))
            if (now - self._last_nav_ts) * 1000.0 < min_iv:
                return

            self._pending_hwnd = fg
            settle = max(100, int(self._cfg.get_nested("dialog_sync", "dialog_settle_ms", default=600)))
            self._settle_timer.start(settle)
        except Exception as exc:
            log(f"DialogSync 轮询异常: {exc}")

    def _on_settle_timeout(self) -> None:
        hwnd = self._pending_hwnd
        self._pending_hwnd = 0
        if not hwnd or not self.enabled or not self._last_folder:
            return
        if not win32gui.IsWindow(hwnd) or int(win32gui.GetForegroundWindow() or 0) != hwnd:
            return
        self._last_nav_ts = time.time()
        self.navigate(hwnd, self._last_folder)

    def navigate(self, hwnd: int, folder: str) -> bool:
        if not folder or not os.path.isdir(folder):
            log(f"跳过导航：目标目录无效 {folder!r}")
            return False
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False

        method = str(self._cfg.get_nested("dialog_sync", "nav_method", default="filename"))
        edits = find_child_controls(hwnd, ctrl_id=1148, cls_name="Edit")
        if edits and method != "address":
            edit = edits[0]
            try:
                previous = win32gui.GetWindowText(edit)
            except Exception:
                previous = ""
            try:
                win32gui.SendMessageTimeout(
                    edit, win32con.WM_SETTEXT, 0, folder, win32con.SMTO_ABORTIFHUNG, 800
                )
                win32gui.PostMessage(edit, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
                win32gui.PostMessage(edit, win32con.WM_KEYUP, win32con.VK_RETURN, 0)
            except Exception as exc:
                log(f"文件名框跳转失败: {exc}")
                return False

            if should_restore_filename(previous, folder):
                QTimer.singleShot(
                    450,
                    lambda h=edit, prev=previous, sent=folder: self._safe_restore_filename(
                        h, prev, sent
                    ),
                )
            log(f"对话框已同步(filename) -> {folder}")
            self.status_message.emit(f"已同步：{folder}")
            return True

        # 地址栏方式（非阻塞分步）
        try:
            if int(win32gui.GetForegroundWindow() or 0) != hwnd:
                win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass

        QTimer.singleShot(80, _ctrl_l)
        QTimer.singleShot(200, lambda f=folder: _send_unicode(f))
        QTimer.singleShot(280, lambda: _tap_vk(win32con.VK_RETURN))
        log(f"对话框已同步(address) -> {folder}")
        self.status_message.emit(f"已同步：{folder}")
        return True

    def _safe_restore_filename(self, edit_hwnd: int, previous: str, sent_folder: str) -> None:
        try:
            if not win32gui.IsWindow(edit_hwnd):
                return
            current = win32gui.GetWindowText(edit_hwnd)
            # 只有当前内容不再是刚写入的目录路径时（说明跳转已完成），才恢复原文件名
            if current.strip() == sent_folder.strip():
                return
            win32gui.SendMessageTimeout(
                edit_hwnd, win32con.WM_SETTEXT, 0, previous, win32con.SMTO_ABORTIFHUNG, 800
            )
        except Exception:
            pass

    def manual_sync(self, via_tray_or_ui: bool = False) -> bool:
        """手动同步当前或最近一次激活的文件对话框。"""
        if not self._last_folder or not os.path.isdir(self._last_folder):
            self.status_message.emit("尚未捕获有效目标目录")
            return False

        fg = int(win32gui.GetForegroundWindow() or 0)
        target_hwnd = 0
        if self.is_file_dialog(fg):
            target_hwnd = fg
        elif via_tray_or_ui or self._hwnd_pid(fg) == self._my_pid:
            # 点击托盘或面板按钮时焦点已被本程序拿走，自动切回最近记录的文件对话框
            if self._last_dialog_hwnd and self.is_file_dialog(self._last_dialog_hwnd):
                target_hwnd = self._last_dialog_hwnd
                try:
                    win32gui.SetForegroundWindow(target_hwnd)
                except Exception:
                    pass

        if not target_hwnd:
            self.status_message.emit("未找到处于前景的文件对话框（请打开对话框后按快捷键同步）")
            return False

        self._last_nav_ts = time.time()
        return self.navigate(target_hwnd, self._last_folder)

    def shutdown(self) -> None:
        self._poll_timer.stop()
        self._settle_timer.stop()
        self._shell = None
        self._recent_ns = None
