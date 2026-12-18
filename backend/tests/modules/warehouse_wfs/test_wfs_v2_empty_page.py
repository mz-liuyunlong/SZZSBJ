"""领星 WFS 结算 V2 空结果：totalCount 为 null、顶层 total 为 0 时按 0 条处理。"""

from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.integrations.lingxing.security import canonical_json
from app.integrations.lingxing.wfs_settlement_v2_client import (
    WFS_V2_ENDPOINT,
    v2_page_succeeded,
    v2_page_total,
)
from app.modules.integration_sync.wfs_recovery import WfsResumePage


def empty_page(**data_extra: object) -> dict[str, object]:
    # 生产 2026-12-15 实际返回的形状（字段名与类型），内容为合成值。
    data: dict[str, object] = {
        "configList": [],
        "dataList": [],
        "total": None,
        "totalCount": None,
    }
    data.update(data_extra)
    return {
        "code": 0,
        "message": "success",
        "error_details": [],
        "request_id": "synthetic",
        "response_time": "synthetic",
        "total": 0,
        "data": data,
    }


def test_empty_result_counts_as_zero() -> None:
    assert v2_page_total(empty_page()) == 0
    assert v2_page_total(empty_page(total=0)) == 0
    payload = empty_page()
    del payload["data"]["total"]  # type: ignore[attr-defined]
    assert v2_page_total(payload) == 0
    assert v2_page_succeeded(WFS_V2_ENDPOINT, Mock(), empty_page())


def test_integer_total_count_unchanged() -> None:
    rows = [{"uniqueId": "a"}, {"uniqueId": "b"}]
    assert v2_page_total({"code": 0, "data": {"totalCount": 2, "dataList": rows}}) == 2
    assert v2_page_total({"code": "0", "data": {"totalCount": 0, "dataList": []}}) == 0


@pytest.mark.parametrize(
    "payload",
    [
        # null 但列表不空：不能当 0。
        {**empty_page(dataList=[{"uniqueId": "a"}]), "total": 0},
        # 顶层 total 不是整数 0。
        {**empty_page(), "total": 1},
        {**empty_page(), "total": None},
        {**empty_page(), "total": "0"},
        {**empty_page(), "total": False},
        # data.total 与 0 冲突。
        empty_page(total=3),
        empty_page(total="0"),
        # totalCount 不是整数。
        empty_page(totalCount="0"),
        empty_page(totalCount=True),
        empty_page(totalCount=-1),
        # 失败码、结构不对。
        {**empty_page(), "code": 100},
        {"code": 0, "total": 0, "data": None},
        {"code": 0, "total": 0, "data": {"totalCount": None}},
        None,
    ],
)
def test_other_null_or_bad_counts_stay_invalid(payload: object) -> None:
    assert v2_page_total(payload) is None  # type: ignore[arg-type]
    assert not v2_page_succeeded(WFS_V2_ENDPOINT, Mock(), payload)  # type: ignore[arg-type]


def test_empty_result_wrong_endpoint_rejected() -> None:
    assert not v2_page_succeeded(
        "/basicOpen/multiplatform/profit/report/order", Mock(), empty_page()
    )


def test_resume_anchor_accepts_empty_page() -> None:
    page = WfsResumePage(uuid4(), uuid4(), 0, 0, sha256(canonical_json([]).encode()).hexdigest())
    assert page.matches(empty_page())
    assert not page.matches({**empty_page(dataList=[{"uniqueId": "a"}]), "total": 0})
