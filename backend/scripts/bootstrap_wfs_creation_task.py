"""登记「WFS 创建结果拉取」任务（PMC · WFS 待创建货件 C2b，幂等）。不调 Walmart。

用法（发版时刘云龙执行）：
    WFS_CREATION_TASK_BOOTSTRAP_AUTHORIZED=true \
        python scripts/bootstrap_wfs_creation_task.py <来源账号>

<来源账号> = 国内仓打包单的 source_account_ref（和国内仓同步任务同一个）。登记后配置是开的
（「确认创建」能马上建一次运行），每 3 分钟的定时默认关，上线时在任务中心打开。
是否真的调 Walmart 仍由服务器变量 WFS_CREATION_MODE 决定（默认 off）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.pmc_wfs.creation_task import bootstrap  # noqa: E402

AUTHORIZATION_ENV = "WFS_CREATION_TASK_BOOTSTRAP_AUTHORIZED"


def main(argv: list[str]) -> int:
    if os.getenv(AUTHORIZATION_ENV, "").casefold() != "true":
        print("WFS_CREATION_TASK_BOOTSTRAP_REQUIRES_AUTHORIZATION")
        return 2
    if len(argv) != 2 or not argv[1].strip():
        print("usage: bootstrap_wfs_creation_task.py <source_account_ref>")
        return 2
    try:
        with get_session_factory()() as session:
            interface_status, config_status = bootstrap(session, argv[1])
    except ValueError as error:
        print(str(error))
        return 2
    except Exception:
        print("WFS_CREATION_TASK_BOOTSTRAP_FAILED")
        return 1
    print(f"interface_status={interface_status}")
    print(f"sync_config_status={config_status}")
    print("config_enabled=true schedule_enabled=false schedule_cron=*/3 * * * *")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
