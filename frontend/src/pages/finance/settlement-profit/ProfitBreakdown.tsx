import { Typography } from "antd";
import { LazyFee } from "./LazyFee";
import { ProfitTip } from "./ProfitTip";
import type { ReactNode } from "react";
import { FinMoney } from "../FinanceBoardFrame";
import type { ApiProfitRow } from "./settlementProfitApi";

import type { Currency } from "./profitCurrency";

const value = (amount?: string | null) => amount == null ? null : Number(amount);

function Breakdown({ row, field, names, title, cur, children, incomplete }: {
  row: ApiProfitRow; field: string; names: Record<string, string>; title: string;
  cur: Currency; children: ReactNode; incomplete?: boolean;
}) {
  const entries = Object.entries(row.display?.components[field] ?? {});
  if (!entries.length) return children;
  return <ProfitTip title={title} note={incomplete || entries.some(([, part]) => part.amount == null) ? "数据不全，暂不计算占比" : undefined}
    detail={entries.map(([key, part]) => <div key={key}>
      <span>{names[key] ?? key}</span><span>{part.amount == null ? "暂无金额" : <FinMoney value={Number(part.amount)} cur={cur} />}</span>
      <span>{part.percent == null ? "—" : part.percent + "%"}</span>
    </div>)}><span>{children}</span></ProfitTip>;
}

export function CostDetails({ row, cur, children }: { cur: Currency; row: ApiProfitRow; children: ReactNode }) {
  if (row.display?.cost_difference) {
    return <ProfitTip title="货本有差异" note="原美元货本与账单月换算金额不一致，请核对汇率。"><span>{children}</span></ProfitTip>;
  }
  return <Breakdown title="货本构成" row={row} field="cost" cur={cur} incomplete={!!row.cost_incomplete_lines}
    names={{ purchase_cny: "采购价", head_cny: "头程", last_leg_cny: "尾程" }}>{children}</Breakdown>;
}

export function OffsiteSpend({ row, cur }: { row: ApiProfitRow; cur: Currency }) {
  const count = row.display?.ad_count ?? 0;
  const shown = value(row.display?.values.offsite);
  return <Breakdown title="站外广告" row={row} field="offsite" cur={cur} names={{ ad_sp_usd: "SP", ad_sb_usd: "SB", ad_sv_usd: "SV" }}>
    {!!count && (shown == null ? (row.income_status === "legacy" ? "未换算" : "缺汇率") : <FinMoney value={shown} cur={cur} />)}
    {count < 3 && <Typography.Text type="secondary">{count ? "（部分缺数）" : "缺数据"}</Typography.Text>}
  </Breakdown>;
}

const profitNames: Record<string, string> = {
  sales_usd: "原销售额", promotion_usd: "原促销合计", refund_usd: "退款", commission_usd: "佣金",
  return_fee_usd: "退货费用", tax_withheld_usd: "代扣税", wfs_fulfillment_fee_usd: "WFS 配送费",
  mcf_fee_usd: "多渠道配送费", storage_fee_usd: "仓储费", transfer_fee_usd: "ITS调拨费",
  sample_fee_usd: "样品费", review_accelerator_usd: "评价加速器", other_wfs_service_usd: "其他 WFS 服务费",
  disposal_loss_usd: "弃置/移除费用", other_platform_fees_usd: "其他平台费用",
  customPromotionFee: "站外推广费", offsite: "站外广告", sem_usd: "站内 SEM", cost: "货本",
};

export function ProfitDetails({ row, cur, net = false }: { row: ApiProfitRow; cur: Currency; net?: boolean }) {
  const cny = cur === "CNY";
  const profit = value(cny ? row.settlement_profit_cny : row.settlement_profit_usd);
  const amount = net ? value(cny ? row.net_profit_cny : row.net_profit_usd) : profit;
  if (amount == null) return <Typography.Text type="secondary">缺金额</Typography.Text>;
  const money = <FinMoney value={amount} cur={cur} />;
  if (!net && !row.fee_parts && row.display?.fields.includes(cny ? "settlement_profit_cny" : "settlement_profit_usd")) {
    return <LazyFee row={row} render={loaded => <ProfitDetails row={loaded} cur={cur} />}>{money}</LazyFee>;
  }
  const parts = row.fee_parts?.[cny ? "settlement_profit_cny" : "settlement_profit_usd"];
  if (!net && !parts) return <ProfitTip title="结算利润" note="缺少可核对的利润分项，显示原结算利润。"><span>{money}</span></ProfitTip>;
  return <Breakdown title={net ? "纯利构成" : "结算利润构成（原核算）"} row={row} cur={cur}
    field={net ? "net" : cny ? "settlement_profit_cny" : "settlement_profit_usd"}
    names={net ? { profit: "结算利润", company: "公司分摊费用" } : profitNames}>{money}</Breakdown>;
}

const feeNames: Record<string, string> = {
  "Walmart Sales Rewards": "销售奖励",
  "Sale / Shipping": "买家运费",
  "Sale / Extra Discount": "额外折扣",
  "Business initiated discrete partner credit": "平台商家补贴",
  "Walmart Customer Care Refund Reversal": "客服退款冲回",
  "Walmart Return Center Refund Reversal": "退货中心退款冲回",
  "Sale / Promo Code": "促销码折扣",
  "Sale / Total Walmart Funded Savings": "沃尔玛承担的优惠",
  "Sale / Extra Savings": "额外优惠",
  "Sale / Commission on Product": "商品佣金",
  "Refund / Commission on Product": "商品佣金退款",
  "Refund / Product Price": "商品退款",
  "Refund / ExcessRefundAdjustment": "超额退款调整",
  "Walmart Return Shipping Charge": "退货运费",
  "Walmart Failed Return Delivery Processing Charge": "退货未签收处理费",
  "Customer Return Reversal": "退货退款冲回",
  "CUSTOMER RETURN REFUND REVERSAL-LOST LATER DELIVERED": "丢失后送达退款冲回",
  "Refund / Promo Code": "促销折扣退款",
  "Refund / Extra Savings": "额外优惠退款",
  "Refund / Total Walmart Funded Savings": "平台补贴退款调整",
  InventoryRemovalOrder: "移除操作费",
  InventoryDisposalOrder: "弃置操作费",
  ReturnProcessingFee: "退货处理费",
  FoundInventory: "库存找回冲回",
  LostInventory: "库存丢失赔付",
  Refund: "WFS 费用返还",
  Charge: "WFS 其他扣费",
  DamageInWarehouse: "仓内损坏赔付",
  PrepServiceFee: "发货包装处理费",
  WFSWalmartFaultReturnRestockedFee: "平台责任退货重上架费",
};

export function FeeDetails({ field, children, row, cur, title }: { row: ApiProfitRow; cur: Currency; title: string; field: string; children: ReactNode }) {
  return <Breakdown title={title} row={row} field={field} names={feeNames} cur={cur}>{children}</Breakdown>;
}
