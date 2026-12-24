"""沃尔玛账户流水只核回应付，不计商品或店铺经营金额。"""

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any, Final

WITHHELD: Final = "Funds withheld to cover future refunds"
RELEASED: Final = "Reserve credited back"
RESERVE_TYPES: Final = {WITHHELD: "Reserve", RELEASED: "Release Reserve"}
PAYMENTS: Final = frozenset(
    {
        "Deposited in PAYONEER account",
        "Deposited in PINGPONG account",
        "Debited from Credit Card account",
    }
)


def reserve_amounts(
    rows: Iterable[dict[str, Any]], *, complete: bool, currency: str | None
) -> tuple[Decimal, ...] | None:
    """保留逐笔有符号金额。凭证可疑时不能用差额反推预留金。"""
    amounts = []
    keys: set[str] = set()
    anonymous: set[Decimal] = set()
    for row in rows:
        kind = str(row.get("Transaction Type") or "").strip()
        desc = str(row.get("Transaction Description") or "").strip()
        if kind not in RESERVE_TYPES.values() and desc not in RESERVE_TYPES:
            continue
        if not complete or currency != "USD" or RESERVE_TYPES.get(desc) != kind:
            return None
        try:
            amount = Decimal(str(row.get("Amount")))
        except InvalidOperation:
            return None
        if not amount.is_finite() or not amount or (amount < 0) != (desc == WITHHELD):
            return None
        # 部分报表没有交易号，不能把同额的重复凭证算两次。
        key = str(row.get("Transaction Key") or "").strip()
        if (key and key in keys) or amount in anonymous or (not key and amount in amounts):
            return None
        if key:
            keys.add(key)
        else:
            anonymous.add(amount)
        amounts.append(amount)
    return tuple(amounts)
