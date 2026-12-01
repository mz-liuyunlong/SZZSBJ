"""SEM 接口返回解析（纯函数，合成数据）。"""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.modules.sem_ads import parsing as p

ROW_INVALID = "WALMART_SEM_REPORT_ROW_INVALID"
ONE_PAGE = {"pageNo": 0, "totalCount": 1, "totalPages": 1}
HEADER = (
    "Date,Campaign ID,Campaign Name,SKU,Item ID,Impressions,Clicks,"
    "Average Click-Through Rate (CTR),Ad Spend,Sales,ROAS"
)


def billing_item(invoice: str, day: str, amount: float) -> dict:
    return {
        "invoiceDate": invoice,
        "billingDateFrom": f"{day}T00:00",
        "billingDateTo": f"{day}T00:00",
        "status": "SUCCESS",
        "amount": amount,
        "currency": "USD",
        "paymentMode": "SETTLEMENT",
    }


def make_zip(text: str, name: str = "SemPerformanceReport_SYN.csv") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text)
    return buffer.getvalue()


def test_billing_body_puts_paging_in_page_object() -> None:
    assert p.billing_body(0) == {"page": {"offset": 0, "limit": 200}}
    assert p.billing_body(2) == {"page": {"offset": 2, "limit": 200}}


def test_parse_billing_page_and_kind_by_sign() -> None:
    page = p.parse_billing_page(
        {
            "data": [
                billing_item("2026-11-30T08:28:07.890", "2026-11-28", -12.5),
                billing_item("2026-11-29T10:18:20.487", "2026-11-29", 3.25),
            ],
            "pagination": {"pageNo": 0, "pageSize": 200, "totalCount": 2, "totalPages": 1},
        }
    )
    assert (page.page_no, page.total_count, page.total_pages) == (0, 2, 1)
    charge, refund = page.rows
    assert charge.invoice_at == datetime(2026, 11, 30, 8, 28, 7, 890000)
    assert charge.billing_date_from == date(2026, 11, 28)
    assert charge.amount == Decimal("-12.5") and charge.kind == "charge"
    assert refund.kind == "refund"
    assert charge.row_hash != refund.row_hash


def test_parse_billing_page_without_data_key_is_an_empty_page() -> None:
    page = p.parse_billing_page(
        {"pagination": {"pageNo": 10, "pageSize": 10, "totalCount": 18, "totalPages": 2}}
    )
    assert page.rows == [] and page.page_no == 10


@pytest.mark.parametrize(
    "payload, code",
    [
        ([], "WALMART_SEM_BILLING_INVALID"),
        ({"data": []}, "WALMART_SEM_BILLING_INVALID"),
        (
            {"data": [{"invoiceDate": "x"}], "pagination": ONE_PAGE},
            "WALMART_SEM_BILLING_ROW_INVALID",
        ),
    ],
)
def test_parse_billing_page_rejects_bad_shapes(payload: object, code: str) -> None:
    with pytest.raises(p.SemParseError, match=code):
        p.parse_billing_page(payload)


def test_parse_report_csv_rows_and_range() -> None:
    text = "\n".join(
        [
            HEADER,
            "2026-11-02,9001,syn-campaign-a,SYN-SKU-1,90000001,120,3,0.025,1.50,9.99,6.66",
            '2026-11-01,9001,syn-campaign-a,SYN-SKU-2,90000002,"1,200",0,,0.00,0.0,',
        ]
    )
    report = p.parse_report_csv(text)
    assert [r.key for r in report.rows] == [
        (date(2026, 11, 2), "9001", "90000001"),
        (date(2026, 11, 1), "9001", "90000002"),
    ]
    assert report.rows[1].impressions == 1200
    assert report.rows[0].ad_spend == Decimal("1.50")
    assert (report.start_date, report.end_date) == (date(2026, 11, 1), date(2026, 11, 2))
    assert len(report.csv_sha256) == 64


def test_no_content_report_is_empty() -> None:
    text = HEADER + "\nNo Content found. Either you do not have report data or you do not have "
    text += "access for this report,,,,,,,,,,\n"
    report = p.parse_report_csv(text)
    assert report.rows == [] and report.start_date is None


@pytest.mark.parametrize(
    "line",
    [
        "2026-11-02,9001,syn,SYN-SKU-1,,1,0,,0.10,0,",
        "2026-11-02,9001,syn,SYN-SKU-1,ITEM-X,1,0,,0.10,0,",
        "2026-11-02,,syn,SYN-SKU-1,90000001,1,0,,0.10,0,",
        "2026-11-02,CAMP-X,syn,SYN-SKU-1,90000001,1,0,,0.10,0,",
        "2026-11-02,9001,syn,SYN-SKU-1,90000001,1,0,,,0,",
        "No Content found. Either you do not have report data,,,,,,,,,,",
    ],
)
def test_report_with_any_bad_item_or_campaign_id_is_refused(line: str) -> None:
    """一行商品 ID / 广告活动 ID 不对，整份报表拒绝，不跳过（#381 终审问题二）。"""
    good = "2026-11-01,9001,syn,SYN-SKU-1,90000001,1,0,,0.10,0,"
    with pytest.raises(p.SemParseError, match="WALMART_SEM_REPORT_ROW_INVALID"):
        p.parse_report_csv(HEADER + "\n" + good + "\n" + line + "\n")


@pytest.mark.parametrize(
    "text, code",
    [
        ("Date,Campaign ID,SKU\n2026-11-02,1,a\n", "WALMART_SEM_REPORT_COLUMNS_CHANGED"),
        (HEADER + "\n11/02/2026,9001,syn,S,90000001,1,0,,0.1,0,\n", ROW_INVALID),
        (HEADER + "\n2026-11-02,9001,syn,S,90000001,1,0,,abc,0,\n", ROW_INVALID),
        (
            HEADER
            + "\n2026-11-02,9001,syn,S,90000001,1,0,,0.1,0,\n"
            + "2026-11-02,9001,syn,S,90000001,2,0,,0.2,0,\n",
            "WALMART_SEM_REPORT_DUPLICATE_ROW",
        ),
    ],
)
def test_report_csv_rejects_bad_shapes(text: str, code: str) -> None:
    with pytest.raises(p.SemParseError, match=code):
        p.parse_report_csv(text)


def test_read_report_csv_from_zip_and_bad_zip() -> None:
    assert p.read_report_csv(make_zip("﻿" + HEADER + "\n")) == HEADER + "\n"
    with pytest.raises(p.SemParseError, match="WALMART_SEM_REPORT_INVALID_ZIP"):
        p.read_report_csv(b"not a zip")
    with pytest.raises(p.SemParseError, match="WALMART_SEM_REPORT_EMPTY_ZIP"):
        p.read_report_csv(make_zip("x", name="readme.txt"))


def test_request_id_and_status() -> None:
    assert p.request_id_of({"requestId": " 01a2-b3 "}) == "01a2-b3"
    assert p.request_id_of({}) is None
    assert p.request_status_of({"requestStatus": "ready"}) == "READY"
    assert p.request_status_of(None) is None
