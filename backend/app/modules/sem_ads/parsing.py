"""SEM 接口返回的解析（纯函数，不连库、不调接口）。

扣费记录（POST /v3/advertising/sem/billing-history）：
- 请求体 {"page": {"offset": 页码, "limit": 每页条数}}；offset 实测是页码（0 起），不是记录偏移，
  limit 最大 200（2026-12-01 生产只读探测）。
- 返回 {"data": [行…], "pagination": {"pageNo", "pageSize", "totalCount", "totalPages"}}；
  行：invoiceDate、billingDateFrom、billingDateTo、status、amount、currency、paymentMode。
  amount 扣费为负、返还为正。

效果报表（SEM_PERFORMANCE，ZIP 里一个 CSV）：
- 列：Date、Campaign ID、Campaign Name、SKU、Item ID、Impressions、Clicks、
  Average Click-Through Rate (CTR)、Ad Spend、Sales、ROAS（点击率、ROAS 不存，页面按合计重算）。
- 没有数据时只有表头加一行提示（第一格以 "No Content found" 开头），按空报表处理。
- 提交：reportType / reportVersion 放查询参数，日期范围放请求体 rowFilters；状态依次为
  RECEIVED → INPROGRESS → READY（或 ERROR），实测生成约 12 分钟；同类报表每店每小时限 1 次。
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

BILLING_PATH: Final = "/v3/advertising/sem/billing-history"
REPORT_REQUEST_PATH: Final = "/v3/reports/reportRequests"
REPORT_STATUS_PATH: Final = "/v3/reports/reportRequests/{request_id}"
REPORT_DOWNLOAD_PATH: Final = "/v3/reports/downloadReport"
REPORT_QUERY: Final = {"reportType": "SEM_PERFORMANCE", "reportVersion": "v1"}
BILLING_PAGE_SIZE: Final = 200
MAX_BILLING_PAGES: Final = 20
MAX_CSV_BYTES: Final = 20 * 1024 * 1024

REPORT_COLUMNS: Final = (
    "Date",
    "Campaign ID",
    "Campaign Name",
    "SKU",
    "Item ID",
    "Impressions",
    "Clicks",
    "Ad Spend",
    "Sales",
)
NO_CONTENT_PREFIX: Final = "No Content found"
_DIGITS = re.compile(r"^[0-9]{1,32}$")


class SemParseError(RuntimeError):
    """args[0] 是稳定错误码。"""


def billing_body(page_no: int) -> dict[str, Any]:
    return {"page": {"offset": page_no, "limit": BILLING_PAGE_SIZE}}


def report_body(start: date, end: date) -> dict[str, Any]:
    """效果报表按日期范围（含两端）。实测 2026-04-01 ~ 10-28 一次提交可用（2026-12-01）。"""
    return {
        "rowFilters": [
            {
                "type": "rangeFilter",
                "columnName": "Date",
                "from": start.isoformat(),
                "to": end.isoformat(),
            }
        ]
    }


@dataclass(frozen=True, slots=True)
class BillingRow:
    invoice_at: datetime
    billing_date_from: date
    billing_date_to: date
    amount: Decimal
    currency_code: str | None
    status: str | None
    payment_mode: str | None

    @property
    def kind(self) -> str:
        return "refund" if self.amount > 0 else "charge"

    @property
    def row_hash(self) -> str:
        parts = (
            self.invoice_at.isoformat(),
            self.billing_date_from.isoformat(),
            self.billing_date_to.isoformat(),
            str(self.amount.normalize()),
            self.currency_code or "",
            self.status or "",
            self.payment_mode or "",
        )
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BillingPage:
    rows: list[BillingRow]
    page_no: int
    total_count: int
    total_pages: int


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    # 接口给的是不带时区的时间；万一带了时区，只保留本地时刻，和库里列（不带时区）一致
    return parsed.replace(tzinfo=None)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        if cleaned.isdigit():
            return int(cleaned)
    return None


def parse_billing_page(payload: Any) -> BillingPage:
    """一页扣费记录。行字段缺失或格式不对 → 整页拒绝（WALMART_SEM_BILLING_ROW_INVALID）。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("pagination"), dict):
        raise SemParseError("WALMART_SEM_BILLING_INVALID")
    items = payload.get("data", [])
    if not isinstance(items, list):
        raise SemParseError("WALMART_SEM_BILLING_INVALID")
    pagination = payload["pagination"]
    page_no = _int(pagination.get("pageNo"))
    total_count = _int(pagination.get("totalCount"))
    total_pages = _int(pagination.get("totalPages"))
    if page_no is None or total_count is None or total_pages is None:
        raise SemParseError("WALMART_SEM_BILLING_INVALID")
    rows: list[BillingRow] = []
    for item in items:
        if not isinstance(item, dict):
            raise SemParseError("WALMART_SEM_BILLING_ROW_INVALID")
        invoice_at = _datetime(item.get("invoiceDate"))
        start = _datetime(item.get("billingDateFrom"))
        end = _datetime(item.get("billingDateTo"))
        amount = _decimal(item.get("amount"))
        if invoice_at is None or start is None or end is None or amount is None:
            raise SemParseError("WALMART_SEM_BILLING_ROW_INVALID")
        rows.append(
            BillingRow(
                invoice_at=invoice_at,
                billing_date_from=start.date(),
                billing_date_to=end.date(),
                amount=amount,
                currency_code=_text(item.get("currency"), 8),
                status=_text(item.get("status"), 32),
                payment_mode=_text(item.get("paymentMode"), 32),
            )
        )
    return BillingPage(rows=rows, page_no=page_no, total_count=total_count, total_pages=total_pages)


@dataclass(frozen=True, slots=True)
class PerformanceRow:
    report_date: date
    campaign_id: str
    campaign_name: str | None
    sku: str | None
    item_id: str
    impressions: int
    clicks: int
    ad_spend: Decimal
    sales: Decimal

    @property
    def key(self) -> tuple[date, str, str]:
        return (self.report_date, self.campaign_id, self.item_id)

    @property
    def row_hash(self) -> str:
        parts = (
            self.report_date.isoformat(),
            self.campaign_id,
            self.campaign_name or "",
            self.sku or "",
            self.item_id,
            str(self.impressions),
            str(self.clicks),
            str(self.ad_spend.normalize()),
            str(self.sales.normalize()),
        )
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PerformanceReport:
    rows: list[PerformanceRow]
    csv_sha256: str

    @property
    def start_date(self) -> date | None:
        return min((r.report_date for r in self.rows), default=None)

    @property
    def end_date(self) -> date | None:
        return max((r.report_date for r in self.rows), default=None)


def read_report_csv(zip_bytes: bytes) -> str:
    """ZIP 里只取第一个 CSV；解压后超过 MAX_CSV_BYTES 拒绝。"""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise SemParseError("WALMART_SEM_REPORT_EMPTY_ZIP")
            # ZIP 头里的大小可以不真实：流式读，读到上限多一个字节就拒绝（#381 审核 P3-1）
            with archive.open(names[0]) as handle:
                raw = handle.read(MAX_CSV_BYTES + 1)
            if len(raw) > MAX_CSV_BYTES:
                raise SemParseError("WALMART_SEM_REPORT_TOO_LARGE")
            return raw.decode("utf-8-sig")
    except (zipfile.BadZipFile, UnicodeDecodeError):
        raise SemParseError("WALMART_SEM_REPORT_INVALID_ZIP") from None


def parse_report_csv(text: str) -> PerformanceReport:
    """表头必须包含 REPORT_COLUMNS；"No Content found" 提示行 → 空报表。

    商品 ID / 广告活动 ID 不是纯数字、花费为空、日期或数字列格式不对、"没有内容"提示和数据行
    同时出现 → 整份报表拒绝，不写任何数据
    （#381 终审问题二：跳过会少算花费，还会把范围内对应的旧数据标成缺失）。
    同一日期 × 广告活动 × 商品出现两次 → 拒绝（实测唯一）。
    """
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    missing = [c for c in REPORT_COLUMNS if c not in header]
    if missing:
        raise SemParseError("WALMART_SEM_REPORT_COLUMNS_CHANGED")
    rows: list[PerformanceRow] = []
    seen: set[tuple[date, str, str]] = set()
    no_content = False
    for raw in reader:
        item = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        if item.get("Date", "").startswith(NO_CONTENT_PREFIX):
            no_content = True
            continue
        if not any(item.values()):
            continue
        item_id = item.get("Item ID", "")
        campaign_id = item.get("Campaign ID", "")
        # 广告活动 ID 和商品 ID 都必须是纯数字（实测如此）；花费不能为空（空花费当 0 会少算）
        if not _DIGITS.match(item_id) or not _DIGITS.match(campaign_id) or not item.get("Ad Spend"):
            raise SemParseError("WALMART_SEM_REPORT_ROW_INVALID")
        try:
            report_date = date.fromisoformat(item["Date"])
        except ValueError:
            raise SemParseError("WALMART_SEM_REPORT_ROW_INVALID") from None
        impressions = _int(item.get("Impressions") or "0")
        clicks = _int(item.get("Clicks") or "0")
        spend = _decimal(item["Ad Spend"])
        sales = _decimal(item.get("Sales") or "0")
        if impressions is None or clicks is None or spend is None or sales is None:
            raise SemParseError("WALMART_SEM_REPORT_ROW_INVALID")
        row = PerformanceRow(
            report_date=report_date,
            campaign_id=campaign_id,
            campaign_name=item.get("Campaign Name") or None,
            sku=(item.get("SKU") or None) and item["SKU"][:128],
            item_id=item_id,
            impressions=impressions,
            clicks=clicks,
            ad_spend=spend,
            sales=sales,
        )
        if row.key in seen:
            raise SemParseError("WALMART_SEM_REPORT_DUPLICATE_ROW")
        seen.add(row.key)
        rows.append(row)
    if no_content and rows:
        # "没有内容"提示和数据行同时出现，报表形状不对
        raise SemParseError("WALMART_SEM_REPORT_ROW_INVALID")
    return PerformanceReport(rows=rows, csv_sha256=digest)


def request_id_of(payload: Any) -> str | None:
    if isinstance(payload, dict):
        value = payload.get("requestId")
        if isinstance(value, str) and value.strip():
            return value.strip()[:128]
    return None


def request_status_of(payload: Any) -> str | None:
    if isinstance(payload, dict):
        value = payload.get("requestStatus")
        if isinstance(value, str) and value.strip():
            return value.strip().upper()[:32]
    return None
