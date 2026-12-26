# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 精简打包配置：单文件、无控制台、排除无关 Qt 模块与多语言包."""

from pathlib import Path

ROOT = Path(SPECPATH)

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

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="BIM效率助手",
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
