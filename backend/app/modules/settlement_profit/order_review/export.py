"""订单审核导出 Excel（Rocky 2026-12-03：按当前筛选导出，最多 5 万行，超过提示先缩小筛选）。

xlsx 用标准库（zipfile）流式写，不加依赖；文字一律写成内联字符串（Excel 不会当公式算，
订单号、ItemID 这类长数字也不会变成科学计数法），金额、件数、汇率写成数字，可以直接求和。
中文显示名与前端 orderReviewApi.ts 的同名表一致；新增编码要两边一起加（有测试兜底）。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import IO, Any, Final
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

EXPORT_MAX_ROWS: Final = 50_000
BEIJING: Final = timezone(timedelta(hours=8))

STATUS_TEXT: Final[dict[str, str]] = {
    "pending": "待审",
    "auto": "自动通过",
    "first_passed": "初审通过",
    "final_passed": "终审通过",
    "rejected": "退回",
}
REASON_TEXT: Final[dict[str, str]] = {
    "wfs_carrier_shipment": "WFS 承运货件（确认头程）",
    "self_fulfilled": "自发货（采购价、头程、尾程）",
    "fixed_value": "成本来源 = 固定值",
    "last_received": "成本来源 = 最近签收成本",
    "cost_missing": "没有成本来源",
    "shipment_detail_invalid": "发货单明细不完整",
    "owner_missing": "商品无负责人",
    "cancelled_refund": "同期卖出又取消（确认无成本）",
    "original_cost_incomplete": "退货原订单成本不全（货本留空）",
    "changed_after_review": "审核后数据有变",
}
KIND_TEXT: Final[dict[str, str]] = {"sale": "销售", "refund": "退款", "mcf": "MCF"}
FULFILLMENT_TEXT: Final[dict[str, str]] = {"wfs": "WFS", "seller": "自发货"}
SOURCE_KIND_TEXT: Final[dict[str, str]] = {
    "shipment": "发货单",
    "entry": "人工录入",
    "fixed_value": "固定值",
    "last_received": "最近签收",
    "missing": "无来源",
    "outbound": "出库单",
    "refund": "退款冲回",
    "cancelled_refund": "取消退款",
}
STAGE_TEXT: Final[dict[str, str]] = {"first": "初审", "final": "终审"}
DECISION_TEXT: Final[dict[str, str]] = {"pass": "通过", "reject": "退回", "revert": "撤销"}


def action_text(stage: str, decision: str) -> str:
    """最近一次审核动作的中文：初审通过 / 终审退回 / 撤销初审 ……"""
    stage_text = STAGE_TEXT.get(stage, stage)
    if decision == "revert":
        return f"撤销{stage_text}"
    return f"{stage_text}{DECISION_TEXT.get(decision, decision)}"


def beijing_time(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def source_parts(sources: Iterable[dict[str, Any]]) -> list[tuple[str, str, Decimal | None]]:
    """成本来源按「类型 + 单据号」合并、件数相加（同前端 sourceParts）。"""
    merged: dict[tuple[str, str], Decimal | None] = {}
    order: list[tuple[str, str]] = []
    for source in sources:
        kind = str(source.get("kind") or "")
        scope_ref = str(source.get("scope_ref") or "")
        ref = scope_ref.split(":", 1)[1] if ":" in scope_ref else ""
        raw = source.get("quantity")
        try:
            quantity = None if raw in (None, "") else Decimal(str(raw))
        except InvalidOperation:  # 段上的件数不是数字：当没有件数，不让导出 500
            quantity = None
        key = (kind, ref)
        if key not in merged:
            order.append(key)
            merged[key] = quantity
        elif quantity is not None:
            current = merged[key]
            merged[key] = quantity if current is None else current + quantity
    return [(kind, ref, merged[(kind, ref)]) for kind, ref in order]


@dataclass(frozen=True, slots=True)
class Column:
    title: str
    width: int
    value: Callable[[Any], object]
    # 0 = 普通；MONEY_STYLE = 金额显示两位小数、千分位（值仍是完整精度的数字）
    style: int = 0


@dataclass(frozen=True, slots=True)
class LastAction:
    stage: str
    decision: str
    comment: str | None
    actor: str
    acted_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExportRow:
    """一行导出：订单行 + 审核行，加上服务层补好的显示信息。"""

    line: Any
    review: Any
    store_name: str | None
    report_date: date | None
    type_names: list[str]
    order_date: date | None
    first_name: str | None
    final_name: str | None
    last: LastAction | None


def _iso(value: date | None) -> str:
    return value.isoformat() if value else ""


def _reasons(row: ExportRow) -> str:
    codes = list(row.line.reasons or [])
    codes += [r for r in (row.review.reasons or []) if r == "changed_after_review"]
    return "；".join(REASON_TEXT.get(code, code) for code in dict.fromkeys(codes))


def _profit(row: ExportRow) -> Decimal | None:
    cost = row.line.cost_total_usd
    return None if cost is None else row.line.settlement_amount_usd - cost


def _sources(row: ExportRow) -> str:
    return "；".join(
        SOURCE_KIND_TEXT.get(kind, kind) + (f" ×{format(qty.normalize(), 'f')}" if qty else "")
        for kind, _, qty in source_parts(row.line.cost_sources or [])
    )


def _documents(row: ExportRow) -> str:
    return "；".join(ref for _, ref, _ in source_parts(row.line.cost_sources or []) if ref)


def _usd(attr: str, title: str) -> Column:
    return Column(f"{title}（USD）", 12, lambda r: getattr(r.line, attr), MONEY_STYLE)


def _cny(attr: str, title: str) -> Column:
    return Column(f"{title}（CNY）", 12, lambda r: getattr(r.line, attr), MONEY_STYLE)


def export_columns() -> list[Column]:
    """导出的列：页面上能配的列全部导出，另加审核人、审核时间（北京时间）、最近审核和备注。"""
    return [
        Column("客户订单号", 22, lambda r: r.line.platform_order_no),
        Column("采购订单号", 22, lambda r: r.line.purchase_order_no),
        Column("订单行号", 9, lambda r: r.line.order_line_no),
        Column("店铺", 20, lambda r: r.store_name or f"{r.line.store_id}（店铺维表无此店）"),
        Column("回款日", 12, lambda r: _iso(r.report_date)),
        Column("账单月", 10, lambda r: r.line.bill_month.strftime("%Y-%m")),
        Column("ItemID", 14, lambda r: r.line.item_id),
        Column("MSKU", 20, lambda r: r.line.msku),
        Column("SKU", 18, lambda r: r.line.sku),
        Column("GTIN", 16, lambda r: r.line.gtin),
        Column("负责人", 12, lambda r: r.line.owner_id),
        Column("类型", 8, lambda r: KIND_TEXT.get(r.line.line_kind, r.line.line_kind)),
        Column(
            "发货类型",
            9,
            lambda r: FULFILLMENT_TEXT.get(r.line.fulfillment_type, r.line.fulfillment_type),
        ),
        Column("件数", 7, lambda r: r.line.quantity),
        Column("订单时间", 12, lambda r: _iso(r.order_date)),
        Column("结算时间", 12, lambda r: _iso(r.line.posted_date)),
        Column("交易类型", 30, lambda r: "；".join(r.type_names)),
        _usd("sales_usd", "销售"),
        _usd("refund_usd", "退款"),
        _usd("promotion_usd", "促销折扣"),
        _usd("commission_usd", "佣金"),
        _usd("return_fee_usd", "退货处理费"),
        _usd("tax_withheld_usd", "税费代收代缴"),
        _usd("wfs_fulfillment_fee_usd", "WFS 配送费"),
        _usd("mcf_fee_usd", "MCF 费"),
        _usd("settlement_amount_usd", "结算净额"),
        _cny("purchase_cny", "采购价"),
        _cny("head_cny", "头程"),
        _cny("last_leg_cny", "尾程"),
        Column("来源类型", 20, _sources),
        Column("单据号", 26, _documents),
        _cny("cost_total_cny", "货本合计"),
        _usd("cost_total_usd", "货本"),
        Column(
            "汇率", 9, lambda r: "汇率缺失" if r.line.fx_status == "missing" else r.line.fx_rate
        ),
        Column("利润（USD）", 12, _profit, MONEY_STYLE),
        Column("待审原因", 32, _reasons),
        Column("审核状态", 10, lambda r: STATUS_TEXT.get(r.review.review_status, "")),
        Column("初审人", 12, lambda r: r.first_name or r.review.first_reviewed_by),
        Column("初审时间（北京）", 17, lambda r: beijing_time(r.review.first_reviewed_at)),
        Column("终审人", 12, lambda r: r.final_name or r.review.final_reviewed_by),
        Column("终审时间（北京）", 17, lambda r: beijing_time(r.review.final_reviewed_at)),
        Column(
            "最近审核", 10, lambda r: action_text(r.last.stage, r.last.decision) if r.last else ""
        ),
        Column("审核备注", 32, lambda r: r.last.comment if r.last else ""),
        Column("备注人", 12, lambda r: r.last.actor if r.last and r.last.comment else ""),
        Column(
            "备注时间（北京）",
            17,
            lambda r: beijing_time(r.last.acted_at) if r.last and r.last.comment else "",
        ),
    ]


# --------------------------------------------------------------------------- xlsx

_ILLEGAL_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_MAIN_NS: Final = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS: Final = "http://schemas.openxmlformats.org/package/2006/relationships"
_SHEET_TYPE: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml"
MONEY_STYLE: Final = 2
XLSX_MEDIA_TYPE: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def column_letter(index: int) -> str:
    """1 → A，27 → AA。"""
    out = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        out = chr(65 + remainder) + out
    return out


def _cell(ref: str, value: object, style: int = 0) -> str:
    style_attr = f' s="{style}"' if style else ""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        value = "是" if value else "否"
    if isinstance(value, (int, Decimal, float)):
        number = format(Decimal(str(value)), "f") if not isinstance(value, int) else str(value)
        return f'<c r="{ref}"{style_attr}><v>{number}</v></c>'
    text = _ILLEGAL_XML.sub("", str(value))
    space = ' xml:space="preserve"' if text != text.strip() else ""
    return f'<c r="{ref}"{style_attr} t="inlineStr"><is><t{space}>{escape(text)}</t></is></c>'


def _write_sheet(out: IO[bytes], columns: Sequence[Column], rows: Iterable[Any]) -> int:
    letters = [column_letter(i) for i in range(1, len(columns) + 1)]
    last = letters[-1]
    head = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_MAIN_NS}" xmlns:r="{_REL_NS}">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews><cols>"
        + "".join(
            f'<col min="{i}" max="{i}" width="{c.width}" customWidth="1"/>'
            for i, c in enumerate(columns, 1)
        )
        + '</cols><sheetData><row r="1">'
        + "".join(_cell(f"{letters[i]}1", c.title, 1) for i, c in enumerate(columns))
        + "</row>"
    )
    out.write(head.encode("utf-8"))
    count = 0
    for row_number, row in enumerate(rows, start=2):
        cells = "".join(
            _cell(f"{letters[i]}{row_number}", c.value(row), c.style) for i, c in enumerate(columns)
        )
        out.write(f'<row r="{row_number}">{cells}</row>'.encode())
        count += 1
    out.write(f'</sheetData><autoFilter ref="A1:{last}{count + 1}"/></worksheet>'.encode())
    return count


def write_xlsx(sheet_name: str, columns: Sequence[Column], rows: Iterable[Any]) -> bytes:
    """一张表的 xlsx：表头加粗、冻结首行、带筛选；行按迭代顺序流式写入压缩包。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_SHEET_TYPE}.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            f'ContentType="{_SHEET_TYPE}.worksheet+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{_SHEET_TYPE}.styles+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PKG_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_REL_NS}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{_MAIN_NS}" xmlns:r="{_REL_NS}"><sheets>'
            f'<sheet name="{escape(sheet_name[:31])}" sheetId="1" r:id="rId1"/>'
            "</sheets></workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PKG_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_REL_NS}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{_REL_NS}/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<styleSheet xmlns="{_MAIN_NS}">'
            '<fonts count="2"><font><sz val="11"/><name val="Arial"/></font>'
            '<font><b/><sz val="11"/><name val="Arial"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
            '</cellStyleXfs><cellXfs count="3">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
            "</cellStyles></styleSheet>",
        )
        with archive.open("xl/worksheets/sheet1.xml", "w", force_zip64=True) as sheet:
            _write_sheet(sheet, columns, rows)
    return buffer.getvalue()
