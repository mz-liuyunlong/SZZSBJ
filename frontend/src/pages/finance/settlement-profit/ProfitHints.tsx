import type { ApiProfitRow } from "./settlementProfitApi";

// 与现有 /summary 快照一致。新口径启用前不可将现有促销合计解释成单项优惠。
const fields: Record<string, [keyof ApiProfitRow, string]> = {
  store: ["store_name", "店铺名称，缺失时显示店铺 ID"],
  item: ["item_id", "Listing 匹配的 ItemID，未匹配时显示 MSKU"],
  sku: ["sku", "商品对应的 SKU"],
  quantity: ["quantity", "所选账期内订单行件数合计"],
  sales: ["sales_usd", "Sale 的 Product Price 合计"],
  revenue: ["sales_revenue_usd", "销售额 + 促销折扣 + 买家运费 + 平台补贴 + 其他收入。买家运费取自 Sale / Shipping，悬停在金额上可查看明细。"],
  income: ["other_income_usd", "丢失后送达、退货、客服及退货中心退款冲回 + Walmart Sales Rewards。销售奖励按店铺账单月商品销售额占比分摊，最后一款补差"],
  refund: ["refund_usd", "原退款 − 已转入其他收入的冲回 + 退款交易中的促销、补贴及商品佣金退款，按实际正负号合计"],
  promotion: ["promotion_usd", "Sale 的 Promo Code 合计。未拆分行沿用含补贴及退款的旧合计"],
  subsidy: ["platform_subsidy_usd", "Sale 的 Extra Discount、Extra Savings、Total Walmart Funded Savings 及 Adjustment 的 Business initiated discrete partner credit"],
  commission: ["commission_usd", "Sale 的 Commission on Product 合计。未拆分行还包含佣金退款"],
  wfs_fee: ["wfs_fulfillment_fee_usd", "WFS Fulfillment fee 合计"],
  return_fee: ["return_fee_usd", "退货运费 + 退货未签收处理费 + WFS ReturnProcessingFee"],
  tax: ["tax_withheld_usd", "买家支付税费（Product tax、Other tax (Fees)）+ 平台扣税（Product tax withheld），销售和退款按原始正负号合计"],
  mcf: ["mcf_fee_usd", "WFS MultiChannelFulfillmentFee 归到本商品的金额合计"],
  storage: ["storage_fee_usd", "分配到该商品的仓储费合计"],
  sample: ["sample_fee_usd", "按整月商品正销售额占比分摊的样品费，已从结算利润扣减。"],
  transfer: ["transfer_fee_usd", "分配到该商品的 ITS 调拨费合计"],
  review: ["review_accelerator_usd", "归属本商品的 Review Accelerator Fee 合计"],
  other_wfs: ["other_wfs_service_usd", "按 WFS 实际费用类型及正负号合计。已拆分行剔除移除费和退货处理费。库存找回照账单扣款"],
  disposal: ["disposal_loss_usd", "InventoryDisposalOrder + InventoryRemovalOrder，仅操作费。未拆分行仅含弃置操作费"],
  sem: ["sem_usd", "商品 SEM 投放花费合计"],
  platform: ["other_platform_fees_usd", "站外推广费按领星正负金额计入利润一次，其他明细仅展示。站外推广费取领星 customPromotionFee，优先按订单和 MSKU 匹配，无订单号时按当月店铺商品销售额分摊。独立打包费按发货数量分摊。弃置货本需核对批次。"],
  cost_usd: ["cost_total_usd", "采购价 + 头程 + 尾程，美元和人民币均取原货本。入仓运输不重复扣减"],
  profit_usd: ["settlement_profit_usd", "账单带符号收支合计 + 站外推广费（扣款为负、冲回为正）− 广告花费 − 货本 − 样品费。美元取 settlement_profit_usd，人民币取 settlement_profit_cny。"],
  company: ["company_cost_usd", "公司分摊费用暂按 0 计算"],
  net: ["net_profit_usd", "纯利 = 结算利润 − 公司分摊费用"],
  margin: ["profit_margin", "结算利润 ÷ 销售收益 × 100%，分母为零显示 —"],
  net_margin: ["net_profit_margin", "纯利 ÷ 销售收益 × 100%，分母为零显示 —"],
};
function hint(field: string, text: string) {
  const [main, ...notes] = text.split("。").filter(Boolean);
  return <div className="sp-hint">
    <div className="sp-hint__main">{main}</div>
    {notes.map(note => <div key={note}>{note}。</div>)}
    <footer>汇总字段 <code>{field}</code></footer>
  </div>;
}
export const headerHints = {
  offsite: hint("ad_sp_usd + ad_sb_usd + ad_sv_usd", "SP + SB + SV。账单仅用于核对，缺项时只显示已知小计。"),
  ...Object.fromEntries(Object.entries(fields).map(([key, [field, formula]]) => [key, hint(field, formula)])),
};
