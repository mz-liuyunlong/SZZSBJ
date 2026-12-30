"""WFS warehouse exceptions are advisory and independent of shipment type or region."""

from typing import Literal

from pydantic import BaseModel

DEFAULT_FC = "LAX2T"
WarehouseKind = Literal["standard", "bulky", "unknown"]
RouteStatus = Literal["normal", "exception", "pending"]
# Only add confirmed warehouse assignments. Suffixes and sample payloads are not a directory.
VERIFIED_WAREHOUSES: dict[str, WarehouseKind] = {}


class DestinationInfo(BaseModel):
    status: RouteStatus
    kind: WarehouseKind
    basis: Literal["preview", "verified", "unknown"]


def classify(fc: str | None, evidence: dict | None = None) -> DestinationInfo:
    code = (fc or "").strip().upper()
    status: RouteStatus = "pending" if not code else "normal" if code == DEFAULT_FC else "exception"
    kind = VERIFIED_WAREHOUSES.get(code, "unknown")
    if kind != "unknown":
        return DestinationInfo(status=status, kind=kind, basis="verified")
    if code and evidence:
        sortable = evidence.get("isSortable")
        non_sortable = evidence.get("isNonSortable")
        if sortable is True and non_sortable is False:
            return DestinationInfo(status=status, kind="standard", basis="preview")
        if sortable is False and non_sortable is True:
            return DestinationInfo(status=status, kind="bulky", basis="preview")
    return DestinationInfo(status=status, kind="unknown", basis="unknown")
