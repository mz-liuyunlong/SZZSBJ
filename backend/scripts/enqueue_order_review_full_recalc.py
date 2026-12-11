"""PR-B 上线：补齐订单审核复审指纹，再把全部期放进重算队列（PRP §6-2）。脚本本身不调外部接口。

默认只演练：同一事务里做完两步、打印行数后回滚。真写要同时满足：
- 环境变量 ORDER_REVIEW_FULL_RECALC_AUTHORIZED=true（负责人授权）
- 参数 --commit
幂等：review_hash 只补为空的；重复入队只更新队列行，不新增。
真写前强制检查（刘云龙终审）：自动重算必须已暂停、没有还在算的期，否则拒绝、什么都不写
（退出码 3）；演练也打印检查结果。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.settlement_profit.order_review.full_recalc import (  # noqa: E402
    backfill_review_hash,
    commit_blockers,
    enqueue_all_periods,
)
from app.modules.settlement_profit.order_review.recalc_control import (  # noqa: E402
    SOURCE_REF,
    is_paused,
)

AUTHORIZATION_ENV = "ORDER_REVIEW_FULL_RECALC_AUTHORIZED"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", action="store_true", help="真写（还要授权环境变量）")
    args = parser.parse_args(argv)
    if args.commit and os.getenv(AUTHORIZATION_ENV, "").casefold() != "true":
        print("ORDER_REVIEW_FULL_RECALC_REQUIRES_AUTHORIZATION")
        return 2
    with get_session_factory()() as session:
        blockers = commit_blockers(session)
        if args.commit and blockers:
            session.rollback()
            print(f"ORDER_REVIEW_FULL_RECALC_BLOCKED {','.join(blockers)}")
            return 3
        filled = backfill_review_hash(session, source_account_ref=SOURCE_REF)
        queued = enqueue_all_periods(session, source_account_ref=SOURCE_REF)
        paused = is_paused(session)
        if args.commit:
            session.commit()
        else:
            session.rollback()
    print(f"mode={'commit' if args.commit else 'dry_run'}")
    print(f"review_hash_filled={filled}")
    print(f"periods_queued={queued}")
    print(f"recalc_paused={'true' if paused else 'false'}")
    print(f"commit_blockers={','.join(blockers) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
