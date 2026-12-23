"""产品标签生成（PRP pmc-domestic-packing-product-label §5）：编码层、几何层、文本层、校验。

不连数据库、不加依赖。编码夹具是开发时用 8088 在用的 reportlab 生成器离线算出、逐位核对过的码字和
模块串（reportlab 不在本项目依赖里，所以写成常量）；GTIN 都是公开示例号，不是真实商品。
"""

import io
import re

import pytest
from pypdf import PdfReader

from app.modules.pmc_domestic import product_label as pl

# GTIN14 -> Code128 码字（reportlab Code128 auto 选 Subset C 的结果）
CODEWORDS = {
    "00012345678905": [105, 0, 1, 23, 45, 67, 89, 5, 24, 106],
    "04006381333931": [105, 4, 0, 63, 81, 33, 39, 31, 2, 106],
    "00614141000036": [105, 0, 61, 41, 41, 0, 0, 36, 45, 106],
}
MODULES_00012345678905 = (
    "1101001110011011001100110011011001110110111010111011000100001011001101101111010001"
    "001100111010011001100011101011"
)
MM = 72 / 25.4


@pytest.mark.parametrize(("gtin14", "words"), CODEWORDS.items())
def test_codewords_match_the_reference_generator(gtin14, words):
    assert pl.codewords(gtin14) == words
    data = words[1:8]
    assert words[0] == 105 and words[-1] == 106  # Start C … Stop
    assert words[8] == (105 + sum(i * v for i, v in enumerate(data, start=1))) % 103


def test_module_string_matches_the_reference_bit_for_bit():
    modules = pl.modules(pl.codewords("00012345678905"))
    assert modules == MODULES_00012345678905
    assert len(modules) == 112  # 9 × 11 + Stop 13，不含静区


def test_codewords_refuse_anything_but_14_digits():
    for bad in ("0001234567890", "000123456789055", "0001234567890A"):
        with pytest.raises(ValueError):
            pl.codewords(bad)


@pytest.mark.parametrize(
    ("gtin", "msku", "reason"),
    [
        ("012345678905", "TEST-MSKU", None),  # 12 位
        ("4006381333931", "TEST-MSKU", None),  # 13 位
        ("00614141000036", "TEST-MSKU", None),  # 14 位
        (None, "TEST-MSKU", "PACKING_LABEL_GTIN_MISSING"),
        ("  ", "TEST-MSKU", "PACKING_LABEL_GTIN_MISSING"),
        ("00000000000001", "TEST-MSKU", "PACKING_LABEL_GTIN_INVALID"),  # 校验位错
        ("96385074", "TEST-MSKU", "PACKING_LABEL_GTIN_INVALID"),  # GTIN-8 不收
        ("0061414100003X", "TEST-MSKU", "PACKING_LABEL_GTIN_INVALID"),
        ("００６１４１４１００００３６", "TEST-MSKU", "PACKING_LABEL_GTIN_INVALID"),  # 全角数字
        ("00614141000036", None, "PACKING_LABEL_MSKU_MISSING"),
        ("00614141000036", " ", "PACKING_LABEL_MSKU_MISSING"),
        ("00614141000036", "测试-1A", "PACKING_LABEL_MSKU_INVALID"),
        ("00614141000036", "TEST\tMSKU", "PACKING_LABEL_MSKU_INVALID"),
    ],
)
def test_block_reason(gtin, msku, reason):
    assert pl.block_reason(gtin, msku) == reason


def test_render_refuses_inputs_that_did_not_pass_the_check():
    with pytest.raises(ValueError):
        pl.render_label("00000000000001", "TEST-SKU", "Product")


def _rects(pdf: bytes):
    stream = re.search(rb"stream\n(.*?)endstream", pdf, re.S).group(1).decode("ascii")
    return [tuple(map(float, m)) for m in re.findall(r"(\S+) (\S+) (\S+) (\S+) re", stream)]


def test_pdf_is_one_page_50x30mm_with_gtin_sku_and_origin_text():
    pdf = pl.render_label("012345678905", "TEST-SKU", "Wooden Tray")
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) == 1
    box = reader.pages[0].mediabox
    assert float(box.width) == pytest.approx(50 * MM, abs=0.01)
    assert float(box.height) == pytest.approx(30 * MM, abs=0.01)
    text = reader.pages[0].extract_text()
    assert "00012345678905" in text  # 左补 0 到 14 位
    assert "TEST-SKU" in text and "CN" in text and "Wooden Tray" in text
    assert pl.render_label("012345678905", "TEST-SKU", "Wooden Tray") == pdf  # 同输入同字节


def test_bar_geometry_matches_the_layout():
    rects = _rects(pl.render_label("00012345678905", "TEST-SKU", "Product"))
    left = min(x for x, _y, _w, _h in rects)
    right = max(x + w for x, _y, w, _h in rects)
    assert left / MM == pytest.approx(3.5, abs=0.01)  # 居中、无静区
    assert (right - left) / MM == pytest.approx(43.0, abs=0.01)  # 50mm × 0.86
    assert {round(y / MM, 3) for _x, y, _w, _h in rects} == {15.8}
    assert {round(h / MM, 3) for _x, _y, _w, h in rects} == {11.5}
    narrowest = min(w for _x, _y, w, _h in rects) / MM
    assert narrowest == pytest.approx(43.0 / 112, abs=0.001)  # 一个模块 ≈ 0.384mm
    ones = MODULES_00012345678905.count("1")
    assert sum(w for _x, _y, w, _h in rects) / MM == pytest.approx(43.0 / 112 * ones, abs=0.01)


def test_pdf_text_escapes_brackets_and_backslash():
    pdf = pl.render_label("00614141000036", "A(1)\\B", "Tray (set)")
    assert b"(A\\(1\\)\\\\B) Tj" in pdf
    assert "A(1)\\B" in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()


def test_filename_is_plain_ascii():
    assert pl.filename("012345678905", "TEST-MSKU-1A") == "TEST-MSKU-1A_00012345678905.pdf"
    assert pl.filename("00614141000036", "A B/C(1)") == "A_B_C_1__00614141000036.pdf"


def test_title_keeps_last_two_characters_and_limits_width():
    title = "2 Pack Small Acacia Wood Tray Set in 2 Sizes for Trinkets"
    assert pl.short_title(title) == "2 Pack Small Acacia Wood Tray ...ts"
    wide = pl.short_title("W" * 80 + "xy")
    assert len(wide) < 35 and wide.endswith("...xy")
    assert pl.printable_title("Tray（2×3）—Set") == "Tray(2x3)-Set"
    assert not pl.printable_title("中文")
    assert not pl.printable_title("   ")
