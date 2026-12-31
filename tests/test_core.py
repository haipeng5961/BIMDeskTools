"""核心模块单元测试."""

from __future__ import annotations

import json
import numpy as np
import pytest

from bimdesk.core.config import ConfigManager, sanitize_config
from bimdesk.core.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    format_hotkey,
    parse_hotkey,
    validate_hotkey,
)
from bimdesk.modules.contrast import build_ramp, make_identity_ramp
from bimdesk.modules.dialog_sync import (
    classify_dialog_signature,
    match_dialog_title,
    parse_address_toolbar_text,
    should_restore_filename,
)
from bimdesk.modules.screenshot.image_ops import invert_bw_array, invert_color_array
from bimdesk.modules.screenshot.translate import parse_baidu_translate_response
from bimdesk.modules.screenshot.voice import (
    _is_private_host,
    extract_openai_voice_text,
    pcm_to_wav,
    resample_pcm_to_16k,
    resolve_voice_endpoint,
)


# ---------- 热键解析与安全校验 ----------
def test_hotkey_parse_and_format():
    mods, vk = parse_hotkey("<ctrl>+<alt>+g")
    assert mods == (MOD_CONTROL | MOD_ALT)
    assert vk == ord("G")
    assert format_hotkey(mods, vk) == "Ctrl+Alt+G"

    mods2, vk2 = parse_hotkey("Alt+A")
    assert mods2 == MOD_ALT and vk2 == ord("A")
    assert format_hotkey(mods2, vk2) == "Alt+A"


def test_hotkey_validation_blocks_shift_only_and_bare_keys():
    ok, _ = validate_hotkey("<shift>+a")
    assert not ok
    ok, _ = validate_hotkey("a")
    assert not ok
    ok, _ = validate_hotkey("Esc")
    assert not ok

    assert validate_hotkey("Alt+A")[0]
    assert validate_hotkey("Ctrl+Alt+G")[0]
    assert validate_hotkey("Ctrl+Shift+A")[0]
    assert validate_hotkey("F1")[0]
    assert validate_hotkey("PrintScreen")[0]


def test_qt_key_to_token_safe_for_special_keys():
    from PySide6.QtCore import Qt
    from bimdesk.ui.hotkey_edit import qt_key_to_token

    assert qt_key_to_token(Qt.Key.Key_F12) == "F12"
    assert qt_key_to_token(Qt.Key.Key_Return) == "Enter"
    assert qt_key_to_token(Qt.Key.Key_A) == "A"
    assert qt_key_to_token(Qt.Key.Key_Escape) == ""
    assert qt_key_to_token(Qt.Key.Key_VolumeUp) == ""


# ---------- 配置管理与脱敏 ----------
def test_config_roundtrip_and_sanitize(tmp_path):
    cfg_path = tmp_path / "config.json"
    cm = ConfigManager(path=cfg_path)
    assert cfg_path.exists()
    assert cm.get_nested("contrast", "apply_on_start") is False

    cm.set_nested("sk-secret-test-123", "screenshot", "mimo_api_key")
    cm.set_nested("sk-openai-test-456", "screenshot", "openai_voice", "api_key")
    cm.set_nested("my_appid", "screenshot", "baidu_translate", "appid")
    cm.set_nested("my_secret", "screenshot", "baidu_translate", "secret")

    cm2 = ConfigManager(path=cfg_path)
    assert cm2.get_nested("screenshot", "mimo_api_key") == "sk-secret-test-123"
    assert cm2.get_nested("screenshot", "openai_voice", "api_key") == "sk-openai-test-456"

    san = sanitize_config(cm2.data)
    assert san["screenshot"]["mimo_api_key"] == ""
    assert san["screenshot"]["openai_voice"]["api_key"] == ""
    assert san["screenshot"]["baidu_translate"]["appid"] == ""
    assert san["screenshot"]["baidu_translate"]["secret"] == ""
    assert san["screenshot"]["baidu_voice"]["api_key"] == ""
    assert san["autostart"] is False


def test_legacy_mimo_auto_migrates_to_openai_voice(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "screenshot": {
                    "voice_engine": "mimo",
                    "mimo_api_key": "sk-legacy-mimo",
                    "mimo_asr_language": "zh",
                }
            }
        ),
        encoding="utf-8",
    )
    cm = ConfigManager(path=cfg_path)
    assert cm.get_nested("screenshot", "voice_engine") == "openai"
    ov = cm.get_nested("screenshot", "openai_voice")
    assert ov["protocol"] == "chat_audio"
    assert ov["base_url"] == "https://api.xiaomimimo.com/v1"
    assert ov["model"] == "mimo-v2.5-asr"
    assert ov["api_key"] == "sk-legacy-mimo"
    assert ov["language"] == "zh"


def test_import_legacy_config(tmp_path):
    legacy = tmp_path / "legacy.json"
    legacy.write_text(
        json.dumps(
            {
                "voice_engine": "baidu",
                "mimo_api": {"api_key": "mimo_k"},
                "baidu_api": {"app_id": "1", "api_key": "ak", "secret_key": "sk"},
                "translate_api": {"appid": "tid", "secret": "tsec"},
                "pen": {"default_color": "#007AFF"},
            }
        ),
        encoding="utf-8",
    )
    cm = ConfigManager(path=tmp_path / "new.json")
    assert cm.import_legacy_screenshot_config(legacy)
    assert cm.get_nested("screenshot", "voice_engine") == "baidu"
    assert cm.get_nested("screenshot", "mimo_api_key") == "mimo_k"
    assert cm.get_nested("screenshot", "openai_voice", "api_key") == "mimo_k"
    assert cm.get_nested("screenshot", "openai_voice", "protocol") == "chat_audio"
    assert cm.get_nested("screenshot", "baidu_voice", "api_key") == "ak"
    assert cm.get_nested("screenshot", "baidu_translate", "appid") == "tid"
    assert cm.get_nested("screenshot", "pen_color") == "#007AFF"


# ---------- 护眼对比度 Gamma 曲线 ----------
def test_contrast_ramps():
    ident = make_identity_ramp()
    assert len(ident) == 768
    assert ident[0] == 0 and ident[255] == 65535
    assert ident[256] == 0 and ident[511] == 65535

    ramp = build_ramp(22, 14, 0.6, 1.12)
    assert len(ramp) == 768
    # 黑场抬升后 R > G > B（暖调）
    assert ramp[0] > ramp[256] > ramp[512] > 0
    # 白场压制后 R > G > B 且均小于 65535
    assert 65535 > ramp[255] > ramp[511] > ramp[767]


# ---------- 对话框目录跟随辅助函数 ----------
def test_dialog_title_and_restore_rules():
    assert match_dialog_title("打开")
    assert match_dialog_title("另存为")
    assert match_dialog_title("Export DWG")
    assert match_dialog_title("附着外部参照")
    assert match_dialog_title("自定义窗口", ["自定义"])
    assert not match_dialog_title("Microsoft Excel")

    assert should_restore_filename("plan.dwg", r"D:\WorkSpace\proj")
    assert not should_restore_filename(r"D:\WorkSpace\old\plan.dwg", r"D:\WorkSpace\proj")
    assert not should_restore_filename("", r"D:\WorkSpace\proj")


def test_dialog_signature_covers_non_open_save_variants():
    # 标准 IFileDialog（无论标题是什么，例如「链接模型」「上传附件」「解压到」）
    assert (
        classify_dialog_signature(
            has_dui=True,
            has_shelldll=True,
            has_comboex=True,
            has_edit_1148=True,
            has_edit_1152=False,
            has_addr_toolbar=True,
            has_browse_tree=False,
        )
        == "file"
    )
    # 旧版 GetOpenFileName（使用 1152 而非 1148）
    assert (
        classify_dialog_signature(
            has_dui=False,
            has_shelldll=True,
            has_comboex=False,
            has_edit_1148=False,
            has_edit_1152=True,
            has_addr_toolbar=False,
            has_browse_tree=False,
        )
        == "file"
    )
    # 无 1148/1152 但带地址栏的「选择文件夹」弹窗
    assert (
        classify_dialog_signature(
            has_dui=True,
            has_shelldll=True,
            has_comboex=False,
            has_edit_1148=False,
            has_edit_1152=False,
            has_addr_toolbar=True,
            has_browse_tree=False,
        )
        == "folder_pick"
    )
    # 经典 SHBrowseForFolder 树形选择文件夹弹窗
    assert (
        classify_dialog_signature(
            has_dui=False,
            has_shelldll=False,
            has_comboex=False,
            has_edit_1148=False,
            has_edit_1152=False,
            has_addr_toolbar=False,
            has_browse_tree=True,
        )
        == "browse_tree"
    )
    # 普通 #32770 确认弹窗（无任何文件/文件夹视图控件）绝不误击
    assert (
        classify_dialog_signature(
            has_dui=False,
            has_shelldll=False,
            has_comboex=False,
            has_edit_1148=False,
            has_edit_1152=False,
            has_addr_toolbar=False,
            has_browse_tree=False,
        )
        == ""
    )


# ---------- CAD 双模式反色 ----------
def test_invert_color_preserves_hue_and_inverts_bg():
    # 4 像素：纯黑、纯白、纯红、亮青
    rgba = np.array(
        [[
            [0, 0, 0, 255],
            [255, 255, 255, 255],
            [255, 0, 0, 255],
            [0, 255, 255, 255],
        ]],
        dtype=np.uint8,
    )
    out = invert_color_array(rgba)
    # 黑底 -> 白底
    assert tuple(out[0, 0, :3]) == (255, 255, 255)
    # 白线 -> 黑线
    assert tuple(out[0, 1, :3]) == (0, 0, 0)
    # 红线仍以红为主通道且在白底上有对比度
    r, g, b = out[0, 2, :3]
    assert r > g and r > b and r < 220
    # 亮青线仍以 G、B 为主通道且压暗可读
    r, g, b = out[0, 3, :3]
    assert g > r and b > r and g < 220


def test_invert_bw_keeps_pure_blue_line():
    rgba = np.array(
        [[
            [0, 0, 0, 255],      # 黑底 -> 白
            [0, 0, 255, 255],    # 纯蓝 CAD 线（旧版平均值 85 < 100 会消失！）-> 应保留为黑线
            [255, 255, 255, 255],# 白线 -> 黑
        ]],
        dtype=np.uint8,
    )
    out = invert_bw_array(rgba)
    assert tuple(out[0, 0, :3]) == (255, 255, 255)
    assert tuple(out[0, 1, :3]) == (0, 0, 0)
    assert tuple(out[0, 2, :3]) == (0, 0, 0)


# ---------- 语音重采样与翻译多行解析 ----------
def test_resolve_voice_endpoint():
    assert (
        resolve_voice_endpoint("https://api.siliconflow.cn/v1", "transcriptions")
        == "https://api.siliconflow.cn/v1/audio/transcriptions"
    )
    assert (
        resolve_voice_endpoint("https://api.siliconflow.cn/", "transcriptions")
        == "https://api.siliconflow.cn/v1/audio/transcriptions"
    )
    assert (
        resolve_voice_endpoint(
            "https://my-proxy.example.com/custom/audio/transcriptions", "transcriptions"
        )
        == "https://my-proxy.example.com/custom/audio/transcriptions"
    )
    assert (
        resolve_voice_endpoint("https://api.groq.com/openai/v1/", "transcriptions")
        == "https://api.groq.com/openai/v1/audio/transcriptions"
    )
    assert (
        resolve_voice_endpoint(
            "https://dashscope.aliyuncs.com/compatible-mode/v1", "chat_audio"
        )
        == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    )
    assert (
        resolve_voice_endpoint("https://api.xiaomimimo.com", "chat_audio")
        == "https://api.xiaomimimo.com/v1/chat/completions"
    )
    assert (
        resolve_voice_endpoint("https://api.example.com/v1/chat/completions", "chat_audio")
        == "https://api.example.com/v1/chat/completions"
    )


def test_extract_openai_voice_text():
    assert extract_openai_voice_text({"text": "  你好世界 "}, "transcriptions") == "你好世界"
    assert extract_openai_voice_text("直接文本 ", "transcriptions") == "直接文本"
    assert (
        extract_openai_voice_text(
            {"choices": [{"message": {"content": " 梁柱节点修改 "}}]}, "chat_audio"
        )
        == "梁柱节点修改"
    )
    assert (
        extract_openai_voice_text(
            {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "第一句"},
                                {"type": "text", "text": "第二句"},
                            ]
                        }
                    }
                ]
            },
            "chat_audio",
        )
        == "第一句第二句"
    )


def test_is_private_host():
    assert _is_private_host("http://192.168.1.5:8045/v1/chat/completions")
    assert _is_private_host("http://127.0.0.1:8000/v1/audio/transcriptions")
    assert _is_private_host("http://localhost:11434/v1/chat/completions")
    assert _is_private_host("http://10.0.0.8:8080/v1")
    assert _is_private_host("http://172.16.5.2/v1")
    assert not _is_private_host("https://api.siliconflow.cn/v1/audio/transcriptions")
    assert not _is_private_host("http://8.137.162.154:37748/v1/chat/completions")


def test_voice_resample_and_wav_header():
    samples_48k = (np.sin(np.linspace(0, 20, 4800)) * 10000).astype(np.int16)
    pcm_16k = resample_pcm_to_16k(samples_48k, 48000)
    assert len(pcm_16k) == 1600 * 2  # int16 = 2 bytes per sample

    wav = pcm_to_wav(pcm_16k, 16000)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert len(wav) == 44 + len(pcm_16k)


def test_translate_multiline_merge():
    resp = {"trans_result": [{"dst": "First line"}, {"dst": "Second line"}]}
    assert parse_baidu_translate_response(resp) == "First line\nSecond line"
    assert parse_baidu_translate_response({"error_code": "52001"}) is None


def test_parse_address_toolbar_text():
    assert parse_address_toolbar_text(r"地址: D:\2-My files\14-project") == r"D:\2-My files\14-project"
    assert parse_address_toolbar_text(r"地址：C:\Windows") == r"C:\Windows"
    assert parse_address_toolbar_text(r"Address: C:\Users\Admin") == r"C:\Users\Admin"
    assert parse_address_toolbar_text(r"地址: \\server\share\bim") == r"\\server\share\bim"
    assert parse_address_toolbar_text("导航按钮") == ""
    assert parse_address_toolbar_text("地址: 此电脑") == ""


def test_light_palette_has_dark_text_on_light_base():
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication
    from bimdesk.app import apply_light_palette

    app = QApplication.instance() or QApplication([])
    apply_light_palette(app)
    pal = app.palette()
    assert pal.color(QPalette.ColorRole.Base).lightness() > 240
    assert pal.color(QPalette.ColorRole.Window).lightness() > 230
    assert pal.color(QPalette.ColorRole.Text).lightness() < 80
    assert pal.color(QPalette.ColorRole.WindowText).lightness() < 80
    assert pal.color(QPalette.ColorRole.ButtonText).lightness() < 80


def test_annotate_missing_keys_show_nonblocking_toast(tmp_path):
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication
    from bimdesk.ui.annotate_window import AnnotateWindow

    app = QApplication.instance() or QApplication([])
    cm = ConfigManager(path=tmp_path / "cfg.json")
    pm = QPixmap(320, 200)
    win = AnnotateWindow(pm, cm)
    events = []
    win.open_settings_requested.connect(lambda idx, msg: events.append((idx, msg)))

    win._on_voice_btn_clicked()
    assert win._toast_level == "warn"
    assert "语音大模型" in win._toast_text
    assert not win._voice_mode
    assert not win._voice_recording
    assert len(events) == 1 and events[0][0] == 1

    # 翻译缺密钥同样不阻塞，直接发出警告横幅
    win.texts.append((win._screen_to_image(100, 100), "你好", win.pen_color, 100.0))
    win._start_translate_text(0)
    assert win._toast_level == "warn"
    assert "翻译" in win._toast_text
    assert len(events) == 2 and events[1][0] == 1
    win.close()
    app.processEvents()


def test_arrow_polygon_and_width_scaling():
    from PySide6.QtCore import QPointF
    from bimdesk.ui.annotate_window import build_arrow_polygon

    # 过短不生成畸形箭头
    assert build_arrow_polygon(QPointF(10, 10), QPointF(11, 11), 4).isEmpty()

    thin = build_arrow_polygon(QPointF(10, 50), QPointF(150, 50), 2)
    thick = build_arrow_polygon(QPointF(10, 50), QPointF(150, 50), 8)
    assert thin.size() == 7 and thick.size() == 7
    # 箭头顶点准确落在终点
    assert abs(thick[3].x() - 150.0) < 1e-6 and abs(thick[3].y() - 50.0) < 1e-6
    # 粗箭头翼宽明显大于细箭头
    thin_span = max(p.y() for p in thin) - min(p.y() for p in thin)
    thick_span = max(p.y() for p in thick) - min(p.y() for p in thick)
    assert thick_span > thin_span * 2.5


def test_annotate_select_and_delete_arrow_and_text(tmp_path):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QPixmap
    from PySide6.QtWidgets import QApplication
    from bimdesk.ui.annotate_window import AnnotateWindow

    app = QApplication.instance() or QApplication([])
    cm = ConfigManager(path=tmp_path / "cfg.json")
    win = AnnotateWindow(QPixmap(360, 220), cm)

    # 添加一条微信风格箭头与一段文字
    win.strokes.append((QColor("#FF3B30"), 5, [QPointF(30, 60), QPointF(180, 60)], "arrow"))
    win.texts.append((QPointF(50, 120), "标注文字", QColor("#007AFF"), 50.0))

    # 命中检测能选中箭头
    assert win._stroke_at(QPointF(105, 60)) == 0
    assert win._stroke_at(QPointF(172, 60)) == 0

    # 点选删除箭头 + 撤销恢复
    win.selected_stroke_idx = 0
    win._update_delete_btn()
    assert win.btn_delete.isEnabled()
    assert win.delete_selected() is True
    assert len(win.strokes) == 0
    assert not win.btn_delete.isEnabled()
    win.undo()
    assert len(win.strokes) == 1

    # 点选删除文字
    win.selected_text_idx = 0
    win._update_delete_btn()
    assert win.btn_delete.isEnabled()
    assert win.delete_selected() is True
    assert len(win.texts) == 0
    win.undo()
    assert len(win.texts) == 1

    # 导出合成包含箭头不报错
    final = win._compose_final()
    assert final.width() > 0 and final.height() > 0
    win.close()
    app.processEvents()


def test_updater_version_asset_and_script(tmp_path):
    from bimdesk.core.updater import (
        build_update_script,
        extract_tag_from_release_url,
        is_newer_version,
        parse_version,
        pick_release_exe_asset,
    )

    assert extract_tag_from_release_url(
        "https://github.com/haipeng5961/BIMDeskTools/releases/tag/v1.2.0"
    ) == "v1.2.0"
    assert extract_tag_from_release_url(
        "https://github.com/haipeng5961/BIMDeskTools/releases"
    ) == ""

    assert parse_version("v1.2.3") == (1, 2, 3)
    assert is_newer_version("v1.0.1", "1.0.0")
    assert is_newer_version("v1.1.0", "1.0.9")
    assert not is_newer_version("v1.0.0", "1.0.0")
    assert not is_newer_version("v0.9.9", "1.0.0")

    rel = {
        "assets": [
            {"name": "other.exe", "browser_download_url": "https://example.com/other.exe"},
            {"name": "SolerTools.exe", "browser_download_url": "https://example.com/SolerTools.exe"},
        ]
    }
    picked = pick_release_exe_asset(rel)
    assert picked is not None and picked["name"] == "SolerTools.exe"
    assert pick_release_exe_asset({"assets": []}) is None

    script = build_update_script(tmp_path / "SolerTools.exe", tmp_path / ".upd.tmp", 12345)
    assert "move /Y" in script
    assert "_MEIPASS2=" in script
    assert "PYINSTALLER_RESET_ENVIRONMENT=1" in script
    assert "config.json" not in script
