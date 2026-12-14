"""迁移环境不停用已有日志器（已知问题：测试顺序互相影响）。

测试在同一进程里跑迁移时，alembic 的 env.py 读 alembic.ini 配日志；
fileConfig 默认会把已经建好的日志器全部停用，之后的测试（如沃尔玛网关的审计日志断言）就收不到日志。
"""

from __future__ import annotations

import logging
from logging.config import fileConfig
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def test_env_keeps_existing_loggers_enabled() -> None:
    source = (BACKEND_ROOT / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "fileConfig(config.config_file_name, disable_existing_loggers=False)" in source


def test_reading_alembic_ini_that_way_leaves_an_app_logger_working(caplog) -> None:
    app_logger = logging.getLogger("szzsbj.walmart.gateway")
    root = logging.getLogger()
    saved = (root.level, list(root.handlers))
    try:
        fileConfig(BACKEND_ROOT / "alembic.ini", disable_existing_loggers=False)
        assert app_logger.disabled is False
    finally:
        root.setLevel(saved[0])
        root.handlers[:] = saved[1]
        app_logger.disabled = False
