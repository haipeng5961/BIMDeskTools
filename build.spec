# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 精简打包配置：单文件、无控制台、排除无关 Qt 模块与多语言包."""

from pathlib import Path
import sys

ROOT = Path(SPECPATH)
PY_DLLS = Path(sys.base_prefix) / "DLLs"

# 需要保留的轻量翻译前缀
_KEEP_QM_PREFIXES = ("qt_zh_CN", "qtbase_zh_CN", "qt_en", "qtbase_en")

excludes = [
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtTest",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtHelp",
    "PySide6.QtPrintSupport",
    "PySide6.QtXml",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "matplotlib",
    "scipy",
    "pandas",
    "PIL",
]

hiddenimports = [
    "win32com.shell.shell",
    "win32com.client",
    "pythoncom",
    "pywintypes",
    "sounddevice",
    "numpy",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(ROOT / "assets" / "app.ico"), "assets")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# 过滤多余 Qt 翻译包与不需要的 WebEngine/PDF 动态库进一步瘦身
def _keep_entry(entry) -> bool:
    name = entry[0].replace("\\", "/")
    lower = name.lower()
    if "translations/" in lower and lower.endswith(".qm"):
        base = name.rsplit("/", 1)[-1]
        return any(base.startswith(p) for p in _KEEP_QM_PREFIXES)
    for bad in (
        "qt6webengine",
        "qt6quick",
        "qt6qml",
        "qt6pdf",
        "qt6multimedia",
        "qt63d",
        "qt6charts",
        "qt6opengl",
        "qt6designer",
        "qt6sql",
        "qt6test",
        "opengl32sw.dll",
        "d3dcompiler_47.dll",
    ):
        if bad in lower:
            return False
    return True

a.datas = [e for e in a.datas if _keep_entry(e)]
a.binaries = [e for e in a.binaries if _keep_entry(e)]

# 强制将 OpenSSL 等与当前 Python 原配的 DLL 替换为 sys.base_prefix/DLLs 下版本，
# 彻底避免 PyInstaller 误从系统 PATH 中的 Anaconda/Miniconda 抓入不兼容旧版 libssl/libcrypto
_fixed_binaries = []
_seen_dlls = set()
for entry in a.binaries:
    dest, src, kind = entry
    src_str = str(src)
    base_name = Path(dest).name
    py_match = PY_DLLS / base_name
    if base_name.lower() in ("libssl-3-x64.dll", "libcrypto-3-x64.dll") and py_match.exists():
        print(f"[build.spec] 强制使用 Python 原配 DLL: {base_name} -> {py_match}")
        _fixed_binaries.append((dest, str(py_match), kind))
        _seen_dlls.add(base_name.lower())
        continue
    if "anaconda" in src_str.lower() or "miniconda" in src_str.lower():
        if py_match.exists():
            print(f"[build.spec] 替换外部 Conda DLL: {base_name} ({src_str}) -> {py_match}")
            _fixed_binaries.append((dest, str(py_match), kind))
            _seen_dlls.add(base_name.lower())
            continue
        print(f"[build.spec] 剔除外部 Conda DLL: {base_name} ({src_str})")
        continue
    _fixed_binaries.append(entry)
    _seen_dlls.add(base_name.lower())

for req_dll in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
    py_dll = PY_DLLS / req_dll
    if req_dll.lower() not in _seen_dlls and py_dll.exists():
        print(f"[build.spec] 补充缺失 Python 原配 DLL: {req_dll} -> {py_dll}")
        _fixed_binaries.append((req_dll, str(py_dll), "BINARY"))

a.binaries = _fixed_binaries

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SolerTools",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "app.ico"),
)
