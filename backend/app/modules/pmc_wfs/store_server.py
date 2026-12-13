"""PMC · WFS 建货件的写入线路（C2c）。

已搬到公共层 ``app.integrations.walmart.store_server.transport``（2026-12-12，方案乙）。
本文件是那个模块的**别名**（PMC 代码AI 条件 C1）：PMC 的 import、下划线名字、monkeypatch、
``walmart_gateway.py`` 运行时的 ``from app.modules.pmc_wfs.store_server import ...`` 全部照旧，
行为一点不变。
"""

import sys

from app.integrations.walmart.store_server import transport as _impl

sys.modules[__name__] = _impl
