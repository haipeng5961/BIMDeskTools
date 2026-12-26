"""统一开机自启管理（注册表优先，启动文件夹 VBS 兜底，不强制自我复制）."""

from __future__ import annotations

import os
import sys
import winreg
from pathlib import Path

from bimdesk import APP_ID
from bimdesk.core.logger import app_dir, log

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = APP_ID


def build_autostart_command(minimized: bool = True) -> str:
    arg = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{arg}'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    runner = pyw if pyw.exists() else exe
    entry = app_dir() / "main.py"
    return f'"{runner}" "{entry}"{arg}'


def _vbs_path() -> Path | None:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return None
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / f"{_VALUE_NAME}.vbs"
    )


def _registry_command() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, _VALUE_NAME)
            return str(val).strip()
    except Exception:
        return ""


def _write_vbs(cmd: str) -> bool:
    p = _vbs_path()
    if p is None:
        return False
    try:
        escaped = cmd.replace('"', '""')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'CreateObject("WScript.Shell").Run "{escaped}", 0, False\r\n', encoding="utf-16")
        return True
    except Exception as exc:
        log(f"写入启动文件夹 VBS 失败: {exc}")
        return False


def is_autostart_enabled() -> bool:
    if _registry_command():
        return True
    p = _vbs_path()
    return bool(p and p.exists())


def set_autostart(enabled: bool) -> bool:
    if not enabled:
        ok = True
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                try:
                    winreg.DeleteValue(k, _VALUE_NAME)
                except FileNotFoundError:
                    pass
        except Exception as exc:
            log(f"删除注册表自启项失败: {exc}")
            ok = False
        p = _vbs_path()
        if p and p.exists():
            try:
                p.unlink()
            except Exception as exc:
                log(f"删除启动文件夹 VBS 失败: {exc}")
                ok = False
        return ok

    cmd = build_autostart_command(minimized=True)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, _VALUE_NAME, 0, winreg.REG_SZ, cmd)
        # 注册表成功则清理冗余 VBS
        p = _vbs_path()
        if p and p.exists():
            try:
                p.unlink()
            except Exception:
                pass
        return True
    except Exception as exc:
        log(f"写注册表自启失败({exc})，尝试启动文件夹方案")
        return _write_vbs(cmd)


def sync_autostart_path_if_enabled() -> None:
    """若用户已启用开机自启且 exe 移动了位置，静默更新自启命令路径。"""
    cur = _registry_command()
    expected = build_autostart_command(minimized=True)
    if cur and cur != expected:
        if set_autostart(True):
            log("检测到程序路径变更，已自动更新开机自启路径")
