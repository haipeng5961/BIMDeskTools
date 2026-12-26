"""统一主控制面板（简洁三标签：护眼对比度 | 截图标注 | 目录跟随）."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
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
from bimdesk.modules.contrast import ContrastController
from bimdesk.modules.dialog_sync import DialogSyncController
from bimdesk.ui.hotkey_edit import HotkeyCaptureDialog

import json
import sys


_APP_STYLE = """
QMainWindow, QWidget#root { background: #F5F6F8; }
QTabWidget::pane {
    border: 1px solid #E1E4E8;
    border-radius: 8px;
    background: #FFFFFF;
    top: -1px;
}
QTabBar::tab {
    padding: 8px 20px;
    margin-right: 4px;
    border: 1px solid transparent;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    color: #5C636E;
    background: #EBEEF2;
    font-size: 13px;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    color: #22262B;
    font-weight: bold;
    border-color: #E1E4E8;
    border-bottom-color: #FFFFFF;
}
QGroupBox {
    font-weight: bold;
    color: #374151;
    border: 1px solid #E5E7EB;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 12px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}
QPushButton {
    background: #FFFFFF;
    border: 1px solid #D0D5DD;
    border-radius: 6px;
    padding: 6px 14px;
    color: #344054;
}
QPushButton:hover { background: #F9FAFB; border-color: #98A2B3; }
QPushButton:pressed { background: #F2F4F7; }
QPushButton#primary {
    background: #A97650;
    border: none;
    color: #FFFFFF;
    font-weight: bold;
}
QPushButton#primary:hover { background: #BA845C; }
QPushButton#primary:pressed { background: #966745; }
QLineEdit, QComboBox, QSpinBox {
    border: 1px solid #D0D5DD;
    border-radius: 5px;
    padding: 5px 8px;
    background: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #A97650; }
"""


class CadPreviewPanel(QWidget):
    """模拟黑底白/彩 CAD 图纸套用护眼滤镜后的即时观感预览区。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(96)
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
        rr = b_r + (w_r - b_r) * ((r / 255.0) ** inv)
        gg = b_g + (w_g - b_g) * ((g / 255.0) ** inv)
        bb = b_b + (w_b - b_b) * ((b / 255.0) ** inv)
        return QColor(_c(rr), _c(gg), _c(bb))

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

        # 网格与简易 CAD 轴线墙体
        p.setPen(QPen(line_dim, 0.7, Qt.PenStyle.DotLine))
        for x in range(32, self.width(), 44):
            p.drawLine(x, 0, x, self.height())
        for y in range(20, self.height(), 32):
            p.drawLine(0, y, self.width(), y)

        p.setPen(QPen(line_red, 1.0, Qt.PenStyle.DashDotLine))
        p.drawLine(24, 52, self.width() - 24, 52)
        p.drawLine(140, 12, 140, self.height() - 12)

        p.setPen(QPen(line_w, 2.0))
        p.drawRect(56, 22, 168, 56)
        p.drawLine(140, 22, 140, 78)

        p.setPen(QPen(line_cyan, 1.5))
        p.drawArc(224, 26, 48, 48, 90 * 16, 90 * 16)
        p.drawLine(248, 50, 248, 26)

        p.setPen(QPen(line_yel, 1.2))
        p.setFont(QFont("Consolas", 9))
        p.drawText(66, 42, "3600 × 6000")
        p.drawText(298, 42, "CAD / BIM 护眼效果预览")
        p.setPen(QPen(line_w, 1.0))
        p.setFont(QFont("Microsoft YaHei", 8))
        p.drawText(298, 64, "黑底抬升为柔和深灰 · 白线去刺眼")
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

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(620, 560)
        self.resize(650, 590)
        self.setStyleSheet(_APP_STYLE)

        self._build_ui()
        self._bind_signals()
        self._refresh_hotkey_labels()
        self._sync_contrast_ui_from_cfg()
        self._sync_screenshot_ui_from_cfg()
        self._sync_dialog_ui_from_cfg()
        self._chk_autostart.setChecked(is_autostart_enabled())

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("root")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(16, 14, 16, 12)
        main_lay.setSpacing(10)

        # 顶部标题区
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        lbl_t = QLabel(f"{APP_NAME}")
        lbl_t.setStyleSheet("font-size: 17px; font-weight: bold; color: #22262B;")
        lbl_sub = QLabel("护眼对比度调节 · 截图标注（语音 / 翻译 / CAD 反色） · 文件对话框目录跟随")
        lbl_sub.setStyleSheet("color: #6B7280; font-size: 12px;")
        title_box.addWidget(lbl_t)
        title_box.addWidget(lbl_sub)
        hdr.addLayout(title_box, 1)
        lbl_ver = QLabel(f"v{APP_VERSION} 绿色便携版")
        lbl_ver.setStyleSheet(
            "color: #6B7280; background: #EBEEF2; padding: 3px 8px; border-radius: 10px; font-size: 11px;"
        )
        hdr.addWidget(lbl_ver, 0, Qt.AlignmentFlag.AlignTop)
        main_lay.addLayout(hdr)

        # 三个核心标签页
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_contrast_tab(), "护眼对比度")
        self._tabs.addTab(self._build_screenshot_tab(), "截图标注")
        self._tabs.addTab(self._build_dialog_tab(), "目录跟随")
        main_lay.addWidget(self._tabs, 1)

        # 底部通用操作栏
        foot = QHBoxLayout()
        self._chk_autostart = QCheckBox("开机自动启动（静默进托盘）")
        self._chk_autostart.clicked.connect(self._on_toggle_autostart)
        foot.addWidget(self._chk_autostart)
        foot.addStretch(1)

        btn_export = QPushButton("导出同事分享包（脱敏）")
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
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        self._preview = CadPreviewPanel()
        lay.addWidget(self._preview)

        def make_slider_row(label: str, lo: int, hi: int, val: int, fmt):
            row = QHBoxLayout()
            cap = QLabel(label)
            cap.setFixedWidth(74)
            cap.setStyleSheet("color: #374151; font-weight: 500;")
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(val)
            val_lbl = QLabel(fmt(val))
            val_lbl.setFixedWidth(52)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setStyleSheet("font-family: Consolas; color: #22262B;")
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
            "background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 6px; "
            "padding: 8px 10px; color: #4B5563; font-size: 12px;"
        )
        lay.addWidget(self._lbl_contrast_status)
        lay.addStretch(1)
        return w

    # ---------- 标签 2：截图标注 ----------
    def _build_screenshot_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        top_bar = QHBoxLayout()
        self._btn_hk_shot = QPushButton("截图热键: Alt+A")
        self._btn_hk_shot.clicked.connect(
            lambda: self._edit_hotkey("screenshot", "开始截图")
        )
        btn_shot_now = QPushButton("立即截图")
        btn_shot_now.setObjectName("primary")
        btn_shot_now.clicked.connect(self._on_trigger_screenshot)
        top_bar.addWidget(self._btn_hk_shot)
        top_bar.addStretch(1)
        top_bar.addWidget(btn_shot_now)
        lay.addLayout(top_bar)

        grp_api = QGroupBox("语音识别与翻译密钥（保存后即时生效，无需重启）")
        form = QFormLayout(grp_api)
        form.setSpacing(8)

        self._cmb_voice = QComboBox()
        self._cmb_voice.addItem("小米 MiMo（默认推荐）", "mimo")
        self._cmb_voice.addItem("百度语音识别", "baidu")
        form.addRow("语音引擎：", self._cmb_voice)

        self._ed_mimo = QLineEdit()
        self._ed_mimo.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_mimo.setPlaceholderText("小米 MiMo API Key（通常以 sk- 开头）")
        form.addRow("MiMo API Key：", self._ed_mimo)

        self._ed_bd_appid = QLineEdit()
        self._ed_bd_appid.setPlaceholderText("百度语音 AppID（选用百度语音时填）")
        self._ed_bd_ak = QLineEdit()
        self._ed_bd_ak.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_bd_ak.setPlaceholderText("百度语音 API Key")
        self._ed_bd_sk = QLineEdit()
        self._ed_bd_sk.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_bd_sk.setPlaceholderText("百度语音 Secret Key")
        form.addRow("百度语音 AppID：", self._ed_bd_appid)
        form.addRow("百度语音 API Key：", self._ed_bd_ak)
        form.addRow("百度语音 Secret：", self._ed_bd_sk)

        self._ed_tr_appid = QLineEdit()
        self._ed_tr_appid.setPlaceholderText("百度翻译开放平台 AppID")
        self._ed_tr_sec = QLineEdit()
        self._ed_tr_sec.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._ed_tr_sec.setPlaceholderText("百度翻译密钥")
        form.addRow("百度翻译 AppID：", self._ed_tr_appid)
        form.addRow("百度翻译密钥：", self._ed_tr_sec)

        link = QLabel(
            '申请地址：<a href="https://platform.mimo.xiaomi.com">小米 MiMo</a>　·　'
            '<a href="https://ai.baidu.com/tech/speech">百度语音</a>　·　'
            '<a href="https://fanyi-api.baidu.com/product/11">百度翻译（通用翻译）</a>'
        )
        link.setOpenExternalLinks(True)
        link.setStyleSheet("color: #6B7280; font-size: 12px;")
        form.addRow("", link)
        lay.addWidget(grp_api)

        grp_pref = QGroupBox("保存与画笔偏好")
        pf = QFormLayout(grp_pref)
        dir_row = QHBoxLayout()
        self._ed_save_dir = QLineEdit()
        self._ed_save_dir.setPlaceholderText("留空则默认保存到程序同目录「截图保存」文件夹")
        btn_pick = QPushButton("浏览…")
        btn_pick.clicked.connect(self._on_pick_save_dir)
        dir_row.addWidget(self._ed_save_dir, 1)
        dir_row.addWidget(btn_pick)
        pf.addRow("默认保存目录：", dir_row)

        tip = QLabel("提示：标注工具栏反色按钮支持「原图 → 彩色反色（保留红绿青图层色） → 纯黑白二值」三态切换。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #6B7280; font-size: 12px;")
        pf.addRow("", tip)
        lay.addWidget(grp_pref)

        save_row = QHBoxLayout()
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
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self._chk_ds_enabled = QCheckBox("启用「打开 / 另存为」对话框自动跟随目录")
        self._chk_ds_enabled.setStyleSheet("font-weight: bold; color: #22262B;")
        self._chk_ds_enabled.toggled.connect(self._dsync.set_enabled)
        top.addWidget(self._chk_ds_enabled)
        top.addStretch(1)
        lay.addLayout(top)

        grp_cur = QGroupBox("当前捕获的目标目录")
        cv = QVBoxLayout(grp_cur)
        self._ed_cur_folder = QLineEdit()
        self._ed_cur_folder.setReadOnly(True)
        self._ed_cur_folder.setPlaceholderText("尚未捕获目录（打开一个文件或切换资源管理器窗口即可）")
        cv.addWidget(self._ed_cur_folder)
        cur_btns = QHBoxLayout()
        btn_open_dir = QPushButton("打开此目录")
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

        grp_opt = QGroupBox("跟随策略（修复 Win11 多标签识别与误击普通弹窗）")
        df = QFormLayout(grp_opt)
        self._cmb_source = QComboBox()
        self._cmb_source.addItem("自动（资源管理器 + 最近打开文件）", "auto")
        self._cmb_source.addItem("仅跟踪资源管理器当前标签", "explorer")
        self._cmb_source.addItem("仅跟踪最近打开文件 (Recent)", "recent")
        df.addRow("目录来源：", self._cmb_source)

        self._cmb_nav = QComboBox()
        self._cmb_nav.addItem("文件名输入框（推荐，兼容性最好）", "filename")
        self._cmb_nav.addItem("地址栏模拟输入（Ctrl+L）", "address")
        df.addRow("跳转方式：", self._cmb_nav)

        self._spn_settle = QSpinBox()
        self._spn_settle.setRange(150, 2500)
        self._spn_settle.setSingleStep(50)
        self._spn_settle.setSuffix(" ms")
        df.addRow("弹窗稳定延迟：", self._spn_settle)

        self._ed_extra_pat = QLineEdit()
        self._ed_extra_pat.setPlaceholderText("可选，逗号分隔额外窗口标题关键词（支持正则）")
        df.addRow("额外标题词：", self._ed_extra_pat)
        lay.addWidget(grp_opt)

        self._lbl_ds_status = QLabel("已就绪，正在后台监听。")
        self._lbl_ds_status.setWordWrap(True)
        self._lbl_ds_status.setStyleSheet("color: #4B5563; font-size: 12px;")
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
        self._chk_c_start.setChecked(bool(self._cfg.get_nested("contrast", "apply_on_start", default=True)))
        self._chk_c_exit.setChecked(bool(self._cfg.get_nested("contrast", "restore_on_exit", default=True)))

    def _sync_screenshot_ui_from_cfg(self) -> None:
        sc = self._cfg.section("screenshot")
        eng = str(sc.get("voice_engine", "mimo")).lower()
        self._cmb_voice.setCurrentIndex(1 if eng == "baidu" else 0)
        self._ed_mimo.setText(str(sc.get("mimo_api_key", "")))
        bv = sc.get("baidu_voice") or {}
        self._ed_bd_appid.setText(str(bv.get("app_id", "")))
        self._ed_bd_ak.setText(str(bv.get("api_key", "")))
        self._ed_bd_sk.setText(str(bv.get("secret_key", "")))
        bt = sc.get("baidu_translate") or {}
        self._ed_tr_appid.setText(str(bt.get("appid", "")))
        self._ed_tr_sec.setText(str(bt.get("secret", "")))
        self._ed_save_dir.setText(str(sc.get("save_dir", "")))

    def _sync_dialog_ui_from_cfg(self) -> None:
        ds = self._cfg.section("dialog_sync")
        self._chk_ds_enabled.setChecked(bool(ds.get("enabled", True)))
        src = str(ds.get("source", "auto"))
        idx_s = self._cmb_source.findData(src)
        self._cmb_source.setCurrentIndex(idx_s if idx_s >= 0 else 0)
        nav = str(ds.get("nav_method", "filename"))
        idx_n = self._cmb_nav.findData(nav)
        self._cmb_nav.setCurrentIndex(idx_n if idx_n >= 0 else 0)
        self._spn_settle.setValue(int(ds.get("dialog_settle_ms", 600)))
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
                return f"{prefix}: {hk} (注册失败)", f"color: #C0392B;"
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
        others = {
            name_map.get(k, k): str(v)
            for k, v in hk_cfg.items()
            if k != key
        }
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
        src_cn = "资源管理器" if source == "explorer" else "最近打开文件"
        self._lbl_ds_status.setText(f"已捕获（来自{src_cn}）：{path}")

    def _on_pick_save_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择截图默认保存目录", self._ed_save_dir.text())
        if d:
            self._ed_save_dir.setText(d)

    def _on_save_screenshot_cfg(self) -> None:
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
        self._cfg.update_section(
            "screenshot",
            {
                "voice_engine": self._cmb_voice.currentData(),
                "mimo_api_key": self._ed_mimo.text().strip(),
                "baidu_voice": {
                    "app_id": self._ed_bd_appid.text().strip(),
                    "api_key": bd_ak,
                    "secret_key": bd_sk,
                },
                "baidu_translate": {
                    "appid": tr_id,
                    "secret": tr_sk,
                },
                "save_dir": self._ed_save_dir.text().strip(),
            },
            save=True,
        )
        QMessageBox.information(self, "已保存", "截图标注设置已保存并立即生效（无需重启）。")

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
        self._lbl_ds_status.setText("目录跟随设置已保存并立即生效。")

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
            QMessageBox.warning(
                self, "设置失败", "写入开机自启失败，可能被安全软件拦截。"
            )

    def _on_open_log(self) -> None:
        p = get_log_path()
        if p.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        else:
            QMessageBox.information(self, "提示", "暂无运行日志文件。")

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
                f"已导出脱敏分享包（已清空所有个人 API 密钥）：\n{path}"
                + ("" if getattr(sys, "frozen", False) else "\n\n（当前为源码运行模式，压缩包仅含配置与说明；打包 exe 后会自动包含程序本体）"),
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
        if self._exiting:
            event.accept()
            return
        event.ignore()
        self.hide()
