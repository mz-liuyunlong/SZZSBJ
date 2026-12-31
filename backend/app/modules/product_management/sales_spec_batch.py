"""Owner-operated audit preview and transactional first load. No gateway calls."""

import argparse
import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from app.db.session import get_session_factory
from app.modules.integration_sync.models import (
    IntegrationInterface,
    IntegrationSyncConfig,
    IntegrationSyncRun,
    IntegrationSyncRunEvent,
)
from app.modules.product_management.models import ProductSalesSpec as Spec
from app.modules.product_management.models import utc_now
from app.modules.product_management.sales_spec_sync import HANDLER, KEY, PATH
from app.modules.product_management.sales_specs import digest, publish, targets
from app.modules.sku_detail.models import LingxingSkuIdentity as Identity

# Reviewed offline manifest with store/MSKU evidence, never committed to the repository.
APPROVED = "efbf5a367c0c2f4288e93b7973d3ed607d9f55ab6c817eb342ac83a523f00da5"


def register(session, account):
    interface = session.scalar(
        select(IntegrationInterface).filter_by(provider="walmart", interface_key=KEY)
    )
    if interface is None:
        interface = IntegrationInterface(
            provider="walmart",
            interface_key=KEY,
            display_name="产品销售规格补缺",
            method="GET",
            endpoint_path=PATH,
            handler_key=HANDLER,
            request_kind="id_batch_page",
            contract_version="v1",
            outbound_enabled=True,
        )
        session.add(interface)
        session.flush()
    if interface.handler_key != HANDLER or interface.endpoint_path != PATH:
        raise ValueError("contract mismatch")
    config = session.scalar(
        select(IntegrationSyncConfig)
        .filter_by(interface_id=interface.id, source_account_ref=account)
        .with_for_update()
    )
    if config is None:
        config = IntegrationSyncConfig(
            interface_id=interface.id,
            source_account_ref=account,
            is_enabled=False,
            schedule_enabled=False,
            schedule_cron="0 18 * * *",
            next_run_at=None,
            max_attempts=1,
        )
        session.add(config)
        session.flush()
    if config.schedule_enabled or config.is_enabled or config.next_run_at:
        raise ValueError("disable task before first load")
    return config


def preview(session, account, rows):
    live = targets(session, account, {r["sku"] for r in rows})
    plan = {}
    seen = 0
    for row in rows:
        target = live.get(row["sku"])
        if not target:
            continue
        seen += 1
        if target.name != row["name"] or not set(map(tuple, row["listings"])) <= set(
            target.listings
        ):
            continue
        plan[target.sku] = (target, row["fields"], row["source"], row["evidence"])
    return seen, plan


def execute(session, account, rows, actor, confirmation):
    seen, plan = preview(session, account, rows)
    signature = digest([account, seen, plan, actor])
    report = dict(
        candidates=len(rows),
        seen=seen,
        eligible=len(plan),
        skipped=len(rows) - len(plan),
        preview=signature,
    )
    if not confirmation:
        return report
    if confirmation != signature:
        raise ValueError("preview changed")
    if not plan:
        return report | {"written": 0}
    config = register(session, account)
    batch = uuid4()
    now = utc_now()
    written = publish(session, account, plan, batch, actor, "首批八店销售规格补缺")
    if written != len(plan):
        raise ValueError("targets changed")
    run = IntegrationSyncRun(
        id=batch,
        config_id=config.id,
        interface_id=config.interface_id,
        provider="walmart",
        interface_key=KEY,
        source_account_ref=account,
        trigger_type="import",
        status="succeeded",
        idempotency_key=f"{KEY}:{signature}",
        requested_by=actor,
        queued_at=now,
        started_at=now,
        finished_at=utc_now(),
        records_seen=seen,
        records_written=written,
        reason="首批八店销售规格补缺",
    )
    session.add(run)
    session.flush()
    session.add(
        IntegrationSyncRunEvent(
            run_id=batch,
            sequence_no=1,
            event_type="state_transition",
            to_status="succeeded",
            message_code="SALES_SPEC_IMPORT",
            actor_ref=actor,
            safe_details={
                "records_seen": seen,
                "records_written": written,
                "skipped": len(rows) - written,
                "candidates": len(rows),
            },
        )
    )
    return report | {"batch": str(batch), "written": written}


def revoke(session, account, batch, actor, confirmation):
    specs = session.scalars(
        select(Spec)
        .where(
            Spec.batch_id == batch,
            Spec.source_account_ref == account,
            Spec.revoked_at.is_(None),
            Spec.origin.in_(["direct", "dual", "incremental"]),
            Spec.value == Spec.original_value,
        )
        .order_by(Spec.identity_id)
        .with_for_update()
    ).all()
    signature = digest([account, batch, actor, [(s.identity_id, s.value) for s in specs]])
    if confirmation:
        if confirmation != signature:
            raise ValueError("withdrawal preview changed")
        for spec in specs:
            spec.revoked_at = utc_now()
            spec.revoked_by = actor
    return dict(eligible=len(specs), preview=signature, revoked=len(specs) if confirmation else 0)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest", type=Path)
    mode.add_argument("--revoke", type=UUID)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--confirm")
    args = parser.parse_args()
    if not args.actor.strip() or len(args.actor) > 128:
        raise ValueError("actor required")
    with get_session_factory()() as session, session.begin():
        account = session.scalars(
            select(Identity.source_account_ref).where(Identity.is_active.is_(True)).distinct()
        ).one()
        if args.revoke:
            result = revoke(session, account, args.revoke, args.actor, args.confirm)
        else:
            data = args.manifest.read_bytes()
            if hashlib.sha256(data).hexdigest() != APPROVED:
                raise ValueError("not the reviewed manifest")
            result = execute(session, account, json.loads(data), args.actor, args.confirm)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
