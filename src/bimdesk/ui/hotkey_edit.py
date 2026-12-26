"""安全的快捷键捕获对话框（显式 Qt.Key 映射，绝不调用 chr(key) 避免功能键崩溃）."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from bimdesk.core.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    format_hotkey,
    parse_hotkey,
    validate_hotkey,
)

_QT_KEY_NAMES: dict[int, str] = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Insert: "Insert",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Print: "PrintScreen",
    Qt.Key.Key_Pause: "Pause",
    Qt.Key.Key_QuoteLeft: "`",
    Qt.Key.Key_Minus: "-",
    Qt.Key.Key_Equal: "=",
    Qt.Key.Key_BracketLeft: "[",
    Qt.Key.Key_BracketRight: "]",
    Qt.Key.Key_Backslash: "\\",
    Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_Apostrophe: "'",
    Qt.Key.Key_Comma: ",",
    Qt.Key.Key_Period: ".",
    Qt.Key.Key_Slash: "/",
}

_MODIFIER_KEYS = {
    Qt.Key.Key_Control,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Shift,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
}


def qt_key_to_token(key: int) -> str:
    """将 Qt.Key 安全转换为热键键名；未知键返回空字符串。"""
    if key in _QT_KEY_NAMES:
        return _QT_KEY_NAMES[key]
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return chr(int(key))
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return chr(int(key))
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
        return f"F{int(key) - int(Qt.Key.Key_F1) + 1}"
    return ""


class HotkeyCaptureDialog(QDialog):
    """弹窗捕获全局热键并实时校验合法性与冲突。"""

    def __init__(
        self,
        title: str,
        current: str = "",
        other_hotkeys: dict[str, str] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(400, 180)
        self.setWindowFlags(
            self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint
        )
        self._other_hotkeys = other_hotkeys or {}
        self._result = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        self._hint = QLabel("请直接按下新的快捷键组合（按 Esc 取消）")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._hint)

        self._preview = QLabel(current or "等待按键...")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setStyleSheet(
            "font-size: 16px; font-weight: bold; color: #22262B;"
            "background: #F0F2F5; border: 1px solid #D0D5DD; border-radius: 6px; padding: 10px;"
        )
        lay.addWidget(self._preview)

        self._err = QLabel("支持 Ctrl/Alt/Win + 键，或单独 F1~F24 / PrintScreen")
        self._err.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._err.setWordWrap(True)
        self._err.setStyleSheet("color: #6B7280; font-size: 12px;")
        lay.addWidget(self._err)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)
        lay.addLayout(btns)

    @property
    def hotkey(self) -> str:
        return self._result

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods_qt = event.modifiers()

        if key == Qt.Key.Key_Escape and mods_qt == Qt.KeyboardModifier.NoModifier:
            self.reject()
            return

        if key in _MODIFIER_KEYS:
            return

        token = qt_key_to_token(key)
        if not token:
            self._err.setStyleSheet("color: #C0392B; font-size: 12px;")
            self._err.setText("不支持该按键，请改用字母、数字、F1~F24 或常见符号键。")
            return

        mods = 0
        if mods_qt & Qt.KeyboardModifier.ControlModifier:
            mods |= MOD_CONTROL
        if mods_qt & Qt.KeyboardModifier.AltModifier:
            mods |= MOD_ALT
        if mods_qt & Qt.KeyboardModifier.ShiftModifier:
            mods |= MOD_SHIFT
        if mods_qt & Qt.KeyboardModifier.MetaModifier:
            mods |= MOD_WIN

        candidate = format_hotkey(mods, parse_hotkey(token)[1])
        ok, err = validate_hotkey(candidate)
        if not ok:
            self._preview.setText(candidate)
            self._err.setStyleSheet("color: #C0392B; font-size: 12px;")
            self._err.setText(err)
            return

        cand_combo = parse_hotkey(candidate)
        for label, existing in self._other_hotkeys.items():
            if existing and parse_hotkey(existing) == cand_combo:
                self._preview.setText(candidate)
                self._err.setStyleSheet("color: #C0392B; font-size: 12px;")
                self._err.setText(f"与「{label}」快捷键冲突，请换一个组合。")
                return

        self._result = candidate
        self._preview.setText(candidate)
        self.accept()
