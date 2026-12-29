import { Tooltip, Typography } from "antd";
import { FinMoney } from "../FinanceBoardFrame";
import { convert, type Currency } from "./profitCurrency";
import type { ApiProfitRow } from "./settlementProfitApi";

const warnings: Record<string, string> = {
  legacy: "明细待核实",
  unlisted: "部分费用未匹配原商品行，待核实",
  period: "账期归属待核",
  promotion: "领星推广费明细不全",
  match: "推广订单与商品未匹配",
  sales: "无商品销售额可分摊推广费",
  packing: "打包费与头程待核",
  disposal: "所选账期有库存弃置，货本暂未扣除，操作费另计",
};

export function PlatformWarnings({ issues }: { issues?: string[] }) {
  if (!issues?.length) return null;
  return <span>其他平台费用仅供核对（{issues.map(k => warnings[k] ?? "待核实").join("、")}）</span>;
}

export function PlatformFees({ row, cur }: { row: ApiProfitRow; cur: Currency }) {
  const parts = row.fee_parts?.other_platform_fees_usd ?? {};
  const issues = row.platform_fee_issues ?? [];
  const amount = row.other_platform_fees_usd == null ? null : convert(Number(row.other_platform_fees_usd), row, cur);
  const total = Object.values(parts).reduce((sum, value) => sum + Math.abs(Number(value)), 0);
  const disposalPending = issues.includes("disposal");
  const entries = [
    ["customPromotionFee", "站外推广费", issues.some(code => ["promotion", "sales", "match", "period", "legacy"].includes(code)) ? "待核实" : "无发生额"],
    ["packingFee", "打包费", "待核实"],
    ["disposalCost", "弃置货本", disposalPending ? "账期待核实" : "待核实"],
    ["sample", "样品费", "待核实"],
  ];
  return <Tooltip color="white" title={<div className="fin-sp__cost-detail">
    <strong>其他平台费用（仅展示，不扣费）</strong>
    {entries.map(([key, label, status]) => {
      const value = parts[key] == null ? null : Number(parts[key]);
      const converted = convert(value, row, cur);
      return <div key={key}>
        <span>{label}</span>
        {value == null ? <span>{status}</span> : converted == null ? <span>汇率待核实</span> : <FinMoney value={converted} cur={cur} />}
        <span>{value != null && total ? (100 * Math.abs(value) / total).toFixed(2) + "%" : "—"}</span>
      </div>;
    })}
    {disposalPending && <p className="fin-sp__disposal-note">
      账期提示不代表本 SKU 已弃置。请核对库存批次和原订单，已扣且未冲回的货本不再扣。无法追溯时暂不扣，移除只计操作费。
    </p>}
  </div>}>
    <span>{amount == null ? <Typography.Text type="secondary">待核实</Typography.Text> : <FinMoney value={amount} cur={cur} />}</span>
  </Tooltip>;
}
