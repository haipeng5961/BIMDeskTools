"""文件对话框目录跟随模块（无感直达切换：锁重绘 + WM_COMMAND(IDOK)，无闪现无输入动画）."""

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
    r"(打开|另存为|选择文件|选择文件夹|选择目录|浏览|导入|导出|加载|插入|保存文件|打开文件|保存|发布|附着|参照|"
    r"链接|添加|上传|下载|解压|输出|打印|新建|创建|更改|定位|指定|查找|替换|合并|打包|归档|绑定|重载|备份|恢复|发送)"
    r"|(open|save\s+as|save\s+file|save\s+copy|select\s+(?:a\s+)?file|select\s+folder|"
    r"choose\s+(?:a\s+)?file|choose\s+folder|browse|import|export|load|attach|publish|"
    r"link|add\s+file|upload|download|extract|output|destination|new\s+project|locate|pick|reference)",
    re.IGNORECASE,
)

# 解析地址栏 ToolbarWindow32 文本（兼容中文 "地址: D:\xxx" 与英文 "Address: C:\xxx"）
_ADDR_PREFIX_RE = re.compile(r"^\s*(?:地址|Address)\s*[:：]\s*(.+?)\s*$", re.IGNORECASE)

_EN_CHANGE = 0x0300

# SendInput 结构体（地址栏备选导航方式使用）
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


def parse_address_toolbar_text(text: str) -> str:
    """从 Windows 文件对话框地址栏 ToolbarWindow32 文本中提取真实目录路径。"""
    m = _ADDR_PREFIX_RE.match(text or "")
    if not m:
        return ""
    candidate = m.group(1).strip()
    if len(candidate) >= 2 and (candidate[1] == ":" or candidate.startswith("\\\\")):
        return candidate
    return ""


def _norm_dir(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(os.path.normpath(path.rstrip("\\/") or path))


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


def get_dialog_current_dir(hwnd: int) -> str:
    """读取文件对话框当前所在目录；未就绪或虚拟目录时返回空字符串。"""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return ""
    found = ""

    def _cb(h: int, _extra: Any) -> bool:
        nonlocal found
        try:
            if win32gui.GetClassName(h) == "ToolbarWindow32":
                txt = win32gui.GetWindowText(h)
                parsed = parse_address_toolbar_text(txt)
                if parsed:
                    found = parsed
                    return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _cb, None)
    except Exception:
        return ""
    return found


def find_filename_edit(hwnd: int) -> int:
    """查找文件/文件夹输入框：优先新版 cmb13/Edit(1148)，回退旧版 edt1/Edit(1152)。"""
    edits = find_child_controls(hwnd, ctrl_id=1148, cls_name="Edit")
    if edits:
        return edits[0]
    edits_legacy = find_child_controls(hwnd, ctrl_id=1152, cls_name="Edit")
    if edits_legacy:
        return edits_legacy[0]
    return 0


def classify_dialog_signature(
    has_dui: bool,
    has_shelldll: bool,
    has_comboex: bool,
    has_edit_1148: bool,
    has_edit_1152: bool,
    has_addr_toolbar: bool,
    has_browse_tree: bool,
) -> str:
    """根据子控件结构指纹判定弹窗类型，不依赖标题关键词，覆盖所有文件/文件夹选择场景。

    返回值: "file" | "folder_pick" | "browse_tree" | ""
    """
    has_shell_view = has_dui or has_shelldll
    has_input = has_edit_1148 or has_edit_1152 or has_comboex
    if has_shell_view and has_input:
        return "file"
    if has_shell_view and has_addr_toolbar:
        return "folder_pick"
    if has_browse_tree:
        return "browse_tree"
    return ""


def detect_dialog_kind(hwnd: int) -> str:
    """扫描 #32770 弹窗子控件结构，自动识别文件打开/保存/链接/上传/解压/选文件夹等全部变体。"""
    has_dui = False
    has_shelldll = False
    has_comboex = False
    has_edit_1148 = False
    has_edit_1152 = False
    has_addr_toolbar = False
    has_browse_tree = False

    def _cb(h: int, _extra: Any) -> bool:
        nonlocal has_dui, has_shelldll, has_comboex, has_edit_1148, has_edit_1152
        nonlocal has_addr_toolbar, has_browse_tree
        try:
            c = win32gui.GetClassName(h)
            if c == "DUIViewWndClassName":
                has_dui = True
            elif c == "SHELLDLL_DefView":
                has_shelldll = True
            elif c == "ComboBoxEx32":
                has_comboex = True
            elif c == "Edit":
                cid = win32gui.GetDlgCtrlID(h)
                if cid == 1148:
                    has_edit_1148 = True
                elif cid == 1152:
                    has_edit_1152 = True
            elif c == "ToolbarWindow32" and not has_addr_toolbar:
                if parse_address_toolbar_text(win32gui.GetWindowText(h)):
                    has_addr_toolbar = True
            elif c == "SHBrowseForFolder ShellNameSpace Control":
                has_browse_tree = True
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _cb, None)
    except Exception:
        return ""
    return classify_dialog_signature(
        has_dui=has_dui,
        has_shelldll=has_shelldll,
        has_comboex=has_comboex,
        has_edit_1148=has_edit_1148,
        has_edit_1152=has_edit_1152,
        has_addr_toolbar=has_addr_toolbar,
        has_browse_tree=has_browse_tree,
    )


def has_file_dialog_signature(hwnd: int) -> bool:
    """校验子控件结构特征（兼容旧调用），防止误击普通 #32770 确认弹窗。"""
    return bool(detect_dialog_kind(hwnd))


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
    """判断是否应当在跳转后恢复原文件名（防止把路径或目标目录误写回）。"""
    prev = (previous or "").strip()
    if not prev:
        return False
    if "\\" in prev or "/" in prev:
        return False
    return _norm_dir(prev) != _norm_dir(target_folder)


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


def _set_redraw(hwnds: list[int], enabled: bool) -> None:
    flag = 1 if enabled else 0
    for h in hwnds:
        if not h:
            continue
        try:
            if win32gui.IsWindow(h):
                win32gui.SendMessageTimeout(
                    h, win32con.WM_SETREDRAW, flag, 0, win32con.SMTO_ABORTIFHUNG, 150
                )
                if enabled:
                    win32gui.InvalidateRect(h, None, True)
                    win32gui.UpdateWindow(h)
        except Exception:
            pass


class DialogSyncController(QObject):
    """非阻塞文件对话框无感目录跟随控制器。"""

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

        self._seen_dialogs: set[int] = set()
        self._pending_hwnd: int = 0
        self._pending_deadline: float = 0.0
        self._nav_active: bool = False

        # 当前无感跳转解锁状态
        self._unlock_state: dict[str, Any] | None = None

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll)
        self._ready_timer = QTimer(self)
        self._ready_timer.setInterval(40)
        self._ready_timer.timeout.connect(self._check_pending_dialog_ready)
        self._unlock_timer = QTimer(self)
        self._unlock_timer.setInterval(25)
        self._unlock_timer.timeout.connect(self._poll_nav_finish)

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
        poll_ms = max(80, int(self._cfg.get_nested("dialog_sync", "poll_ms", default=150)))
        self._poll_timer.setInterval(poll_ms)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def set_enabled(self, enabled: bool) -> None:
        self._cfg.set_nested(bool(enabled), "dialog_sync", "enabled", save=True)
        self.status_message.emit("目录跟随已启用" if enabled else "目录跟随已暂停")

    def _set_folder(self, path: str, source: str) -> None:
        if not path or not os.path.isdir(path):
            return
        if _norm_dir(path) == _norm_dir(self._last_folder):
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

    def _prune_seen_dialogs(self) -> None:
        dead = [h for h in self._seen_dialogs if not win32gui.IsWindow(h)]
        for h in dead:
            self._seen_dialogs.discard(h)

    def is_file_dialog(self, hwnd: int, cls_name: str = "") -> bool:
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        try:
            cls = cls_name or win32gui.GetClassName(hwnd)
        except Exception:
            return False
        if cls != "#32770":
            return False
        # 第一性原理：优先按控件结构指纹识别，不再受限于「打开/另存为」标题关键词
        if detect_dialog_kind(hwnd):
            return True
        # 兜底：若用户配置了额外标题词，且窗口匹配，也尝试放行
        extra = self._cfg.get_nested("dialog_sync", "extra_title_patterns", default=[])
        if extra:
            try:
                title = win32gui.GetWindowText(hwnd)
            except Exception:
                title = ""
            if match_dialog_title(title, extra):
                return True
        return False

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

            # 持续跟踪目标目录（从资源管理器切回对话框时，目录已是最新的）
            self._update_target(fg, cls)

            if self._seen_dialogs and len(self._seen_dialogs) > 32:
                self._prune_seen_dialogs()

            is_dlg = self.is_file_dialog(fg, cls)
            if is_dlg:
                self._last_dialog_hwnd = fg

            if not self.enabled:
                self._last_fg = fg
                return

            if fg == self._last_fg:
                return
            self._last_fg = fg

            if not is_dlg:
                return

            already_seen = fg in self._seen_dialogs
            self._seen_dialogs.add(fg)

            if not self._last_folder:
                return

            now = time.time()
            min_iv = int(self._cfg.get_nested("dialog_sync", "min_interval_ms", default=500))
            if not already_seen and (now - self._last_nav_ts) * 1000.0 < min_iv:
                return

            if already_seen:
                # 切回已打开的对话框：控件早已就绪，仅延迟 40ms 无感直达！
                self._pending_hwnd = fg
                self._pending_deadline = now + 0.3
                QTimer.singleShot(40, self._check_pending_dialog_ready)
            else:
                # 首次弹出新对话框：每 40ms 快速探测控件就绪，最长等待 dialog_settle_ms
                settle_ms = max(200, int(self._cfg.get_nested("dialog_sync", "dialog_settle_ms", default=500)))
                self._pending_hwnd = fg
                self._pending_deadline = now + (settle_ms / 1000.0)
                self._ready_timer.start()
        except Exception as exc:
            log(f"DialogSync 轮询异常: {exc}")

    def _check_pending_dialog_ready(self) -> None:
        hwnd = self._pending_hwnd
        if not hwnd or not self.enabled or not self._last_folder:
            self._ready_timer.stop()
            self._pending_hwnd = 0
            return
        if not win32gui.IsWindow(hwnd) or int(win32gui.GetForegroundWindow() or 0) != hwnd:
            self._ready_timer.stop()
            self._pending_hwnd = 0
            return

        kind = detect_dialog_kind(hwnd)
        cur_dir = get_dialog_current_dir(hwnd)
        edit = find_filename_edit(hwnd)
        if kind == "browse_tree":
            ready = bool(find_child_controls(hwnd, ctrl_id=14148, cls_name="Edit"))
        elif kind == "folder_pick":
            ready = bool(cur_dir)
        else:
            ready = bool(edit) and bool(cur_dir)
        timed_out = time.time() >= self._pending_deadline
        if not ready and not timed_out:
            return

        self._ready_timer.stop()
        self._pending_hwnd = 0

        if cur_dir and _norm_dir(cur_dir) == _norm_dir(self._last_folder):
            return

        self._last_nav_ts = time.time()
        self.navigate(hwnd, self._last_folder)

    def _finish_unlock(self) -> None:
        state = self._unlock_state
        if state is None:
            self._unlock_timer.stop()
            return
        self._unlock_timer.stop()
        self._unlock_state = None
        self._nav_active = False

        edit = state["edit"]
        prev = state["prev"]
        target = state["target"]
        frozen = state["frozen"]
        try:
            if win32gui.IsWindow(edit) and should_restore_filename(prev, target):
                cur_txt = win32gui.GetWindowText(edit)
                if _norm_dir(cur_txt) != _norm_dir(target):
                    win32gui.SendMessageTimeout(
                        edit, win32con.WM_SETTEXT, 0, prev, win32con.SMTO_ABORTIFHUNG, 500
                    )
        except Exception:
            pass
        finally:
            _set_redraw(frozen, True)

    def _poll_nav_finish(self) -> None:
        state = self._unlock_state
        if state is None:
            self._unlock_timer.stop()
            return
        state["ticks"] += 1
        dlg = state["dlg"]
        edit = state["edit"]
        target = state["target"]

        if not win32gui.IsWindow(dlg) or not win32gui.IsWindow(edit):
            self._finish_unlock()
            return

        cur_dir = get_dialog_current_dir(dlg)
        try:
            edit_txt = win32gui.GetWindowText(edit)
        except Exception:
            edit_txt = ""

        # 一旦地址栏已是目标目录，或对话框已清空路径（导航完成），立即恢复文件名并解除重绘锁定
        done = (
            (cur_dir and _norm_dir(cur_dir) == _norm_dir(target))
            or edit_txt.strip() == ""
            or state["ticks"] >= 16
        )
        if done:
            self._finish_unlock()

    def navigate(self, hwnd: int, folder: str) -> bool:
        if not folder or not os.path.isdir(folder):
            log(f"跳过导航：目标目录无效 {folder!r}")
            return False
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False

        # 如果已经在目标目录中，直接跳过
        cur_dir = get_dialog_current_dir(hwnd)
        if cur_dir and _norm_dir(cur_dir) == _norm_dir(folder):
            return True

        kind = detect_dialog_kind(hwnd)
        method = str(self._cfg.get_nested("dialog_sync", "nav_method", default="filename"))

        # 经典 SHBrowseForFolder 树形「浏览文件夹」弹窗（底栏输入框 ID 14148）
        # 仅安全预填目标路径，不自动发送 IDOK，防止替用户直接确认关闭弹窗
        if kind == "browse_tree":
            tree_edits = find_child_controls(hwnd, ctrl_id=14148, cls_name="Edit")
            if tree_edits:
                edit = tree_edits[0]
                try:
                    cur_txt = win32gui.GetWindowText(edit)
                    if _norm_dir(cur_txt) == _norm_dir(folder):
                        return True
                    win32gui.SendMessageTimeout(
                        edit, win32con.WM_SETTEXT, 0, folder, win32con.SMTO_ABORTIFHUNG, 800
                    )
                    log(f"树形文件夹弹窗已填入路径 -> {folder}")
                    self.status_message.emit(f"已填入：{folder}（确认后点确定）")
                    return True
                except Exception as exc:
                    log(f"树形文件夹弹窗填入失败: {exc}")
                    return False

        edit = find_filename_edit(hwnd)
        if edit and method != "address":
            if self._unlock_state is not None:
                self._finish_unlock()

            ok_btns = find_child_controls(hwnd, ctrl_id=1, cls_name="Button")
            ok_btn = ok_btns[0] if ok_btns else 0
            combo = win32gui.GetParent(edit) or 0
            comboex = win32gui.GetParent(combo) if combo else 0
            frozen = [h for h in (comboex, combo, edit) if h]

            try:
                previous = win32gui.GetWindowText(edit)
            except Exception:
                previous = ""

            # 末尾加反斜杠，确保系统严格按目录跳转，绝不误打开选中项
            path_send = folder.rstrip("\\/") + "\\"
            unlocked_by_timer = False
            _set_redraw(frozen, False)
            try:
                win32gui.SendMessageTimeout(
                    edit, win32con.WM_SETTEXT, 0, path_send, win32con.SMTO_ABORTIFHUNG, 800
                )
                if combo:
                    cid = win32gui.GetDlgCtrlID(edit)
                    win32gui.SendMessageTimeout(
                        combo,
                        win32con.WM_COMMAND,
                        (_EN_CHANGE << 16) | cid,
                        edit,
                        win32con.SMTO_ABORTIFHUNG,
                        500,
                    )
                # 通过 WM_COMMAND(IDOK) 直接触发无感导航（即使焦点在文件列表内部也 100% 生效）
                win32gui.SendMessageTimeout(
                    hwnd,
                    win32con.WM_COMMAND,
                    win32con.IDOK,
                    ok_btn,
                    win32con.SMTO_ABORTIFHUNG,
                    1500,
                )
                self._nav_active = True
                self._unlock_state = {
                    "dlg": hwnd,
                    "edit": edit,
                    "prev": previous,
                    "target": folder,
                    "frozen": frozen,
                    "ticks": 0,
                }
                self._unlock_timer.start()
                unlocked_by_timer = True
            except Exception as exc:
                log(f"无感切换目录失败: {exc}")
                return False
            finally:
                if not unlocked_by_timer:
                    _set_redraw(frozen, True)

            log(f"对话框已无感切换 -> {folder}")
            self.status_message.emit(f"已同步：{folder}")
            return True

        # 地址栏备选方案（仅在无 1148 编辑框或用户主动切换时使用）
        try:
            if int(win32gui.GetForegroundWindow() or 0) != hwnd:
                win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        QTimer.singleShot(60, _ctrl_l)
        QTimer.singleShot(150, lambda f=folder: _send_unicode(f))
        QTimer.singleShot(220, lambda: _tap_vk(win32con.VK_RETURN))
        log(f"对话框已同步(address) -> {folder}")
        self.status_message.emit(f"已同步：{folder}")
        return True

    def manual_sync(self, via_tray_or_ui: bool = False) -> bool:
        """手动同步当前或最近一次激活的文件对话框。"""
        if not self._last_folder or not os.path.isdir(self._last_folder):
            self.status_message.emit("尚未捕获到文件夹，请先在资源管理器中打开任意目录")
            return False

        fg = int(win32gui.GetForegroundWindow() or 0)
        target_hwnd = 0
        if self.is_file_dialog(fg):
            target_hwnd = fg
        elif via_tray_or_ui or self._hwnd_pid(fg) == self._my_pid:
            if self._last_dialog_hwnd and self.is_file_dialog(self._last_dialog_hwnd):
                target_hwnd = self._last_dialog_hwnd
                try:
                    win32gui.SetForegroundWindow(target_hwnd)
                except Exception:
                    pass

        if not target_hwnd:
            self.status_message.emit("未找到已打开的文件或文件夹选择窗口")
            return False

        self._last_nav_ts = time.time()
        return self.navigate(target_hwnd, self._last_folder)

    def shutdown(self) -> None:
        self._poll_timer.stop()
        self._ready_timer.stop()
        if self._unlock_state is not None:
            self._finish_unlock()
        self._shell = None
        self._recent_ns = None
