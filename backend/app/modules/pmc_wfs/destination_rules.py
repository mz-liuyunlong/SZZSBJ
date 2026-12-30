"""WFS warehouse exceptions are advisory and independent of shipment type or region."""

from typing import Literal

from pydantic import BaseModel

DEFAULT_FC = "LAX2T"
WarehouseKind = Literal["standard", "bulky", "transfer", "hybrid", "returns", "unknown"]
RouteStatus = Literal["normal", "exception", "pending"]
# Owner-supplied WFS distribution map (2026-12-30). Exact codes, not suffixes.
VERIFIED_WAREHOUSES: dict[str, WarehouseKind] = {
    **dict.fromkeys(
        "LAX1S LAX2S PHX1S DFW5S DFW6S ORD1S IND3S KY1S MEM1S ATL1S MCO1S PHL1S PHL5S NJ3S".split(),
        "standard",
    ),
    **dict.fromkeys("SMF1N SLC1N LAX2N DFW2N IND2N CVG1N BNA1N ATL2N MCO2N PHL2N".split(), "bulky"),
    **dict.fromkeys("SMF1T LAX2T IND2T NJ3T".split(), "transfer"),
    **dict.fromkeys("MCI1 ATL3 PHL4".split(), "hybrid"),
    **dict.fromkeys("KY1R PHL2R".split(), "returns"),
}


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
