"""统一配置管理（便携优先、原子写盘、热更新信号、脱敏导出）."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from bimdesk.core.logger import data_dir, log

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "autostart": False,
    "hotkeys": {
        "screenshot": "Alt+A",
        "contrast_toggle": "Ctrl+Alt+G",
        "dialog_sync_now": "Ctrl+Alt+D",
    },
    "contrast": {
        "black_lift": 22,
        "white_cut": 14,
        "warmth": 60,
        "gamma": 112,
        "apply_on_start": False,
        "restore_on_exit": True,
    },
    "screenshot": {
        "voice_engine": "openai",
        "openai_voice": {
            "protocol": "transcriptions",  # "transcriptions" (/audio/transcriptions) | "chat_audio" (/chat/completions)
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "FunAudioLLM/SenseVoiceSmall",
            "api_key": "",
            "language": "auto",
        },
        "mimo_api_key": "",
        "mimo_asr_language": "auto",
        "baidu_voice": {
            "app_id": "",
            "api_key": "",
            "secret_key": "",
            "lm_id": "",
        },
        "baidu_translate": {
            "appid": "",
            "secret": "",
        },
        "pen_color": "#FF3B30",
        "pen_width": 4,
        "font_size": 17,
        "save_dir": "",
    },
    "dialog_sync": {
        "enabled": True,
        "poll_ms": 150,
        "min_interval_ms": 500,
        "dialog_settle_ms": 500,
        "source": "auto",
        "nav_method": "filename",
        "extra_title_patterns": [],
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """将 override 深度合并到 base 副本上。"""
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """生成清空所有个人 API 密钥后的脱敏配置副本，用于分享给同事。"""
    out = deep_merge(DEFAULT_CONFIG, cfg)
    out["autostart"] = False
    sc = out.setdefault("screenshot", {})
    sc["mimo_api_key"] = ""
    sc["save_dir"] = ""
    ov = sc.setdefault("openai_voice", {})
    ov["api_key"] = ""
    bv = sc.setdefault("baidu_voice", {})
    bv["app_id"] = ""
    bv["api_key"] = ""
    bv["secret_key"] = ""
    bv["lm_id"] = ""
    bt = sc.setdefault("baidu_translate", {})
    bt["appid"] = ""
    bt["secret"] = ""
    return out


class ConfigManager(QObject):
    """统一 JSON 配置管理器，修改后通过 changed(section) 实时通知各模块。"""

    changed = Signal(str)

    def __init__(self, path: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.path: Path = path if path is not None else (data_dir() / "config.json")
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self.data = copy.deepcopy(DEFAULT_CONFIG)
            self.save(emit_section=None)
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = deep_merge(DEFAULT_CONFIG, raw)
                self._migrate_legacy_voice_cfg()
            else:
                log("配置文件顶层非字典，已回退默认值")
                self.data = copy.deepcopy(DEFAULT_CONFIG)
        except Exception as exc:
            log(f"读取 config.json 失败，使用默认配置: {exc}")
            self.data = copy.deepcopy(DEFAULT_CONFIG)

    def _migrate_legacy_voice_cfg(self) -> None:
        """向后兼容：将旧版 voice_engine='mimo' 与 mimo_api_key 自动迁移到通用 openai_voice。"""
        sc = self.section("screenshot")
        eng = str(sc.get("voice_engine", "openai")).lower()
        if eng == "mimo":
            sc["voice_engine"] = "openai"
        ov = sc.get("openai_voice")
        if not isinstance(ov, dict):
            ov = copy.deepcopy(DEFAULT_CONFIG["screenshot"]["openai_voice"])
            sc["openai_voice"] = ov
        mimo_key = str(sc.get("mimo_api_key", "")).strip()
        if mimo_key and not str(ov.get("api_key", "")).strip():
            ov["protocol"] = "chat_audio"
            ov["base_url"] = "https://api.xiaomimimo.com/v1"
            ov["model"] = "mimo-v2.5-asr"
            ov["api_key"] = mimo_key
            ov["language"] = str(sc.get("mimo_asr_language", "auto") or "auto")

    def save(self, emit_section: str | None = "all") -> bool:
        """原子写盘，防止异常断电损坏配置。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            content = json.dumps(self.data, ensure_ascii=False, indent=2)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".config_", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(content)
                os.replace(tmp_name, self.path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            if emit_section is not None:
                self.changed.emit(emit_section)
            return True
        except Exception as exc:
            log(f"保存 config.json 失败: {exc}")
            return False

    def section(self, name: str) -> dict[str, Any]:
        val = self.data.get(name)
        if not isinstance(val, dict):
            val = copy.deepcopy(DEFAULT_CONFIG.get(name, {}))
            self.data[name] = val
        return val

    def get_nested(self, *keys: str, default: Any = None) -> Any:
        cur: Any = self.data
        for k in keys:
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    def set_nested(self, value: Any, *keys: str, save: bool = True) -> None:
        cur = self.data
        for k in keys[:-1]:
            nxt = cur.get(k)
            if not isinstance(nxt, dict):
                nxt = {}
                cur[k] = nxt
            cur = nxt
        cur[keys[-1]] = value
        if save:
            self.save(emit_section=keys[0])

    def update_section(self, name: str, values: dict[str, Any], save: bool = True) -> None:
        cur = self.section(name)
        self.data[name] = deep_merge(cur, values)
        if save:
            self.save(emit_section=name)

    def export_sanitized_dict(self) -> dict[str, Any]:
        return sanitize_config(self.data)

    def import_legacy_screenshot_config(self, legacy_path: Path) -> bool:
        """可选辅助：从旧版 简洁截图 config.json 导入密钥与偏好。"""
        if not legacy_path.exists():
            return False
        try:
            old = json.loads(legacy_path.read_text(encoding="utf-8"))
            if not isinstance(old, dict):
                return False
            sc = self.section("screenshot")
            old_eng = str(old.get("voice_engine", "")).lower()
            if old_eng == "baidu":
                sc["voice_engine"] = "baidu"
            elif old_eng in ("mimo", "openai"):
                sc["voice_engine"] = "openai"
            mimo_key = str((old.get("mimo_api") or {}).get("api_key", "")).strip()
            if mimo_key:
                sc["mimo_api_key"] = mimo_key
                sc["openai_voice"] = {
                    "protocol": "chat_audio",
                    "base_url": "https://api.xiaomimimo.com/v1",
                    "model": "mimo-v2.5-asr",
                    "api_key": mimo_key,
                    "language": str(sc.get("mimo_asr_language", "auto") or "auto"),
                }
            bv_old = old.get("baidu_api") or {}
            if bv_old.get("api_key"):
                sc["baidu_voice"] = {
                    "app_id": str(bv_old.get("app_id", "")),
                    "api_key": str(bv_old.get("api_key", "")),
                    "secret_key": str(bv_old.get("secret_key", "")),
                    "lm_id": str(bv_old.get("lm_id", "")),
                }
            bt_old = old.get("translate_api") or {}
            if bt_old.get("appid") and bt_old.get("secret"):
                sc["baidu_translate"] = {
                    "appid": str(bt_old["appid"]),
                    "secret": str(bt_old["secret"]),
                }
            pen_old = old.get("pen") or {}
            if pen_old.get("default_color"):
                sc["pen_color"] = str(pen_old["default_color"])
            self.save(emit_section="screenshot")
            return True
        except Exception as exc:
            log(f"导入旧版截图配置失败: {exc}")
            return False
