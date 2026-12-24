"""沃尔玛费用中文展示，原始名称仍用于查询、分组和计算。"""

from typing import Final

ITS_FEE_NAME: Final = "ITS调拨费"
ITS_FEE_CODES: Final = frozenset({"InventoryTransferFee", "WFS InventoryTransferFee"})
