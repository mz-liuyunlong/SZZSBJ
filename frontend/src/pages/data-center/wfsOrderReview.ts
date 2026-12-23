export const wfsOrderReviewCode = "SYNC_WFS_V2_ORDER_REVIEW_REQUIRED";

const reviewReasons = new Map([
  ["multiple_sales", "同一订单和 MSKU 匹配到多条销售记录"],
  ["boundary_fee", "同一订单和 MSKU 在结算窗口前也有费用记录"],
  ["fulfilment_unverified", "订单的 WFS 履约属性待确认"],
  ["fee_credit", "费用中含正向冲销记录"],
  ["missing_sales", "未找到匹配的销售记录"],
  ["listing_identity_unresolved", "未能唯一匹配店铺商品"],
]);

export function wfsOrderReviewReason(reason: unknown) {
  return (typeof reason === "string" && reviewReasons.get(reason)) || "WFS 结算订单待核对";
}
