"""全屏冻结选区遮罩（防重入、高 DPI 逻辑坐标精准裁剪）."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from bimdesk.modules.screenshot.capture import grab_virtual, virtual_geometry


class SelectOverlay(QWidget):
    """覆盖虚拟桌面的冻结截图选区窗口。"""

    captured = Signal(QPixmap, QPoint)
    cancelled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        self.setMouseTracking(True)

        self._screen_geo = virtual_geometry()
        self._bg = grab_virtual(self._screen_geo)
        self._origin = QPoint()
        self._rubber = QRect()
        self._dragging = False
        self.setGeometry(self._screen_geo)

    def _crop_frozen(self, rect: QRect) -> QPixmap:
        if self._bg.isNull() or self.width() <= 0 or self.height() <= 0:
            return QPixmap()
        sx = self._bg.width() / float(self.width())
        sy = self._bg.height() / float(self.height())
        r = QRect(
            int(round(rect.x() * sx)),
            int(round(rect.y() * sy)),
            max(1, int(round(rect.width() * sx))),
            max(1, int(round(rect.height() * sy))),
        )
        r = r.intersected(QRect(0, 0, self._bg.width(), self._bg.height()))
        pix = self._bg.copy(r)
        pix.setDevicePixelRatio(self._bg.devicePixelRatio())
        return pix

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            self.close()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._rubber = QRect()
            self._dragging = True
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self._rubber = QRect(self._origin, event.position().toPoint()).normalized()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._dragging:
            return
        self._dragging = False
        if self._rubber.width() < 5 or self._rubber.height() < 5:
            self.cancelled.emit()
            self.close()
            return
        global_pos = self._screen_geo.topLeft() + self._rubber.topLeft()
        pix = self._crop_frozen(self._rubber)
        self.hide()
        if not pix.isNull():
            self.captured.emit(pix, global_pos)
        else:
            self.cancelled.emit()
        self.close()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        if not self._bg.isNull():
            p.drawPixmap(self.rect(), self._bg)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if not self._rubber.isNull():
            if not self._bg.isNull():
                sx = self._bg.width() / float(max(1, self.width()))
                sy = self._bg.height() / float(max(1, self.height()))
                src = QRect(
                    int(round(self._rubber.x() * sx)),
                    int(round(self._rubber.y() * sy)),
                    int(round(self._rubber.width() * sx)),
                    int(round(self._rubber.height() * sy)),
                )
                p.drawPixmap(self._rubber, self._bg, src)
            p.setPen(QPen(QColor(0, 200, 255), 2))
            p.drawRect(self._rubber)
            # 尺寸角标（显示真实像素大小）
            dpr = float(self._bg.devicePixelRatio() or 1.0)
            pw = int(round(self._rubber.width() * dpr))
            ph = int(round(self._rubber.height() * dpr))
            txt = f"{pw} × {ph}"
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(txt) + 12
            th = fm.height() + 6
            tx = self._rubber.x()
            ty = self._rubber.y() - th - 4
            if ty < 4:
                ty = self._rubber.y() + 4
            p.fillRect(QRect(tx, ty, tw, th), QColor(20, 24, 30, 200))
            p.setPen(QColor(255, 255, 255))
            p.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, txt)
        p.end()
