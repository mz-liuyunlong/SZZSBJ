import json
import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.modules.new_products.field_access import FieldAccess, redact_payload
from app.modules.new_products.tracking_period import attach_period
from app.modules.product_report_exports.export_rows import tracking


def item(start="2026-01-01"):
    return {
        "listing": {"source_account_ref": "a", "store_id": "s", "item_id": "1"},
        "tracking_start_date": start,
    }


@pytest.mark.parametrize(
    ("period", "end"), [(30, "2026-01-30"), (60, "2026-03-01"), (180, "2026-06-29")]
)
def test_windows_and_export(period, end):
    def execute(statement, params):
        assert json.loads(params["windows"]) == [
            dict(account="a", store="s", item="1", started="2026-01-01", until_day=end)
        ]
        return SimpleNamespace(
            mappings=lambda: [
                dict(
                    account="a", store="s", item="1", qty=0, margin=Decimal("-4.23"), elapsed=period
                )
            ]
        )

    rows = [item(), item(None), item("2027-01-01")]
    rows[1]["listing"]["item_id"] = "2"
    rows[2]["listing"]["item_id"] = "3"
    attach_period(SimpleNamespace(execute=execute), rows, period, date(2026, 7, 1))
    assert tracking(rows[0], period)["sales"] == 0
    assert tracking(rows[0], period)["margin"] == Decimal("-4.23")
    assert tracking(redact_payload(rows[0], FieldAccess()), period)["margin"] is None
    assert all(r["tracking_period"]["sales_qty"] is None for r in rows[1:])


@pytest.mark.skipif(
    not os.getenv("TRACKING_TEMP_PG_PORT"), reason="requires disposable local PostgreSQL"
)
def test_period_sql():
    port = int(os.environ["TRACKING_TEMP_PG_PORT"])
    with Session(create_engine(f"postgresql+psycopg://postgres@127.0.0.1:{port}/postgres")) as db:
        db.execute(
            text("""CREATE TEMP TABLE mart_daily_sales_item_day (
            source_account_ref text,store_id text,item_id text,business_date_la date,
            sales_qty numeric,sales_amount numeric,gross_profit_amount numeric,cost_status text)""")
        )
        db.execute(
            text("""INSERT INTO pg_temp.mart_daily_sales_item_day VALUES
        ('a','s','1','2025-12-31',100,99,99,'complete'),
        ('a','s','1','2026-01-01',1,10,-2,'complete'),
        ('a','s','1','2026-01-30',2,30,6,'complete'),
        ('a','s','1','2026-01-31',4,60,-24,'complete'),
        ('a','s','1','2026-03-02',8,100,70,'complete'),
        ('a','s','1','2026-06-30',16,100,100,'complete'),
        ('a','s','5','2026-01-15',0,0,0,'complete'),
        ('a','s','2','2026-01-01',0,0,0,'complete'),
        ('a','s','3','2026-01-01',1,100,80,'partial'),
        ('b','s','1','2026-01-01',100,100,100,'complete'),
        ('a','x','1','2026-01-01',100,100,100,'complete')""")
        )
        for days, qty, margin in [(30, 3, 10), (60, 7, -20), (180, 15, 25)]:
            row = item()
            attach_period(db, [row], days, date(2026, 7, 1))
            assert tracking(row, days)["sales"] == qty
            assert isinstance(tracking(row, days)["sales"], int)
            assert tracking(row, days)["margin"] == margin
        for key, qty in [("2", 0), ("3", 1), ("4", None)]:
            row = item()
            row["listing"]["item_id"] = key
            attach_period(db, [row], 30, date(2026, 1, 15))
            assert tracking(row, 30)["sales"] == qty
            assert tracking(row, 30)["margin"] is None
            assert tracking(row, 30)["elapsed"] == 15
