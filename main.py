"""SolerTools 启动入口."""

from __future__ import annotations

import sys
from pathlib import Path

# 确保源码模式下能找到 src/bimdesk
_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.exists() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from bimdesk.app import run


if __name__ == "__main__":
    raise SystemExit(run())
