"""Only called for task runs filtered by the authenticated source scope."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.integration_sync.schemas import AdsExecution, AdsStep, SyncRunRead

from .schemas import ADVERTISERS, KEY


def timeline(db: Session, rid: UUID) -> list[AdsStep]:
    from .daily import STEPS

    result = []
    for row in db.execute(
        text("""select occurred_at,message_code,safe_details
        from gov_integration_sync_run_events where run_id=:id and event_type='ads_step'
        order by sequence_no limit 200"""),
        dict(id=rid),
    ):
        if row.message_code not in STEPS:
            continue
        fields = row.safe_details or {}
        result.append(
            AdsStep(
                at=row.occurred_at,
                action=STEPS[row.message_code],
                elapsed_ms=fields.get("elapsed", 0),
                count=fields.get("count", 0),
                http=fields.get("http", 0),
            )
        )
    return result


def attach_daily(db: Session, runs: list[SyncRunRead]) -> None:
    refs = {"ads:" + code for code in ADVERTISERS}
    visible = {
        r.id: r
        for r in runs
        if r.interface_key == KEY and r.provider == "walmart" and r.source_account_ref in refs
    }
    if not visible:
        return
    from .daily import ERRORS, STEPS

    for row in db.execute(
        text("""
        SELECT r.id, a.receipt, e.message_code, e.occurred_at, s.name
        FROM gov_integration_sync_runs r
        LEFT JOIN gov_ads_billing_attempts a ON a.run_id=r.id
        LEFT JOIN LATERAL (SELECT message_code,occurred_at FROM gov_integration_sync_run_events
            WHERE run_id=r.id AND event_type='ads_step' ORDER BY sequence_no DESC LIMIT 1) e ON true
        LEFT JOIN LATERAL (SELECT min(btrim(store_name)) AS name FROM dim_lingxing_stores
            WHERE source_account_ref='primary' AND (lower(platform_code)='walmart'
            OR lower(platform_code_raw)='walmart'
            OR lower(platform_name_raw) IN ('walmart','沃尔玛'))
            AND btrim(store_name) LIKE split_part(r.source_account_ref,':',2)||'-%'
            HAVING count(*)=1) s ON true WHERE r.id=ANY(:ids)
    """),
        dict(ids=list(visible)),
    ):
        run = visible[row.id]
        code = run.source_account_ref[4:]
        receipt = row.receipt or {}
        status = STEPS.get(row.message_code, "专机已领取")
        if run.status == "queued":
            status = "等待专机领取"
        elif run.status == "succeeded":
            status = "已入库" if run.records_written else "核对无变化"
            if run.trigger_type == "import":
                status = "历史导入回执"
        elif run.status in ("failed", "canceled"):
            status = (
                "专机心跳超时"
                if run.error_code == "SYNC_LOCK_LEASE_EXPIRED"
                else ERRORS.get((run.error_code or "").removeprefix("ADS_").lower(), "执行未完成")
            ) + " · 未入库"
        run.ads_billing_progress = status
        run.ads_execution = AdsExecution(
            store=row.name or code,
            captured_at=receipt.get("captured_at"),
            progress=status,
            received_at=run.finished_at or row.occurred_at or run.started_at or run.queued_at,
            **{
                k: receipt.get(k) if run.status == "succeeded" else None
                for k in ("inserted", "updated", "unchanged", "lines")
            },
        )
