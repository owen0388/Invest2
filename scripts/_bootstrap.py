"""脚本公共引导：把 ``backend`` 加入 sys.path 并初始化日志。

所有 scripts/*.py 第一行 ``from _bootstrap import bootstrap``，保证无论从项目
根目录还是 scripts 目录执行都能正确导入 ``app.*``。
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def bootstrap(level: str | None = None):
    """返回 Settings，并完成日志初始化。"""
    from app.core.config import get_settings
    from app.core.logging import setup_logging

    settings = get_settings()
    setup_logging(level or settings.log_level, settings.logs_dir / "invest2.log", force=True)
    settings.ensure_dirs()
    return settings


__all__ = ["PROJECT_ROOT", "BACKEND_DIR", "bootstrap"]
