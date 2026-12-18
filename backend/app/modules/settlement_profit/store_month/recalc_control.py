"""结算利润（店铺 × 月）自动重算的暂停开关。

共用 ops_settlement_recalc_control，自己一行 store_month_recalc（迁移 0121，方案 v0.8 §3 第 6 条）。
规矩同订单审核：暂停时照常入队、不领取；页面手动重算不受暂停限制。
SP-1 只读状态；暂停 / 恢复的页面接口随自动消费一起做。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.models import STORE_MONTH_CONTROL_KEY, OpsSettlementRecalcControl


def is_paused(session: Session) -> bool:
    """只读；没有开关行按未暂停。"""
    return bool(
        session.scalar(
            select(OpsSettlementRecalcControl.paused).where(
                OpsSettlementRecalcControl.control_key == STORE_MONTH_CONTROL_KEY
            )
        )
    )


def paused_for_claim(session: Session) -> bool:
    """领取前在领取事务里 FOR SHARE 锁开关行再判断（同订单审核，和暂停的 FOR UPDATE 互斥）。"""
    return bool(
        session.scalar(
            select(OpsSettlementRecalcControl.paused)
            .where(OpsSettlementRecalcControl.control_key == STORE_MONTH_CONTROL_KEY)
            .with_for_update(read=True)
        )
    )
