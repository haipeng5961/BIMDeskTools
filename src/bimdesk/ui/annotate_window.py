"""悬浮截图标注窗口（完整保留原版高效交互，修复反色卡死/翻译阻塞/语音无法取消/高DPI放大/撤销越界等全部Bug）."""

from __future__ import annotations

import copy
import datetime
import math
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGridLayout,
    QLabel,
    QPushButton,
    QSlider,
    QTextEdit,
    QWidget,
)

from bimdesk.core.config import ConfigManager
from bimdesk.core.icons import svg_icon
from bimdesk.core.logger import data_dir, log
from bimdesk.modules.screenshot.image_ops import (
    INVERT_BW,
    INVERT_COLOR,
    INVERT_LABELS,
    INVERT_NONE,
    apply_invert_mode,
)
from bimdesk.modules.screenshot.translate import TranslateWorker
from bimdesk.modules.screenshot.voice import VoiceWorker, resolve_openai_voice_cfg

COLOR_LIST = [
    "#000000", "#FF3B30", "#FF9500", "#FFCC00", "#34C759",
    "#5AC8FA", "#007AFF", "#AF52DE", "#FFFFFF",
]

_BTN_STYLE = """
QPushButton { background: transparent; border: none; border-radius: 6px; padding: 0; }
QPushButton:hover { background: #E9ECEF; }
QPushButton:pressed { background: #DEE2E6; }
QPushButton:disabled { opacity: 0.35; }
"""


def build_arrow_polygon(start: QPointF, end: QPointF, width: int) -> QPolygonF:
    """生成微信截图风格的实心锥形箭头多边形（尾细头尖，粗细随 width 1..10 等比缩放）。"""
    dx = end.x() - start.x()
    dy = end.y() - start.y()
    length = math.hypot(dx, dy)
    if length < 4.0:
        return QPolygonF()

    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux

    # 基于线宽 1..10 计算箭尾、颈部、翼宽与箭头长度，保证长短箭头都协调好看
    tail_half = max(0.6, width * 0.22)
    neck_half = max(1.4, width * 0.62)
    head_half = max(4.5, width * 2.15)
    head_len = max(11.0, width * 4.4)
    if head_len > length * 0.72:
        scale = (length * 0.72) / head_len
        head_len *= scale
        head_half *= scale
        neck_half *= scale

    neck_x = end.x() - ux * head_len
    neck_y = end.y() - uy * head_len
    # 翼根略微向后折，呈现微信箭头经典的内收尖锐感
    wing_x = neck_x - ux * (head_len * 0.12)
    wing_y = neck_y - uy * (head_len * 0.12)

    return QPolygonF([
        QPointF(start.x() + nx * tail_half, start.y() + ny * tail_half),
        QPointF(neck_x + nx * neck_half, neck_y + ny * neck_half),
        QPointF(wing_x + nx * head_half, wing_y + ny * head_half),
        QPointF(end.x(), end.y()),
        QPointF(wing_x - nx * head_half, wing_y - ny * head_half),
        QPointF(neck_x - nx * neck_half, neck_y - ny * neck_half),
        QPointF(start.x() - nx * tail_half, start.y() - ny * tail_half),
    ])


def _unpack_stroke(item: tuple) -> tuple[QColor, int, list[QPointF], str]:
    """兼容 3 元组旧数据与 4 元组 (color, width, pts, kind) 数据。"""
    if len(item) >= 4:
        return item[0], item[1], item[2], str(item[3] or "pen")
    return item[0], item[1], item[2], "pen"


class AnnotateWindow(QWidget):
    """置顶悬浮截图标注窗：画笔、文字、语音、异步翻译、彩色/黑白双模式CAD反色、旋转、镜像、撤销重做。"""

    open_settings_requested = Signal(int, str)  # (tab_index, reason)

    def __init__(
        self,
        pixmap: QPixmap,
        config: ConfigManager,
        global_pos: QPoint | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = config
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)

        # 以逻辑尺寸存储并渲染，彻底修复高分屏 (dpr>1) 窗口异常放大问题
        self._dpr = float(pixmap.devicePixelRatio() or 1.0)
        self._base_pix = QPixmap(pixmap)
        self.origin_pix = QPixmap(pixmap)
        self._invert_mode = INVERT_NONE

        sc = self._cfg.section("screenshot")
        self.pen_color = QColor(str(sc.get("pen_color", "#FF3B30")))
        if not self.pen_color.isValid():
            self.pen_color = QColor("#FF3B30")
        self.pen_width = max(1, min(10, int(sc.get("pen_width", 4))))
        self.font_size = max(10, min(28, int(sc.get("font_size", 17))))
        self._color_idx = self._find_color_idx(self.pen_color)

        self.strokes: list[tuple[QColor, int, list[QPointF], str]] = []
        self.current_stroke: tuple[QColor, int, list[QPointF], str] | None = None
        self.texts: list[tuple[QPointF, str, QColor, float]] = []
        self.undo_history: list = []
        self.redo_stack: list = []

        self.selected_stroke_idx = -1
        self.selected_text_idx = -1
        self.dragging_text_idx = -1
        self.dragging_stroke_idx = -1
        self._drag_pos: QPoint | None = None
        self._drag_offset = QPointF()
        self._drag_start_pt = QPointF()
        self._drag_before_snapshot = None
        self._stroke_drag_start = QPointF()
        self._stroke_orig_pts: list[QPointF] = []
        self._stroke_before_snapshot = None

        self._rotation = 0.0
        self._arrow_mode = False
        self._text_mode = False
        self._voice_mode = False
        self._voice_recording = False
        self._translate_mode = False
        self._translating = False
        self._text_edit: QTextEdit | None = None
        self._color_popup: QWidget | None = None
        self._earth_cursor_cache: QCursor | None = None

        self.voice_thread: QThread | None = None
        self.voice_worker: VoiceWorker | None = None
        self.voice_pending_pos: QPointF | None = None
        self._trans_workers: list[TranslateWorker] = []

        self._build_toolbar()

        self._toolbar_hidden = False
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._hide_toolbar)
        self._idle_timer.start(1800)

        self._right_timer = QTimer(self)
        self._right_timer.setSingleShot(True)
        self._right_timer.timeout.connect(self._do_right_switch)
        self._right_pending: tuple[str, int] | None = None

        self._toast_text = ""
        self._toast_level = "info"
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        lw, lh = self._logical_size()
        self._pad = max(16, int(min(max(lw, lh) * 0.12, 90)))
        self._bump_h = 16
        self.toolbar_h = 56
        win_w = max(lw + self._pad * 2, self.toolbar.width() + 24)
        win_h = lh + self.toolbar_h + self._pad
        self.setFixedSize(win_w, win_h)
        self._pix_x = (win_w - lw) // 2
        self._pix_y = self.toolbar_h + 6

        if global_pos is not None:
            self.move(global_pos.x() - self._pix_x, global_pos.y() - self._pix_y)
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                self.move(avail.center() - self.rect().center())
        self._layout_toolbar()
        self._clamp_to_screens()

    def _logical_size(self) -> tuple[int, int]:
        dpr = float(self.origin_pix.devicePixelRatio() or 1.0)
        return (
            max(1, int(round(self.origin_pix.width() / dpr))),
            max(1, int(round(self.origin_pix.height() / dpr))),
        )

    def _clamp_to_screens(self) -> None:
        desktop = QGuiApplication.primaryScreen()
        if desktop is None:
            return
        geo = desktop.availableGeometry()
        x = max(geo.left() - self.width() + 120, min(self.x(), geo.right() - 120))
        y = max(geo.top(), min(self.y(), geo.bottom() - 80))
        self.move(x, y)

    def _find_color_idx(self, c: QColor) -> int:
        up = c.name().upper()
        for i, h in enumerate(COLOR_LIST):
            if h.upper() == up:
                return i
        return 1

    def _make_btn(self, key: str, tip: str, color: str = "#333333", size: int = 34, icon_sz: int = 19) -> QPushButton:
        b = QPushButton(self)
        b.setFixedSize(size, 32)
        b.setIcon(svg_icon(key, color, icon_sz))
        b.setIconSize(QSize(icon_sz, icon_sz))
        b.setToolTip(tip)
        b.setStyleSheet(_BTN_STYLE)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        return b

    def _build_toolbar(self) -> None:
        self.btn_color = QPushButton(self)
        self.btn_color.setFixedSize(26, 26)
        self.btn_color.setToolTip("颜色与粗细（画笔 / 箭头通用；滚轮快速切色）")
        self.btn_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_color_btn()
        self.btn_color.clicked.connect(self._show_color_popup)

        self.btn_arrow = self._make_btn("arrow", "箭头标注（微信风格，拖拽绘制；颜色与粗细点左侧色点调整）")
        self.btn_arrow.clicked.connect(self._toggle_arrow_mode)

        self.btn_delete = self._make_btn("trash", "删除选中标记或文字（Delete / Backspace）", color="#9CA3AF")
        self.btn_delete.setEnabled(False)
        self.btn_delete.clicked.connect(self.delete_selected)

        self.btn_voice = self._make_btn("mic", "语音输入（点击后在图上选点说话；右键或Esc取消）")
        self.btn_voice.clicked.connect(self._on_voice_btn_clicked)

        self.btn_text = self._make_btn("text", "添加文字（点击后在图上选点输入）")
        self.btn_text.clicked.connect(self._start_text_mode)

        self.btn_translate = self._make_btn("translate", "中译英（点击激活，再点图上文字翻译；右键或再点退出）")
        self.btn_translate.clicked.connect(self._toggle_translate)

        self.btn_invert = self._make_btn("contrast", "CAD反色切换：原图 → 彩色反色 → 纯黑白二值")
        self.btn_invert.clicked.connect(self._cycle_invert_mode)

        self.font_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.font_slider.setFixedSize(56, 20)
        self.font_slider.setRange(10, 28)
        self.font_slider.setValue(self.font_size)
        self.font_slider.setToolTip("文字大小")
        self.font_slider.valueChanged.connect(self._on_font_size)
        self.font_slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 3px; background: #CCC; border-radius: 1px; }"
            "QSlider::handle:horizontal { width: 12px; height: 12px; margin: -5px 0; "
            "background: #555; border-radius: 6px; }"
        )

        self.undo_label = QLabel("0", self)
        self.undo_label.setFixedSize(36, 26)
        self.undo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.undo_label.setToolTip("滚轮向上撤销 / 向下重做")
        self.undo_label.setStyleSheet(
            "background: #E8EAED; border-radius: 6px; color: #333; "
            "font-size: 12px; font-weight: bold;"
        )

        self.btn_rotate = self._make_btn("rotate", "顺时针旋转 90°")
        self.btn_rotate.clicked.connect(self._rotate_90)

        self.btn_mirror = self._make_btn("mirror", "水平镜像")
        self.btn_mirror.clicked.connect(self._flip_horizontal)

        self.btn_save = self._make_btn("save", "保存为 PNG / JPG")
        self.btn_save.clicked.connect(self._save_image)

        self.btn_cancel = self._make_btn("x", "取消关闭 (Esc)", color="#666666", size=30, icon_sz=17)
        self.btn_cancel.clicked.connect(self.close)

        self.btn_done = self._make_btn("check", "完成并复制到剪贴板", color="#07C160", size=34, icon_sz=20)
        self.btn_done.clicked.connect(self.finish)

        self.toolbar = QWidget(self)
        self.toolbar.setStyleSheet("background: transparent;")
        lay = QGridLayout(self.toolbar)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(4)
        widgets = [
            self.btn_color, self.btn_arrow, self.btn_delete, self.btn_voice,
            self.btn_text, self.btn_translate, self.btn_invert, self.font_slider,
            self.undo_label, self.btn_rotate, self.btn_mirror, self.btn_save,
            self.btn_cancel, self.btn_done,
        ]
        for i, w in enumerate(widgets):
            lay.addWidget(w, 0, i, Qt.AlignmentFlag.AlignVCenter)
        self.toolbar.adjustSize()

    def _show_toast(self, text: str, ms: int = 1800, level: str = "info") -> None:
        self._toast_text = text
        self._toast_level = level
        self._toast_timer.start(ms)
        self.update()

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self._toast_level = "info"
        self.update()

    def _layout_toolbar(self) -> None:
        self.toolbar.move((self.width() - self.toolbar.width()) // 2, 18)

    def _capsule_rect(self) -> QRectF:
        return QRectF(self.toolbar.geometry()).adjusted(-6, -2, 6, 2)

    def _bump_rect(self) -> QRectF:
        g = self._capsule_rect()
        bw = 64.0
        cx = g.center().x()
        return QRectF(cx - bw / 2 - 9, g.top() - self._bump_h, bw + 18, self._bump_h + 8)

    def _hide_toolbar(self) -> None:
        if self._translate_mode or self._voice_mode or self._voice_recording or self._translating:
            return
        pos = self.mapFromGlobal(QCursor.pos())
        if self.toolbar.geometry().contains(pos) or self._bump_rect().contains(QPointF(pos)):
            self._idle_timer.start(1000)
            return
        self._toolbar_hidden = True
        self.toolbar.hide()
        self.update()

    def _show_toolbar(self) -> None:
        if self._toolbar_hidden:
            self._toolbar_hidden = False
            self.toolbar.show()
            self.update()

    def _update_color_btn(self) -> None:
        self.btn_color.setStyleSheet(
            f"background-color: {self.pen_color.name()}; border: 2px solid #CCC; border-radius: 13px;"
        )

    def _show_color_popup(self) -> None:
        if self._color_popup and self._color_popup.isVisible():
            self._color_popup.close()
            return
        popup = QWidget(self)
        popup.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        popup.setStyleSheet("background: white; border: 1px solid #E0E0E0; border-radius: 8px;")
        outer = QGridLayout(popup)
        outer.setSpacing(8)
        outer.setContentsMargins(8, 8, 8, 8)
        for i, hex_c in enumerate(COLOR_LIST):
            row, col = divmod(i, 5)
            btn = QPushButton(popup)
            btn.setFixedSize(26, 26)
            border = "2px solid #333" if hex_c.upper() == "#FFFFFF" else "none"
            btn.setStyleSheet(f"background-color: {hex_c}; border: {border}; border-radius: 13px;")
            btn.clicked.connect(lambda _chk=False, c=hex_c: self.set_color(c))
            outer.addWidget(btn, row, col)

        preview_lbl = QLabel(popup)
        preview_lbl.setFixedSize(26, 26)

        def update_preview(w: int) -> None:
            d = max(4.0, min(20.0, w * 2.0))
            pm = QPixmap(26, 26)
            pm.fill(Qt.GlobalColor.white)
            pp = QPainter(pm)
            pp.setRenderHint(QPainter.RenderHint.Antialiasing)
            pp.setBrush(QColor("#333"))
            pp.setPen(Qt.PenStyle.NoPen)
            pp.drawEllipse(QRectF((26 - d) / 2, (26 - d) / 2, d, d))
            pp.end()
            preview_lbl.setPixmap(pm)

        update_preview(self.pen_width)
        outer.addWidget(preview_lbl, 1, 4)

        pen_slider = QSlider(Qt.Orientation.Horizontal, popup)
        pen_slider.setFixedWidth(130)
        pen_slider.setRange(1, 10)
        pen_slider.setValue(self.pen_width)
        width_label = QLabel(f"粗细: {self.pen_width}", popup)
        width_label.setStyleSheet("color: #4B5563; font-size: 11px; border: none;")

        _width_snap_saved = [False]

        def on_w(w: int) -> None:
            self.pen_width = w
            width_label.setText(f"粗细: {w}")
            update_preview(w)
            self._cfg.set_nested(w, "screenshot", "pen_width", save=False)
            idx = self.selected_stroke_idx
            if 0 <= idx < len(self.strokes):
                old_c, old_w, pts, kind = _unpack_stroke(self.strokes[idx])
                if old_w != w:
                    if not _width_snap_saved[0]:
                        self._snapshot()
                        _width_snap_saved[0] = True
                    self.strokes[idx] = (old_c, w, pts, kind)
                    self.update()

        pen_slider.valueChanged.connect(on_w)
        outer.addWidget(width_label, 2, 0, 1, 5, Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(pen_slider, 3, 0, 1, 5, Qt.AlignmentFlag.AlignHCenter)
        popup.adjustSize()

        bx = self.btn_color.mapToGlobal(QPoint(13, 0)).x() - 21
        by = self.btn_color.mapToGlobal(self.btn_color.rect().bottomLeft()).y() + 4
        self._color_popup = popup
        self._idle_timer.stop()
        popup.installEventFilter(self)
        popup.move(bx, by)
        popup.show()

    def _toggle_arrow_mode(self) -> None:
        self._arrow_mode = not self._arrow_mode
        if self._arrow_mode:
            if self._translate_mode:
                self._translate_mode = False
                self._apply_translate_visual(False)
            if self._voice_mode:
                self._reset_voice_btn()
            self._text_mode = False
            self.btn_arrow.setIcon(svg_icon("arrow", "#2F6FED", 19))
            self.btn_arrow.setStyleSheet(
                "QPushButton{background:#DCEBFF;border:2px solid #2F6FED;border-radius:6px;}"
            )
            self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
            self._show_toast("箭头模式：拖拽绘制（左侧色点调颜色/粗细，右键/Esc退出）", 2200)
        else:
            self.btn_arrow.setIcon(svg_icon("arrow", "#333333", 19))
            self.btn_arrow.setStyleSheet(_BTN_STYLE)
            self.unsetCursor()

    def _update_delete_btn(self) -> None:
        has_sel = (
            0 <= self.selected_stroke_idx < len(self.strokes)
            or 0 <= self.selected_text_idx < len(self.texts)
        )
        self.btn_delete.setEnabled(has_sel)
        if has_sel:
            self.btn_delete.setIcon(svg_icon("trash", "#DC2626", 19))
            self.btn_delete.setToolTip("删除当前选中项（Delete / Backspace）")
        else:
            self.btn_delete.setIcon(svg_icon("trash", "#9CA3AF", 19))
            self.btn_delete.setToolTip("先单击选中箭头、画笔或文字，再点此删除或按 Delete")

    def delete_selected(self) -> bool:
        """删除当前选中的文字、画笔或箭头（支持撤销）。"""
        if self._text_edit is not None and self._text_edit.isVisible():
            return False
        if 0 <= self.selected_text_idx < len(self.texts):
            self._snapshot()
            del self.texts[self.selected_text_idx]
            self.selected_text_idx = -1
            self._update_delete_btn()
            self.update()
            self._show_toast("已删除文字（Ctrl+Z 可撤销）", 1200)
            return True
        if 0 <= self.selected_stroke_idx < len(self.strokes):
            self._snapshot()
            del self.strokes[self.selected_stroke_idx]
            self.selected_stroke_idx = -1
            self._update_delete_btn()
            self.update()
            self._show_toast("已删除标记（Ctrl+Z 可撤销）", 1200)
            return True
        return False

    def set_color(self, hex_color: str) -> None:
        self.pen_color = QColor(hex_color)
        self._color_idx = self._find_color_idx(self.pen_color)
        self._update_color_btn()
        self._apply_color_to_edit(self.pen_color)
        self._recolor_selected_item(self.pen_color)
        if self._color_popup:
            self._color_popup.close()

    def _apply_color_to_edit(self, color: QColor) -> None:
        te = self._text_edit
        if te is not None and te.isVisible():
            cur = te.textCursor()
            cur.select(QTextCursor.SelectionType.Document)
            fmt = QTextCharFormat()
            fmt.setForeground(color)
            cur.mergeCharFormat(fmt)
            te.setTextCursor(cur)
            te._edit_color = color.name().upper()  # type: ignore[attr-defined]

    def _recolor_selected_item(self, color: QColor) -> bool:
        if self._text_edit is not None and self._text_edit.isVisible():
            return False
        if 0 <= self.selected_text_idx < len(self.texts):
            pt, text, old_c, wrap_x = self.texts[self.selected_text_idx]
            if old_c.name().upper() == color.name().upper():
                return False
            self._snapshot()
            self.texts[self.selected_text_idx] = (pt, text, QColor(color), wrap_x)
            self.update()
            return True
        idx = self.selected_stroke_idx
        if idx < 0 or idx >= len(self.strokes):
            return False
        old_color, w, pts, kind = _unpack_stroke(self.strokes[idx])
        if old_color.name().upper() == color.name().upper():
            return False
        self._snapshot()
        self.strokes[idx] = (QColor(color), w, pts, kind)
        self.update()
        return True

    def _on_font_size(self, v: int) -> None:
        self.font_size = v
        self.update()

    # ---------- 三态 CAD 反色 ----------
    def _cycle_invert_mode(self) -> None:
        self._invert_mode = (self._invert_mode + 1) % 3
        self.origin_pix = apply_invert_mode(self._base_pix, self._invert_mode)
        if self._invert_mode == INVERT_COLOR:
            self.btn_invert.setIcon(svg_icon("contrast", "#FFFFFF", 19))
            self.btn_invert.setStyleSheet(
                "QPushButton{background:#0E9F6E;border:none;border-radius:6px;}"
                "QPushButton:hover{background:#0B875E;}"
            )
        elif self._invert_mode == INVERT_BW:
            self.btn_invert.setIcon(svg_icon("contrast", "#FFFFFF", 19))
            self.btn_invert.setStyleSheet(
                "QPushButton{background:#374151;border:none;border-radius:6px;}"
                "QPushButton:hover{background:#1F2937;}"
            )
        else:
            self.btn_invert.setIcon(svg_icon("contrast", "#333333", 19))
            self.btn_invert.setStyleSheet(_BTN_STYLE)
        self._show_toast(INVERT_LABELS[self._invert_mode], 1500)
        self.update()

    # ---------- 语音输入（支持取消） ----------
    def _reset_voice_btn(self) -> None:
        self._voice_mode = False
        self._voice_recording = False
        self.btn_voice.setIcon(svg_icon("mic", "#333333", 19))
        self.btn_voice.setStyleSheet(_BTN_STYLE)
        self.btn_voice.setEnabled(True)
        self.btn_voice.setToolTip("语音输入（点击后在图上选点说话；右键或Esc取消）")
        if self._translate_mode:
            self.setCursor(self._earth_cursor())
        else:
            self.unsetCursor()

    def _on_voice_btn_clicked(self) -> None:
        # 正在录音 -> 停止并识别
        if self._voice_recording and self.voice_worker is not None:
            self.voice_worker.stop_event.set()
            self.btn_voice.setEnabled(False)
            self._show_toast("正在识别语音…", 5000)
            return
        # 等待选点中再点一次 -> 取消退出语音模式
        if self._voice_mode:
            self._reset_voice_btn()
            self._show_toast("已取消语音模式", 1000)
            return
        # 检查当前所选引擎是否已配置凭证（绝不弹模态框卡死置顶无边框窗）
        sc = self._cfg.section("screenshot")
        engine = str(sc.get("voice_engine", "openai")).lower()
        if engine == "baidu":
            bv = sc.get("baidu_voice") or {}
            if not str(bv.get("api_key", "")).strip() or not str(bv.get("secret_key", "")).strip():
                msg = "未配置百度语音密钥：请在主面板「截图标注」页填写后再试"
                self._show_toast(msg, 4000, level="warn")
                self.open_settings_requested.emit(1, msg)
                return
        else:
            ov = resolve_openai_voice_cfg(sc)
            if not ov["base_url"] or not ov["model"] or not ov["api_key"]:
                msg = "未配置语音大模型地址、模型或 API Key：请在主面板「截图标注」页填写后再试"
                self._show_toast(msg, 4000, level="warn")
                self.open_settings_requested.emit(1, msg)
                return

        if self._translate_mode:
            self._translate_mode = False
            self._apply_translate_visual(False)
        if self._arrow_mode:
            self._toggle_arrow_mode()
        self._text_mode = False
        self._voice_mode = True
        self.voice_pending_pos = None
        self.btn_voice.setIcon(svg_icon("mic_red", "#FA5151", 19))
        self.btn_voice.setStyleSheet(
            "QPushButton{background:#FEE2E2;border:1px solid #FCA5A5;border-radius:6px;}"
        )
        self.btn_voice.setToolTip("点击取消语音模式，或在图上左键选点开始录音")
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        self._show_toast("请点击图中位置开始说话（右键/Esc 取消）", 2600)

    def _start_recording(self, img_pos: QPointF) -> None:
        if self.voice_thread is not None and self.voice_thread.isRunning():
            return
        self._voice_mode = False
        self._voice_recording = True
        self.voice_pending_pos = img_pos
        self.unsetCursor()
        self.btn_voice.setIcon(svg_icon("stop", "#FA5151", 19))
        self.btn_voice.setToolTip("点击停止录音并识别（Esc 取消）")
        self.btn_voice.setEnabled(True)
        self._show_toast("录音中… 再次点击停止按钮结束（Esc 取消）", 30000)

        self.voice_worker = VoiceWorker(self._cfg)
        self.voice_thread = QThread(self)
        self.voice_worker.moveToThread(self.voice_thread)
        self.voice_thread.started.connect(self.voice_worker.run)
        self.voice_worker.finished.connect(self._on_voice_text)
        self.voice_worker.failed.connect(self._on_voice_fail)
        self.voice_worker.cancelled.connect(self._on_voice_cancelled)
        self.voice_worker.finished.connect(self.voice_thread.quit)
        self.voice_worker.failed.connect(self.voice_thread.quit)
        self.voice_worker.cancelled.connect(self.voice_thread.quit)
        self.voice_thread.start()

    def _cancel_voice(self) -> None:
        if self._voice_recording and self.voice_worker is not None:
            self.voice_worker.cancel_event.set()
            self._show_toast("已取消录音", 1000)
        elif self._voice_mode:
            self._reset_voice_btn()
            self._show_toast("已取消语音模式", 1000)

    def _on_voice_cancelled(self) -> None:
        self._reset_voice_btn()

    def _on_voice_text(self, text: str) -> None:
        self._reset_voice_btn()
        self._clear_toast()
        text = text.strip()
        if not text:
            return
        if text[-1] not in "。，；：！？.,;:!?":
            text += "。"
        lw, lh = self._logical_size()
        pt = self.voice_pending_pos or QPointF(lw / 2.0, lh / 3.0)
        self._snapshot()
        self.texts.append((pt, text, QColor(self.pen_color), pt.x()))
        self.update()

    def _on_voice_fail(self, msg: str) -> None:
        self._reset_voice_btn()
        self._show_toast(f"语音识别失败：{msg}", 4200, level="error")

    # ---------- 文字模式与编辑器 ----------
    def _start_text_mode(self) -> None:
        if self._translate_mode:
            self._translate_mode = False
            self._apply_translate_visual(False)
        if self._arrow_mode:
            self._toggle_arrow_mode()
        if self._voice_mode:
            self._reset_voice_btn()
        self._text_mode = True
        self.setCursor(QCursor(Qt.CursorShape.IBeamCursor))
        self._show_toast("请点击图中位置输入文字", 1600)

    def _wrap_max_width(self, anchor_x: float, fm: QFontMetrics) -> int:
        lw, _ = self._logical_size()
        one_char = fm.horizontalAdvance("一")
        return max(int(lw - one_char - anchor_x), self.font_size * 2)

    def _wrap_text(self, text: str, fm: QFontMetrics, max_w: int) -> list[str]:
        lines: list[str] = []
        for raw_line in text.split("\n"):
            cur = ""
            for ch in raw_line:
                if fm.horizontalAdvance(cur + ch) > max_w and cur:
                    lines.append(cur)
                    cur = ch
                else:
                    cur += ch
            lines.append(cur)
        return lines

    def _image_to_screen(self, pt: QPointF) -> QPointF:
        lw, lh = self._logical_size()
        cx = self._pix_x + lw / 2.0
        cy = self._pix_y + lh / 2.0
        dx = pt.x() - lw / 2.0
        dy = pt.y() - lh / 2.0
        a = math.radians(self._rotation)
        return QPointF(
            cx + dx * math.cos(a) - dy * math.sin(a),
            cy + dx * math.sin(a) + dy * math.cos(a),
        )

    def _screen_to_image(self, sx: float, sy: float) -> QPointF:
        lw, lh = self._logical_size()
        cx = self._pix_x + lw / 2.0
        cy = self._pix_y + lh / 2.0
        dx = sx - cx
        dy = sy - cy
        a = math.radians(-self._rotation)
        return QPointF(
            dx * math.cos(a) - dy * math.sin(a) + lw / 2.0,
            dx * math.sin(a) + dy * math.cos(a) + lh / 2.0,
        )

    def _show_text_editor(
        self,
        img_pt: QPointF,
        existing_text: str = "",
        existing_idx: int = -1,
        existing_color: QColor | None = None,
    ) -> None:
        if self._text_edit is not None:
            self._text_edit.deleteLater()
            self._text_edit = None

        wp = self._image_to_screen(img_pt)
        font = QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold)
        fm = QFontMetrics(font)
        line_h = int(self.font_size * 1.8)
        anchor_x = (
            self.texts[existing_idx][3]
            if 0 <= existing_idx < len(self.texts)
            else img_pt.x()
        )
        max_w = self._wrap_max_width(anchor_x, fm)
        lines = self._wrap_text(existing_text, fm, max_w) if existing_text else [""]
        total_h = max(line_h, len(lines) * line_h)

        c = QColor(existing_color) if existing_color else QColor(self.pen_color)
        ed = QTextEdit(self)
        ed.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        ed.setFixedSize(max_w, total_h + 6)
        ed.setStyleSheet(
            f"QTextEdit{{background:transparent;border:1px dashed #888;margin:0;padding:0;color:{c.name()};}}"
        )
        ed.setFont(font)
        ed.document().setDocumentMargin(0)
        ed.setPlainText(existing_text)

        blk = QTextBlockFormat()
        blk.setLineHeight(line_h, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cur = ed.textCursor()
        cur.select(QTextCursor.SelectionType.Document)
        cur.setBlockFormat(blk)
        cur = ed.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        ed.setTextCursor(cur)

        ed.move(int(wp.x()), int(wp.y() - total_h / 2 + self.font_size - fm.ascent()))
        ed.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ed.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ed._img_pt = img_pt  # type: ignore[attr-defined]
        ed._edit_idx = existing_idx  # type: ignore[attr-defined]
        ed._edit_color = c.name().upper() if existing_color else None  # type: ignore[attr-defined]
        ed._pending_preedit = ""  # type: ignore[attr-defined]
        ed.installEventFilter(self)

        def _adjust_h() -> None:
            if self._text_edit is ed:
                dh = ed.document().size().height()
                ed.setFixedHeight(max(line_h + 6, int(dh + 6)))

        ed.textChanged.connect(_adjust_h)
        self._text_edit = ed
        ed.show()
        ed.setFocus()
        self.update()

    def _commit_open_text_edit(self) -> None:
        if self._text_edit is None:
            return
        self._on_text_editing_finished()

    def _on_text_editing_finished(self) -> None:
        ed = self._text_edit
        if ed is None:
            return
        text = ed.toPlainText().strip()
        pend = (getattr(ed, "_pending_preedit", "") or "").strip()
        if pend and pend not in text:
            text = (text + pend) if text else pend
        pt: QPointF = ed._img_pt  # type: ignore[attr-defined]
        edit_idx: int = ed._edit_idx  # type: ignore[attr-defined]
        edit_color = getattr(ed, "_edit_color", None)
        self._text_edit = None
        ed.deleteLater()

        if 0 <= edit_idx < len(self.texts):
            old_pt, old_text, old_color, old_wrap_x = self.texts[edit_idx]
            if not text or (text == old_text and not edit_color):
                self.update()
                return
            self._snapshot()
            new_c = QColor(edit_color) if edit_color else old_color
            self.texts[edit_idx] = (pt, text, new_c, old_wrap_x)
        else:
            if not text:
                self.update()
                return
            self._snapshot()
            self.texts.append((pt, text, QColor(self.pen_color), pt.x()))
        self.update()

    def eventFilter(self, obj, event) -> bool:
        if obj is self._text_edit and self._text_edit is not None:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self._on_text_editing_finished()
                return True
            if event.type() == QEvent.Type.InputMethod:
                try:
                    obj._pending_preedit = event.preeditString() or ""
                except Exception:
                    obj._pending_preedit = ""
        elif obj is self._color_popup and event.type() == QEvent.Type.Hide:
            self._idle_timer.start(1800)
        return super().eventFilter(obj, event)

    # ---------- 异步翻译 ----------
    def _earth_cursor(self) -> QCursor:
        if self._earth_cursor_cache is not None:
            return self._earth_cursor_cache
        sz = 26
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2F6FED"))
        p.drawEllipse(2, 2, sz - 4, sz - 4)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(2, 2, sz - 4, sz - 4)
        p.drawLine(4, sz // 2, sz - 4, sz // 2)
        p.drawEllipse(8, 2, 10, sz - 4)
        p.drawEllipse(2, 6, sz - 4, 14)
        p.end()
        self._earth_cursor_cache = QCursor(pm, sz // 2, sz // 2)
        return self._earth_cursor_cache

    def _toggle_translate(self) -> None:
        self._translate_mode = not self._translate_mode
        if self._translate_mode and self._voice_mode:
            self._reset_voice_btn()
        if self._translate_mode and self._arrow_mode:
            self._toggle_arrow_mode()
        self._apply_translate_visual(self._translate_mode)
        if self._translate_mode:
            self._show_toast("翻译模式：点击图上文字中译英（右键/再点退出）", 2400)

    def _apply_translate_visual(self, active: bool) -> None:
        if active:
            self.setCursor(self._earth_cursor())
            self.btn_translate.setStyleSheet(
                "QPushButton{background:#DCEBFF;border:2px solid #2F6FED;border-radius:6px;}"
            )
            self._idle_timer.stop()
        else:
            self.unsetCursor()
            self.btn_translate.setStyleSheet(_BTN_STYLE)

    def _start_translate_text(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.texts):
            return
        bt = self._cfg.get_nested("screenshot", "baidu_translate", default={}) or {}
        appid = str(bt.get("appid", "")).strip()
        secret = str(bt.get("secret", "")).strip()
        if not appid or not secret:
            msg = "未配置百度翻译密钥：请在主面板「截图标注」页填写后再试"
            self._show_toast(msg, 4000, level="warn")
            self.open_settings_requested.emit(1, msg)
            return
        src = self.texts[idx][1].strip()
        if not src:
            return
        self._translating = True
        self._show_toast("正在翻译…", 10000)
        worker = TranslateWorker(idx, src, appid, secret, parent=self)
        self._trans_workers.append(worker)
        worker.succeeded.connect(self._on_translate_ok)
        worker.failed.connect(self._on_translate_fail)
        worker.finished.connect(lambda w=worker: self._cleanup_trans_worker(w))
        worker.start()

    def _cleanup_trans_worker(self, w: TranslateWorker) -> None:
        if w in self._trans_workers:
            self._trans_workers.remove(w)
        w.deleteLater()
        if not self._trans_workers:
            self._translating = False

    def _on_translate_ok(self, idx: int, en: str) -> None:
        self._clear_toast()
        if idx < 0 or idx >= len(self.texts):
            return
        pt, text, tcolor, wrap_x = self.texts[idx]
        font = QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold)
        fm = QFontMetrics(font)
        max_w = self._wrap_max_width(wrap_x, fm)
        lines = self._wrap_text(text.strip(), fm, max_w)
        line_h = int(self.font_size * 1.8)
        total_h = len(lines) * line_h
        gap = self.font_size * 0.6
        new_y = pt.y() + total_h / 2.0 + line_h / 2.0 + gap
        self._snapshot()
        self.texts.append((QPointF(pt.x(), new_y), en, QColor(tcolor), wrap_x))
        self.update()

    def _on_translate_fail(self, msg: str) -> None:
        self._show_toast(msg, 4200, level="error")

    # ---------- 旋转 / 镜像 / 撤销 / 重做 ----------
    def _clear_pending_interaction(self) -> None:
        self._right_timer.stop()
        self._right_pending = None
        self.selected_stroke_idx = -1
        self.selected_text_idx = -1
        self.dragging_stroke_idx = -1
        self.dragging_text_idx = -1
        self._update_delete_btn()

    def _snapshot(self) -> None:
        self.undo_history.append((
            copy.deepcopy(self.strokes),
            copy.deepcopy(self.texts),
            self._rotation,
        ))
        self.redo_stack.clear()
        self._update_undo_label()

    def undo(self) -> None:
        if not self.undo_history:
            return
        self._clear_pending_interaction()
        self.redo_stack.append((
            copy.deepcopy(self.strokes),
            copy.deepcopy(self.texts),
            self._rotation,
        ))
        self.strokes, self.texts, self._rotation = self.undo_history.pop()
        self._adjust_for_rotation(anchor_window=False)
        self._update_undo_label()
        self.update()

    def redo(self) -> None:
        if not self.redo_stack:
            return
        self._clear_pending_interaction()
        self.undo_history.append((
            copy.deepcopy(self.strokes),
            copy.deepcopy(self.texts),
            self._rotation,
        ))
        self.strokes, self.texts, self._rotation = self.redo_stack.pop()
        self._adjust_for_rotation(anchor_window=False)
        self._update_undo_label()
        self.update()

    def _update_undo_label(self) -> None:
        self.undo_label.setText(str(-len(self.redo_stack)))

    def _rotate_90(self) -> None:
        self._commit_open_text_edit()
        pre_btn = self.btn_rotate.mapToGlobal(QPoint(0, 0))
        self._rotation = (self._rotation + 90.0) % 360.0
        self._adjust_for_rotation(anchor_window=True, pre_btn_global=pre_btn)
        self.update()

    def _adjust_for_rotation(
        self, anchor_window: bool = False, pre_btn_global: QPoint | None = None
    ) -> None:
        lw, lh = self._logical_size()
        a = math.radians(self._rotation % 360.0)
        bw = abs(lw * math.cos(a)) + abs(lh * math.sin(a))
        bh = abs(lw * math.sin(a)) + abs(lh * math.cos(a))
        pad = max(12, int(self._pad))
        win_w = max(int(round(bw)) + pad * 2, self.toolbar.width() + 24)
        win_h = int(round(bh)) + self.toolbar_h + pad
        self.setFixedSize(win_w, win_h)
        cx = win_w / 2.0
        cy = self.toolbar_h + 6 + bh / 2.0
        self._pix_x = cx - lw / 2.0
        self._pix_y = cy - lh / 2.0
        self._layout_toolbar()
        if anchor_window and pre_btn_global is not None:
            cur = self.btn_rotate.mapToGlobal(QPoint(0, 0))
            self.move(self.x() + pre_btn_global.x() - cur.x(), self.y() + pre_btn_global.y() - cur.y())

    def _flip_horizontal(self) -> None:
        self._commit_open_text_edit()
        lw, _ = self._logical_size()
        if lw <= 1:
            return
        self._snapshot()

        def _mirror_pix(pm: QPixmap) -> QPixmap:
            img = pm.toImage()
            dpr = img.devicePixelRatio()
            mir = img.mirrored(True, False)
            mir.setDevicePixelRatio(dpr)
            return QPixmap.fromImage(mir)

        self._base_pix = _mirror_pix(self._base_pix)
        self.origin_pix = _mirror_pix(self.origin_pix)
        self.strokes = [
            (c, w, [QPointF(lw - p.x(), p.y()) for p in pts], kind)
            for c, w, pts, kind in (_unpack_stroke(s) for s in self.strokes)
        ]
        fm = QFontMetrics(QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold))
        new_texts: list[tuple[QPointF, str, QColor, float]] = []
        for pt, text, tcolor, wrap_x in self.texts:
            max_w = self._wrap_max_width(wrap_x, fm)
            lines = self._wrap_text(text, fm, max_w)
            block_w = max((fm.horizontalAdvance(ln) for ln in lines), default=0)
            new_x = max(0.0, lw - pt.x() - block_w)
            new_texts.append((QPointF(new_x, pt.y()), text, tcolor, new_x))
        self.texts = new_texts
        self._clear_pending_interaction()
        self.update()
        self._show_toast("已水平镜像", 1000)

    # ---------- 合成导出 ----------
    def _compose_final(self) -> QPixmap:
        lw, lh = self._logical_size()
        dpr = float(self.origin_pix.devicePixelRatio() or 1.0)
        a = math.radians(self._rotation)
        bw = abs(lw * math.cos(a)) + abs(lh * math.sin(a))
        bh = abs(lw * math.sin(a)) + abs(lh * math.cos(a))
        final = QPixmap(int(round(bw * dpr)), int(round(bh * dpr)))
        final.fill(Qt.GlobalColor.transparent)
        final.setDevicePixelRatio(dpr)

        p = QPainter(final)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(bw / 2.0, bh / 2.0)
        p.rotate(self._rotation)
        p.translate(-lw / 2.0, -lh / 2.0)
        p.drawPixmap(QRectF(0, 0, lw, lh), self.origin_pix, QRectF(0, 0, self.origin_pix.width(), self.origin_pix.height()))

        for item in self.strokes:
            color, width, pts, kind = _unpack_stroke(item)
            if len(pts) < 2:
                continue
            if kind == "arrow":
                poly = build_arrow_polygon(pts[0], pts[-1], width)
                if not poly.isEmpty():
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(color)
                    p.drawPolygon(poly)
                continue
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            path = QPainterPath()
            path.moveTo(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            p.drawPath(path)

        p.resetTransform()
        p.translate(bw / 2.0, bh / 2.0)
        font = QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold)
        p.setFont(font)
        fm = p.fontMetrics()
        line_h = int(self.font_size * 1.8)
        for pt, text, tcolor, wrap_x in self.texts:
            dx = pt.x() - lw / 2.0
            dy = pt.y() - lh / 2.0
            rx = dx * math.cos(a) - dy * math.sin(a)
            ry = dx * math.sin(a) + dy * math.cos(a)
            p.setPen(QPen(tcolor))
            max_w = self._wrap_max_width(wrap_x, fm)
            lines = self._wrap_text(text, fm, max_w)
            total_h = len(lines) * line_h
            start_y = -total_h / 2.0 + self.font_size
            for i, ln in enumerate(lines):
                p.drawText(int(rx), int(start_y + i * line_h + ry), ln)
        p.end()
        return final

    def _save_image(self) -> None:
        self._commit_open_text_edit()
        default_name = f"截图_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        cfg_dir = str(self._cfg.get_nested("screenshot", "save_dir", default="") or "").strip()
        default_dir = cfg_dir if cfg_dir and os.path.isdir(cfg_dir) else str(data_dir() / "截图保存")
        try:
            os.makedirs(default_dir, exist_ok=True)
        except Exception:
            default_dir = str(Path.home() / "Desktop")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存图片",
            os.path.join(default_dir, default_name),
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg);;所有文件 (*)",
        )
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".png"
        final = self._compose_final()
        if final.save(path):
            log(f"截图已保存: {path}")
            self._show_toast("已保存到文件", 1600)
        else:
            self._show_toast("图片保存失败，请换一个路径或格式重试", 3500, level="error")

    def finish(self) -> None:
        self._commit_open_text_edit()
        final = self._compose_final()
        QApplication.clipboard().setPixmap(final)
        log("截图已复制到剪贴板")
        self.close()

    # ---------- 命中检测与绘制 ----------
    @staticmethod
    def _point_to_line_dist(p: QPointF, a: QPointF, b: QPointF) -> float:
        dx = b.x() - a.x()
        dy = b.y() - a.y()
        if dx == 0 and dy == 0:
            return math.hypot(p.x() - a.x(), p.y() - a.y())
        t = ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / (dx * dx + dy * dy)
        t = max(0.0, min(1.0, t))
        return math.hypot(p.x() - (a.x() + t * dx), p.y() - (a.y() + t * dy))

    def _stroke_at(self, pt: QPointF, margin: float = 5.0) -> int:
        for idx in range(len(self.strokes) - 1, -1, -1):
            _c, width, pts, kind = _unpack_stroke(self.strokes[idx])
            if not pts:
                continue
            if kind == "arrow" and len(pts) >= 2:
                poly = build_arrow_polygon(pts[0], pts[-1], width)
                if not poly.isEmpty() and poly.containsPoint(pt, Qt.FillRule.OddEvenFill):
                    return idx
                tol = max(width * 2.0, 7.0) + margin * 0.6
                if self._point_to_line_dist(pt, pts[0], pts[-1]) <= tol:
                    return idx
                continue
            tol = width / 2.0 + margin
            if len(pts) == 1:
                if math.hypot(pt.x() - pts[0].x(), pt.y() - pts[0].y()) <= tol:
                    return idx
                continue
            for j in range(len(pts) - 1):
                if self._point_to_line_dist(pt, pts[j], pts[j + 1]) <= tol:
                    return idx
        return -1

    def _text_window_rect(self, pt: QPointF, text: str, anchor_x: float) -> tuple[float, float, float, float]:
        font = QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold)
        fm = QFontMetrics(font)
        line_h = int(self.font_size * 1.8)
        max_w = self._wrap_max_width(anchor_x, fm)
        lines = self._wrap_text(text, fm, max_w)
        max_lw = max((fm.horizontalAdvance(ln) for ln in lines), default=0)
        total_h = len(lines) * line_h
        wp = self._image_to_screen(pt)
        start_y = wp.y() - total_h / 2.0 + self.font_size
        top = start_y - fm.ascent()
        bottom = start_y + (len(lines) - 1) * line_h + fm.descent()
        return (wp.x(), top, wp.x() + max_lw, bottom)

    def _do_right_switch(self) -> None:
        pending = self._right_pending
        self._right_pending = None
        if not pending:
            return
        kind, idx = pending
        if kind == "text" and 0 <= idx < len(self.texts):
            pt, text, tcolor, wrap_x = self.texts[idx]
            ci = (self._find_color_idx(tcolor) + 1) % len(COLOR_LIST)
            nc = QColor(COLOR_LIST[ci])
            self._snapshot()
            self.texts[idx] = (pt, text, nc, wrap_x)
            self.pen_color = nc
            self._color_idx = ci
        elif kind == "stroke" and 0 <= idx < len(self.strokes):
            color, width, pts, skind = _unpack_stroke(self.strokes[idx])
            ci = (self._find_color_idx(color) + 1) % len(COLOR_LIST)
            nc = QColor(COLOR_LIST[ci])
            self._snapshot()
            self.strokes[idx] = (nc, width, pts, skind)
            self.pen_color = nc
            self._color_idx = ci
        self._update_color_btn()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lw, lh = self._logical_size()
        cx = self._pix_x + lw / 2.0
        cy = self._pix_y + lh / 2.0

        p.save()
        p.translate(cx, cy)
        p.rotate(self._rotation)
        p.translate(-lw / 2.0, -lh / 2.0)
        p.drawPixmap(
            QRectF(0, 0, lw, lh),
            self.origin_pix,
            QRectF(0, 0, self.origin_pix.width(), self.origin_pix.height()),
        )
        p.setClipRect(QRectF(0, 0, lw, lh))

        for i, item in enumerate(self.strokes):
            color, width, pts, kind = _unpack_stroke(item)
            if len(pts) < 2:
                continue
            if kind == "arrow":
                poly = build_arrow_polygon(pts[0], pts[-1], width)
                if not poly.isEmpty():
                    if i == self.selected_stroke_idx:
                        p.setPen(QPen(QColor(0, 150, 255, 160), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                        p.setBrush(Qt.BrushStyle.NoBrush)
                        p.drawPolygon(poly)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(color)
                    p.drawPolygon(poly)
                continue
            path = QPainterPath()
            path.moveTo(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            p.setBrush(Qt.BrushStyle.NoBrush)
            if i == self.selected_stroke_idx:
                p.setPen(QPen(QColor(0, 150, 255, 130), width + 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPath(path)
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(path)

        if self.current_stroke is not None:
            color, width, pts, kind = _unpack_stroke(self.current_stroke)
            if len(pts) >= 2:
                if kind == "arrow":
                    poly = build_arrow_polygon(pts[0], pts[-1], width)
                    if not poly.isEmpty():
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(color)
                        p.drawPolygon(poly)
                else:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    path = QPainterPath()
                    path.moveTo(pts[0])
                    for pt in pts[1:]:
                        path.lineTo(pt)
                    p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    p.drawPath(path)

        p.setPen(QPen(QColor(180, 180, 180), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(0, 0, lw, lh))
        p.restore()

        font = QFont("Microsoft YaHei", self.font_size, QFont.Weight.Bold)
        p.setFont(font)
        fm = p.fontMetrics()
        line_h = int(self.font_size * 1.8)
        for ti, (pt, text, tcolor, wrap_x) in enumerate(self.texts):
            if self._text_edit is not None and getattr(self._text_edit, "_edit_idx", -1) == ti:
                continue
            wp = self._image_to_screen(pt)
            p.setPen(QPen(tcolor))
            max_w = self._wrap_max_width(wrap_x, fm)
            lines = self._wrap_text(text, fm, max_w)
            total_h = len(lines) * line_h
            start_y = wp.y() - total_h / 2.0 + self.font_size
            for i, ln in enumerate(lines):
                p.drawText(int(wp.x()), int(start_y + i * line_h), ln)
            if ti == self.selected_text_idx:
                x0, y0, x1, y1 = self._text_window_rect(pt, text, wrap_x)
                p.save()
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(0, 122, 255, 210), 1.5, Qt.PenStyle.DashLine))
                p.drawRoundedRect(QRectF(x0 - 4, y0 - 3, (x1 - x0) + 8, (y1 - y0) + 6), 4, 4)
                p.restore()

        # 白色胶囊工具栏与顶部拖拽凸起把手
        if not self._toolbar_hidden:
            g = self._capsule_rect()
            path = QPainterPath()
            path.addRoundedRect(g, g.height() / 2.0, g.height() / 2.0)
            tcx = g.center().x()
            bw, bh, slope = 72.0, float(self._bump_h), 11.0
            x1, x2, top = tcx - bw / 2.0, tcx + bw / 2.0, g.top()
            bump = QPainterPath()
            bump.moveTo(x1 - slope, top + 5)
            bump.lineTo(x1, top - bh + 5)
            bump.quadTo(x1, top - bh, x1 + 6, top - bh)
            bump.lineTo(x2 - 6, top - bh)
            bump.quadTo(x2, top - bh, x2, top - bh + 5)
            bump.lineTo(x2 + slope, top + 5)
            bump.lineTo(x2 + slope, top + 10)
            bump.lineTo(x1 - slope, top + 10)
            bump.closeSubpath()
            merged = path.united(bump)
            p.setPen(QPen(QColor(218, 222, 228), 1))
            p.setBrush(QColor(255, 255, 255, 245))
            p.drawPath(merged)
            # 凸起把手内两道轻灰横线提示可拖拽
            p.setPen(QPen(QColor(180, 184, 190), 1.5))
            p.drawLine(QPointF(tcx - 14, top - bh + 6), QPointF(tcx + 14, top - bh + 6))
            p.drawLine(QPointF(tcx - 10, top - bh + 10), QPointF(tcx + 10, top - bh + 10))

        # 轻量浮动状态提示条（支持 info / warn / error 三级高对比配色，不阻塞交互）
        if self._toast_text:
            tf = QFont("Microsoft YaHei", 9, QFont.Weight.Bold if self._toast_level != "info" else QFont.Weight.Normal)
            p.setFont(tf)
            tfm = p.fontMetrics()
            max_tw = max(180.0, float(self.width()) - 40.0)
            tw = min(max_tw, float(tfm.horizontalAdvance(self._toast_text)) + 28.0)
            text_rect = tfm.boundingRect(0, 0, int(tw - 24), 200, Qt.TextFlag.TextWordWrap, self._toast_text)
            th = max(30.0, float(text_rect.height()) + 14.0)
            tx = (self.width() - tw) / 2.0
            ty = self._pix_y + 12.0
            tr = QRectF(tx, ty, tw, th)
            bg_color = (
                QColor(220, 38, 38, 240) if self._toast_level == "error"
                else QColor(217, 119, 6, 240) if self._toast_level == "warn"
                else QColor(30, 34, 40, 220)
            )
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg_color)
            p.drawRoundedRect(tr, min(15.0, th / 2.0), min(15.0, th / 2.0))
            p.setPen(QColor(255, 255, 255))
            p.drawText(
                tr.adjusted(12, 4, -12, -4),
                int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                self._toast_text,
            )
        p.end()

    # ---------- 鼠标 / 滚轮 / 键盘事件 ----------
    def mousePressEvent(self, event: QMouseEvent) -> None:
        ep = event.position()
        btn = event.button()

        if self._translate_mode:
            if btn == Qt.MouseButton.RightButton:
                self._toggle_translate()
                return
            if btn == Qt.MouseButton.LeftButton:
                for i, (pt, text, _tc, wx) in enumerate(self.texts):
                    x0, y0, x1, y1 = self._text_window_rect(pt, text, wx)
                    if (x0 - 6) <= ep.x() <= (x1 + 6) and (y0 - 6) <= ep.y() <= (y1 + 6):
                        self._start_translate_text(i)
                        return
            return

        if self._voice_mode and btn == Qt.MouseButton.RightButton:
            self._cancel_voice()
            return

        if self._arrow_mode and btn == Qt.MouseButton.RightButton:
            self._toggle_arrow_mode()
            return

        if btn == Qt.MouseButton.MiddleButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            return

        if btn == Qt.MouseButton.LeftButton and self._bump_rect().contains(ep):
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        if btn == Qt.MouseButton.RightButton:
            pt_inner = self._screen_to_image(ep.x(), ep.y())
            is_dbl = event.type() == QEvent.Type.MouseButtonDblClick
            hit: tuple[str, int] | None = None
            for i, (pt, text, _tc, wx) in enumerate(self.texts):
                x0, y0, x1, y1 = self._text_window_rect(pt, text, wx)
                if (x0 - 6) <= ep.x() <= (x1 + 6) and (y0 - 6) <= ep.y() <= (y1 + 6):
                    hit = ("text", i)
                    break
            if hit is None:
                si = self._stroke_at(pt_inner, margin=4.0)
                if si >= 0:
                    hit = ("stroke", si)
            if hit is None:
                self._right_timer.stop()
                self._right_pending = None
                return
            if is_dbl:
                self._right_timer.stop()
                self._right_pending = None
                self._snapshot()
                kind, idx = hit
                if kind == "text" and 0 <= idx < len(self.texts):
                    del self.texts[idx]
                    if self.selected_text_idx == idx:
                        self.selected_text_idx = -1
                    elif self.selected_text_idx > idx:
                        self.selected_text_idx -= 1
                elif kind == "stroke" and 0 <= idx < len(self.strokes):
                    del self.strokes[idx]
                    if self.selected_stroke_idx == idx:
                        self.selected_stroke_idx = -1
                    elif self.selected_stroke_idx > idx:
                        self.selected_stroke_idx -= 1
                self._update_delete_btn()
                self.update()
            else:
                self._right_pending = hit
                self._right_timer.start(240)
            return

        if self._text_edit is not None and not self._text_edit.underMouse():
            self._on_text_editing_finished()
            return

        pt_inner = self._screen_to_image(ep.x(), ep.y())
        if self._voice_mode:
            self._start_recording(pt_inner)
            return

        # 命中已有文字：双击编辑，单击选中并拖动
        for i, (pt, text, tcolor, wx) in enumerate(self.texts):
            x0, y0, x1, y1 = self._text_window_rect(pt, text, wx)
            if (x0 - 6) <= ep.x() <= (x1 + 6) and (y0 - 6) <= ep.y() <= (y1 + 6):
                self.selected_stroke_idx = -1
                self.selected_text_idx = i
                self._update_delete_btn()
                if event.type() == QEvent.Type.MouseButtonDblClick:
                    self._show_text_editor(pt, text, i, tcolor)
                    return
                self.dragging_text_idx = i
                self._drag_offset = pt_inner - pt
                self._drag_start_pt = QPointF(pt)
                self._drag_before_snapshot = (
                    copy.deepcopy(self.strokes),
                    copy.deepcopy(self.texts),
                    self._rotation,
                )
                self.update()
                return

        if ep.y() < self.toolbar_h:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            return

        if self._text_mode:
            self._text_mode = False
            self.unsetCursor()
            self._show_text_editor(pt_inner)
            return

        hit_stroke = self._stroke_at(pt_inner)
        if hit_stroke >= 0:
            self.selected_text_idx = -1
            self.selected_stroke_idx = hit_stroke
            self.dragging_stroke_idx = hit_stroke
            self._stroke_drag_start = pt_inner
            self._stroke_orig_pts = [QPointF(p) for p in _unpack_stroke(self.strokes[hit_stroke])[2]]
            self._stroke_before_snapshot = (
                copy.deepcopy(self.strokes),
                copy.deepcopy(self.texts),
                self._rotation,
            )
            self._update_delete_btn()
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            self.update()
            return

        if self.selected_stroke_idx >= 0 or self.selected_text_idx >= 0:
            self.selected_stroke_idx = -1
            self.selected_text_idx = -1
            self._update_delete_btn()
            self.update()
        if self._arrow_mode:
            self.current_stroke = (QColor(self.pen_color), self.pen_width, [pt_inner, pt_inner], "arrow")
        else:
            self.current_stroke = (QColor(self.pen_color), self.pen_width, [pt_inner], "pen")

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._toolbar_hidden:
            self._show_toolbar()
        ep = event.position()
        if self._translate_mode:
            self.setCursor(self._earth_cursor())
        elif self._drag_pos is not None and (
            event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.MiddleButton)
        ):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            return
        elif self._bump_rect().contains(ep) and not self._text_mode and not self._voice_mode:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif not self._text_mode and not self._voice_mode and ep.y() > self.toolbar_h:
            if self.dragging_stroke_idx >= 0 or self._stroke_at(self._screen_to_image(ep.x(), ep.y())) >= 0:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.unsetCursor()
        elif not self._text_mode and not self._voice_mode:
            self.unsetCursor()

        if self._translate_mode or self._voice_mode or self._voice_recording:
            self._idle_timer.stop()
        elif ep.y() > self.toolbar_h:
            self._idle_timer.start(1800)
        else:
            self._idle_timer.stop()

        pt_inner = self._screen_to_image(ep.x(), ep.y())
        if self.dragging_stroke_idx >= 0 and self.dragging_stroke_idx < len(self.strokes):
            delta = pt_inner - self._stroke_drag_start
            _c, _w, pts, _k = _unpack_stroke(self.strokes[self.dragging_stroke_idx])
            pts[:] = [QPointF(o.x() + delta.x(), o.y() + delta.y()) for o in self._stroke_orig_pts]
            self.update()
            return

        if 0 <= self.dragging_text_idx < len(self.texts):
            _pt, text, tcolor, wrap_x = self.texts[self.dragging_text_idx]
            self.texts[self.dragging_text_idx] = (pt_inner - self._drag_offset, text, tcolor, wrap_x)
            self.update()
            return

        if self.current_stroke is not None:
            _c, _w, pts, kind = _unpack_stroke(self.current_stroke)
            if kind == "arrow":
                pts[-1] = pt_inner
            else:
                pts.append(pt_inner)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.dragging_stroke_idx >= 0:
            idx = self.dragging_stroke_idx
            self.dragging_stroke_idx = -1
            if 0 <= idx < len(self.strokes) and self._stroke_orig_pts:
                cur_pts = self.strokes[idx][2]
                moved = len(cur_pts) == len(self._stroke_orig_pts) and any(
                    abs(a.x() - b.x()) > 0.5 or abs(a.y() - b.y()) > 0.5
                    for a, b in zip(cur_pts, self._stroke_orig_pts)
                )
                if moved and self._stroke_before_snapshot is not None:
                    self.undo_history.append(self._stroke_before_snapshot)
                    self.redo_stack.clear()
                    self._update_undo_label()
            self._stroke_orig_pts = []
            self._stroke_before_snapshot = None
            return

        if self._drag_pos is not None:
            self._drag_pos = None
            self.unsetCursor()

        if self.dragging_text_idx >= 0:
            idx = self.dragging_text_idx
            self.dragging_text_idx = -1
            if (
                0 <= idx < len(self.texts)
                and self.texts[idx][0] != self._drag_start_pt
                and self._drag_before_snapshot is not None
            ):
                self.undo_history.append(self._drag_before_snapshot)
                self.redo_stack.clear()
                self._update_undo_label()
            self._drag_before_snapshot = None
            return

        if self.current_stroke is not None:
            _c, _w, pts, kind = _unpack_stroke(self.current_stroke)
            # 过短的误点击箭头不加入列表
            if kind == "arrow" and (len(pts) < 2 or math.hypot(pts[-1].x() - pts[0].x(), pts[-1].y() - pts[0].y()) < 6.0):
                self.current_stroke = None
                self.update()
                return
            self._snapshot()
            self.strokes.append(self.current_stroke)
            self.current_stroke = None
            self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._show_toolbar()
        self._idle_timer.start(1800)
        if self.btn_color.rect().contains(self.btn_color.mapFromGlobal(QCursor.pos())):
            step = 1 if event.angleDelta().y() > 0 else -1
            self._color_idx = (self._color_idx + step) % len(COLOR_LIST)
            self.pen_color = QColor(COLOR_LIST[self._color_idx])
            self._update_color_btn()
            self._apply_color_to_edit(self.pen_color)
            self._recolor_selected_item(self.pen_color)
            event.accept()
            return
        if event.angleDelta().y() > 0:
            self.undo()
        else:
            self.redo()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._voice_mode or self._voice_recording:
                self._cancel_voice()
                return
            if self._translate_mode:
                self._toggle_translate()
                return
            if self._arrow_mode:
                self._toggle_arrow_mode()
                return
            self.close()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._text_edit is None:
            if self.delete_selected():
                return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_Z:
                self.undo()
                return
            if event.key() == Qt.Key.Key_Y:
                self.redo()
                return
            if event.key() == Qt.Key.Key_S:
                self._save_image()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._text_edit is None:
            self.finish()

    def closeEvent(self, event) -> None:
        self._idle_timer.stop()
        self._right_timer.stop()
        self._toast_timer.stop()
        if self.voice_worker is not None:
            self.voice_worker.cancel_event.set()
        if self.voice_thread is not None and self.voice_thread.isRunning():
            self.voice_thread.quit()
            self.voice_thread.wait(1500)
        for w in list(self._trans_workers):
            if w.isRunning():
                w.wait(500)
        super().closeEvent(event)
