"""Offline checks for the two Walmart pages, with no secrets or provider traffic."""

import csv
import io
import zipfile
from unittest.mock import Mock

import pytest

from app.integrations.walmart.client import WalmartResult
from app.integrations.walmart.gateway import Actor, GatewayError
from app.modules.warehouse_storage_fee.preview import HEADERS
from app.modules.warehouse_storage_fee.reports import (
    ReportReader,
    month_of,
    ready,
    records,
    storage,
)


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


def test_storage_exact_period_and_amounts() -> None:
    meta = {"dataStartTime": "2024-02-01T00:00:00Z", "dataEndTime": "2024-02-29T23:59:59Z"}
    assert month_of(meta) == "2024-02"
    defaults = {name: "1" for name in HEADERS.values()}
    defaults.update({"Days in report period": "29", "Final storage fee": "1.0010"})
    result = storage("CN0000", "2024-02", [defaults])
    assert result["rows"][0]["final_storage_fee"] == "1.0010"
    with pytest.raises(ValueError):
        storage("CN0000", "2024-02", [defaults, defaults])
    with pytest.raises(ValueError):
        storage("CN0000", "2024-03", [defaults])
    with pytest.raises(ValueError):
        month_of({**meta, "dataEndTime": "2024-02-20"})
    with pytest.raises(ValueError):
        month_of({"requestSubmissionDate": "2024-03-01"})


def test_quality_never_returns_other_skus() -> None:
    g = Mock()
    g.call.return_value = WalmartResult(
        200, {"items": [{"sku": "B", "itemId": 2, "attributes": []}]}
    )
    assert reader(g).quality(["A"])["rows"] == []
    assert g.call.call_args.kwargs["body"] == {"skus": ["A"], "limit": 1}
