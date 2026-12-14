"""个人信息检查（照搬 PR 2 的 wfs_report_engine._pii_scan，2026-10 r3 修过误判）。

下载后、导入前在内存里查：表头像买家 / 收件人的姓名、邮箱、电话、地址、邮编，或内容里出现邮箱、
带分隔符的电话（纯数字、小数、日期都不算）。只回命中的列名，不回值。
订单号类表头（Order ID、Customer Order ID）不是个人信息，不拦。
"""

from __future__ import annotations

import csv
import io
import re
from typing import Final

EMAIL_VALUE_RE: Final = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_VALUE_RE: Final = re.compile(r"^(\+?1[ .-])?(\(\d{3}\) ?|\d{3}[ -])\d{3}[ -]\d{4}$")
PII_HEADER_RE: Final = re.compile(
    r"(customer|buyer|recipient|shipping|ship to|consumer|shopper)[ _]*"
    r"(name|email|phone|address|city|zip|postal)"
    r"|^name$|first ?name|last ?name|full ?name|e-?mail|phone|street|address|postal|zip ?code",
    re.I,
)
MAX_ROWS: Final = 200_000


def scan(content: bytes) -> list[str]:
    """一个 CSV：命中的列名（表头像个人信息，或有值像邮箱 / 带分隔符电话）。空 = 没命中。"""
    text = io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", errors="replace", newline="")
    reader = csv.reader(text)
    header = [h.strip() for h in next(reader, [])]
    hits = {h for h in header if h and PII_HEADER_RE.search(h)}
    for index, row in enumerate(reader):
        for col, cell in enumerate(row):
            cell = cell.strip()
            if cell and (EMAIL_VALUE_RE.search(cell) or PHONE_VALUE_RE.match(cell)):
                hits.add(header[col] if col < len(header) else f"col{col}")
        if index >= MAX_ROWS:
            break
    return sorted(hits)
