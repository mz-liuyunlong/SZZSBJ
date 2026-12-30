"""No provider, broker or production database. All identifiers are synthetic."""

from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.integration_sync.data_pages_real_sync import DataPagesRealSyncRunner
from app.modules.wfs_fees.service import WfsFeeService
from tests.db.test_domestic_chain_postgresql import _alembic
from tests.modules.settlement_profit import test_store_month_calc_postgresql as monthly
from tests.modules.wfs_fees import synth as S
from tests.modules.wfs_fees.test_postgresql import _upload

ITEM = "30000000001"
MSKU = "MATCH-1U"


def ingest(db, stores):
    runner = DataPagesRealSyncRunner(
        session=db,
        client=None,
        source_account_ref="primary",
        business_date=monthly.P1_DATE,
        page_size=20,
        campaign_type="sp",
        max_advertisers=1,
    )
    rows = [
        dict(
            store_id=sid,
            item_id=ITEM,
            msku=MSKU,
            local_sku="MATCH",
            gtin=S.GTIN_1,
            price=str(price),
            available_quantity=0,
            wfs_available_quantity=qty,
        )
        for sid, price, qty in stores
    ]
    assert runner._write_listings(rows) == len(rows)
    runner._refresh_listing_mart()


@pytest.fixture
def session(listing_db):
    migrated = _alembic(listing_db, listing_db.database, "head")
    assert migrated.returncode == 0, migrated.stderr[-800:]
    engine = create_engine(listing_db)
    try:
        with Session(engine) as db:
            yield db
    finally:
        engine.dispose()


def test_same_msku_flow(session, tmp_path, monkeypatch):
    db = session
    settings = Settings()
    settings.media_storage_root = tmp_path
    service = WfsFeeService(db, settings)
    stores = [(S.STORE_A, 32, 17), (S.STORE_B, 41, 0)]
    ingest(db, stores)
    ingest(db, [(S.STORE_B, 42, 3)])
    rows = db.execute(
        text("""select m.store_id,m.sale_price_amount,i.wfs_available_quantity,
    m.wfs_available_quantity,i.local_sku,m.local_sku
    from mart_listing_management_current m join fact_walmart_listing_inventory_daily i
    using(source_account_ref,store_id,item_id,msku)
    where m.source_account_ref='primary' and m.item_id=:item and m.msku=:sku
    order by m.store_id"""),
        dict(item=ITEM, sku=MSKU),
    ).all()
    assert rows == [
        (S.STORE_A, 32, 17, 17, "MATCH", "MATCH"),
        (S.STORE_B, 42, 3, 3, "MATCH", "MATCH"),
    ]
    for idx, (sid, sales, fee) in enumerate([(S.STORE_A, 32, 2), (S.STORE_B, 42, 5)]):
        monkeypatch.setattr(monthly, "STORE", sid)
        monthly.seed_period(db, monthly.P1, monthly.P1_DATE, date(2026, 10, 6), date(2026, 10, 19))
        monthly.seed_bill(
            db,
            monthly.P1,
            monthly.P1_DATE,
            [
                ("Sale", "Purchase", "Product Price", str(sales), "O1"),
                ("Sale", "Purchase", "Commission on Product", "-3", "O1"),
                ("Adjustment", "WFS LostInventory", "Fee/Reimbursement", str(fee), None),
            ],
        )
        monthly.seed_line(
            db, monthly.P1, "O1", ITEM, str(sales), "-3", cost=str(4 + idx), msku=MSKU
        )
        db.flush()
        report = S.settlement(
            [
                S.fee(
                    "LostInventory",
                    "2026-10-14",
                    str(-fee),
                    gtin=S.GTIN_1,
                    ref=f"ref{idx}",
                    partner=str(781000 + idx),
                )
            ]
        )
        result = _upload(service, report, store_id=sid)
        assert result.store_id == sid
        from app.modules.wfs_fees.models import WalmartWfsFeeLine as Fee

        [line] = db.scalars(select(Fee).where(Fee.store_id == sid)).all()
        assert (line.item_id, line.msku, line.report_key, line.amount_usd) == (
            ITEM,
            MSKU,
            monthly.P1,
            fee,
        )
        db.flush()
    for sid, sales, fee, cost in [(S.STORE_A, 32, 2, 4), (S.STORE_B, 42, 5, 5)]:
        for status in ("calculated", "unchanged"):
            out = monthly.recalc_store_month(
                db, store_id=sid, bill_month=monthly.MONTH, now=monthly.NOW
            )
            assert out.status == status
            model = monthly.SettlementProfitItemMonth
            [row] = db.scalars(
                select(model).where(model.store_id == sid, model.bill_month == monthly.MONTH)
            ).all()
            assert (row.item_id, row.sales_usd, row.other_wfs_service_usd, row.cost_total_usd) == (
                ITEM,
                sales,
                fee,
                cost,
            )
            assert row.settlement_profit_usd == D(sales - 3 + fee - cost)
