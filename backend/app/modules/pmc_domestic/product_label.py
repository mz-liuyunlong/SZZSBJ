"""打包单（仓库）产品标签：50×30mm 单页 PDF，条码 Code128 编 14 位 GTIN。

PRP：PRPs/pmc-domestic-packing-product-label.md。

快照确定条码和 SKU，已匹配的 Listing 提供英文标题。标准 PDF 字体，无额外依赖。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

BlockReason = Literal[
    "PACKING_LABEL_GTIN_MISSING",
    "PACKING_LABEL_GTIN_INVALID",
    "PACKING_LABEL_MSKU_MISSING",
    "PACKING_LABEL_MSKU_INVALID",
    "PACKING_LABEL_LISTING_MISMATCH",
    "PACKING_LABEL_TEXT_INVALID",
]

# Code128 码字 0..106 的条 / 空宽度（模块数，条起头）；106 = Stop（7 段 13 模块，含终止条）。
_PATTERNS = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 "
    "221213 221312 231212 112232 122132 122231 113222 123122 123221 "
    "223211 221132 221231 213212 223112 312131 311222 321122 321221 "
    "312212 322112 322211 212123 212321 232121 111323 131123 131321 "
    "112313 132113 132311 211313 231113 231311 112133 112331 132131 "
    "113123 113321 133121 313121 211331 231131 213113 213311 213131 "
    "311123 311321 331121 312113 312311 332111 314111 221411 431111 "
    "111224 111422 121124 121421 141122 141221 112214 112412 122114 "
    "122411 142112 142211 241211 221114 413111 241112 134111 111242 "
    "121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 "
    "113141 114131 311141 411131 211412 211214 211232 2331112"
).split()
START_C = 105
STOP = 106

MM = 72 / 25.4
PAGE_W_MM, PAGE_H_MM = 50.0, 30.0
BAR_TOTAL_MM = PAGE_W_MM * 0.86  # 条码总宽约占标签 86%（与样张一致）
BAR_HEIGHT_MM = 11.5
BAR_BOTTOM_MM = 15.8
GTIN_SIZE, GTIN_BASELINE_MM = 9.8, 11.1
FOOT_SIZE, FOOT_BASELINE_MM = 9.3, 2.3
DIGIT_EM = 0.556
# Times-Roman 的可打印 ASCII 字宽，单位为 1/1000 em，避免宽字符越过纸边。
# fmt: off
_TIMES_WIDTHS = (
    250, 333, 408, 500, 500, 833, 778, 180, 333, 333, 500, 564, 250, 333, 250, 278,
    500, 500, 500, 500, 500, 500, 500, 500, 500, 500, 278, 278, 564, 564, 564, 444,
    921, 722, 667, 667, 722, 611, 556, 722, 722, 333, 389, 722, 611, 889, 722, 722,
    556, 722, 667, 556, 611, 722, 722, 944, 722, 722, 611, 333, 278, 333, 469, 500,
    333, 444, 500, 444, 500, 444, 333, 500, 500, 278, 278, 500, 278, 778, 500, 500,
    500, 500, 333, 389, 278, 500, 500, 722, 500, 500, 444, 480, 200, 480, 541,
)
# fmt: on
TITLE_SIZE = 7.35


def printable_title(title: str | None) -> str:
    value = unicodedata.normalize("NFKC", " ".join((title or "").split()))
    value = value.translate(str.maketrans("×‐‑–—‘’“”", "x----''" + '"' * 2))
    if not value.isascii() or not value.isprintable() or not re.search("[A-Za-z]", value):
        return ""
    return value


def short_title(title: str) -> str:
    def fits(line):
        return sum(_TIMES_WIDTHS[ord(c) - 32] for c in line) * TITLE_SIZE / 1000 <= 42 * MM

    if len(title) <= 35 and fits(title):
        return title
    prefix = title[:30]
    suffix = "..." + title[-2:]
    while not fits(prefix + suffix):
        prefix = prefix[:-1]
    return prefix + suffix


def gtin_check_ok(digits: str) -> bool:
    """GS1 校验位：12～14 位都按「左补 0 到 14 位」算，补 0 不改变结果。"""
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def block_reason(gtin: str | None, msku: str | None) -> BlockReason | None:
    """为什么这张单出不了标签；能出返回 None。只看审批快照里的 GTIN / MSKU，不回退。"""
    value = (gtin or "").strip()
    if not value:
        return "PACKING_LABEL_GTIN_MISSING"
    if not (value.isascii() and value.isdigit() and len(value) in (12, 13, 14)):
        return "PACKING_LABEL_GTIN_INVALID"
    if not gtin_check_ok(value):
        return "PACKING_LABEL_GTIN_INVALID"
    name = (msku or "").strip()
    if not name:
        return "PACKING_LABEL_MSKU_MISSING"
    if any(not 32 <= ord(ch) <= 126 for ch in name):
        return "PACKING_LABEL_MSKU_INVALID"
    return None


def codewords(gtin14: str) -> list[int]:
    """Start C + 7 对数字 + 校验字符 + Stop；校验字符 = (105 + Σ 位置 × 值) mod 103。"""
    if not (len(gtin14) == 14 and gtin14.isascii() and gtin14.isdigit()):
        raise ValueError("Code128 Subset C here takes exactly 14 digits")
    data = [int(gtin14[i : i + 2]) for i in range(0, 14, 2)]
    check = (START_C + sum(pos * value for pos, value in enumerate(data, start=1))) % 103
    return [START_C, *data, check, STOP]


def modules(words: list[int]) -> str:
    """模块串：'1' = 条，'0' = 空；14 位 GTIN 共 112 模块，不含静区。"""
    out = []
    for word in words:
        for index, width in enumerate(_PATTERNS[word]):
            out.append(("1" if index % 2 == 0 else "0") * int(width))
    return "".join(out)


def bars(gtin14: str) -> list[tuple[float, float]]:
    """条的 (左边 x, 宽度)，单位 pt；条码水平居中、总宽 = 50mm × 0.86。"""
    pattern = modules(codewords(gtin14))
    module = BAR_TOTAL_MM * MM / len(pattern)
    left = (PAGE_W_MM * MM - BAR_TOTAL_MM * MM) / 2
    result = []
    for match in re.finditer("1+", pattern):
        result.append((left + match.start() * module, (match.end() - match.start()) * module))
    return result


def _num(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _pdf_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _content(gtin14: str, sku: str, title: str) -> bytes:
    width = PAGE_W_MM * MM
    y, height = BAR_BOTTOM_MM * MM, BAR_HEIGHT_MM * MM
    lines = ["0 g"]
    lines += [f"{_num(x)} {_num(y)} {_num(w)} {_num(height)} re" for x, w in bars(gtin14)]
    lines.append("f")
    gtin_x = (width - len(gtin14) * DIGIT_EM * GTIN_SIZE) / 2
    # Helvetica 数字、字母的宽度上限按字符类别估算，长 SKU 缩小字号，留出 CN 的独立区域。
    sku_em = sum(DIGIT_EM if c.isdigit() else 1 for c in sku)
    sku_size = min(FOOT_SIZE, 34 * MM / sku_em)
    for font, size, x, base, text in (
        ("F1", GTIN_SIZE, gtin_x, GTIN_BASELINE_MM * MM, gtin14),
        ("F2", TITLE_SIZE, 3.8 * MM, 7.8 * MM, short_title(title)),
        ("F1", sku_size, 3.2 * MM, FOOT_BASELINE_MM * MM, sku),
        ("F1", FOOT_SIZE, 40 * MM, FOOT_BASELINE_MM * MM, "CN"),
    ):
        lines.append(
            f"BT /{font} {_num(size)} Tf {_num(x)} {_num(base)} Td ({_pdf_text(text)}) Tj ET"
        )
    return ("\n".join(lines) + "\n").encode("ascii")


def render_label(gtin: str, sku: str, title: str) -> bytes:
    """只接受通过身份核对的标签内容。"""
    title = printable_title(title)
    if block_reason(gtin, sku) is not None or not title:
        raise ValueError("invalid label text")
    stream = _content(gtin.strip().zfill(14), sku.strip(), title)
    w, h = _num(PAGE_W_MM * MM), _num(PAGE_H_MM * MM)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] "
            "/Resources << /Font << /F1 4 0 R /F2 6 0 R >> >> /Contents 5 0 R >>"
        ).encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def filename(gtin: str, msku: str) -> str:
    """``<MSKU>_<GTIN14>.pdf``：MSKU 里字母数字 ``-_`` 以外的字符换成 ``_``，纯 ASCII。"""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", msku.strip()) or "label"
    return f"{safe}_{gtin.strip().zfill(14)}.pdf"
