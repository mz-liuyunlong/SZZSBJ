"""WFS 建货件 · 店铺子服务器执行脚本。

已搬到公共层 ``app.integrations.walmart.store_server.store_exec``（2026-12-12，方案乙）。
本文件是那个模块的**别名**（PMC 代码AI 条件 C1）；装到子服务器的是公共的 ``store_exec.py``
（目标文件名仍是 ``wfs_store_exec.py``，C2）。改执行脚本要 PMC 代码AI 一起审。
"""

import sys

from app.integrations.walmart.store_server import store_exec as _impl

sys.modules[__name__] = _impl
