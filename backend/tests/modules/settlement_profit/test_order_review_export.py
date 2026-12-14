"""订单审核导出 Excel：xlsx 结构、文字 / 数字写法、显示名覆盖、成本来源合并。不需要数据库。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

from app.modules.settlement_profit.models import REVIEW_STATUSES
from app.modules.settlement_profit.order_review import export, service

NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def read_xlsx(content: bytes) -> list[dict[str, object]]:
    """把导出的第一张表读回成 [{表头: 值}]：内联文字 → str，数字 → Decimal。"""
    with ZipFile(BytesIO(content)) as archive:
        names = set(archive.namelist())
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml"} <= names
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows: list[list[tuple[str, object]]] = []
    for row in root.iterfind("x:sheetData/x:row", NS):
        cells: list[tuple[str, object]] = []
        for cell in row.iterfind("x:c", NS):
            column = "".join(ch for ch in cell.attrib["r"] if ch.isalpha())
            inline = cell.find("x:is", NS)
            if cell.get("t") == "inlineStr" and inline is not None:
                cells.append((column, "".join(inline.itertext())))
            else:
                cells.append((column, Decimal(cell.findtext("x:v", "", NS))))
        rows.append(cells)
    header = {column: value for column, value in rows[0]}
    return [{str(header[column]): value for column, value in row} for row in rows[1:]]


@dataclass
class Item:
    text: str
    amount: Decimal | None


def test_xlsx_keeps_text_as_text_and_numbers_as_numbers() -> None:
    columns = [
        export.Column("文字", 10, lambda r: r.text),
        export.Column("金额", 10, lambda r: r.amount),
    ]
    rows = [
        Item("=1+1", Decimal("-3.5000")),  # 以 = 开头也只是文字，Excel 不会当公式算
        Item("108811234567890123", None),  # 长数字按文字写，不变成科学计数法；空值不写格子
        Item("a\x01b <&> ", Decimal("0")),  # 控制字符去掉、XML 转义、首尾空格保留
    ]
    content = export.write_xlsx("订单审核", columns, rows)
    assert read_xlsx(content) == [
        {"文字": "=1+1", "金额": Decimal("-3.5000")},
        {"文字": "108811234567890123"},
        {"文字": "ab <&> ", "金额": Decimal("0")},
    ]
    with ZipFile(BytesIO(content)) as archive:
        sheet = archive.read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in sheet
    assert 'state="frozen"' in sheet and '<autoFilter ref="A1:B4"/>' in sheet


def test_empty_export_has_only_the_header() -> None:
    content = export.write_xlsx("订单审核", export.export_columns(), [])
    with ZipFile(BytesIO(content)) as archive:
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    header = ["".join(c.itertext()) for c in root.iterfind("x:sheetData/x:row/x:c", NS)]
    assert header[:4] == ["采购订单号", "客户订单号", "订单行号", "店铺"]
    assert header[-4:] == ["最近审核", "审核备注", "备注人", "备注时间（北京）"]
    assert len(header) == len(set(header))


# 页面列设置里的全部列键（orderReviewColumns.ts 的 OR_COLUMN_GROUPS），导出要每个都认
PAGE_KEYS = [
    "purchaseOrder", "order", "orderLine", "store", "period", "item", "msku", "sku", "gtin",
    "owner", "kind", "fulfillment", "qty", "orderTime", "posted", "types", "sales", "refund",
    "promotion", "commission", "returnFee", "tax", "wfsFee", "mcfFee", "settlement", "purchase",
    "head", "lastLeg", "sourceKind", "sourceDoc", "costTotal", "costUsd", "fx", "profit",
    "reasons", "costEntry", "note", "version", "status",
]  # fmt: skip
# PR-B 加的「成本录入人 / 时间」（costEntry）页面第 4 轮才加进列设置，默认不勾


def test_export_only_the_picked_columns_in_page_order() -> None:
    """导出只导页面选中的列、按页面顺序（Rocky 2026-12-08）；一个页面列可以带几列；
    不认识的键跳过；没给或一个都不认识导出全部列。"""
    titles = [c.title for c in export.export_columns(["msku", "purchaseOrder", "x", "msku"])]
    assert titles == ["MSKU", "采购订单号"]
    status = [c.title for c in export.export_columns(["status"])]
    assert status == ["审核状态", "初审人", "初审时间（北京）", "终审人", "终审时间（北京）"]
    assert [c.title for c in export.export_columns(["period"])] == ["回款日", "账单月"]
    every = [c.title for c in export.export_columns()]
    assert [c.title for c in export.export_columns([])] == every
    assert [c.title for c in export.export_columns(["x"])] == every
    assert {c.key for c in export.export_columns()} == set(PAGE_KEYS)
    assert sorted(c.title for c in export.export_columns(PAGE_KEYS)) == sorted(every)


@dataclass
class SourceRow:
    line: object


@dataclass
class SourceLine:
    cost_sources: list[dict[str, object]]


def test_source_kinds_without_quantity() -> None:
    """来源类型只列类型、不带件数，同类型去重，多种用顿号连（Rocky 2026-12-08）。"""
    (column,) = export.export_columns(["sourceKind"])
    row = SourceRow(
        SourceLine(
            [
                {"kind": "shipment", "scope_ref": "shipping:SP9001", "quantity": "2"},
                {"kind": "shipment", "scope_ref": "shipping:SP9002", "quantity": "1"},
                {"kind": "missing", "scope_ref": "order:900001", "quantity": "1"},
            ]
        )
    )
    assert column.value(row) == "发货单、无来源"


def test_labels_cover_every_code() -> None:
    """新增审核状态 / 发货类型 / 成本来源类型时，导出的中文名要一起加。"""
    assert set(export.STATUS_TEXT) == set(REVIEW_STATUSES)
    assert set(export.FULFILLMENT_TEXT) == set(service.FULFILLMENT_TYPES)
    assert set(service.SOURCE_KINDS) <= set(export.SOURCE_KIND_TEXT)
    assert service.CHANGED_AFTER_REVIEW in export.REASON_TEXT


def test_small_helpers() -> None:
    assert [export.column_letter(i) for i in (1, 26, 27, 52, 53)] == ["A", "Z", "AA", "AZ", "BA"]
    assert export.action_text("first", "pass") == "初审通过"
    assert export.action_text("final", "reject") == "终审退回"
    assert export.action_text("final", "revert") == "撤销终审"
    assert export.beijing_time(datetime(2026, 12, 3, 16, 5, tzinfo=UTC)) == "2026-12-04 00:05"
    assert export.beijing_time(None) == ""
    parts = export.source_parts(
        [
            {"kind": "shipment", "scope_ref": "shipping:SP9001", "quantity": "2"},
            {"kind": "shipment", "scope_ref": "shipping:SP9001", "quantity": "4"},
            {"kind": "missing", "quantity": None},
        ]
    )
    assert parts == [("shipment", "SP9001", Decimal("6")), ("missing", "", None)]
    # 件数不是数字：当没有件数，不抛错
    assert export.source_parts([{"kind": "entry", "quantity": "abc"}]) == [("entry", "", None)]
