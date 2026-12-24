/** 仅限沃尔玛 ITS。英文原值保留给筛选、接口和导出原文列。 */
export const ITS_FEE_NAME = "ITS调拨费";

export function walmartFeeName(code: string, fallback = code): string {
  return code === "InventoryTransferFee" || code === "WFS InventoryTransferFee" ? ITS_FEE_NAME : fallback;
}
