"""统一日志、崩溃捕获与路径工具."""

from __future__ import annotations

import faulthandler
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import TextIO

from bimdesk import APP_ID

_lock = threading.Lock()
_log_file: TextIO | None = None
_log_path: Path | None = None
_data_dir_cache: Path | None = None
_MAX_LOG_BYTES = 5 * 1024 * 1024


def app_dir() -> Path:
    """返回程序所在目录（打包后为 exe 目录，源码运行为项目根目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # src/bimdesk/core/logger.py -> 项目根目录
    return Path(__file__).resolve().parents[3]


def resource_path(rel_path: str) -> Path:
    """返回打包或源码模式下的资源路径。"""
    base = Path(getattr(sys, "_MEIPASS", app_dir()))
    candidate = base / rel_path
    if candidate.exists():
        return candidate
    return app_dir() / rel_path


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_test_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def data_dir() -> Path:
    """便携优先：exe 同目录可写则用同目录，否则回退至 %LOCALAPPDATA%\\BIMDeskTools。"""
    global _data_dir_cache
    if _data_dir_cache is not None:
        return _data_dir_cache

    base = app_dir()
    if _is_dir_writable(base):
        _data_dir_cache = base
        return base

    fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_ID
    fallback.mkdir(parents=True, exist_ok=True)
    _data_dir_cache = fallback
    return fallback


def get_log_path() -> Path:
    global _log_path
    if _log_path is None:
        _log_path = data_dir() / "运行日志.txt"
    return _log_path


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > _MAX_LOG_BYTES:
            old = path.with_name("运行日志.old.txt")
            old.unlink(missing_ok=True)
            path.replace(old)
    except Exception:
        pass


def install_loggers() -> Path:
    """初始化日志文件、faulthandler 以及全局异常钩子。"""
    global _log_file
    path = get_log_path()
    try:
        _rotate_if_needed(path)
        _log_file = open(path, "a", encoding="utf-8", buffering=1)
        _log_file.write(f"\n===== 启动 {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        _log_file.flush()
    except Exception:
        _log_file = None

    if _log_file is not None:
        try:
            faulthandler.enable(file=_log_file, all_threads=True)
        except Exception:
            pass

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log(f"[未捕获异常]\n{msg.rstrip()}")

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        msg = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        name = args.thread.name if args.thread else "unknown"
        log(f"[线程异常:{name}]\n{msg.rstrip()}")

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        tags = {
            QtMsgType.QtWarningMsg: "WARN",
            QtMsgType.QtCriticalMsg: "CRIT",
            QtMsgType.QtFatalMsg: "FATAL",
        }

        def _qt_handler(mode, ctx, message) -> None:
            tag = tags.get(mode)
            if not tag:
                return
            log(f"[Qt:{tag}] {message}")
            if mode == QtMsgType.QtFatalMsg and _log_file is not None:
                try:
                    faulthandler.dump_traceback(file=_log_file, all_threads=True)
                except Exception:
                    pass

        qInstallMessageHandler(_qt_handler)
    except Exception:
        pass

    return path


def log(msg: str) -> None:
    """线程安全写入一行运行日志。"""
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {msg}\n"
    with _lock:
        if _log_file is not None:
            try:
                _log_file.write(line)
                _log_file.flush()
                return
            except Exception:
                pass
        try:
            sys.stderr.write(line)
        except Exception:
            pass


def close_loggers() -> None:
    global _log_file
    with _lock:
        if _log_file is not None:
            try:
                _log_file.flush()
                _log_file.close()
            except Exception:
                pass
            _log_file = None
