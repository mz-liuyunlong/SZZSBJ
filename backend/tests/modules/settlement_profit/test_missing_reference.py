from decimal import Decimal
from uuid import uuid4

import pytest

from app.modules.settlement_profit.order_review import missing_reference as ref


def flow(source: str, price: str) -> ref.Flow:
    return ref.Flow(
        run_id=uuid4(),
        cost_source=source,
        quantity=-1,
        purchase_total_amount=Decimal(price),
        logistics_total_amount=Decimal("-2.1234"),
        other_total_amount=Decimal("-1.1"),
    )


def test_history_is_not_summed_across_runs() -> None:
    rows = [
        flow("无源单配置-固定值", "-100"),
        flow("发货单:SP-1", "-10"),
        flow("shipment:SP-1", "-11"),
    ]
    line = ref.Line(quantity=Decimal(1))
    result = ref.historical(line, rows)
    assert result and result.purchase and result.head
    assert "SP-1" in result.basis and result.purchase.amount == "10.0000"
    assert result.head.amount == "3.2234"
    line.quantity = Decimal(2)
    assert ref.historical(line, rows) is None
    rows[2].run_id = rows[1].run_id
    result = ref.historical(line, rows)
    assert result and result.purchase and result.purchase.amount == "10.5000"
    rows[2].currency_code = "USD"
    assert ref.historical(line, rows) is None


def test_recent_received_is_a_reference_only() -> None:
    result = ref.historical(ref.Line(quantity=Decimal(1)), [flow(ref.LAST_RECEIVED_SOURCE, "-4")])
    assert result and "最近签收" in result.basis


@pytest.mark.parametrize(
    "change",
    [
        "ok",
        "storeId",
        "platformOrderNo",
        "referenceNo",
        "msku",
        "localSku",
        "quantity",
        "repeat",
        "currency",
        "permit",
        "code",
        "nan",
    ],
)
def test_order_requires_exact_identity_and_permitted_item_cny(change: str) -> None:
    line = ref.Line(
        store_id="1",
        platform_order_no="cust",
        purchase_order_no="po",
        sku="sku",
        msku="ms",
        quantity=Decimal(1),
    )
    order = dict(storeId="1", platformOrderNo="po", referenceNo="cust")
    price = dict(value="-12.3456", currency="CNY", permit=True, source=1)
    item = dict(
        msku="ms", localSku="sku", quantity=1, transaction=dict(cgCost=price, headCost=price)
    )
    if change in order:
        order[change] = "other"
    if change in item:
        item[change] = "other"
    if change == "permit":
        price["permit"] = False
    if change == "currency":
        price["currency"] = "USD"
    if change == "nan":
        price["value"] = "NaN"
    items = [item, item] if change == "repeat" else [item]
    result = ref.parse_order(
        line,
        dict(
            code=1 if change == "code" else 0,
            data=dict(total=1, list=[dict(order=order, itemList=items)]),
        ),
    )
    if change == "ok":
        assert result.purchase and result.purchase.amount == "12.3456"
        assert "预估" in result.basis
    else:
        assert result.purchase is None and result.head is None


def test_single_po_registered_read_only_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    executor = MagicMock(return_value={"code": 0, "data": {"total": 0, "list": []}})
    settings = SimpleNamespace(
        lingxing_dry_run=False, lingxing_enable_real_calls=True, lingxing_enable_token_requests=True
    )
    monkeypatch.setattr(ref, "get_settings", lambda: settings)
    monkeypatch.setattr(ref, "get_shared_lingxing_token_manager", lambda _: None)
    monkeypatch.setattr(ref, "LingxingBusinessApiExecutor", lambda *a, **kw: executor)
    line = ref.Line(
        store_id="S", purchase_order_no="PO", posted_date=date(2026, 11, 1), quantity=Decimal(1)
    )
    assert ref.order_lookup(line).source == "none"
    executor.assert_called_once()
    request = executor.call_args.args[0]
    assert request.api_path == "/cepfPlatformOrder/open-api/newPlatformOrder/list"
    assert request.parameters["searchMultiValue"] == ["PO"]
    assert request.parameters["storeIdList"] == ["S"]
    executor.close.assert_called_once()
    executor.side_effect = RuntimeError("offline")
    assert ref.order_lookup(line).source == "unavailable"
    line.quantity = Decimal(2)
    assert ref.order_lookup(line).source == "none"
    assert executor.call_count == 2
