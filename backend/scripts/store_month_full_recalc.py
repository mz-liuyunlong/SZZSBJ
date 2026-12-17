"""结算利润（店铺 × 月）首次全量重算（方案 v0.8 §7A、导师回复 39）。脚本本身不调外部接口。

默认只演练：每个（店铺, 账单月）算完就回滚，打印结果。真写要同时满足：
- 环境变量 STORE_MONTH_FULL_RECALC_AUTHORIZED=true（负责人授权）
- 参数 --commit
- 结算利润自动重算已暂停（store_month_recalc），否则拒绝、什么都不写（退出码 3）
逐个「店铺 × 月」算、每个单独提交；中途断了重跑即可（内容没变不写新版本）。有失败的退出码 1。
可选 --store（逗号分隔店铺编号）、--month（YYYY-MM，逗号分隔）缩小范围。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.db.session import get_session_factory  # noqa: E402
from app.modules.settlement_profit.store_month.full_recalc import (  # noqa: E402
    REVIEW_COUNTS,
    commit_blockers,
    run,
    scope,
)

AUTHORIZATION_ENV = "STORE_MONTH_FULL_RECALC_AUTHORIZED"


def _months(value: str | None) -> list[date] | None:
    if not value:
        return None
    out = []
    for part in value.split(","):
        year, month = part.strip().split("-")
        out.append(date(int(year), int(month), 1))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", action="store_true", help="真写（还要授权环境变量）")
    parser.add_argument("--store", help="只算这些店铺（逗号分隔）")
    parser.add_argument("--month", help="只算这些账单月（YYYY-MM，逗号分隔）")
    args = parser.parse_args(argv)
    if args.commit and os.getenv(AUTHORIZATION_ENV, "").casefold() != "true":
        print("STORE_MONTH_FULL_RECALC_REQUIRES_AUTHORIZATION")
        return 2
    stores = [s for s in (args.store or "").split(",") if s.strip()] or None
    with get_session_factory()() as session:
        blockers = commit_blockers(session)
        if args.commit and blockers:
            session.rollback()
            print(f"STORE_MONTH_FULL_RECALC_BLOCKED {','.join(blockers)}")
            return 3
        pairs = scope(session, store_ids=stores, months=_months(args.month))
        session.rollback()
        report = run(session, pairs, commit=args.commit)
    print(f"mode={'commit' if args.commit else 'dry_run'}")
    print(f"store_months={report.total}")
    for status, count in sorted(report.by_status.items()):
        print(f"status_{status}={count}")
    print(f"failed={len(report.failed)}")
    # 上线统计（终审第 4 轮）：已审 → 待审、已审被删（应恒为 0）、
    # 已审标「不在账单里」、调整被自动作废
    print("review_counts（店铺:月 | 已审→待审 | 已审被删 | 已审标不在账单里 | 调整自动作废）")
    for label, counts in sorted(report.review_counts.items()):
        print(" | ".join([label, *(str(counts[name]) for name in REVIEW_COUNTS)]))
    for name in REVIEW_COUNTS:
        print(f"{name}_total={report.totals[name]}")
    print(f"commit_blockers={','.join(blockers) or 'none'}")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
