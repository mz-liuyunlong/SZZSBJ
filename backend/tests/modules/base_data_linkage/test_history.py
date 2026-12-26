"""Exercise date discovery and durable page expansion in a synthetic SQLite DB."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.modules.base_data_linkage import queue as q
from app.modules.base_data_linkage.consumer import staged_processor
from app.modules.base_data_linkage.dispatch import drain_batch
from app.modules.base_data_linkage.history import (
    DAY_SOURCES,
    DateRange,
    date_page,
    expand_intent,
    scope_ranges,
    seed_account,
)
from app.modules.base_data_linkage.models import change_intents, recalc_work

OLD = date(2020, 1, 1)
MID = date(2024, 6, 1)
NEW = date(2026, 11, 30)


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(q.release_policy, "OPERATING_LINKAGE_RELEASED", True)
    clock = datetime(2026, 12, 14, tzinfo=UTC)
    monkeypatch.setattr(q, "_now", lambda session: clock)
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    tables = [
        sa.Table(
            name, metadata, sa.Column("source_account_ref", sa.String()), sa.Column(day, sa.Date())
        )
        for name, day in DAY_SOURCES
    ]
    with engine.begin() as conn:
        metadata.create_all(conn)
        change_intents.create(conn)
        recalc_work.create(conn)
        for table in tables:
            col = list(table.c)[1].name
            conn.execute(
                table.insert(),
                [
                    {"source_account_ref": "a", col: OLD},
                    {"source_account_ref": "a", col: MID},
                    {"source_account_ref": "b", col: NEW},
                ],
            )
        conn.execute(tables[-1].insert(), {"source_account_ref": "a", "business_date_la": NEW})
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_all_history_including_mart_only_and_account_isolation(ctx):
    assert date_page(ctx, account="a", ranges=(DateRange(None, None),), cursor=None) == (
        OLD,
        MID,
        NEW,
    )
    assert date_page(ctx, account="b", ranges=(DateRange(None, None),), cursor=None) == (NEW,)


def test_disjoint_old_new_ranges(ctx):
    ranges = (DateRange(OLD, OLD + timedelta(days=1)), DateRange(NEW, NEW + timedelta(days=1)))
    assert date_page(ctx, account="a", ranges=ranges, cursor=None) == (OLD, NEW)


def test_half_open_month_and_cursor(ctx):
    ranges = (DateRange(date(2024, 6, 1), date(2026, 11, 30)),)
    assert date_page(ctx, account="a", ranges=ranges, cursor=None) == (MID,)
    assert date_page(ctx, account="a", ranges=ranges, cursor=MID) == ()


def test_keyset_pagination(ctx):
    ranges = (DateRange(None, None),)
    assert date_page(ctx, account="a", ranges=ranges, cursor=None, limit=1) == (OLD, MID)
    assert date_page(ctx, account="a", ranges=ranges, cursor=OLD, limit=1) == (MID, NEW)
    assert date_page(ctx, account="a", ranges=ranges, cursor=NEW, limit=1) == ()


def test_seed_idempotent(ctx):
    a = seed_account(ctx, account="a", plan_key="reviewed-1")
    assert a == seed_account(ctx, account="a", plan_key="reviewed-1")
    assert a != seed_account(ctx, account="b", plan_key="reviewed-1")
    ctx.rollback()
    assert ctx.scalar(sa.select(sa.func.count()).select_from(change_intents)) == 0


def test_expand_pages_and_all_work(ctx):
    seed_account(ctx, account="a", plan_key="reviewed-1")
    ctx.commit()

    def process(session, claim, payload):
        if claim.queue == "work":
            # Synthetic consumer only; no business DB involved.
            return True
        return expand_intent(session, claim, payload, page_size=1)

    result = drain_batch(
        ctx, account="a", process=process, fence=lambda: None, progress=lambda *args: None, limit=20
    )
    assert result.errors == 0
    rows = ctx.execute(
        sa.select(recalc_work.c.target_kind, recalc_work.c.scope_key, recalc_work.c.status)
    ).all()
    assert set(rows) == {("operating_day", day.isoformat(), "done") for day in (OLD, MID, NEW)} | {
        ("listing_current", "current", "done"),
        ("product_current", "current", "done"),
    }
    assert ctx.scalar(sa.select(change_intents.c.cursor_date)) == NEW
    assert ctx.scalar(sa.select(change_intents.c.status)) == "done"


def test_expansion_atomic_rollback(ctx):
    seed_account(ctx, account="a", plan_key="reviewed-1")
    ctx.commit()
    claim = q.claim_next(ctx, queue="intent", source_account_ref="a")
    assert claim is not None
    ctx.commit()
    expand_intent(ctx, claim, q.read_claim(ctx, claim), page_size=1)
    ctx.rollback()
    assert ctx.scalar(sa.select(sa.func.count()).select_from(recalc_work)) == 0
    assert ctx.scalar(sa.select(change_intents.c.cursor_date)) is None


@pytest.mark.parametrize("scope", [{}, {"account_wide": True}, "bad"])
def test_invalid_scope_rejected(scope):
    with pytest.raises(ValueError):
        scope_ranges({"source_kind": "sku_detail", "new_scope": scope})


def test_actual_wfs_not_approved():
    with pytest.raises(ValueError, match="SOURCE_NOT_APPROVED"):
        scope_ranges(
            {
                "source_kind": "wfs_actual",
                "new_scope": q.ImpactScope(account_wide=True).payload(),
            }
        )


def test_dispatches_three_work_kinds():
    session, day, listing, product = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    plan = MagicMock()
    identity_id = uuid4()
    processor = staged_processor(
        operating=day, listing=listing, plan_products=plan, product=product
    )
    claim = q.Claim("work", uuid4(), "a", 1, uuid4(), 1)
    for kind, key in [
        ("operating_day", OLD.isoformat()),
        ("listing_current", "current"),
        ("product_current", "current"),
        ("product_current", str(identity_id)),
    ]:
        assert processor(
            session, claim, {"source_account_ref": "a", "target_kind": kind, "scope_key": key}
        )
    day.assert_called_once_with(session, "a", OLD)
    listing.assert_called_once_with(session, "a")
    plan.assert_called_once_with(session, claim)
    product.assert_called_once_with(session, "a", identity_id)


def test_processor_account_scope_and_unknown_target():
    handler = MagicMock()
    processor = staged_processor(
        operating=handler, listing=handler, plan_products=handler, product=handler
    )
    claim = q.Claim("work", uuid4(), "a", 1, uuid4(), 1)
    for account, kind in [("b", "listing_current"), ("a", "finance")]:
        with pytest.raises(ValueError):
            processor(
                MagicMock(),
                claim,
                {"source_account_ref": account, "target_kind": kind, "scope_key": "current"},
            )
    handler.assert_not_called()


def test_no_sales_still_queues_current_projection(ctx):
    seed_account(ctx, account="empty", plan_key="reviewed-1")
    ctx.commit()
    claim = q.claim_next(ctx, queue="intent", source_account_ref="empty")
    assert claim is not None
    ctx.commit()
    assert expand_intent(ctx, claim, q.read_claim(ctx, claim))
    kinds = set(ctx.scalars(sa.select(recalc_work.c.target_kind)))
    assert kinds == {"listing_current", "product_current"}


def test_commission_uses_old_and_new_dates(ctx):
    q.record_intent(
        ctx,
        source_account_ref="a",
        source_kind="commission",
        source_event_key="commission-1",
        old_scope=q.ImpactScope(
            store_ids=("old-store",), date_from=OLD, date_to_exclusive=OLD + timedelta(days=1)
        ),
        new_scope=q.ImpactScope(
            store_ids=("new-store",), date_from=NEW, date_to_exclusive=NEW + timedelta(days=1)
        ),
    )
    ctx.commit()
    claim = q.claim_next(ctx, queue="intent", source_account_ref="a")
    assert claim is not None
    ctx.commit()
    assert expand_intent(ctx, claim, q.read_claim(ctx, claim))
    assert set(ctx.execute(sa.select(recalc_work.c.target_kind, recalc_work.c.scope_key))) == {
        ("operating_day", OLD.isoformat()),
        ("operating_day", NEW.isoformat()),
    }


def test_official_sem_only_candidate(ctx):
    from app.modules.integration_sync.data_pages_sem_source import HISTORY_ACCOUNT, OFFICIAL_START

    metadata = sa.MetaData()
    perf = sa.Table(
        "ods_walmart_sem_performance_daily",
        metadata,
        sa.Column("source_account_ref", sa.String),
        sa.Column("store_id", sa.String),
        sa.Column("report_date", sa.Date),
        sa.Column("report_request_id", sa.String),
        sa.Column("missing_since", sa.DateTime(timezone=True)),
        sa.Column("ad_spend", sa.Numeric),
    )
    report = sa.Table(
        "ods_walmart_sem_report_requests",
        metadata,
        sa.Column("source_account_ref", sa.String),
        sa.Column("store_id", sa.String),
        sa.Column("request_id", sa.String),
        sa.Column("status", sa.String),
        sa.Column("row_count", sa.Integer),
        sa.Column("csv_sha256", sa.String),
        sa.Column("data_start_date", sa.Date),
        sa.Column("data_end_date", sa.Date),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    metadata.create_all(ctx.connection())
    now = datetime(2026, 12, 14, tzinfo=UTC)
    start = OFFICIAL_START
    days = [start + timedelta(days=i) for i in range(6)]
    evidence = dict(
        source_account_ref=HISTORY_ACCOUNT,
        store_id="s",
        request_id="valid",
        status="downloaded",
        row_count=1,
        csv_sha256="a" * 64,
        data_start_date=start - timedelta(days=1),
        data_end_date=days[-1],
        finished_at=now,
    )
    ctx.execute(report.insert(), evidence)
    ctx.execute(report.insert(), dict(evidence, source_account_ref="other", request_id="other"))
    for day, request, missing, spend in [
        (days[0], "valid", None, 2),
        (days[1], "no-evidence", None, 3),
        (days[2], "other", None, 4),
        (days[3], "valid", now, 5),
        (days[4], "valid", None, 0),
        (start - timedelta(days=1), "valid", None, 6),
        (days[5], "valid", None, 7),
    ]:
        ctx.execute(
            perf.insert(),
            dict(
                source_account_ref=HISTORY_ACCOUNT,
                store_id="s",
                report_date=day,
                report_request_id=request,
                missing_since=missing,
                ad_spend=spend,
            ),
        )
    assert date_page(
        ctx, account=HISTORY_ACCOUNT, ranges=(DateRange(None, None),), cursor=None
    ) == (days[0], days[5])
    assert date_page(
        ctx, account=HISTORY_ACCOUNT, ranges=(DateRange(None, None),), cursor=days[0]
    ) == (days[5],)
    assert date_page(
        ctx, account=HISTORY_ACCOUNT, ranges=(DateRange(start, days[5]),), cursor=None
    ) == (days[0],)
    assert date_page(ctx, account="other", ranges=(DateRange(None, None),), cursor=None) == ()


def test_order_only_history_date(ctx):
    only_day = date(2021, 3, 15)
    orders = sa.table(
        "fact_walmart_order_items",
        sa.column("source_account_ref", sa.String()),
        sa.column("business_date_la", sa.Date()),
    )
    ctx.execute(orders.insert(), {"source_account_ref": "a", "business_date_la": only_day})
    assert only_day in date_page(ctx, account="a", ranges=(DateRange(None, None),), cursor=None)
    assert only_day not in date_page(ctx, account="b", ranges=(DateRange(None, None),), cursor=None)
