"""Lingxing WFS shipment contracts for the PMC WFS shipment board (PRP PR-1).

Two read-only endpoints, both filtered by **creation time** only (probe 2026-12-14):

* ``LX-C95DBD64F2A9`` 查询WFS货件列表 ``/cepf/warehouse/api/openApi/queryWFSCargoPage``;
* ``LX-C99E2D00C76D`` 查询平台仓发货单列表 ``/cepf/warehouse/api/openApi/queryShippingListPage``.

The request body is exactly ``offset`` / ``length`` / ``start_time`` / ``end_time``: no store,
status or update-time filter, so one run pulls every store's documents created in the window.
Contract snapshots: docs/integrations/lingxing/contracts/wfs-storage-inbound-transport-lx-*.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

from pydantic import JsonValue

WFS_SHIPMENT_LIST_ENDPOINT: Final = "/cepf/warehouse/api/openApi/queryWFSCargoPage"
WFS_SHIPPING_LIST_ENDPOINT: Final = "/cepf/warehouse/api/openApi/queryShippingListPage"

type PmcWfsEndpoint = Literal[
    "/cepf/warehouse/api/openApi/queryWFSCargoPage",
    "/cepf/warehouse/api/openApi/queryShippingListPage",
]

PMC_WFS_MAX_PAGE_SIZE: Final = 200
# 一次运行最多 400 天（默认窗口是近 366 天，按创建时间整窗重拉）
PMC_WFS_MAX_WINDOW_DAYS: Final = 400
PMC_WFS_DATE_FORMAT: Final = "%Y-%m-%d"
PMC_WFS_BODY_FIELDS: Final = frozenset({"offset", "length", "start_time", "end_time"})


class PmcWfsContractError(ValueError):
    """Contract validation failed before any network call."""


@dataclass(frozen=True, slots=True)
class PmcWfsEndpointSpec:
    interface_key: str
    registry_interface_id: str
    api_path: PmcWfsEndpoint
    object_type: str


PMC_WFS_ENDPOINT_SPECS: Final[dict[str, PmcWfsEndpointSpec]] = {
    WFS_SHIPMENT_LIST_ENDPOINT: PmcWfsEndpointSpec(
        interface_key="wfsShipmentList",
        registry_interface_id="LX-C95DBD64F2A9",
        api_path=WFS_SHIPMENT_LIST_ENDPOINT,
        object_type="pmc_wfs_shipment_list",
    ),
    WFS_SHIPPING_LIST_ENDPOINT: PmcWfsEndpointSpec(
        interface_key="wfsShippingList",
        registry_interface_id="LX-C99E2D00C76D",
        api_path=WFS_SHIPPING_LIST_ENDPOINT,
        object_type="pmc_wfs_shipping_list",
    ),
}
PMC_WFS_ENDPOINTS: Final = frozenset(PMC_WFS_ENDPOINT_SPECS)


def get_pmc_wfs_spec(api_path: str) -> PmcWfsEndpointSpec:
    spec = PMC_WFS_ENDPOINT_SPECS.get(api_path)
    if spec is None:
        raise PmcWfsContractError("PMC_WFS_ENDPOINT_NOT_REGISTERED")
    return spec


def validate_pmc_wfs_window(start: date, end: date) -> None:
    if start > end or (end - start).days + 1 > PMC_WFS_MAX_WINDOW_DAYS:
        raise PmcWfsContractError("PMC_WFS_WINDOW_INVALID")


def build_pmc_wfs_page_body(
    api_path: str, *, start: date, end: date, offset: int, length: int
) -> dict[str, JsonValue]:
    get_pmc_wfs_spec(api_path)
    validate_pmc_wfs_window(start, end)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise PmcWfsContractError("PMC_WFS_OFFSET_INVALID")
    if (
        isinstance(length, bool)
        or not isinstance(length, int)
        or not 1 <= length <= PMC_WFS_MAX_PAGE_SIZE
    ):
        raise PmcWfsContractError("PMC_WFS_LENGTH_INVALID")
    return {
        "offset": offset,
        "length": length,
        "start_time": start.strftime(PMC_WFS_DATE_FORMAT),
        "end_time": end.strftime(PMC_WFS_DATE_FORMAT),
    }


def _data(payload: JsonValue) -> dict[str, JsonValue] | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    return data if isinstance(data, dict) else None


def pmc_wfs_provider_code(payload: JsonValue) -> str | None:
    if not isinstance(payload, dict) or "code" not in payload:
        return None
    return str(payload["code"])


def pmc_wfs_records(payload: JsonValue) -> list[JsonValue] | None:
    data = _data(payload)
    if data is None:
        return None
    for key in ("records", "list"):
        records = data.get(key)
        if isinstance(records, list):
            return records
    return None


def pmc_wfs_total(payload: JsonValue) -> int | None:
    data = _data(payload)
    if data is None:
        return None
    total = data.get("total")
    if isinstance(total, str) and total.strip().isdigit():
        return int(total.strip())
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    return total


def pmc_wfs_response_succeeded(endpoint: str, response: object, payload: JsonValue) -> bool:
    del response
    return (
        endpoint in PMC_WFS_ENDPOINTS
        and pmc_wfs_provider_code(payload) == "0"
        and pmc_wfs_records(payload) is not None
    )
