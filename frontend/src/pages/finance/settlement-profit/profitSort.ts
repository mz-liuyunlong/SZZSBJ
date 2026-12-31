// 排序和合计共用页面列到金额字段的映射，双币快照列直接读对应币种。
import { type Currency } from "./profitCurrency";
import { type ApiProfitRow } from "./settlementProfitApi";

export const amounts = {
  sales: "sales_usd", revenue: "sales_revenue_usd", income: "other_income_usd", refund: "refund_usd",
  promotion: "promotion_usd", subsidy: "platform_subsidy_usd", commission: "commission_usd",
  wfs_fee: "wfs_fulfillment_fee_usd", return_fee: "return_fee_usd", tax: "tax_withheld_usd", mcf: "mcf_fee_usd",
  storage: "storage_fee_usd", transfer: "transfer_fee_usd", sample: "sample_fee_usd", review: "review_accelerator_usd",
  other_wfs: "other_wfs_service_usd", disposal: "disposal_loss_usd", sem: "sem_usd", platform: "other_platform_fees_usd",
} as const satisfies Record<string, keyof ApiProfitRow>;
export const nativeFields = (cur: Currency) => cur === "USD" ? {
  cost_usd: "cost_total_usd", company: "company_cost_usd", net: "net_profit_usd", profit_usd: "settlement_profit_usd",
} as const : {
  cost_usd: "cost_total_cny", company: "company_cost_cny", net: "net_profit_cny", profit_usd: "settlement_profit_cny",
} as const;
export type ProfitSort = { key: string; order: "ascend" | "descend" } | null;
