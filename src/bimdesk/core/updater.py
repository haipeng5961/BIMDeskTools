"""GitHub Release 自动检查更新与绿色便携一键原地升级模块."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import requests
from PySide6.QtCore import QObject, QThread, Signal

from bimdesk import APP_VERSION
from bimdesk.core.logger import log

GITHUB_REPO = "haipeng5961/BIMDeskTools"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LATEST_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"


def extract_tag_from_release_url(final_url: str) -> str:
    """从 GitHub /releases/latest 跳转后的最终 URL 中提取 tag（如 /releases/tag/v1.1.0 -> v1.1.0）。"""
    m = re.search(r"/releases/tag/([^/?#]+)", str(final_url or ""))
    return m.group(1).strip() if m else ""


def parse_version(ver: str) -> tuple[int, ...]:
    """将 'v1.2.3' / '1.0.0' 等版本号解析为整数元组。"""
    nums = re.findall(r"\d+", str(ver or ""))
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums[:4])


def is_newer_version(remote: str, current: str = APP_VERSION) -> bool:
    """比较远端版本号是否高于当前版本。"""
    r = parse_version(remote)
    c = parse_version(current)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def pick_release_exe_asset(release: dict[str, Any]) -> dict[str, Any] | None:
    """从 Release 资产列表中优先选择 SolerTools.exe，其次任意 .exe。"""
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    fallback: dict[str, Any] | None = None
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip().lower()
        url = str(item.get("browser_download_url", "")).strip()
        if not url or not name.endswith(".exe"):
            continue
        if name == "solertools.exe":
            return item
        if fallback is None:
            fallback = item
    return fallback


def _clean_relaunch_env() -> dict[str, str]:
    """清理 PyInstaller 注入的 _MEIPASS2 / _PYI_* 变量，避免新版重启时误读旧临时目录。"""
    env = os.environ.copy()
    for key in list(env.keys()):
        upper = key.upper()
        if upper.startswith("_MEI") or upper.startswith("_PYI_") or upper in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(key, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def build_update_script(current_exe: Path, new_exe: Path, pid: int) -> str:
    """生成绿色便携原地替换脚本（不修改用户 config.json，替换后干净环境自动重启新版）。"""
    cur = str(current_exe)
    nxt = str(new_exe)
    work = str(current_exe.parent)
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        "set \"_MEIPASS2=\"\r\n"
        "set \"PYINSTALLER_RESET_ENVIRONMENT=1\"\r\n"
        f"set \"PID={int(pid)}\"\r\n"
        f"set \"CUR={cur}\"\r\n"
        f"set \"NEW={nxt}\"\r\n"
        f"set \"WORK={work}\"\r\n"
        "set /a TRIES=0\r\n"
        ":wait_loop\r\n"
        "tasklist /FI \"PID eq %PID%\" 2>nul | find \"%PID%\" >nul\r\n"
        "if not errorlevel 1 (\r\n"
        "    set /a TRIES+=1\r\n"
        "    if %TRIES% GEQ 30 goto do_replace\r\n"
        "    timeout /t 1 /nobreak >nul\r\n"
        "    goto wait_loop\r\n"
        ")\r\n"
        ":do_replace\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        "move /Y \"%NEW%\" \"%CUR%\" >nul 2>nul\r\n"
        "if errorlevel 1 (\r\n"
        "    copy /Y \"%NEW%\" \"%CUR%\" >nul 2>nul\r\n"
        "    del /F /Q \"%NEW%\" >nul 2>nul\r\n"
        ")\r\n"
        "if exist \"%CUR%\" (\r\n"
        "    start \"\" /D \"%WORK%\" \"%CUR%\"\r\n"
        ")\r\n"
        "del /F /Q \"%~f0\" >nul 2>nul\r\n"
    )


def launch_self_replace(new_exe: Path) -> tuple[bool, str]:
    """在打包模式下写出并启动后台批处理脚本，随后由调用方退出当前进程完成原地升级。"""
    if not getattr(sys, "frozen", False):
        return False, "当前为源码运行模式，请直接执行 git pull 更新"
    if not new_exe.exists() or new_exe.stat().st_size < 1024 * 1024:
        return False, "下载的更新文件不完整，已取消替换"
    current_exe = Path(sys.executable).resolve()
    try:
        fd, bat_path_str = tempfile.mkstemp(prefix="solertools_update_", suffix=".bat")
        os.close(fd)
        bat_path = Path(bat_path_str)
        script = build_update_script(current_exe, new_exe.resolve(), os.getpid())
        bat_path.write_text(script, encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat_path)],
            creationflags=flags,
            close_fds=True,
            env=_clean_relaunch_env(),
        )
        log(f"已启动更新替换脚本: {bat_path}")
        return True, "正在替换并重启新版…"
    except Exception as exc:
        log(f"启动更新替换脚本失败: {exc}")
        return False, f"启动更新脚本失败：{exc}"


class UpdateCheckWorker(QThread):
    """后台查询 GitHub Latest Release 信息。"""

    found = Signal(dict)  # {has_update, version, notes, html_url, asset_name, download_url, size}
    failed = Signal(str, bool)  # (message, is_no_release)

    def __init__(self, current_version: str = APP_VERSION, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._current = current_version

    def _fallback_web_check(self) -> None:
        """API 遇到 403 限流时，改走 GitHub 网页版 /releases/latest 跳转（不消耗 API 配额）。"""
        try:
            r = requests.get(
                RELEASES_LATEST_WEB_URL,
                headers={"User-Agent": f"SolerTools/{self._current}"},
                allow_redirects=True,
                timeout=10,
            )
        except Exception as exc:
            self.failed.emit(f"检查更新失败，请检查网络连接：{exc}", False)
            return

        if r.status_code == 404:
            self.failed.emit("GitHub 暂未发布 Release 版本", True)
            return
        if r.status_code != 200:
            self.failed.emit(f"检查更新失败（HTTP {r.status_code}）", False)
            return

        tag = extract_tag_from_release_url(r.url)
        if not tag:
            self.failed.emit("GitHub 暂未发布 Release 版本", True)
            return

        dl_url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/SolerTools.exe"
        self.found.emit(
            {
                "has_update": is_newer_version(tag, self._current),
                "version": tag.lstrip("vV"),
                "tag_name": tag,
                "notes": "（GitHub API 限流，已通过网页通道检测到新版）",
                "html_url": r.url,
                "asset_name": "SolerTools.exe",
                "download_url": dl_url,
                "size": 0,
            }
        )

    def run(self) -> None:
        try:
            r = requests.get(
                RELEASES_API_URL,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"SolerTools/{self._current}",
                },
                timeout=10,
            )
        except Exception as exc:
            self.failed.emit(f"检查更新失败，请检查网络连接：{exc}", False)
            return

        if r.status_code == 403:
            # 常见于代理共享出口 IP 触发 GitHub API 60次/小时未认证限流，自动走网页通道兜底
            log("GitHub API 返回 403 限流，自动回退网页 /releases/latest 通道检查更新")
            self._fallback_web_check()
            return
        if r.status_code == 404:
            self.failed.emit("GitHub 暂未发布 Release 版本", True)
            return
        if r.status_code != 200:
            self.failed.emit(f"检查更新失败（HTTP {r.status_code}）", False)
            return

        try:
            data = r.json()
        except Exception as exc:
            self.failed.emit(f"解析更新信息失败：{exc}", False)
            return

        tag = str(data.get("tag_name") or "").strip()
        if not tag:
            self.failed.emit("未获取到有效版本号", False)
            return
        asset = pick_release_exe_asset(data)
        self.found.emit(
            {
                "has_update": is_newer_version(tag, self._current),
                "version": tag.lstrip("vV"),
                "tag_name": tag,
                "notes": str(data.get("body") or "").strip(),
                "html_url": str(data.get("html_url") or RELEASES_PAGE_URL).strip(),
                "asset_name": str((asset or {}).get("name") or ""),
                "download_url": str((asset or {}).get("browser_download_url") or ""),
                "size": int((asset or {}).get("size") or 0),
            }
        )


class UpdateDownloadWorker(QThread):
    """后台流式下载新版 exe 到同目录临时文件。"""

    progress = Signal(int, int)  # (downloaded, total)
    completed = Signal(str)  # temp_file_path
    failed = Signal(str)

    def __init__(
        self,
        download_url: str,
        dest_path: Path,
        expected_size: int = 0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._url = download_url
        self._dest = dest_path
        self._expected_size = expected_size

    def run(self) -> None:
        try:
            with requests.get(self._url, stream=True, timeout=30) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or self._expected_size or 0)
                downloaded = 0
                self._dest.parent.mkdir(parents=True, exist_ok=True)
                with open(self._dest, "wb") as f:
                    for chunk in r.iter_content(chunk_size=128 * 1024):
                        if self.isInterruptionRequested():
                            raise RuntimeError("已取消下载")
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        self.progress.emit(downloaded, total)
        except Exception as exc:
            try:
                self._dest.unlink(missing_ok=True)
            except OSError:
                pass
            self.failed.emit(f"下载失败：{exc}")
            return

        if downloaded < 1024 * 1024:
            try:
                self._dest.unlink(missing_ok=True)
            except OSError:
                pass
            self.failed.emit("下载文件异常过小，已中止更新")
            return

        if self._expected_size > 0 and downloaded != self._expected_size:
            try:
                self._dest.unlink(missing_ok=True)
            except OSError:
                pass
            self.failed.emit("下载文件大小校验不一致，请重试")
            return

        self.completed.emit(str(self._dest))
