"""Win32 原生 RegisterHotKey 全局热键管理器（彻底替代不稳定的 pynput 钩子）."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal
from PySide6.QtWidgets import QWidget

from bimdesk.core.logger import log

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_MOD_ALIASES: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "<ctrl>": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "<alt>": MOD_ALT,
    "shift": MOD_SHIFT,
    "<shift>": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "cmd": MOD_WIN,
    "<cmd>": MOD_WIN,
    "meta": MOD_WIN,
    "<meta>": MOD_WIN,
}

_SPECIAL_VK: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "page_up": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "page_down": 0x22,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "printscreen": 0x2C,
    "print_screen": 0x2C,
    "prtsc": 0x2C,
    "pause": 0x13,
    "capslock": 0x14,
    "caps_lock": 0x14,
    "`": 0xC0,
    "~": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}

_VK_TO_NAME: dict[int, str] = {
    0x20: "Space",
    0x0D: "Enter",
    0x09: "Tab",
    0x1B: "Esc",
    0x08: "Backspace",
    0x2E: "Delete",
    0x2D: "Insert",
    0x24: "Home",
    0x23: "End",
    0x21: "PageUp",
    0x22: "PageDown",
    0x26: "Up",
    0x28: "Down",
    0x25: "Left",
    0x27: "Right",
    0x2C: "PrintScreen",
    0x13: "Pause",
    0xC0: "`",
    0xBD: "-",
    0xBB: "=",
    0xDB: "[",
    0xDD: "]",
    0xDC: "\\",
    0xBA: ";",
    0xDE: "'",
    0xBC: ",",
    0xBE: ".",
    0xBF: "/",
}

# 允许不带 Ctrl/Alt/Win 修饰键单独作为全局热键的功能键
_STANDALONE_SAFE_VKS: set[int] = set(range(0x70, 0x88)) | {0x2C, 0x13}  # F1..F24, PrtSc, Pause


def key_token_to_vk(token: str) -> int:
    t = (token or "").strip().lower()
    if not t:
        return 0
    if t.startswith("<") and t.endswith(">"):
        t = t[1:-1].strip()
    if t in _SPECIAL_VK:
        return _SPECIAL_VK[t]
    if t.startswith("f") and t[1:].isdigit():
        n = int(t[1:])
        if 1 <= n <= 24:
            return 0x70 + (n - 1)
    if len(t) == 1:
        if "a" <= t <= "z":
            return ord(t.upper())
        if "0" <= t <= "9":
            return ord(t)
    return 0


def vk_to_name(vk: int) -> str:
    if vk in _VK_TO_NAME:
        return _VK_TO_NAME[vk]
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x70 + 1}"
    return ""


def parse_hotkey(text: str) -> tuple[int, int]:
    """解析热键字符串（兼容旧版 '<alt>+a' 和新版 'Alt+A'），返回 (mods, vk)。"""
    mods = 0
    vk = 0
    for part in (text or "").split("+"):
        p = part.strip().lower()
        if not p:
            continue
        if p in _MOD_ALIASES:
            mods |= _MOD_ALIASES[p]
        else:
            vk = key_token_to_vk(p)
    return mods, vk


def format_hotkey(mods: int, vk: int) -> str:
    """将 (mods, vk) 格式化为规范可读字符串，如 'Ctrl+Alt+G'。"""
    parts: list[str] = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    if mods & MOD_WIN:
        parts.append("Win")
    key_name = vk_to_name(vk)
    if key_name:
        parts.append(key_name)
    return "+".join(parts)


def validate_hotkey(text: str) -> tuple[bool, str]:
    """校验热键是否合法且安全（禁止裸字母/单独 Shift+字母等影响打字的组合）。"""
    mods, vk = parse_hotkey(text)
    if vk == 0:
        return False, "未能识别主键，请使用字母、数字、F1~F24 或方向键等。"
    if vk == 0x1B and mods == 0:
        return False, "不能将 Esc 单独设为全局热键。"
    has_primary_mod = bool(mods & (MOD_CONTROL | MOD_ALT | MOD_WIN))
    if not has_primary_mod and vk not in _STANDALONE_SAFE_VKS:
        if mods & MOD_SHIFT:
            return False, "不能仅用 Shift + 普通键（会影响正常输入大写/符号），请加上 Ctrl 或 Alt。"
        return False, "普通按键需要搭配 Ctrl、Alt 或 Win 键使用；单键仅支持 F1~F24 / PrintScreen / Pause。"
    return True, ""


@dataclass
class HotkeyStatus:
    name: str
    hotkey: str
    registered: bool
    error: str = ""


class _HotkeyNativeFilter(QAbstractNativeEventFilter):
    def __init__(self, manager: HotkeyManager) -> None:
        super().__init__()
        self._manager = manager

    def nativeEventFilter(self, event_type, message):
        if event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    hk_id = int(msg.wParam)
                    self._manager._dispatch(hk_id)
                    return True, 0
            except Exception:
                pass
        return False, 0


class HotkeyManager(QObject):
    """统一管理多个 Win32 原生全局热键。"""

    triggered = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._u32 = ctypes.windll.user32
        self._receiver = QWidget(None)
        self._receiver.hide()
        self._hwnd = int(self._receiver.winId())
        self._next_id = 0x5100
        self._id_to_name: dict[int, str] = {}
        self._name_to_id: dict[str, int] = {}
        self._statuses: dict[str, HotkeyStatus] = {}
        self._filter = _HotkeyNativeFilter(self)

    def install_filter(self, app) -> None:
        app.installNativeEventFilter(self._filter)

    def _dispatch(self, hk_id: int) -> None:
        name = self._id_to_name.get(hk_id)
        if name:
            log(f"热键触发: {name}")
            self.triggered.emit(name)

    def unregister_all(self) -> None:
        for hk_id in list(self._id_to_name.keys()):
            try:
                self._u32.UnregisterHotKey(self._hwnd, hk_id)
            except Exception:
                pass
        self._id_to_name.clear()
        self._name_to_id.clear()
        self._statuses.clear()

    def register_batch(self, mapping: dict[str, str]) -> dict[str, HotkeyStatus]:
        """批量重新注册热键，自动检测相互冲突并返回每项状态。"""
        self.unregister_all()
        seen_combos: dict[tuple[int, int], str] = {}

        for name, text in mapping.items():
            ok, err = validate_hotkey(text)
            if not ok:
                st = HotkeyStatus(name=name, hotkey=text, registered=False, error=err)
                self._statuses[name] = st
                log(f"热键校验失败 [{name}={text}]: {err}")
                continue

            mods, vk = parse_hotkey(text)
            norm = format_hotkey(mods, vk)
            if (mods, vk) in seen_combos:
                conflict = seen_combos[(mods, vk)]
                err = f"与「{conflict}」快捷键冲突"
                st = HotkeyStatus(name=name, hotkey=norm, registered=False, error=err)
                self._statuses[name] = st
                log(f"热键冲突 [{name}={norm}]: {err}")
                continue

            hk_id = self._next_id
            self._next_id += 1
            res = self._u32.RegisterHotKey(self._hwnd, hk_id, mods | MOD_NOREPEAT, vk)
            if res:
                seen_combos[(mods, vk)] = name
                self._id_to_id_store(hk_id, name)
                st = HotkeyStatus(name=name, hotkey=norm, registered=True)
                log(f"热键注册成功 [{name}={norm}]")
            else:
                win_err = ctypes.GetLastError()
                err = (
                    "已被其他程序占用，请在面板中更换组合键"
                    if win_err == 1409
                    else f"系统注册失败 (错误码 {win_err})"
                )
                st = HotkeyStatus(name=name, hotkey=norm, registered=False, error=err)
                log(f"热键注册失败 [{name}={norm}]: {err}")
            self._statuses[name] = st

        return dict(self._statuses)

    def _id_to_id_store(self, hk_id: int, name: str) -> None:
        self._id_to_name[hk_id] = name
        self._name_to_id[name] = hk_id

    def statuses(self) -> dict[str, HotkeyStatus]:
        return dict(self._statuses)

    def close(self) -> None:
        self.unregister_all()
        try:
            self._receiver.deleteLater()
        except Exception:
            pass
