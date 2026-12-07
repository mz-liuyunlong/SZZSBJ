"""迁移 0112 回填采购订单号（#401 审核 P2-1）。

升到 0111 → 造账单明细和结果行 → 升到 0112 逐行核对回填 → 降回 0111 列已删 → 再升回。
账单明细的客户订单号 / PO 号带首尾空格也要对上；同一单多个 PO 取最小；已删除的账单行不算；
别的店同号不算；对不上的结果行保持空。迁移前列不存在，所以没有「已有值」可覆盖。

一次性 PostgreSQL 库，需要 DOMESTIC_CHAIN_DB_TESTS=1（CI 的 Domestic chain job 显式列入本文件）。
"""

from __future__ import annotations

import sqlalchemy as sa

from tests.db.domestic_postgresql_support import admin_url, create_database, drop_database
from tests.db.test_domestic_chain_postgresql import _alembic

ORDER_NOS_0112 = "20261207_0112_settlement_order_lines_purchase_order_no"
BEFORE_0112 = "20261207_0111_review_action_comment_only_for_reject"
ACCOUNT = "primary"
STORE = "9000001"
OTHER_STORE = "9000002"

INSERT_BILL = sa.text(
    "insert into ods_lingxing_walmart_bill_lines (id, source_account_ref, store_id, line_key, "
    "lx_line_id, report_key, report_date, posted_at, posted_date, amount, currency_code, "
    "customer_order_no, purchase_order_no, delete_flag, row_hash, first_seen_at, last_seen_at) "
    "values (gen_random_uuid(), :account, :store, :key, :key, 'SYN-R1', date '2026-11-07', "
    "timestamp '2026-11-03 10:00', date '2026-11-03', 0, 'USD', :customer, :po, :deleted, :key, "
    "now(), now())"
)
INSERT_LINE = sa.text(
    "insert into fact_settlement_order_lines (id, source_account_ref, store_id, period_key, "
    "bill_month, line_key, line_kind, fulfillment_type, platform_order_no, order_line_no, "
    "calc_version, content_hash) values (gen_random_uuid(), :account, :store, 'SYN-P1', "
    "date '2026-11-01', :key, 'sale', 'wfs', :order_no, '1', 1, :key)"
)

# (店铺, 客户订单号, PO 号, 已删除)
BILL_ROWS = [
    (STORE, " 9000000000000001 ", " 9100000000000001 ", 0),  # 首尾空格也要对上
    (STORE, "9000000000000002", "9100000000000003", 0),
    (STORE, "9000000000000002", "9100000000000002", 0),  # 同一单两个 PO：取最小
    (STORE, "9000000000000002", "9100000000000000", 1),  # 已删除：不算
    (OTHER_STORE, "9000000000000003", "9100000000000009", 0),  # 别的店同号：不算
    (STORE, "9000000000000004", "  ", 0),  # PO 空白：不算
]
# 结果行：订单号 → 期望回填的采购订单号
EXPECTED = {
    "9000000000000001": "9100000000000001",
    "9000000000000002": "9100000000000002",
    "9000000000000003": None,
    "9000000000000004": None,
    "9000000000000005": None,  # 账单里没有
}


def _purchase_order_nos(engine: sa.Engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("select platform_order_no, purchase_order_no from fact_settlement_order_lines")
        ).all()
    return {order_no: po for order_no, po in rows}


def _has_column(engine: sa.Engine) -> bool:
    with engine.connect() as conn:
        found = conn.execute(
            sa.text(
                "select count(*) from information_schema.columns where table_name = "
                "'fact_settlement_order_lines' and column_name = 'purchase_order_no'"
            )
        )
        return found.scalar_one() == 1


def test_purchase_order_no_backfill_and_downgrade() -> None:
    url = admin_url()  # skips unless DOMESTIC_CHAIN_DB_TESTS=1
    database = create_database(url, "ordernos")
    try:
        before = _alembic(url, database, BEFORE_0112)
        assert before.returncode == 0, before.stderr
        engine = sa.create_engine(url.set(database=database), hide_parameters=True)
        try:
            with engine.begin() as conn:
                for index, (store, customer, po, deleted) in enumerate(BILL_ROWS):
                    conn.execute(
                        INSERT_BILL,
                        {
                            "account": ACCOUNT,
                            "store": store,
                            "key": f"SYN-BILL-{index}",
                            "customer": customer,
                            "po": po,
                            "deleted": deleted,
                        },
                    )
                for index, order_no in enumerate(EXPECTED):
                    conn.execute(
                        INSERT_LINE,
                        {
                            "account": ACCOUNT,
                            "store": STORE,
                            "key": f"SYN-LINE-{index}",
                            "order_no": order_no,
                        },
                    )
            assert not _has_column(engine)

            upgraded = _alembic(url, database, ORDER_NOS_0112)
            assert upgraded.returncode == 0, upgraded.stderr
            assert _purchase_order_nos(engine) == EXPECTED

            downgraded = _alembic(url, database, BEFORE_0112, command="downgrade")
            assert downgraded.returncode == 0, downgraded.stderr
            assert not _has_column(engine)

            again = _alembic(url, database, ORDER_NOS_0112)
            assert again.returncode == 0, again.stderr
            assert _purchase_order_nos(engine) == EXPECTED
        finally:
            engine.dispose()
    finally:
        drop_database(url, database)
