"""Offline checks for the two Walmart pages, with no secrets or provider traffic."""

import csv
import io
import zipfile
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.gateway import Actor, GatewayError
from app.modules.warehouse_storage_fee.reports import (
    ReportReader,
    ready,
    records,
)
from app.modules.warehouse_storage_fee.storage import project
from app.modules.wfs_fees.parsing import parse_storage


def archive(fields: list[str], values: list[str]) -> bytes:
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerows([fields, values])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zipped:
        zipped.writestr("report.csv", text.getvalue().encode("utf-8-sig"))
    return buf.getvalue()


def reader(gateway: Mock) -> ReportReader:
    return ReportReader(
        gateway,
        Actor(
            kind="user", uid="123", permissions=frozenset({"*"}), store_codes=frozenset({"TEST"})
        ),
        "TEST",
    )


@pytest.mark.parametrize("typ", ["ITEM", "PROMO"])
def test_ready_gateway_zip(typ: str) -> None:
    g = Mock()
    entry = {"reportType": typ, "requestStatus": "READY", "requestId": "valid"}
    data = {"requests": [{**entry, "requestId": "pending", "requestStatus": "INPROGRESS"}, entry]}
    payload = archive(["SKU", "Item ID", "Current Price"], ["A", "009", "12.99"])
    g.call.side_effect = [WalmartResult(200, data), WalmartResult(200, None, zip_bytes=payload)]
    result = reader(g).products() if typ == "ITEM" else reader(g).promotions()
    row = result["rows"][0]
    assert (row["item"] if typ == "ITEM" else row)["Item ID"] == "009"
    assert [c.args for c in g.call.call_args_list] == [
        ("TEST", "report_requests_list"),
        ("TEST", "report_download"),
    ]
    assert g.call.call_args.kwargs["params"] == {"requestId": "valid"}
    assert g.call.call_args.kwargs["actor"].store_codes == frozenset({"TEST"})


def test_fallback_uses_scoped_gateway_scan() -> None:
    g = Mock()
    g.call.return_value = WalmartResult(200, {"requests": []})
    g.pages.return_value = ({"sku": "A", "itemId": 123, "price": {"amount": 0}},)
    item = reader(g).products()["rows"][0]["item"]
    assert item["Price"] == "0" and item["Item ID"] == "123"
    assert g.pages.call_args.kwargs["contract"].strict_snapshot
    assert g.pages.call_args.kwargs["run_id"]


def test_no_unknown_response_as_zero() -> None:
    with pytest.raises(ValueError):
        ready({"unexpected": []}, "ITEM")
    with pytest.raises(ValueError):
        records(archive(["SKU", "SKU"], ["1", "2"]))
    g = Mock()
    g.call.return_value = WalmartResult(429, {})
    with pytest.raises(GatewayError):
        reader(g).products()
    g.pages.assert_not_called()


def test_actual_period_and_redacted_specifications():
    report = parse_storage(
        b"GTIN,SKU,Item ID,Length (in),Days in report period,Final storage fee\n"
        b"000000001,A,009,2.6,7,1.0010",
        period_start=date(2026, 12, 4),
        period_end=date(2026, 12, 10),
    )
    parsed = report.lines[0]
    line = SimpleNamespace(
        **vars(parsed),
        id="one",
        msku="A",
        period_start=report.period_start,
        period_end=report.period_end,
    )
    row = project(line, "TEST", specs_only=False)
    assert row["final_storage_fee"] == "1.0010" and row["original_amount"] == ""
    assert row["month"] == "2026-12-04 ~ 2026-12-10"
    spec = project(line, "TEST", specs_only=True)
    assert spec["length_in"] == "2.6" and "final_storage_fee" not in spec
    assert "discount_savings" not in spec


def test_quality_never_returns_other_skus() -> None:
    g = Mock()
    g.call.return_value = WalmartResult(
        200, {"items": [{"sku": "B", "itemId": 2, "attributes": []}]}
    )
    assert reader(g).quality(["A"])["rows"] == []
    assert g.call.call_args.kwargs["body"] == {"query": {"field": "sku", "value": "A"}}
    assert g.call.call_args.kwargs["params"] == {"limit": 1}
