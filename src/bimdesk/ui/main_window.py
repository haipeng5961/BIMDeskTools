"""统一主控制面板（强制浅色高对比可读排版 + 动态表单 + 通俗中文引导）."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from bimdesk import APP_NAME, APP_VERSION
from bimdesk.core.autostart import is_autostart_enabled, set_autostart
from bimdesk.core.config import ConfigManager
from bimdesk.core.hotkey import HotkeyManager
from bimdesk.core.icons import app_icon
from bimdesk.core.logger import app_dir, get_log_path, log
from bimdesk.core.updater import (
    RELEASES_PAGE_URL,
    UpdateCheckWorker,
    UpdateDownloadWorker,
    launch_self_replace,
)
from bimdesk.modules.contrast import ContrastController
from bimdesk.modules.dialog_sync import DialogSyncController
from bimdesk.modules.screenshot.voice import (
    VOICE_PRESETS,
    VoiceTestWorker,
    resolve_openai_voice_cfg,
)
from bimdesk.ui.hotkey_edit import HotkeyCaptureDialog

_APP_STYLE = """
QMainWindow, QWidget#root {
    background: #F5F6F8;
    color: #1F2937;
    font-family: "Microsoft YaHei UI", "Microsoft YaHei";
    font-size: 13px;
}
QWidget#tabPage {
    background: #FFFFFF;
}
QWidget, QLabel, QCheckBox, QGroupBox {
    color: #1F2937;
}
QScrollArea, QScrollArea > QWidget > QWidget {
    background: transparent;
    border: none;
}
QTabWidget::pane {
    border: 1px solid #DDE1E7;
    border-radius: 8px;
    background: #FFFFFF;
    top: -1px;
}
QTabBar::tab {
    padding: 9px 22px;
    margin-right: 4px;
    border: 1px solid transparent;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    color: #4B5563;
    background: #E8ECF1;
    font-size: 13px;
}
QTabBar::tab:hover {
    color: #1F2937;
    background: #F0F3F7;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    color: #111827;
    font-weight: bold;
    border-color: #DDE1E7;
    border-bottom-color: #FFFFFF;
}
QGroupBox {
    font-weight: bold;
    color: #1F2937;
    background: #FFFFFF;
    border: 1px solid #E2E6EC;
    border-radius: 8px;
    margin-top: 8px;
    padding: 10px 12px 10px 12px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #1F2937;
    background: #FFFFFF;
}
QPushButton {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 6px 14px;
    min-height: 20px;
    color: #1F2937;
    font-size: 13px;
}
QPushButton:hover { background: #F8FAFC; border-color: #94A3B8; }
QPushButton:pressed { background: #EEF2F6; }
QPushButton#primary {
    background: #A97650;
    border: 1px solid #A97650;
    color: #FFFFFF;
    font-weight: bold;
}
QPushButton#primary:hover { background: #BA845C; border-color: #BA845C; }
QPushButton#primary:pressed { background: #966745; border-color: #966745; }
QPushButton#chip {
    background: #F3F4F6;
    border: 1px solid #D1D5DB;
    border-radius: 5px;
    padding: 3px 9px;
    min-height: 16px;
    color: #374151;
    font-size: 12px;
}
QPushButton#chip:hover { background: #EFE6DE; border-color: #A97650; color: #1F2937; }
QPushButton#chip:pressed { background: #E5D5C7; }
QPushButton:disabled {
    background: #F3F4F6;
    color: #9CA3AF;
    border-color: #E5E7EB;
}
QLineEdit, QComboBox, QSpinBox {
    color: #1F2937;
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 3px 10px;
    min-height: 24px;
    font-size: 13px;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1px solid #A97650;
    background: #FFFFFF;
}
QLineEdit:read-only {
    background: #F8FAFC;
    color: #374151;
}
QComboBox QAbstractItemView {
    color: #1F2937;
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    selection-background-color: #EFE6DE;
    selection-color: #111827;
    outline: 0;
}
QCheckBox {
    color: #1F2937;
    spacing: 7px;
}
QSlider::groove:horizontal {
    height: 5px;
    background: #E2E6EC;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #A97650;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    width: 16px;
    height: 16px;
    margin: -6px 0;
    background: #FFFFFF;
    border: 2px solid #A97650;
    border-radius: 8px;
}
"""


def _wrap_in_scroll(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


def _status_badge(configured: bool) -> QLabel:
    lbl = QLabel("已配置" if configured else "未配置")
    if configured:
        lbl.setStyleSheet(
            "color: #065F46; background: #D1FAE5; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px; font-weight: bold;"
        )
    else:
        lbl.setStyleSheet(
            "color: #4B5563; background: #E5E7EB; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px;"
        )
    return lbl


def _set_badge(lbl: QLabel, configured: bool) -> None:
    lbl.setText("已配置" if configured else "未配置")
    if configured:
        lbl.setStyleSheet(
            "color: #065F46; background: #D1FAE5; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px; font-weight: bold;"
        )
    else:
        lbl.setStyleSheet(
            "color: #4B5563; background: #E5E7EB; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px;"
        )


class CadPreviewPanel(QWidget):
    """模拟黑底白/彩 CAD 图纸套用护眼滤镜后的即时观感预览区。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(104)
        self._black = 22
        self._white_cut = 14
        self._warm = 60
        self._gamma = 112

    def set_params(self, black: int, white_cut: int, warm: int, gamma: int) -> None:
        self._black = black
        self._white_cut = white_cut
        self._warm = warm
        self._gamma = gamma
        self.update()

    def _map_rgb(self, r: int, g: int, b: int) -> QColor:
        warm = self._warm / 100.0
        gam = max(0.2, self._gamma / 100.0)
        inv = 1.0 / gam
        b_r = self._black * (1.0 + 0.30 * warm)
        b_g = self._black
        b_b = self._black * (1.0 - 0.30 * warm)
        w_r = 255.0 - self._white_cut * (1.0 - 0.35 * warm)
        w_g = 255.0 - self._white_cut
        w_b = 255.0 - self._white_cut * (1.0 + 0.35 * warm)

        def _c(v: float) -> int:
            return int(max(0, min(255, round(v))))

        return QColor(
            _c(b_r + (w_r - b_r) * ((r / 255.0) ** inv)),
            _c(b_g + (w_g - b_g) * ((g / 255.0) ** inv)),
            _c(b_b + (w_b - b_b) * ((b / 255.0) ** inv)),
        )

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = self._map_rgb(10, 10, 10)
        line_w = self._map_rgb(235, 235, 235)
        line_dim = self._map_rgb(130, 130, 130)
        line_cyan = self._map_rgb(80, 210, 220)
        line_red = self._map_rgb(235, 90, 90)
        line_yel = self._map_rgb(235, 210, 80)

        path = QPainterPath()
        path.addRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        p.fillPath(path, bg)
        p.setClipPath(path)

        p.setPen(QPen(line_dim, 0.7, Qt.PenStyle.DotLine))
        for x in range(32, self.width(), 44):
            p.drawLine(x, 0, x, self.height())
        for y in range(20, self.height(), 32):
            p.drawLine(0, y, self.width(), y)

        p.setPen(QPen(line_red, 1.0, Qt.PenStyle.DashDotLine))
        p.drawLine(24, 54, self.width() - 24, 54)
        p.drawLine(140, 12, 140, self.height() - 12)

        p.setPen(QPen(line_w, 2.0))
        p.drawRect(56, 24, 168, 56)
        p.drawLine(140, 24, 140, 80)

        p.setPen(QPen(line_cyan, 1.5))
        p.drawArc(224, 28, 48, 48, 90 * 16, 90 * 16)
        p.drawLine(248, 52, 248, 28)

        p.setPen(QPen(line_yel, 1.2))
        p.setFont(QFont("Consolas", 9))
        p.drawText(66, 44, "3600 × 6000")
        p.drawText(304, 44, "CAD / BIM 护眼效果预览")
        p.setPen(QPen(line_w, 1.0))
        p.setFont(QFont("Microsoft YaHei", 9))
        p.drawText(304, 68, "黑底抬升为柔和深灰 · 白线去刺眼")
        p.end()


class MainWindow(QMainWindow):
    """三合一主控制面板。"""

    def __init__(
        self,
        config: ConfigManager,
        contrast: ContrastController,
        dialog_sync: DialogSyncController,
        hotkeys: HotkeyManager,
        on_trigger_screenshot,
        on_request_exit,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = config
        self._contrast = contrast
        self._dsync = dialog_sync
        self._hotkeys = hotkeys
        self._on_trigger_screenshot = on_trigger_screenshot
        self._on_request_exit = on_request_exit
        self._exiting = False
        self._voice_test_worker: VoiceTestWorker | None = None
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_dl_worker: UpdateDownloadWorker | None = None
        self._latest_update_info: dict | None = None

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(720, 700)
        self.resize(760, 860)
        self.setStyleSheet(_APP_STYLE)

        self._build_ui()
        self._bind_signals()
        self._refresh_hotkey_labels()
        self._sync_contrast_ui_from_cfg()
        self._sync_screenshot_ui_from_cfg()
        self._sync_dialog_ui_from_cfg()
        self._chk_autostart.setChecked(is_autostart_enabled())

        # 截图标注密钥 500ms 防抖自动保存（粘贴即生效，免去漏点保存按钮）
        self._sc_autosave_timer = QTimer(self)
        self._sc_autosave_timer.setSingleShot(True)
        self._sc_autosave_timer.setInterval(500)
        self._sc_autosave_timer.timeout.connect(self._autosave_screenshot_cfg)
        for ed in (
            self._ed_openai_url,
            self._ed_openai_model,
            self._ed_openai_key,
            self._ed_bd_appid,
            self._ed_bd_ak,
            self._ed_bd_sk,
            self._ed_tr_appid,
            self._ed_tr_sec,
            self._ed_save_dir,
        ):
            ed.textChanged.connect(self._schedule_sc_autosave)
        self._cmb_voice.currentIndexChanged.connect(self._schedule_sc_autosave)
        self._cmb_openai_proto.currentIndexChanged.connect(self._schedule_sc_autosave)
        # 启动后静默检查一次 GitHub 新版本（无更新或不联网时绝不弹窗打扰）
        QTimer.singleShot(4500, lambda: self._check_for_updates(silent=True))

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("root")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(18, 14, 18, 14)
        main_lay.setSpacing(12)

        # 顶部标题区
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        lbl_t = QLabel(APP_NAME)
        lbl_t.setStyleSheet("font-size: 18px; font-weight: bold; color: #111827;")
        lbl_sub = QLabel("护眼对比度调节 · 截图标注（语音 / 翻译 / CAD 反色） · 弹窗目录自动跟随")
        lbl_sub.setStyleSheet("color: #4B5563; font-size: 12px;")
        title_box.addWidget(lbl_t)
        title_box.addWidget(lbl_sub)
        hdr.addLayout(title_box, 1)
        self._btn_ver = QPushButton(f"v{APP_VERSION} 绿色便携版")
        self._btn_ver.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ver.setToolTip("点击检查 GitHub 新版本")
        self._btn_ver.setStyleSheet(
            "QPushButton { color: #374151; background: #E5E7EB; padding: 4px 10px; "
            "border: none; border-radius: 10px; font-size: 11px; font-weight: 500; }"
            "QPushButton:hover { background: #D1D5DB; }"
        )
        self._btn_ver.clicked.connect(lambda: self._check_for_updates(silent=False))
        hdr.addWidget(self._btn_ver, 0, Qt.AlignmentFlag.AlignTop)
        main_lay.addLayout(hdr)

        # 三个核心标签页（每个都包在无边框滚动区，任意 DPI 缩放都不裁切）
        self._tabs = QTabWidget()
        self._tabs.addTab(_wrap_in_scroll(self._build_contrast_tab()), "护眼对比度")
        self._tabs.addTab(_wrap_in_scroll(self._build_screenshot_tab()), "截图标注")
        self._tabs.addTab(_wrap_in_scroll(self._build_dialog_tab()), "目录跟随")
        main_lay.addWidget(self._tabs, 1)

        # 底部通用操作栏
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._chk_autostart = QCheckBox("开机自动启动（静默进托盘）")
        self._chk_autostart.clicked.connect(self._on_toggle_autostart)
        foot.addWidget(self._chk_autostart)
        foot.addStretch(1)

        self._btn_check_update = QPushButton("检查更新")
        self._btn_check_update.setToolTip("从 GitHub Releases 检查并一键更新（保留本地 config.json）")
        self._btn_check_update.clicked.connect(lambda: self._check_for_updates(silent=False))
        foot.addWidget(self._btn_check_update)

        btn_export = QPushButton("导出同事分享包")
        btn_export.setToolTip("自动清空所有个人 API 密钥，生成可直接发给同事的 ZIP")
        btn_export.clicked.connect(self._on_export_share_package)
        foot.addWidget(btn_export)

        btn_log = QPushButton("查看日志")
        btn_log.clicked.connect(self._on_open_log)
        foot.addWidget(btn_log)

        btn_hide = QPushButton("收进托盘")
        btn_hide.clicked.connect(self.hide)
        foot.addWidget(btn_hide)
        main_lay.addLayout(foot)

    # ---------- 标签 1：护眼对比度 ----------
    def _build_contrast_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("tabPage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)

        self._preview = CadPreviewPanel()
        lay.addWidget(self._preview)

        def make_slider_row(label: str, lo: int, hi: int, val: int, fmt):
            row = QHBoxLayout()
            row.setSpacing(12)
            cap = QLabel(label)
            cap.setFixedWidth(74)
            cap.setStyleSheet("color: #1F2937; font-weight: bold;")
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(val)
            val_lbl = QLabel(fmt(val))
            val_lbl.setFixedWidth(54)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setStyleSheet("font-family: Consolas; color: #111827; font-weight: bold;")
            row.addWidget(cap)
            row.addWidget(sl, 1)
            row.addWidget(val_lbl)
            lay.addLayout(row)
            return sl, val_lbl

        self._sl_lo, self._lbl_lo = make_slider_row("黑场抬升", 0, 40, 22, str)
        self._sl_hi, self._lbl_hi = make_slider_row("白场压制", 0, 40, 14, str)
        self._sl_warm, self._lbl_warm = make_slider_row("暖色强度", 0, 100, 60, lambda v: f"{v}%")
        self._sl_gam, self._lbl_gam = make_slider_row("中间调", 80, 140, 112, lambda v: f"{v/100:.2f}")

        for sl in (self._sl_lo, self._sl_hi, self._sl_warm, self._sl_gam):
            sl.valueChanged.connect(self._on_contrast_slider_changed)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btn_apply = QPushButton("应用舒适档")
        btn_apply.setObjectName("primary")
        btn_apply.clicked.connect(lambda: self._contrast.apply(save=True))
        btn_restore = QPushButton("还原精确档")
        btn_restore.clicked.connect(self._contrast.restore)
        self._btn_hk_contrast = QPushButton("切换热键: Ctrl+Alt+G")
        self._btn_hk_contrast.clicked.connect(
            lambda: self._edit_hotkey("contrast_toggle", "护眼舒适档切换")
        )
        btns.addWidget(btn_apply)
        btns.addWidget(btn_restore)
        btns.addStretch(1)
        btns.addWidget(self._btn_hk_contrast)
        lay.addLayout(btns)

        opts = QHBoxLayout()
        self._chk_c_start = QCheckBox("启动时自动应用舒适档")
        self._chk_c_exit = QCheckBox("退出时自动还原精确色彩")
        self._chk_c_start.toggled.connect(
            lambda v: self._cfg.set_nested(bool(v), "contrast", "apply_on_start")
        )
        self._chk_c_exit.toggled.connect(
            lambda v: self._cfg.set_nested(bool(v), "contrast", "restore_on_exit")
        )
        opts.addWidget(self._chk_c_start)
        opts.addWidget(self._chk_c_exit)
        opts.addStretch(1)
        lay.addLayout(opts)

        self._lbl_contrast_status = QLabel("就绪")
        self._lbl_contrast_status.setWordWrap(True)
        self._lbl_contrast_status.setStyleSheet(
            "background: #F3F4F6; border: 1px solid #E5E7EB; border-radius: 6px; "
            "padding: 9px 12px; color: #374151; font-size: 12px;"
        )
        lay.addWidget(self._lbl_contrast_status)
        lay.addStretch(1)
        return w

    # ---------- 标签 2：截图标注 ----------
    def _build_screenshot_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("tabPage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(7)

        top_bar = QHBoxLayout()
        self._btn_hk_shot = QPushButton("截图热键: Alt+A")
        self._btn_hk_shot.clicked.connect(
            lambda: self._edit_hotkey("screenshot", "开始截图")
        )
        btn_import_old = QPushButton("导入旧版 config.json")
        btn_import_old.setToolTip("一键导入旧版「简洁截图」的 config.json，自动匹配语音与翻译密钥")
        btn_import_old.clicked.connect(self._on_import_legacy_cfg)
        btn_shot_now = QPushButton("立即截图")
        btn_shot_now.setObjectName("primary")
        btn_shot_now.clicked.connect(self._on_trigger_screenshot)
        top_bar.addWidget(self._btn_hk_shot)
        top_bar.addStretch(1)
        top_bar.addWidget(btn_import_old)
        top_bar.addWidget(btn_shot_now)
        lay.addLayout(top_bar)

        # 语音设置分组（按所选引擎动态显示对应字段，清爽明了）
        grp_voice = QGroupBox("语音识别（选填，不填不影响画线/文字/反色截图）")
        gv_lay = QVBoxLayout(grp_voice)
        gv_lay.setSpacing(6)

        head_v = QHBoxLayout()
        lbl_eng = QLabel("语音引擎：")
        lbl_eng.setFixedWidth(100)
        lbl_eng.setStyleSheet("color: #1F2937;")
        self._cmb_voice = QComboBox()
        self._cmb_voice.addItem("通用大模型 API（推荐，支持任意中转）", "openai")
        self._cmb_voice.addItem("百度语音识别（传统兼容）", "baidu")
        self._cmb_voice.currentIndexChanged.connect(self._on_voice_engine_changed)
        self._badge_voice = _status_badge(False)
        self._btn_test_voice = QPushButton("测试连通")
        self._btn_test_voice.setToolTip("发送 0.5 秒静音测试当前接口地址、模型名和 API Key 是否有效")
        self._btn_test_voice.clicked.connect(self._on_test_voice_api)
        head_v.addWidget(lbl_eng)
        head_v.addWidget(self._cmb_voice, 1)
        head_v.addWidget(self._badge_voice)
        head_v.addWidget(self._btn_test_voice)
        gv_lay.addLayout(head_v)

        self._w_openai = QWidget()
        of_lay = QVBoxLayout(self._w_openai)
        of_lay.setContentsMargins(0, 0, 0, 0)
        of_lay.setSpacing(6)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        lbl_preset = QLabel("快捷预设：")
        lbl_preset.setFixedWidth(100)
        lbl_preset.setStyleSheet("color: #4B5563; font-size: 12px;")
        preset_row.addWidget(lbl_preset)
        for name, proto, url, model in VOICE_PRESETS:
            chip = QPushButton(name)
            chip.setObjectName("chip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f"填入 {name} 默认地址与模型：{model}")
            chip.clicked.connect(
                lambda _checked=False, p=proto, u=url, m=model, n=name: self._apply_voice_preset(
                    n, p, u, m
                )
            )
            preset_row.addWidget(chip)
        preset_row.addStretch(1)
        of_lay.addLayout(preset_row)

        of = QFormLayout()
        of.setContentsMargins(0, 0, 0, 0)
        of.setSpacing(6)
        self._cmb_openai_proto = QComboBox()
        self._cmb_openai_proto.addItem("音频转写 (/audio/transcriptions，Whisper/SenseVoice)", "transcriptions")
        self._cmb_openai_proto.addItem("多模态对话 (/chat/completions，MiMo/Qwen-Omni)", "chat_audio")
        self._ed_openai_url = QLineEdit()
        self._ed_openai_url.setPlaceholderText("如 https://api.siliconflow.cn/v1 或完整端点 URL")
        self._ed_openai_model = QLineEdit()
        self._ed_openai_model.setPlaceholderText("如 FunAudioLLM/SenseVoiceSmall、whisper-1、mimo-v2.5-asr")
        self._ed_openai_key = QLineEdit()
        self._ed_openai_key.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_openai_key.setPlaceholderText("粘贴对应平台或中转站的 API Key（通常以 sk- 开头）")
        for t, w_field in (
            ("接口协议：", self._cmb_openai_proto),
            ("接口地址：", self._ed_openai_url),
            ("模型名称：", self._ed_openai_model),
            ("API Key：", self._ed_openai_key),
        ):
            lb = QLabel(t)
            lb.setFixedWidth(100)
            of.addRow(lb, w_field)
        of_lay.addLayout(of)
        gv_lay.addWidget(self._w_openai)

        self._w_baidu = QWidget()
        bf = QFormLayout(self._w_baidu)
        bf.setContentsMargins(0, 0, 0, 0)
        bf.setSpacing(8)
        self._ed_bd_appid = QLineEdit()
        self._ed_bd_appid.setPlaceholderText("百度语音 AppID")
        self._ed_bd_ak = QLineEdit()
        self._ed_bd_ak.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_bd_ak.setPlaceholderText("百度语音 API Key")
        self._ed_bd_sk = QLineEdit()
        self._ed_bd_sk.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_bd_sk.setPlaceholderText("百度语音 Secret Key")
        for t, ed in (
            ("AppID：", self._ed_bd_appid),
            ("API Key：", self._ed_bd_ak),
            ("Secret Key：", self._ed_bd_sk),
        ):
            lb = QLabel(t)
            lb.setFixedWidth(100)
            bf.addRow(lb, ed)
        gv_lay.addWidget(self._w_baidu)

        self._lbl_voice_test = QLabel(
            "支持任意 OpenAI 兼容语音接口或中转站；点击上方预设自动填地址与模型"
        )
        self._lbl_voice_test.setWordWrap(True)
        self._lbl_voice_test.setStyleSheet("color: #4B5563; font-size: 12px;")
        gv_lay.addWidget(self._lbl_voice_test)
        lay.addWidget(grp_voice)

        # 翻译设置分组
        grp_tr = QGroupBox("中译英（选填，百度通用翻译 API）")
        tf_lay = QVBoxLayout(grp_tr)
        tf_lay.setSpacing(6)
        tr_head = QHBoxLayout()
        tr_hint = QLabel("填好后点击标注工具栏「地球图标」，再点图中文字即可译成英文")
        tr_hint.setStyleSheet("color: #4B5563; font-size: 12px;")
        self._badge_tr = _status_badge(False)
        tr_head.addWidget(tr_hint, 1)
        tr_head.addWidget(self._badge_tr)
        tf_lay.addLayout(tr_head)

        tr_form = QFormLayout()
        tr_form.setSpacing(6)
        self._ed_tr_appid = QLineEdit()
        self._ed_tr_appid.setPlaceholderText("百度翻译 AppID")
        self._ed_tr_sec = QLineEdit()
        self._ed_tr_sec.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_tr_sec.setPlaceholderText("百度翻译密钥")
        lb_tid = QLabel("AppID：")
        lb_tid.setFixedWidth(100)
        lb_tsk = QLabel("密钥：")
        lb_tsk.setFixedWidth(100)
        tr_form.addRow(lb_tid, self._ed_tr_appid)
        tr_form.addRow(lb_tsk, self._ed_tr_sec)
        tf_lay.addLayout(tr_form)

        link_t = QLabel(
            '申请入口：<a style="color:#2563EB;" href="https://fanyi-api.baidu.com/product/11">百度翻译开放平台（每月免费 5 万字符）</a>'
        )
        link_t.setOpenExternalLinks(True)
        link_t.setStyleSheet("color: #4B5563; font-size: 12px;")
        tf_lay.addWidget(link_t)
        lay.addWidget(grp_tr)

        # 保存目录
        grp_pref = QGroupBox("保存偏好")
        pf = QVBoxLayout(grp_pref)
        pf.setSpacing(5)
        dir_row = QHBoxLayout()
        lbl_sd = QLabel("默认保存目录：")
        lbl_sd.setFixedWidth(100)
        self._ed_save_dir = QLineEdit()
        self._ed_save_dir.setPlaceholderText("留空则默认保存到程序同目录「截图保存」文件夹")
        btn_pick = QPushButton("浏览…")
        btn_pick.clicked.connect(self._on_pick_save_dir)
        dir_row.addWidget(lbl_sd)
        dir_row.addWidget(self._ed_save_dir, 1)
        dir_row.addWidget(btn_pick)
        pf.addLayout(dir_row)
        tip = QLabel("反色按钮支持三态循环：原图 → 彩色反色（白底彩线） → 纯黑白二值（白底黑线）")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #4B5563; font-size: 12px;")
        pf.addWidget(tip)
        lay.addWidget(grp_pref)

        save_row = QHBoxLayout()
        self._lbl_sc_saved = QLabel("")
        self._lbl_sc_saved.setStyleSheet("color: #059669; font-size: 12px; font-weight: bold;")
        save_row.addWidget(self._lbl_sc_saved)
        save_row.addStretch(1)
        btn_save_sc = QPushButton("保存截图标注设置")
        btn_save_sc.setObjectName("primary")
        btn_save_sc.clicked.connect(self._on_save_screenshot_cfg)
        save_row.addWidget(btn_save_sc)
        lay.addLayout(save_row)
        lay.addStretch(1)
        return w

    # ---------- 标签 3：目录跟随 ----------
    def _build_dialog_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("tabPage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        intro = QLabel(
            "打开或切回任何软件的文件/文件夹选择框（打开、另存为、链接、插入、上传、解压、输出目录、浏览文件夹等）时，自动无感切换到你刚才浏览的文件夹。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(
            "color: #374151; background: #F3F4F6; border: 1px solid #E5E7EB; "
            "border-radius: 6px; padding: 9px 12px; font-size: 12px;"
        )
        lay.addWidget(intro)

        self._chk_ds_enabled = QCheckBox("开启自动目录跟随")
        self._chk_ds_enabled.setStyleSheet("font-weight: bold; color: #111827; font-size: 14px;")
        self._chk_ds_enabled.toggled.connect(self._dsync.set_enabled)
        lay.addWidget(self._chk_ds_enabled)

        grp_cur = QGroupBox("当前记住的文件夹")
        cv = QVBoxLayout(grp_cur)
        cv.setSpacing(10)
        self._ed_cur_folder = QLineEdit()
        self._ed_cur_folder.setReadOnly(True)
        self._ed_cur_folder.setPlaceholderText("打开一个文件夹或文件后会自动显示在这里")
        cv.addWidget(self._ed_cur_folder)

        cur_btns = QHBoxLayout()
        cur_btns.setSpacing(8)
        btn_open_dir = QPushButton("打开此文件夹")
        btn_open_dir.clicked.connect(self._on_open_target_dir)
        btn_copy_dir = QPushButton("复制路径")
        btn_copy_dir.clicked.connect(self._on_copy_target_dir)
        self._btn_hk_sync = QPushButton("手动同步热键: Ctrl+Alt+D")
        self._btn_hk_sync.clicked.connect(
            lambda: self._edit_hotkey("dialog_sync_now", "手动同步当前对话框")
        )
        btn_sync_now = QPushButton("立即同步")
        btn_sync_now.setObjectName("primary")
        btn_sync_now.clicked.connect(lambda: self._dsync.manual_sync(via_tray_or_ui=True))
        cur_btns.addWidget(btn_open_dir)
        cur_btns.addWidget(btn_copy_dir)
        cur_btns.addStretch(1)
        cur_btns.addWidget(self._btn_hk_sync)
        cur_btns.addWidget(btn_sync_now)
        cv.addLayout(cur_btns)
        lay.addWidget(grp_cur)

        grp_opt = QGroupBox("跟随设置")
        df = QFormLayout(grp_opt)
        df.setSpacing(10)
        df.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self._cmb_source = QComboBox()
        self._cmb_source.addItem("自动（文件夹窗口 + 最近打开的文件）", "auto")
        self._cmb_source.addItem("仅跟随当前打开的文件夹窗口", "explorer")
        self._cmb_source.addItem("仅跟随最近打开过的文件所在目录", "recent")

        self._cmb_nav = QComboBox()
        self._cmb_nav.addItem("静默直达（推荐，无闪现无输入动画）", "filename")
        self._cmb_nav.addItem("地址栏模拟输入（兼容极少数特殊弹窗）", "address")

        self._spn_settle = QSpinBox()
        self._spn_settle.setRange(200, 2000)
        self._spn_settle.setSingleStep(50)
        self._spn_settle.setSuffix(" 毫秒")

        self._ed_extra_pat = QLineEdit()
        self._ed_extra_pat.setPlaceholderText("可选；系统文件/文件夹弹窗已自动识别，仅用于极少数特殊自绘窗口（逗号分隔）")

        for title, widget in (
            ("目录来源：", self._cmb_source),
            ("切换方式：", self._cmb_nav),
            ("新弹窗等待：", self._spn_settle),
            ("额外标题词：", self._ed_extra_pat),
        ):
            lb = QLabel(title)
            lb.setFixedWidth(96)
            lb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            df.addRow(lb, widget)
        lay.addWidget(grp_opt)

        self._lbl_ds_status = QLabel("已就绪，正在后台监听。")
        self._lbl_ds_status.setWordWrap(True)
        self._lbl_ds_status.setStyleSheet("color: #374151; font-size: 12px;")
        lay.addWidget(self._lbl_ds_status)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        btn_save_ds = QPushButton("保存目录跟随设置")
        btn_save_ds.setObjectName("primary")
        btn_save_ds.clicked.connect(self._on_save_dialog_cfg)
        save_row.addWidget(btn_save_ds)
        lay.addLayout(save_row)
        lay.addStretch(1)
        return w

    # ---------- 信号与数据绑定 ----------
    def _bind_signals(self) -> None:
        self._contrast.state_changed.connect(self._on_contrast_state_changed)
        self._dsync.folder_changed.connect(self._on_folder_changed)
        self._dsync.status_message.connect(lambda m: self._lbl_ds_status.setText(m))

    def _on_voice_engine_changed(self) -> None:
        eng = self._cmb_voice.currentData()
        is_baidu = eng == "baidu"
        self._w_openai.setVisible(not is_baidu)
        self._w_baidu.setVisible(is_baidu)
        self._lbl_voice_test.setStyleSheet("color: #4B5563; font-size: 12px;")
        if is_baidu:
            self._lbl_voice_test.setText(
                "百度短语音传统兼容模式：填入 AppID / API Key / Secret Key 后可点「测试连通」"
            )
        else:
            self._lbl_voice_test.setText(
                "支持任意 OpenAI 兼容语音接口或中转站；点击上方预设自动填地址与模型"
            )
        self._refresh_key_badges()

    def _apply_voice_preset(self, name: str, protocol: str, base_url: str, model: str) -> None:
        idx = self._cmb_openai_proto.findData(protocol)
        if idx >= 0:
            self._cmb_openai_proto.setCurrentIndex(idx)
        self._ed_openai_url.setText(base_url)
        self._ed_openai_model.setText(model)
        self._lbl_voice_test.setStyleSheet("color: #374151; font-size: 12px;")
        hint = "请粘贴对应 API Key 后点「测试连通」" if not self._ed_openai_key.text().strip() else "可点「测试连通」验证当前配置"
        self._lbl_voice_test.setText(f"已填入「{name}」预设（{model}），{hint}")

    def _current_voice_snapshot(self) -> dict:
        eng = self._cmb_voice.currentData()
        return {
            "voice_engine": eng,
            "openai_voice": {
                "protocol": self._cmb_openai_proto.currentData() or "transcriptions",
                "base_url": self._ed_openai_url.text().strip(),
                "model": self._ed_openai_model.text().strip(),
                "api_key": self._ed_openai_key.text().strip(),
                "language": str(self._cfg.get_nested("screenshot", "openai_voice", "language", default="auto")),
            },
            "baidu_voice": {
                "app_id": self._ed_bd_appid.text().strip(),
                "api_key": self._ed_bd_ak.text().strip(),
                "secret_key": self._ed_bd_sk.text().strip(),
            },
        }

    def _on_test_voice_api(self) -> None:
        if self._voice_test_worker is not None and self._voice_test_worker.isRunning():
            return
        snap = self._current_voice_snapshot()
        self._btn_test_voice.setEnabled(False)
        self._btn_test_voice.setText("测试中…")
        self._lbl_voice_test.setStyleSheet("color: #374151; font-size: 12px;")
        self._lbl_voice_test.setText("正在发送 0.5 秒静音测试接口连通性…")

        worker = VoiceTestWorker(snap, parent=self)
        self._voice_test_worker = worker
        worker.completed.connect(self._on_voice_test_done)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_voice_test_done(self, ok: bool, msg: str) -> None:
        self._voice_test_worker = None
        self._btn_test_voice.setEnabled(True)
        self._btn_test_voice.setText("测试连通")
        if ok:
            self._lbl_voice_test.setStyleSheet("color: #059669; font-size: 12px; font-weight: bold;")
            self._lbl_voice_test.setText(f"✓ {msg}")
        else:
            self._lbl_voice_test.setStyleSheet("color: #DC2626; font-size: 12px; font-weight: bold;")
            self._lbl_voice_test.setText(f"✗ {msg}")

    def _refresh_key_badges(self) -> None:
        eng = self._cmb_voice.currentData()
        if eng == "baidu":
            ok_v = bool(self._ed_bd_ak.text().strip() and self._ed_bd_sk.text().strip())
        else:
            ok_v = bool(
                self._ed_openai_url.text().strip()
                and self._ed_openai_model.text().strip()
                and self._ed_openai_key.text().strip()
            )
        _set_badge(self._badge_voice, ok_v)
        ok_t = bool(self._ed_tr_appid.text().strip() and self._ed_tr_sec.text().strip())
        _set_badge(self._badge_tr, ok_t)

    def _sync_contrast_ui_from_cfg(self) -> None:
        lo, hi, warm, gam = self._contrast.params()
        for sl, val in (
            (self._sl_lo, lo),
            (self._sl_hi, hi),
            (self._sl_warm, warm),
            (self._sl_gam, gam),
        ):
            sl.blockSignals(True)
            sl.setValue(val)
            sl.blockSignals(False)
        self._lbl_lo.setText(str(lo))
        self._lbl_hi.setText(str(hi))
        self._lbl_warm.setText(f"{warm}%")
        self._lbl_gam.setText(f"{gam / 100.0:.2f}")
        self._preview.set_params(lo, hi, warm, gam)
        self._chk_c_start.setChecked(bool(self._cfg.get_nested("contrast", "apply_on_start", default=False)))
        self._chk_c_exit.setChecked(bool(self._cfg.get_nested("contrast", "restore_on_exit", default=True)))

    def _sync_screenshot_ui_from_cfg(self) -> None:
        sc = self._cfg.section("screenshot")
        eng = str(sc.get("voice_engine", "openai")).lower()
        self._cmb_voice.setCurrentIndex(1 if eng == "baidu" else 0)
        ov = resolve_openai_voice_cfg(sc)
        idx_p = self._cmb_openai_proto.findData(ov["protocol"])
        self._cmb_openai_proto.setCurrentIndex(idx_p if idx_p >= 0 else 0)
        self._ed_openai_url.setText(ov["base_url"])
        self._ed_openai_model.setText(ov["model"])
        self._ed_openai_key.setText(ov["api_key"])
        bv = sc.get("baidu_voice") or {}
        self._ed_bd_appid.setText(str(bv.get("app_id", "")))
        self._ed_bd_ak.setText(str(bv.get("api_key", "")))
        self._ed_bd_sk.setText(str(bv.get("secret_key", "")))
        bt = sc.get("baidu_translate") or {}
        self._ed_tr_appid.setText(str(bt.get("appid", "")))
        self._ed_tr_sec.setText(str(bt.get("secret", "")))
        self._ed_save_dir.setText(str(sc.get("save_dir", "")))
        self._on_voice_engine_changed()

    def _sync_dialog_ui_from_cfg(self) -> None:
        ds = self._cfg.section("dialog_sync")
        self._chk_ds_enabled.setChecked(bool(ds.get("enabled", True)))
        src = str(ds.get("source", "auto"))
        idx_s = self._cmb_source.findData(src)
        self._cmb_source.setCurrentIndex(idx_s if idx_s >= 0 else 0)
        nav = str(ds.get("nav_method", "filename"))
        idx_n = self._cmb_nav.findData(nav)
        self._cmb_nav.setCurrentIndex(idx_n if idx_n >= 0 else 0)
        self._spn_settle.setValue(int(ds.get("dialog_settle_ms", 500)))
        pats = ds.get("extra_title_patterns") or []
        self._ed_extra_pat.setText(",".join(str(p) for p in pats if p))
        if self._dsync.last_folder:
            self._ed_cur_folder.setText(self._dsync.last_folder)

    def _refresh_hotkey_labels(self) -> None:
        st = self._hotkeys.statuses()

        def _fmt(name: str, prefix: str) -> tuple[str, str]:
            info = st.get(name)
            hk = info.hotkey if info else str(self._cfg.get_nested("hotkeys", name, default="未设置"))
            if info and not info.registered:
                return f"{prefix}: {hk} (注册失败)", "color: #C0392B; border-color: #FCA5A5;"
            return f"{prefix}: {hk}", ""

        for btn, key, prefix in (
            (self._btn_hk_shot, "screenshot", "截图热键"),
            (self._btn_hk_contrast, "contrast_toggle", "切换热键"),
            (self._btn_hk_sync, "dialog_sync_now", "手动同步热键"),
        ):
            txt, style = _fmt(key, prefix)
            btn.setText(txt)
            btn.setStyleSheet(style)
            info = st.get(key)
            btn.setToolTip(info.error if (info and not info.registered) else "点击修改快捷键")

    def _edit_hotkey(self, key: str, label: str) -> None:
        hk_cfg = self._cfg.section("hotkeys")
        name_map = {
            "screenshot": "开始截图",
            "contrast_toggle": "护眼舒适档切换",
            "dialog_sync_now": "手动同步当前对话框",
        }
        others = {name_map.get(k, k): str(v) for k, v in hk_cfg.items() if k != key}
        dlg = HotkeyCaptureDialog(
            f"修改「{label}」快捷键",
            current=str(hk_cfg.get(key, "")),
            other_hotkeys=others,
            parent=self,
        )
        if dlg.exec() != HotkeyCaptureDialog.DialogCode.Accepted:
            return
        self._cfg.set_nested(dlg.hotkey, "hotkeys", key, save=True)
        statuses = self._hotkeys.register_batch(dict(self._cfg.section("hotkeys")))
        self._refresh_hotkey_labels()
        st = statuses.get(key)
        if st and not st.registered:
            QMessageBox.warning(self, "热键注册失败", f"{label} ({dlg.hotkey})：{st.error}")

    def _on_contrast_slider_changed(self) -> None:
        lo = self._sl_lo.value()
        hi = self._sl_hi.value()
        warm = self._sl_warm.value()
        gam = self._sl_gam.value()
        self._lbl_lo.setText(str(lo))
        self._lbl_hi.setText(str(hi))
        self._lbl_warm.setText(f"{warm}%")
        self._lbl_gam.setText(f"{gam / 100.0:.2f}")
        self._preview.set_params(lo, hi, warm, gam)
        self._contrast.set_params(lo, hi, warm, gam, apply_if_active=True)

    def _on_contrast_state_changed(self, applied: bool, status_text: str) -> None:
        self._lbl_contrast_status.setText(status_text)

    def _on_folder_changed(self, path: str, source: str) -> None:
        self._ed_cur_folder.setText(path)
        src_cn = "文件夹窗口" if source == "explorer" else "最近打开的文件"
        self._lbl_ds_status.setText(f"已记住（来自{src_cn}）：{path}")

    def _on_pick_save_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择截图默认保存目录", self._ed_save_dir.text())
        if d:
            self._ed_save_dir.setText(d)

    def _schedule_sc_autosave(self) -> None:
        self._refresh_key_badges()
        self._sc_autosave_timer.start()

    def _autosave_screenshot_cfg(self) -> None:
        tr_id = self._ed_tr_appid.text().strip()
        tr_sk = self._ed_tr_sec.text().strip()
        bd_ak = self._ed_bd_ak.text().strip()
        bd_sk = self._ed_bd_sk.text().strip()
        if bool(tr_id) != bool(tr_sk) or bool(bd_ak) != bool(bd_sk):
            self._lbl_sc_saved.setStyleSheet("color: #D97706; font-size: 12px;")
            self._lbl_sc_saved.setText("AppID 与密钥需成对填写，填完后自动保存")
            return
        self._write_screenshot_cfg()
        self._lbl_sc_saved.setStyleSheet("color: #059669; font-size: 12px; font-weight: bold;")
        self._lbl_sc_saved.setText("✓ 已自动保存并立即生效")

    def _write_screenshot_cfg(self) -> None:
        ov_url = self._ed_openai_url.text().strip()
        ov_model = self._ed_openai_model.text().strip()
        ov_key = self._ed_openai_key.text().strip()
        ov_proto = self._cmb_openai_proto.currentData() or "transcriptions"
        payload = {
            "voice_engine": self._cmb_voice.currentData(),
            "openai_voice": {
                "protocol": ov_proto,
                "base_url": ov_url,
                "model": ov_model,
                "api_key": ov_key,
                "language": str(
                    self._cfg.get_nested("screenshot", "openai_voice", "language", default="auto")
                ),
            },
            "baidu_voice": {
                "app_id": self._ed_bd_appid.text().strip(),
                "api_key": self._ed_bd_ak.text().strip(),
                "secret_key": self._ed_bd_sk.text().strip(),
            },
            "baidu_translate": {
                "appid": self._ed_tr_appid.text().strip(),
                "secret": self._ed_tr_sec.text().strip(),
            },
            "save_dir": self._ed_save_dir.text().strip(),
        }
        # 若当前是 MiMo 接口，同步更新旧字段保持一致
        if "xiaomimimo.com" in ov_url.lower() and ov_key:
            payload["mimo_api_key"] = ov_key
        self._cfg.update_section("screenshot", payload, save=True)
        self._refresh_key_badges()

    def _on_import_legacy_cfg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择旧版「简洁截图」的 config.json", "", "JSON 配置 (*.json);;所有文件 (*)"
        )
        if not path:
            return
        ok = self._cfg.import_legacy_screenshot_config(Path(path))
        if not ok:
            QMessageBox.warning(self, "导入失败", "未能从所选文件中读取有效的旧版配置，请确认选择的是简洁截图的 config.json。")
            return
        # 临时阻塞信号防止重复触发防抖保存提示
        self._sc_autosave_timer.stop()
        editors = (
            self._ed_openai_url,
            self._ed_openai_model,
            self._ed_openai_key,
            self._ed_bd_appid,
            self._ed_bd_ak,
            self._ed_bd_sk,
            self._ed_tr_appid,
            self._ed_tr_sec,
            self._ed_save_dir,
        )
        for ed in editors:
            ed.blockSignals(True)
        self._cmb_voice.blockSignals(True)
        self._cmb_openai_proto.blockSignals(True)
        self._sync_screenshot_ui_from_cfg()
        for ed in editors:
            ed.blockSignals(False)
        self._cmb_voice.blockSignals(False)
        self._cmb_openai_proto.blockSignals(False)

        sc = self._cfg.section("screenshot")
        parts = []
        ov = resolve_openai_voice_cfg(sc)
        if ov["api_key"]:
            parts.append("通用大模型语音(MiMo)")
        bv = sc.get("baidu_voice") or {}
        if bv.get("api_key") and bv.get("secret_key"):
            parts.append("百度语音")
        bt = sc.get("baidu_translate") or {}
        if bt.get("appid") and bt.get("secret"):
            parts.append("百度翻译")
        summary = "、".join(parts) if parts else "未检测到有效密钥"
        self._lbl_sc_saved.setStyleSheet("color: #059669; font-size: 12px; font-weight: bold;")
        self._lbl_sc_saved.setText(f"✓ 已导入：{summary}（立即生效）")

    def _on_save_screenshot_cfg(self) -> None:
        self._sc_autosave_timer.stop()
        tr_id = self._ed_tr_appid.text().strip()
        tr_sk = self._ed_tr_sec.text().strip()
        if bool(tr_id) != bool(tr_sk):
            QMessageBox.warning(self, "填写不完整", "百度翻译的 AppID 和密钥需要同时填写，或者都留空。")
            return
        bd_ak = self._ed_bd_ak.text().strip()
        bd_sk = self._ed_bd_sk.text().strip()
        if bool(bd_ak) != bool(bd_sk):
            QMessageBox.warning(self, "填写不完整", "百度语音的 API Key 和 Secret Key 需要同时填写，或者都留空。")
            return
        self._write_screenshot_cfg()
        self._lbl_sc_saved.setStyleSheet("color: #059669; font-size: 12px; font-weight: bold;")
        self._lbl_sc_saved.setText("✓ 已保存并立即生效（无需重启）")

    def _on_save_dialog_cfg(self) -> None:
        raw_pats = [x.strip() for x in self._ed_extra_pat.text().split(",") if x.strip()]
        self._cfg.update_section(
            "dialog_sync",
            {
                "source": self._cmb_source.currentData(),
                "nav_method": self._cmb_nav.currentData(),
                "dialog_settle_ms": self._spn_settle.value(),
                "extra_title_patterns": raw_pats,
            },
            save=True,
        )
        self._dsync.apply_config()
        self._lbl_ds_status.setText("✓ 目录跟随设置已保存并立即生效。")

    def _on_open_target_dir(self) -> None:
        p = self._ed_cur_folder.text().strip()
        if p and os.path.isdir(p):
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    def _on_copy_target_dir(self) -> None:
        p = self._ed_cur_folder.text().strip()
        if p:
            QApplication.clipboard().setText(p)
            self._lbl_ds_status.setText("路径已复制到剪贴板。")

    def _on_toggle_autostart(self, checked: bool) -> None:
        ok = set_autostart(checked)
        if ok:
            self._cfg.data["autostart"] = bool(checked)
            self._cfg.save(emit_section="autostart")
        else:
            self._chk_autostart.blockSignals(True)
            self._chk_autostart.setChecked(not checked)
            self._chk_autostart.blockSignals(False)
            QMessageBox.warning(self, "设置失败", "写入开机自启失败，可能被安全软件拦截。")

    def _on_open_log(self) -> None:
        p = get_log_path()
        if p.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        else:
            QMessageBox.information(self, "提示", "暂无运行日志文件。")

    # ---------- GitHub 自动检查与一键更新 ----------
    def _check_for_updates(self, silent: bool = False) -> None:
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return
        if not silent:
            self._btn_check_update.setEnabled(False)
            self._btn_check_update.setText("检查中…")
        worker = UpdateCheckWorker(APP_VERSION, parent=self)
        self._update_check_worker = worker
        worker.found.connect(lambda info, s=silent: self._on_update_check_found(info, s))
        worker.failed.connect(lambda msg, no_rel, s=silent: self._on_update_check_failed(msg, no_rel, s))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_update_check_found(self, info: dict, silent: bool) -> None:
        self._update_check_worker = None
        self._btn_check_update.setEnabled(True)
        self._btn_check_update.setText("检查更新")
        if info.get("has_update"):
            self._latest_update_info = info
            ver = info["version"]
            self._btn_ver.setText(f"发现新版 v{ver}（点击更新）")
            self._btn_ver.setStyleSheet(
                "QPushButton { color: #FFFFFF; background: #D97706; padding: 4px 10px; "
                "border: none; border-radius: 10px; font-size: 11px; font-weight: bold; }"
                "QPushButton:hover { background: #B45309; }"
            )
            self._btn_check_update.setText(f"更新至 v{ver}")
            if not silent:
                self._prompt_update_dialog(info)
        elif not silent:
            QMessageBox.information(
                self, "检查更新", f"当前已是最新版本（v{APP_VERSION}）。"
            )

    def _on_update_check_failed(self, msg: str, is_no_release: bool, silent: bool) -> None:
        self._update_check_worker = None
        self._btn_check_update.setEnabled(True)
        self._btn_check_update.setText("检查更新")
        if silent:
            return
        if is_no_release:
            QMessageBox.information(
                self,
                "检查更新",
                f"GitHub 暂未发布正式 Release（当前 v{APP_VERSION}）。\n"
                "推送 v* 标签后会自动构建发布，届时即可一键更新。",
            )
        else:
            QMessageBox.warning(self, "检查更新失败", msg)

    def _prompt_update_dialog(self, info: dict) -> None:
        ver = info["version"]
        notes = (info.get("notes") or "无更新说明").strip()
        if len(notes) > 400:
            notes = notes[:400] + "…"
        can_auto = bool(getattr(sys, "frozen", False) and info.get("download_url"))
        box = QMessageBox(self)
        box.setWindowTitle(f"发现新版本 v{ver}")
        box.setText(f"当前版本：v{APP_VERSION}  →  最新版本：v{ver}\n\n更新说明：\n{notes}")
        if can_auto:
            btn_ok = box.addButton("立即更新（保留配置）", QMessageBox.ButtonRole.AcceptRole)
        else:
            btn_ok = box.addButton("打开下载页面", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not btn_ok:
            return
        if not can_auto:
            QDesktopServices.openUrl(QUrl(info.get("html_url") or RELEASES_PAGE_URL))
            return
        self._start_update_download(info)

    def _start_update_download(self, info: dict) -> None:
        dest = Path(sys.executable).resolve().with_name(".SolerTools_update.tmp")
        dlg = QProgressDialog(f"正在下载 v{info['version']}…", "取消", 0, 100, self)
        dlg.setWindowTitle("正在更新")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)

        worker = UpdateDownloadWorker(
            info["download_url"], dest, int(info.get("size") or 0), parent=self
        )
        self._update_dl_worker = worker
        dlg.canceled.connect(worker.requestInterruption)

        def _on_prog(done: int, total: int) -> None:
            if total > 0:
                dlg.setMaximum(100)
                dlg.setValue(int(done * 100 / total))
                dlg.setLabelText(
                    f"正在下载 v{info['version']}：{done / 1048576:.1f} / {total / 1048576:.1f} MB"
                )
            else:
                dlg.setMaximum(0)
                dlg.setLabelText(f"正在下载 v{info['version']}：{done / 1048576:.1f} MB")

        def _on_done(tmp_path: str) -> None:
            dlg.close()
            self._update_dl_worker = None
            ok, msg = launch_self_replace(Path(tmp_path))
            if ok:
                self._on_request_exit()
            else:
                QMessageBox.warning(self, "更新失败", msg)

        def _on_fail(err: str) -> None:
            dlg.close()
            self._update_dl_worker = None
            QMessageBox.warning(self, "下载更新失败", err)

        worker.progress.connect(_on_prog)
        worker.completed.connect(_on_done)
        worker.failed.connect(_on_fail)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_export_share_package(self) -> None:
        default_zip = str(app_dir() / f"{APP_NAME}_同事分享包.zip")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出脱敏分享包", default_zip, "ZIP 压缩包 (*.zip)"
        )
        if not path:
            return
        try:
            sanitized = json.dumps(
                self._cfg.export_sanitized_dict(), ensure_ascii=False, indent=2
            )
            readme = (
                f"{APP_NAME} v{APP_VERSION} 使用说明\n"
                "========================================\n\n"
                "1. 绿色便携版：把文件夹放到桌面或 D 盘（勿放 Program Files），双击 exe 即可运行。\n"
                "2. 所有个人 API 密钥已自动清空，语音/翻译可在主面板「截图标注」中填入自己的 Key，保存即生效。\n"
                "3. 默认快捷键：\n"
                "   - 开始截图：Alt+A\n"
                "   - 护眼对比度切换：Ctrl+Alt+G\n"
                "   - 手动同步当前对话框目录：Ctrl+Alt+D\n"
                "4. 右上角关闭按钮会收进右下角系统托盘，右键托盘「退出」即可彻底关闭并还原屏幕。\n"
            )
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("config.json", sanitized)
                zf.writestr("使用说明.txt", readme)
                if getattr(sys, "frozen", False):
                    exe_path = Path(sys.executable)
                    if exe_path.exists():
                        zf.write(exe_path, arcname=exe_path.name)
            log(f"已导出脱敏分享包: {path}")
            QMessageBox.information(
                self,
                "导出成功",
                f"已导出脱敏分享包（已清空所有个人 API 密钥）：\n{path}",
            )
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", f"导出分享包失败：{exc}")

    def show_and_focus(self, tab_index: int | None = None) -> None:
        if tab_index is not None:
            self._tabs.setCurrentIndex(tab_index)
        self._chk_autostart.setChecked(is_autostart_enabled())
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def prepare_exit(self) -> None:
        self._exiting = True

    def closeEvent(self, event) -> None:
        if hasattr(self, "_sc_autosave_timer") and self._sc_autosave_timer.isActive():
            self._sc_autosave_timer.stop()
            self._autosave_screenshot_cfg()
        if self._exiting:
            event.accept()
            return
        event.ignore()
        self.hide()
