"""护眼黑白对比度调节引擎（硬件 Gamma 查找表，修复返回值忽略、全零还原、多屏热插拔与唤醒丢失）."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication

from bimdesk.core.config import ConfigManager
from bimdesk.core.logger import log

WM_DISPLAYCHANGE = 0x007E
WM_POWERBROADCAST = 0x0218
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMRESUMESUSPEND = 0x0007
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_UNLOCK = 0x0008


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MonitorEnumProc = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM
)

GammaRamp = (wintypes.WORD * 256) * 3


def clamp255(v: float) -> float:
    if v < 0.0:
        return 0.0
    if v > 255.0:
        return 255.0
    return v


def to_u16(v: float) -> int:
    return int(round(clamp255(v) * 257.0))


def make_identity_ramp() -> list[int]:
    """生成标准线性恒等 Gamma 曲线（768 个 uint16，R/G/B 各 256）。"""
    ch = [i * 257 for i in range(256)]
    return ch + ch + ch


def build_ramp(black: float, white_cut: float, warm: float, gamma: float) -> list[int]:
    """根据黑场抬升/白场压制/暖色比例/中间调构建 768 长度 Gamma LUT。

    完全延续原版 `黑白对比度调节.exe` 曲线公式：
    - black: 0..40
    - white_cut: 0..40
    - warm: 0.0..1.0
    - gamma: 0.80..1.40（内部保护 >= 0.20）
    """
    if gamma < 0.20:
        gamma = 0.20

    b_r = clamp255(black * (1.0 + 0.30 * warm))
    b_g = clamp255(black)
    b_b = clamp255(black * (1.0 - 0.30 * warm))

    w_r = clamp255(255.0 - white_cut * (1.0 - 0.35 * warm))
    w_g = clamp255(255.0 - white_cut)
    w_b = clamp255(255.0 - white_cut * (1.0 + 0.35 * warm))

    r_ch: list[int] = []
    g_ch: list[int] = []
    b_ch: list[int] = []
    inv_g = 1.0 / gamma
    for i in range(256):
        t = (i / 255.0) ** inv_g
        r_ch.append(to_u16(b_r + (w_r - b_r) * t))
        g_ch.append(to_u16(b_g + (w_g - b_g) * t))
        b_ch.append(to_u16(b_b + (w_b - b_b) * t))
    return r_ch + g_ch + b_ch


def _to_ctypes_ramp(values: list[int]) -> GammaRamp:
    buf = GammaRamp()
    for i in range(256):
        buf[0][i] = values[i]
        buf[1][i] = values[256 + i]
        buf[2][i] = values[512 + i]
    return buf


def _is_valid_ramp(values: list[int]) -> bool:
    if len(values) != 768:
        return False
    # 全零或极低最大值都视为异常曲线，禁止作为还原基准
    if max(values) < 8192:
        return False
    return True


def enum_display_devices() -> list[str]:
    u32 = ctypes.windll.user32
    found: list[str] = []

    def _cb(hmon, hdc, rect_ptr, data):
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            name = mi.szDevice
            if name and name not in found:
                found.append(name)
        return True

    cb = _MonitorEnumProc(_cb)
    try:
        u32.EnumDisplayMonitors(None, None, cb, 0)
    except Exception as exc:
        log(f"枚举显示器失败: {exc}")
    if not found:
        found.append("")
    return found


def _open_dc(device: str):
    if not device:
        return ctypes.windll.user32.GetDC(None)
    return ctypes.windll.gdi32.CreateDCW(None, device, None, None)


def _close_dc(device: str, hdc) -> None:
    if not hdc:
        return
    if not device:
        ctypes.windll.user32.ReleaseDC(None, hdc)
    else:
        ctypes.windll.gdi32.DeleteDC(hdc)


def read_gamma_ramp(device: str) -> list[int] | None:
    """读取显示器当前 Gamma LUT；失败或返回全零时返回 None。"""
    hdc = _open_dc(device)
    if not hdc:
        return None
    try:
        buf = GammaRamp()
        ok = bool(ctypes.windll.gdi32.GetDeviceGammaRamp(hdc, ctypes.byref(buf)))
        if not ok:
            return None
        vals = [int(buf[0][i]) for i in range(256)]
        vals += [int(buf[1][i]) for i in range(256)]
        vals += [int(buf[2][i]) for i in range(256)]
        if not _is_valid_ramp(vals):
            return None
        return vals
    finally:
        _close_dc(device, hdc)


def write_gamma_ramp(device: str, values: list[int]) -> bool:
    """写入显示器 Gamma LUT，如实返回操作系统是否接受。"""
    if len(values) != 768:
        return False
    hdc = _open_dc(device)
    if not hdc:
        return False
    try:
        buf = _to_ctypes_ramp(values)
        return bool(ctypes.windll.gdi32.SetDeviceGammaRamp(hdc, ctypes.byref(buf)))
    finally:
        _close_dc(device, hdc)


@dataclass
class ApplyResult:
    total: int
    succeeded: int
    failed_devices: list[str] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return self.total > 0 and self.succeeded == self.total

    @property
    def any_failed(self) -> bool:
        return len(self.failed_devices) > 0


class _DisplayEventFilter(QAbstractNativeEventFilter):
    def __init__(self, controller: ContrastController) -> None:
        super().__init__()
        self._ctrl = controller

    def nativeEventFilter(self, event_type, message):
        if event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_DISPLAYCHANGE:
                    self._ctrl.schedule_reapply("display_change")
                elif msg.message == WM_POWERBROADCAST and msg.wParam in (
                    PBT_APMRESUMEAUTOMATIC,
                    PBT_APMRESUMESUSPEND,
                ):
                    self._ctrl.schedule_reapply("power_resume")
                elif msg.message == WM_WTSSESSION_CHANGE and msg.wParam == WTS_SESSION_UNLOCK:
                    self._ctrl.schedule_reapply("session_unlock")
            except Exception:
                pass
        return False, 0


class ContrastController(QObject):
    """护眼对比度控制器，支持多屏热插拔、唤醒自动恢复和失败诊断。"""

    state_changed = Signal(bool, str)  # (applied, status_text)

    def __init__(self, config: ConfigManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = config
        self._devices: list[str] = []
        self._origins: dict[str, list[int]] = {}
        self._applied: bool = False
        self._last_result: ApplyResult = ApplyResult(0, 0)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._flush_save)
        self._reapply_timer = QTimer(self)
        self._reapply_timer.setSingleShot(True)
        self._reapply_timer.setInterval(800)
        self._reapply_timer.timeout.connect(self._handle_env_change)
        self._native_filter = _DisplayEventFilter(self)

        self.refresh_devices(capture_origins=True)

        app = QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(lambda _s: self.schedule_reapply("screen_added"))
            app.screenRemoved.connect(lambda _s: self.schedule_reapply("screen_removed"))

    def install_filter(self, app) -> None:
        app.installNativeEventFilter(self._native_filter)

    @property
    def applied(self) -> bool:
        return self._applied

    @property
    def devices(self) -> list[str]:
        return list(self._devices)

    @property
    def last_result(self) -> ApplyResult:
        return self._last_result

    def params(self) -> tuple[int, int, int, int]:
        c = self._cfg.section("contrast")
        return (
            int(c.get("black_lift", 22)),
            int(c.get("white_cut", 14)),
            int(c.get("warmth", 60)),
            int(c.get("gamma", 112)),
        )

    def refresh_devices(self, capture_origins: bool = True) -> list[str]:
        devs = enum_display_devices()
        self._devices = devs
        if capture_origins:
            for d in devs:
                if d not in self._origins:
                    origin = read_gamma_ramp(d)
                    if origin is None:
                        log(f"读取显示器 {d or 'PRIMARY'} 原始 Gamma 失败，使用标准线性曲线作为还原基准")
                        origin = make_identity_ramp()
                    self._origins[d] = origin
        return list(devs)

    def schedule_reapply(self, reason: str) -> None:
        log(f"检测到显示/电源变化 ({reason})，将刷新设备并在需要时重应用舒适档")
        self._reapply_timer.start()

    def _handle_env_change(self) -> None:
        self.refresh_devices(capture_origins=True)
        if self._applied:
            self.apply(save=False)

    def _format_status(self, prefix: str, res: ApplyResult) -> str:
        n = len(self._devices)
        if res.any_failed:
            names = "、".join(d or "主屏" for d in res.failed_devices)
            return (
                f"{prefix}（部分失败：成功 {res.succeeded}/{res.total}，"
                f"被系统/驱动拒绝：{names}，若开启了 HDR 或自动颜色管理请关闭后重试）"
            )
        return f"{prefix}　·　显示器 {n} 台"

    def set_params(
        self,
        black_lift: int,
        white_cut: int,
        warmth: int,
        gamma: int,
        apply_if_active: bool = True,
    ) -> None:
        c = self._cfg.section("contrast")
        c["black_lift"] = max(0, min(40, int(black_lift)))
        c["white_cut"] = max(0, min(40, int(white_cut)))
        c["warmth"] = max(0, min(100, int(warmth)))
        c["gamma"] = max(80, min(140, int(gamma)))
        self._save_timer.start()
        if apply_if_active and self._applied:
            self.apply(save=False)

    def _flush_save(self) -> None:
        self._cfg.save(emit_section="contrast")

    def apply(self, save: bool = True) -> ApplyResult:
        self.refresh_devices(capture_origins=True)
        black, white_cut, warmth, gamma = self.params()
        ramp = build_ramp(float(black), float(white_cut), warmth / 100.0, gamma / 100.0)
        ok_count = 0
        failed: list[str] = []
        for d in self._devices:
            if write_gamma_ramp(d, ramp):
                ok_count += 1
            else:
                failed.append(d)
        res = ApplyResult(total=len(self._devices), succeeded=ok_count, failed_devices=failed)
        self._last_result = res
        self._applied = ok_count > 0
        if save:
            self._save_timer.stop()
            self._cfg.save(emit_section="contrast")
        if ok_count == 0 and self._devices:
            msg = self._format_status("舒适档应用失败", res)
        elif failed:
            msg = self._format_status("已应用舒适档", res)
        else:
            msg = self._format_status("已应用舒适档", res)
        self.state_changed.emit(self._applied, msg)
        return res

    def restore(self) -> ApplyResult:
        self.refresh_devices(capture_origins=False)
        ok_count = 0
        failed: list[str] = []
        for d in self._devices:
            ramp = self._origins.get(d) or make_identity_ramp()
            if write_gamma_ramp(d, ramp):
                ok_count += 1
            else:
                failed.append(d)
        res = ApplyResult(total=len(self._devices), succeeded=ok_count, failed_devices=failed)
        self._last_result = res
        self._applied = False
        msg = self._format_status("已还原精确色彩", res)
        self.state_changed.emit(self._applied, msg)
        return res

    def toggle(self) -> bool:
        if self._applied:
            self.restore()
        else:
            self.apply()
        return self._applied

    def shutdown(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._cfg.save(emit_section=None)
        if self._reapply_timer.isActive():
            self._reapply_timer.stop()
        if self._cfg.get_nested("contrast", "restore_on_exit", default=True) and self._applied:
            self.restore()
