"""截图图像向量化处理（numpy 毫秒级：彩色反色保留图层色 + 纯黑白打印二值化）."""

from __future__ import annotations

import numpy as np
from PySide6.QtGui import QImage, QPixmap

INVERT_NONE = 0
INVERT_COLOR = 1  # 彩色反色：黑底变白底，保留红绿青蓝黄等 CAD 图层色彩
INVERT_BW = 2     # 纯黑白二值：打印级白底黑线

INVERT_LABELS = {
    INVERT_NONE: "原图",
    INVERT_COLOR: "彩色反色（白底彩线）",
    INVERT_BW: "纯黑白二值（白底黑线）",
}


def qimage_to_rgba_array(img: QImage) -> np.ndarray:
    """将 QImage 安全转换为独立可写的 (H, W, 4) uint8 RGBA 数组。"""
    conv = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = conv.width(), conv.height()
    bpl = conv.bytesPerLine()
    ptr = conv.bits()
    buf = np.frombuffer(ptr, dtype=np.uint8, count=bpl * h)
    arr = buf.reshape((h, bpl))[:, : w * 4].reshape((h, w, 4)).copy()
    return arr


def rgba_array_to_qimage(arr: np.ndarray, dpr: float = 1.0) -> QImage:
    h, w, _ = arr.shape
    contig = np.ascontiguousarray(arr, dtype=np.uint8)
    img = QImage(contig.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    img.setDevicePixelRatio(dpr)
    return img


def invert_color_array(rgba: np.ndarray) -> np.ndarray:
    """HSL 亮度翻转彩色反色：黑底变白底、保留色相与饱和度，并对亮彩线压暗亮度增强白底可读性。"""
    out = rgba.copy()
    rgb = rgba[..., :3].astype(np.float32) / 255.0

    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    max_c = np.maximum(np.maximum(r, g), b)
    min_c = np.minimum(np.minimum(r, g), b)
    delta = max_c - min_c

    # 计算 Hue (0..6)
    h = np.zeros_like(max_c)
    mask_d = delta > 1e-6
    mask_r = mask_d & (max_c == r)
    mask_g = mask_d & (max_c == g) & (~mask_r)
    mask_b = mask_d & (~mask_r) & (~mask_g)
    h[mask_r] = ((g[mask_r] - b[mask_r]) / delta[mask_r]) % 6.0
    h[mask_g] = ((b[mask_g] - r[mask_g]) / delta[mask_g]) + 2.0
    h[mask_b] = ((r[mask_b] - g[mask_b]) / delta[mask_b]) + 4.0

    # 计算 HSL Lightness 与 Saturation
    lum = 0.5 * (max_c + min_c)
    denom = 1.0 - np.abs(2.0 * lum - 1.0)
    sat = np.zeros_like(lum)
    mask_s = denom > 1e-6
    sat[mask_s] = np.clip(delta[mask_s] / denom[mask_s], 0.0, 1.0)

    # 翻转亮度：黑底 -> 白底，白线 -> 黑线
    new_lum = 1.0 - lum
    # 针对原本黑底上的高饱和彩色线条（黄/青/亮绿等），压低翻转后亮度上限保证在白底上清晰不发虚
    vivid = sat > 0.20
    new_lum = np.where(vivid & (new_lum > 0.45), 0.38 + (new_lum - 0.45) * 0.14, new_lum)
    new_lum = np.clip(new_lum, 0.0, 1.0)

    # HSL -> RGB
    c = (1.0 - np.abs(2.0 * new_lum - 1.0)) * sat
    x = c * (1.0 - np.abs((h % 2.0) - 1.0))
    m = new_lum - 0.5 * c

    nr = np.zeros_like(max_c)
    ng = np.zeros_like(max_c)
    nb = np.zeros_like(max_c)

    s0 = (h >= 0) & (h < 1)
    s1 = (h >= 1) & (h < 2)
    s2 = (h >= 2) & (h < 3)
    s3 = (h >= 3) & (h < 4)
    s4 = (h >= 4) & (h < 5)
    s5 = h >= 5

    nr[s0], ng[s0], nb[s0] = c[s0], x[s0], 0.0
    nr[s1], ng[s1], nb[s1] = x[s1], c[s1], 0.0
    nr[s2], ng[s2], nb[s2] = 0.0, c[s2], x[s2]
    nr[s3], ng[s3], nb[s3] = 0.0, x[s3], c[s3]
    nr[s4], ng[s4], nb[s4] = x[s4], 0.0, c[s4]
    nr[s5], ng[s5], nb[s5] = c[s5], 0.0, x[s5]

    out[..., 0] = np.clip(np.round((nr + m) * 255.0), 0, 255).astype(np.uint8)
    out[..., 1] = np.clip(np.round((ng + m) * 255.0), 0, 255).astype(np.uint8)
    out[..., 2] = np.clip(np.round((nb + m) * 255.0), 0, 255).astype(np.uint8)
    return out


def invert_bw_array(rgba: np.ndarray) -> np.ndarray:
    """纯黑白二值化：用 max(R,G,B) + 感知亮度识别亮线，防止纯蓝/深红 CAD 线被误吞成白色。"""
    out = rgba.copy()
    r = rgba[..., 0].astype(np.float32)
    g = rgba[..., 1].astype(np.float32)
    b = rgba[..., 2].astype(np.float32)
    max_c = np.maximum(np.maximum(r, g), b)
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    is_line = (max_c > 75.0) | (luma > 65.0)
    val = np.where(is_line, 0, 255).astype(np.uint8)
    out[..., 0] = val
    out[..., 1] = val
    out[..., 2] = val
    return out


def apply_invert_mode(pix: QPixmap, mode: int) -> QPixmap:
    if mode == INVERT_NONE or pix.isNull():
        return QPixmap(pix)
    dpr = float(pix.devicePixelRatio() or 1.0)
    arr = qimage_to_rgba_array(pix.toImage())
    if mode == INVERT_COLOR:
        res = invert_color_array(arr)
    elif mode == INVERT_BW:
        res = invert_bw_array(arr)
    else:
        return QPixmap(pix)
    return QPixmap.fromImage(rgba_array_to_qimage(res, dpr=dpr))
