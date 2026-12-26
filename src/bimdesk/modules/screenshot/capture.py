"""多屏截图与黑块窗口补漏（修复混合 DPI 下坐标错位与高分屏窗口放大问题）."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap

from bimdesk.core.logger import log

PW_RENDERFULLCONTENT = 2

_SKIP_CLASSES = (
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "TaskListThumbnailWnd",
    "ForegroundStaging",
    "InputSiteWindowClass",
    "Windows.UI.Core.CoreWindow",
    "MsgrIMEWindowClass",
    "IME",
)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def virtual_geometry() -> QRect:
    rect = QRect()
    for s in QGuiApplication.screens():
        rect = rect.united(s.geometry())
    if rect.isNull() or rect.width() <= 0 or rect.height() <= 0:
        primary = QGuiApplication.primaryScreen()
        if primary is not None:
            return primary.geometry()
    return rect


def black_ratio(pix: QPixmap, step: int = 16) -> float:
    if pix.isNull():
        return 1.0
    try:
        img = pix.toImage()
        w, h = img.width(), img.height()
        n = 0
        dark = 0
        for y in range(0, h, step):
            for x in range(0, w, step):
                c = img.pixelColor(x, y)
                n += 1
                if c.red() < 24 and c.green() < 24 and c.blue() < 24:
                    dark += 1
        return dark / float(n) if n else 1.0
    except Exception:
        return 0.0


def _screen_dpr_for_phys_rect(r: wintypes.RECT) -> float:
    """估算 Win32 物理窗口矩形所在屏幕的 DPR。"""
    cx = (r.left + r.right) // 2
    cy = (r.top + r.bottom) // 2
    try:
        for s in QGuiApplication.screens():
            g = s.geometry()
            dpr = float(s.devicePixelRatio() or 1.0)
            # 若物理坐标大致落在当前屏的物理范围内则返回其 DPR
            if g.x() <= cx <= g.x() + int(g.width() * dpr) and g.y() <= cy <= g.y() + int(g.height() * dpr):
                return dpr
    except Exception:
        pass
    p = QGuiApplication.primaryScreen()
    return float(p.devicePixelRatio() or 1.0) if p else 1.0


def _window_to_image(u32, g32, hwnd: int, w: int, h: int) -> QImage | None:
    if w <= 0 or h <= 0 or w > 8000 or h > 8000:
        return None
    hdc = u32.GetDC(0)
    mdc = g32.CreateCompatibleDC(hdc)
    bmp = g32.CreateCompatibleBitmap(hdc, w, h)
    old = g32.SelectObject(mdc, bmp)
    try:
        for flag in (PW_RENDERFULLCONTENT, 0):
            try:
                ok = u32.PrintWindow(hwnd, mdc, flag)
            except Exception:
                ok = 0
            if not ok:
                continue
            buf = ctypes.create_string_buffer(w * h * 4)
            bi = _BITMAPINFO()
            bi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bi.bmiHeader.biWidth = w
            bi.bmiHeader.biHeight = -h
            bi.bmiHeader.biPlanes = 1
            bi.bmiHeader.biBitCount = 32
            bi.bmiHeader.biCompression = 0
            if not g32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0):
                continue
            qimg = QImage(buf.raw, w, h, w * 4, QImage.Format.Format_RGB32)
            if qimg.isNull():
                continue
            # 过滤几乎全黑的无效 PrintWindow 输出
            n = 0
            dark = 0
            for yy in range(0, h, 24):
                for xx in range(0, w, 24):
                    px = qimg.pixel(xx, yy)
                    n += 1
                    if (px & 0xFFFFFF) < 0x181818:
                        dark += 1
            if n and dark / float(n) > 0.98:
                continue
            return qimg.copy()
        return None
    finally:
        try:
            g32.SelectObject(mdc, old)
            g32.DeleteObject(bmp)
            g32.DeleteDC(mdc)
            u32.ReleaseDC(0, hdc)
        except Exception:
            pass


def grab_virtual(geo: QRect) -> QPixmap:
    """抓取虚拟桌面，保持逻辑尺寸与最大 DPR 一致。"""
    screens = QGuiApplication.screens()
    dpr = max((float(s.devicePixelRatio() or 1.0) for s in screens), default=1.0)
    out = QPixmap(int(round(geo.width() * dpr)), int(round(geo.height() * dpr)))
    out.fill(QColor(0, 0, 0))
    out.setDevicePixelRatio(dpr)

    p = QPainter(out)
    for s in screens:
        try:
            shot = s.grabWindow(0)
        except Exception:
            continue
        if shot.isNull():
            continue
        r = s.geometry().translated(-geo.topLeft())
        p.drawPixmap(QRect(r.x(), r.y(), r.width(), r.height()), shot)
    p.end()

    if not out.isNull() and black_ratio(out) > 0.92:
        log(f"抓屏疑似过黑 ({black_ratio(out)*100:.0f}%)，尝试逐窗口 PrintWindow 兜底")
        fb = capture_by_windows(geo, dpr)
        if not fb.isNull():
            return fb

    return patch_black_windows(out, geo)


def capture_by_windows(geo: QRect, dpr: float = 1.0) -> QPixmap:
    try:
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        w = int(round(geo.width() * dpr))
        h = int(round(geo.height() * dpr))
        out = QPixmap(w, h)
        out.fill(QColor(0, 0, 0))
        out.setDevicePixelRatio(dpr)

        def _cls(hwnd: int) -> str:
            buf = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(hwnd, buf, 256)
            return buf.value

        hwnds: list[int] = []
        hwnd = u32.GetTopWindow(0)
        guard = 0
        while hwnd and guard < 400:
            guard += 1
            hwnds.append(hwnd)
            hwnd = u32.GetWindow(hwnd, 2)

        mypid = os.getpid()
        for hwnd in reversed(hwnds):
            if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
                continue
            pid = wintypes.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == mypid or _cls(hwnd) in ("Progman", "WorkerW"):
                continue
            r = wintypes.RECT()
            if not u32.GetWindowRect(hwnd, ctypes.byref(r)):
                continue
            ww = r.right - r.left
            wh = r.bottom - r.top
            if ww < 40 or wh < 40:
                continue
            img = _window_to_image(u32, g32, hwnd, ww, wh)
            if img is None:
                continue
            win_dpr = _screen_dpr_for_phys_rect(r)
            lx = (r.left / win_dpr) - geo.x()
            ly = (r.top / win_dpr) - geo.y()
            lw = ww / win_dpr
            lh = wh / win_dpr
            p = QPainter(out)
            p.drawImage(QRect(int(lx), int(ly), int(lw), int(lh)), img)
            p.end()
        return out
    except Exception as exc:
        log(f"逐窗口抓屏兜底失败: {exc}")
        return QPixmap()


def patch_black_windows(pix: QPixmap, geo: QRect) -> QPixmap:
    """将硬件加速导致抓屏成纯黑块的窗口区域用 PrintWindow 重画补漏（严格换算逻辑坐标）。"""
    if pix.isNull():
        return pix
    try:
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        dpr = float(pix.devicePixelRatio() or 1.0)
        img = pix.toImage()
        pw, ph = img.width(), img.height()
        mypid = os.getpid()
        cands: list[tuple[int, int, int, int, int, QRect]] = []

        def _cls(hwnd: int) -> str:
            buf = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(hwnd, buf, 256)
            return buf.value

        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lp):
            try:
                if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
                    return True
                if _cls(hwnd) in _SKIP_CLASSES:
                    return True
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == mypid:
                    return True
                r = wintypes.RECT()
                if not u32.GetWindowRect(hwnd, ctypes.byref(r)):
                    return True
                ww = r.right - r.left
                wh = r.bottom - r.top
                if ww < 200 or wh < 150:
                    return True
                win_dpr = _screen_dpr_for_phys_rect(r)
                # 统一转换到虚拟桌面逻辑坐标，再映射到画布像素
                log_x = (r.left / win_dpr) - geo.x()
                log_y = (r.top / win_dpr) - geo.y()
                log_w = ww / win_dpr
                log_h = wh / win_dpr
                px0 = max(0, int(round(log_x * dpr)))
                py0 = max(0, int(round(log_y * dpr)))
                px1 = min(pw, int(round((log_x + log_w) * dpr)))
                py1 = min(ph, int(round((log_y + log_h) * dpr)))
                if px1 - px0 < 200 or py1 - py0 < 150:
                    return True
                n = 0
                dark = 0
                for yy in range(py0, py1, 24):
                    for xx in range(px0, px1, 24):
                        c = img.pixelColor(xx, yy)
                        n += 1
                        if c.red() < 24 and c.green() < 24 and c.blue() < 24:
                            dark += 1
                if n and dark / float(n) > 0.90:
                    cands.append(
                        (int(hwnd), ww, wh, int(round(log_x)), int(round(log_y)),
                         QRect(int(round(log_x)), int(round(log_y)), int(round(log_w)), int(round(log_h))))
                    )
            except Exception:
                pass
            return True

        u32.EnumWindows(enum_proc(_cb), 0)
        if not cands:
            return pix

        patched = 0
        for hwnd, ww, wh, _lx, _ly, log_rect in cands:
            win_img = _window_to_image(u32, g32, hwnd, ww, wh)
            if win_img is None:
                continue
            p = QPainter(pix)
            p.drawImage(log_rect, win_img)
            p.end()
            patched += 1
        if patched:
            log(f"抓屏补漏：已用 PrintWindow 重画 {patched} 个黑块窗口")
        return pix
    except Exception as exc:
        log(f"抓屏补漏异常: {exc}")
        return pix
