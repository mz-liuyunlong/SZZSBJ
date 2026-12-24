"""Opt-in WFS eligibility for store-month calculations and future month close."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.settlement_profit.order_review.calc import month_is_closed
from app.modules.settlement_profit.store_month.sources import Period
from app.modules.wfs_fees.models import WalmartWfsFeeLine, not_superseded
from app.modules.wfs_fees.period_read import read_periods
from app.modules.wfs_fees.period_review import PASSED, active_rules, annotate, covered, rule_for
from app.modules.wfs_fees.service import SOURCE_REF, lock_store


class WfsApprovalRequired(ValueError):
    def __init__(self, period_key: str, reason: str) -> None:
        self.period_key = period_key
        self.reason = reason
        super().__init__(f"WFS 账期 {period_key} 暂不可用（{reason}）")


def approved_periods(
    session: Session,
    *,
    store_id: str,
    bill_month: date,
    periods: list[Period],
    closing: bool = False,
    fingerprints: dict[str, str] | None = None,
    writing: bool = True,
) -> set[str]:
    """Return reviewed periods only. Unconfigured periods keep their original inputs."""
    rules = active_rules(session)
    if not any(r.profit_enabled for r in rules) or month_is_closed(
        session, store_id=store_id, bill_month=bill_month
    ):
        return set()
    keys = {
        p.key for p in periods if (rule := rule_for(rules, p.report_date)) and rule.profit_enabled
    }
    if not keys:
        return set()
    if writing:
        lock_store(session, store_id)
    result = read_periods(
        session,
        stores=[store_id],
        keys=sorted(keys),
        month=None,
        status=None,
        page=1,
        page_size=len(keys),
    )
    if len(result.items) != len(keys):
        raise WfsApprovalRequired(" / ".join(sorted(keys)), "账期发生变化")
    for row in result.items:
        key = row.report_key or ""
        if row.bill_month != bill_month.isoformat()[:7]:
            raise WfsApprovalRequired(key, "账单月发生变化")
        f = WalmartWfsFeeLine
        if (
            row.period_start_date
            and row.period_end_date
            and session.scalar(
                select(f.id)
                .where(
                    f.source_account_ref == SOURCE_REF,
                    f.store_id == store_id,
                    f.parent_line_id.is_(None),
                    f.missing_since.is_(None),
                    not_superseded(f.extra),
                    f.report_key.is_(None),
                    f.date_charged.between(row.period_start_date, row.period_end_date),
                )
                .limit(1)
            )
        ):
            raise WfsApprovalRequired(key, "存在未归期费用")
        if row.status == "no_fees" and covered(session, row):
            if fingerprints is not None:
                fingerprints[key] = "no_fees"
            continue
        annotate(session, row, rules, None)
        if row.blocker or row.review_status not in PASSED:
            raise WfsApprovalRequired(key, row.blocker or "待初审")
        if fingerprints is not None:
            fingerprints[key] = row.snapshot
        if closing and (row.review_status != "final_passed" or row.unresolved):
            raise WfsApprovalRequired(key, "待终审或归属未完成")
    return keys
