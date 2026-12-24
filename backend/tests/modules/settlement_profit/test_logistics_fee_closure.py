"""物流费用按同一笔结算或商品分摊计入一次；全部为合成账单。"""

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.settlement_profit.order_review import calc
from app.modules.settlement_profit.order_review.rules import group_order_rows
from app.modules.settlement_profit.store_month import service
from app.modules.settlement_profit.store_month.compute import WfsLineIn
from app.modules.settlement_profit.store_month.compute import compute as compute_month
from tests.modules.settlement_profit.test_order_review_rules import (
    MSKU,
    ORDER,
    SELLER,
    DictLookups,
    compute,
    flow,
    outbound,
    sale_rows,
)
from tests.modules.settlement_profit.test_store_month_compute import (
    MONTH,
    P1,
    bill,
    inputs,
    line,
    sale,
)


@pytest.mark.parametrize("fee_first", [True, False])
def test_wfs_deduction_is_independent_of_fee_row_position(fee_first):
    price, *_, fee, _storage, _returns = sale_rows()
    fee = replace(fee, fulfillment_type=None)
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.outbound[ORDER] = [outbound("WO1", (MSKU, 1, "8"))]
    result = compute([fee, price] if fee_first else [price, fee], lookups)
    assert result.fulfillment_type == "wfs"
    assert result.wfs_fulfillment_fee_usd == -4
    assert result.settlement_amount_usd == 16
    assert result.cost_total_cny == 8
    assert result.last_leg_cny is None


def test_wfs_charge_alone_without_fulfillment_is_a_settlement_deduction():
    charge = replace(sale_rows()[5], fulfillment_type=None)
    lookups = DictLookups()
    lookups.flows = [flow()]
    lookups.outbound[ORDER] = [outbound("A", (MSKU, 1, "8"))]
    result = compute([charge], lookups)
    assert result.fulfillment_type == "wfs"
    assert result.wfs_fulfillment_fee_usd == result.settlement_amount_usd == -4
    assert result.last_leg_cny is None


@pytest.mark.parametrize("po_first", [True, False])
def test_split_outbounds_on_both_identifiers_are_counted_once(po_first):
    price, commission = sale_rows(SELLER, qty=2)[:2]
    price = replace(price, purchase_order_no=None)
    commission = replace(commission, purchase_order_no="PO")
    shared = outbound("WO1", (MSKU, 1, "3"))
    lookups = DictLookups()
    lookups.outbound[ORDER] = [shared]
    lookups.outbound["PO"] = [shared, outbound("WO2", (MSKU, 1, "5"))]
    result = compute([commission, price] if po_first else [price, commission], lookups)
    assert result.purchase_order_no == "PO"
    assert result.last_leg_cny == 8
    assert [o["no"] for o in result.cost_sources[0]["outbound_order_nos"]] == ["WO1", "WO2"]


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (outbound("B", (MSKU, None, "6")), "outbound_count_missing"),
        (outbound("B", (MSKU, 1, None), fee="70"), "apportion_freight_missing"),
        (outbound("B", (MSKU, 1, "6"), currency=""), "freight_currency_unconverted"),
    ],
)
def test_incomplete_split_leaves_all_prefill_blank(second, reason):
    lookups = DictLookups()
    lookups.outbound[ORDER] = [outbound("A", (MSKU, 1, "2")), second]
    result = compute(sale_rows(SELLER, qty=2)[:1], lookups)
    source = result.cost_sources[0]
    assert source["last_leg_note"] == reason
    assert source["last_leg_prefill_cny"] is None
    assert source["last_leg_msku_total_cny"] is None
    assert result.last_leg_cny is None
    assert "self_fulfilled" in result.reasons


def test_last_leg_uses_billed_quantity_even_when_cost_flow_covers_more():
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.outbound[ORDER] = [outbound("A", (MSKU, 1, "8"))]
    result = compute(sale_rows(SELLER, qty=1)[:1], lookups)
    assert result.last_leg_cny == 8


def test_partial_outbound_prefills_billed_quantity_and_requires_review():
    lookups = DictLookups()
    lookups.flows = [flow(qty=2)]
    lookups.outbound[ORDER] = [outbound("A", (MSKU, 1, "8"))]
    result = compute(sale_rows(SELLER, qty=2)[:1], lookups)
    assert result.last_leg_cny == 16
    assert result.cost_sources[0]["last_leg_msku_total_cny"] == "8.0000"
    assert "self_fulfilled" in result.reasons
    assert not result.auto_passed


def test_mcf_and_inbound_reconcile_once_in_their_own_destinations():
    po = replace(bill("WFS MultiChannelFulfillmentFee", "-6"), purchase_order_no="PO")
    store_fee = bill("WFS MultiChannelFulfillmentFee", "-4")
    inbound = bill("WFS InboundTransportationFee", "-10")
    [group] = group_order_rows([po, store_fee, inbound])
    assert group.rows == [po]
    product = line("111", "50", "0")
    product = replace(
        product, amounts={**product.amounts, "mcf_fee_usd": D("-6")}, settlement_amount_usd=D("44")
    )
    detail = WfsLineIn("in", None, P1.key, "InboundTransportationFee", "111", None, D("-9"))
    result = compute_month(
        inputs(
            order_lines=[product],
            bill_rows={P1.key: [*sale("ORDER", "50", "0"), po, store_fee, inbound]},
            settlement_wfs=[detail],
            inbound_wfs=[detail],
        )
    )
    [item] = result.items
    assert item.values["settlement_profit_usd"] == 41
    assert [(s.source_kind, s.amount_usd) for s in result.store_items] == [("mcf", -4)]
    rec = result.reconcile[0].values
    assert (rec["order_lines_usd"], rec["store_columns_usd"], rec["inbound_vs_bill_usd"]) == (
        44,
        -4,
        1,
    )
    assert rec["diff_usd"] == 0


def test_summary_selects_active_mcf_for_requested_store_and_month(monkeypatch):
    # 此处只验证单列项 SQL。实扣汇总的多表查询由隔离库测试覆盖。
    monkeypatch.setattr(service, "_snapshots", lambda *_: ({}, {}))
    monkeypatch.setattr("app.modules.wfs_fees.period_review.active_rules", lambda _: [])
    session = Mock()
    session.scalar.return_value = 0
    session.execute.return_value.one.return_value = SimpleNamespace(
        **dict.fromkeys(service.MONEY_COLUMNS, 0),
        settlement_profit_usd=None,
        cost_total_usd=None,
        cost_incomplete_lines=0,
    )
    item = dict(
        store_id="123",
        source_kind="mcf",
        period_key=P1.key,
        amount_usd=D("-4"),
        assign_status="not_applicable",
        notes=[],
    )
    active = SimpleNamespace(**item, reasons=[])
    archived = SimpleNamespace(**item, reasons=[service.NOT_IN_BILL])
    session.scalars.side_effect = [
        Mock(all=lambda: []),
        Mock(all=lambda: [active, archived]),
        Mock(all=lambda: [MONTH]),
    ]
    result = service.summary(session, bill_month=MONTH, store_ids=["123"])
    query = session.scalars.call_args_list[1].args[0]
    sql = str(query.compile(compile_kwargs={"literal_binds": True}))
    assert ".source_kind IN (" in sql and "'mcf'" in sql
    assert ".store_id IN ('123')" in sql and ".bill_month = '2026-10-01'" in sql
    assert [(c.store_id, c.kind, c.amount_usd) for c in result.store_columns] == [
        ("123", "mcf", "-4.0000")
    ]
    assert result.totals["mcf_fee_usd"] == "0.0000"
    assert result.items == [] and result.months == [MONTH]


def test_month_choices_union_product_and_active_store_column_months():
    # 无业务库时检查实际交给 PostgreSQL 的查询，UNION 去重，留痕行在合并前排除。
    session = Mock()
    session.scalars.return_value.all.return_value = []
    service.months(session)
    query = session.scalars.call_args.args[0]
    compiled = query.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())
    assert " UNION SELECT " in sql
    assert service.SettlementProfitItemMonth.__tablename__ in sql
    assert service.SettlementStoreMonthItem.__tablename__ in sql
    assert ".source_kind IN (" in sql and ".reasons @>" in sql and "NOT " in sql
    assert list(service.STORE_COLUMN_KINDS) in compiled.params.values()
    assert [service.NOT_IN_BILL] in compiled.params.values()
    assert sql.endswith("ORDER BY bill_month DESC")


def test_new_logistics_version_invalidates_old_fingerprint_once(monkeypatch):
    session = Mock()
    session.scalars.return_value.one_or_none.return_value = P1
    session.scalars.return_value.all.return_value = []
    session.execute.return_value.all.return_value = []
    monkeypatch.setattr(calc, "load_settings", lambda *a, **kw: calc.ReviewSettings())
    monkeypatch.setattr(calc, "month_is_closed", lambda *a, **kw: False)
    monkeypatch.setattr(calc, "load_usd_cny_rates", lambda session: {})
    rows = [replace(bill("WFS Fulfillment fee", "-4"), purchase_order_no="PO")]
    monkeypatch.setattr(calc, "load_bill_rows", lambda *a, **kw: rows)
    calculator = calc.OrderReviewCalculator(session, source_account_ref="primary")
    write_fact, write_review = Mock(return_value={}), Mock()
    monkeypatch.setattr(calculator, "_write_fact", write_fact)
    monkeypatch.setattr(calculator, "_write_review", write_review)

    with monkeypatch.context() as old:
        old.setattr(calc, "CALC_VERSION", "2026-12-13.1")
        prior = calculator.recalc_period("123", P1.key)
    write_fact.reset_mock()
    write_review.reset_mock()
    changed = calculator.recalc_period("123", P1.key, skip_if_fingerprint=prior.fingerprint)
    assert (changed.status, changed.lines_total) == ("calculated", 1)
    assert changed.fingerprint and changed.fingerprint != prior.fingerprint
    again = calculator.recalc_period("123", P1.key, skip_if_fingerprint=changed.fingerprint)
    assert (again.status, again.fingerprint) == ("unchanged", changed.fingerprint)
    write_fact.assert_called_once()
    write_review.assert_called_once()


def test_closed_bill_month_stops_before_loading_logistics_or_comparing_versions(monkeypatch):
    session = Mock()
    # 锁账期、取默认分界日、再查最新关账动作；随后不得开始读账单或写结果。
    session.scalars.return_value.one_or_none.side_effect = [P1, None, "close"]
    load_rows = Mock(side_effect=AssertionError("closed month loaded bill rows"))
    monkeypatch.setattr(calc, "load_bill_rows", load_rows)
    calculator = calc.OrderReviewCalculator(session, source_account_ref="primary")
    result = calculator.recalc_period("123", P1.key, skip_if_fingerprint="old-fingerprint")
    assert (result.status, result.lines_total, result.fingerprint) == ("skipped_closed", 0, None)
    load_rows.assert_not_called()
    session.flush.assert_not_called()
    session.add.assert_not_called()
