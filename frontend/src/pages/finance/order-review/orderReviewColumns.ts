/** 订单审核列配置（复用 Listing 管理的列配置抽屉）：采购订单号在左、状态 + 操作在右固定；只记在本浏览器。 */
import type { RuntimeColumnGroup } from "@/components/report-table/RuntimeColumnConfigDrawer";
import { readUserPreference, writeUserPreference } from "@/shared/preferences/userPreferenceCache";

export const OR_COLUMN_PREF_KEY = "finance-order-review:columns";
// 2026-12-03 改版（订单号 / 行号拆开、加 SKU / 发货类型、成本来源拆两列）：版本 +1，旧的列配置作废、回到新默认
// 2026-12-03 第二批加「审核备注」列：版本再 +1，已存的列配置回到新默认，才看得到新列
// 2026-12-07 加「订单时间」列（领星下单日期，默认显示，在结算时间前）：版本再 +1
// 2026-12-07 两个单号：「订单号」改名「客户订单号」，加「采购订单号」默认显示：版本再 +1
// 2026-12-08 采购订单号固定最左、不能取消，客户订单号改为可选列（默认显示）：版本再 +1
export const OR_COLUMN_PREF_VERSION = 6;
export const OR_FIXED_KEYS = ["purchaseOrder", "status"];
export const OR_DEFAULT_KEYS = [
  "purchaseOrder", "order", "store", "item", "msku", "sku", "kind", "fulfillment", "qty", "orderTime", "posted", "sales", "refund", "promotion", "commission",
  "wfsFee", "purchase", "head", "lastLeg", "sourceKind", "sourceDoc", "costTotal", "profit", "reasons", "note", "status",
];
/** 能点表头排序的列 → 后端 sort_by 字段（后端白名单） */
export const OR_SORT_FIELDS: Record<string, string> = {
  order: "platform_order_no", purchaseOrder: "purchase_order_no", store: "store_name", period: "period_key", item: "item_id", msku: "msku", sku: "sku",
  kind: "line_kind", fulfillment: "fulfillment_type", qty: "quantity", orderTime: "order_date", posted: "posted_date", sales: "sales_usd",
  settlement: "settlement_amount_usd", costTotal: "cost_total_cny", status: "review_status",
};
export const OR_COLUMN_GROUPS: RuntimeColumnGroup[] = [
  { title: "订单", fields: [
    { key: "purchaseOrder", title: "采购订单号（固定左侧）" }, { key: "order", title: "客户订单号" }, { key: "orderLine", title: "订单行号" }, { key: "store", title: "店铺" }, { key: "period", title: "回款日" },
    { key: "item", title: "ItemID" }, { key: "msku", title: "MSKU" }, { key: "sku", title: "SKU" }, { key: "gtin", title: "GTIN" },
    { key: "owner", title: "负责人" }, { key: "kind", title: "类型" }, { key: "fulfillment", title: "发货类型" }, { key: "qty", title: "件数" },
    { key: "orderTime", title: "订单时间" }, { key: "posted", title: "结算时间" }, { key: "types", title: "交易类型" },
  ] },
  { title: "收入与费用（USD）", fields: [
    { key: "sales", title: "销售" }, { key: "refund", title: "退款" }, { key: "promotion", title: "促销折扣" },
    { key: "commission", title: "佣金" }, { key: "returnFee", title: "退货处理费" }, { key: "tax", title: "税费代收代缴" },
    { key: "wfsFee", title: "WFS 配送费" }, { key: "mcfFee", title: "MCF 费" }, { key: "settlement", title: "结算净额" },
  ] },
  { title: "货本（CNY）", fields: [
    { key: "purchase", title: "采购价" }, { key: "head", title: "头程" }, { key: "lastLeg", title: "尾程" },
    { key: "sourceKind", title: "来源类型" }, { key: "sourceDoc", title: "单据号" }, { key: "costTotal", title: "货本合计" }, { key: "costUsd", title: "货本（USD）" },
    { key: "fx", title: "汇率" }, { key: "profit", title: "利润（USD）" },
  ] },
  { title: "审核", fields: [
    { key: "reasons", title: "待审原因" }, { key: "costEntry", title: "成本录入人 / 时间" }, { key: "note", title: "审核备注" }, { key: "version", title: "版本" }, { key: "status", title: "状态 + 操作（固定右侧）" },
  ] },
];

export const readOrderReviewColumns = () => {
  const stored = readUserPreference<string[]>("anonymous", OR_COLUMN_PREF_KEY, OR_COLUMN_PREF_VERSION);
  return stored?.length ? stored : OR_DEFAULT_KEYS;
};
export const writeOrderReviewColumns = (keys: string[]) => writeUserPreference("anonymous", OR_COLUMN_PREF_KEY, OR_COLUMN_PREF_VERSION, keys);
