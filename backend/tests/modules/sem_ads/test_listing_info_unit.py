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


def _sql(statement) -> str:
    return str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    ).lower()


def test_owner_filter_uses_only_the_product_owner() -> None:
    """筛选 = 产品管理负责人 ILIKE，不用 Listing 表的 owner_ref 兜底（Rocky 2026-12-16）。

    两边本地 SKU 都去空格；空本地 SKU 不 join。
    """
    sql = _sql(listing_info.owner_keys("甲"))
    assert "owner_ref" not in sql and "coalesce(" not in sql
    assert "nullif(btrim(" in sql
    assert " or " not in sql


def test_sku_keys_match_listing_msku_or_local_sku_exactly() -> None:
    sql = _sql(listing_info.sku_keys(" Loc-1 "))
    assert "lower(btrim(" in sql and "msku" in sql and "local_sku" in sql
    assert "'loc-1'" in sql and " like " not in sql
