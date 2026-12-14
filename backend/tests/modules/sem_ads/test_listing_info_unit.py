"""data_pages.listing_info 的不连库部分：分批、LIKE 转义、负责人筛选和显示同一个表达式。"""

from __future__ import annotations

from sqlalchemy.dialects import postgresql

from app.modules.data_pages import listing_info


def test_chunks_split_and_respect_patched_batch_size(monkeypatch) -> None:
    assert [list(c) for c in listing_info.chunks([1, 2, 3, 4, 5], 2)] == [[1, 2], [3, 4], [5]]
    monkeypatch.setattr(listing_info, "BATCH_SIZE", 3)
    assert [len(c) for c in listing_info.chunks(list(range(7)))] == [3, 3, 1]
    assert list(listing_info.chunks([])) == []


def test_like_pattern_escapes_wildcards() -> None:
    assert listing_info.like_pattern("a%b_c\\") == "%a\\%b\\_c\\\\%"


def test_owner_filter_uses_product_owner_first_then_listing_owner() -> None:
    """筛选 = coalesce(产品管理负责人, Listing 负责人) ILIKE，不是「任一命中」。

    两边本地 SKU 都去空格。
    """
    sql = str(
        listing_info.owner_keys("甲").compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "coalesce(" in sql.lower()
    assert sql.lower().count("btrim(") >= 3
    assert " or " not in sql.lower()
