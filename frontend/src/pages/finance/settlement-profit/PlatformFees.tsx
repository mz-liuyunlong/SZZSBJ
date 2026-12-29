import { ProfitTip } from "./ProfitTip";
import { FinMoney } from "../FinanceBoardFrame";
import { convert, type Currency } from "./profitCurrency";
import type { ApiProfitRow } from "./settlementProfitApi";

const warnings: Record<string, string> = {
  legacy: "缺少可用的商品费用明细",
  unlisted: "部分费用未匹配原商品行",
  period: "账期归属待核",
  promotion: "领星推广费明细不全",
  match: "推广订单与商品未匹配",
  sales: "无商品销售额可分摊推广费",
  packing: "打包费与头程待核",
  disposal: "所选账期有库存弃置，货本暂未扣除，操作费另计",
};

export function PlatformWarnings({ issues }: { issues?: string[] }) {
  if (!issues?.length) return null;
  return <span>其他平台费用仅供核对（{issues.map(k => warnings[k] ?? "来源异常").join("、")}）</span>;
}

export function PlatformFees({ row, cur }: { row: ApiProfitRow; cur: Currency }) {
  const parts = row.fee_parts?.other_platform_fees_usd ?? {};
  const issues = row.platform_fee_issues ?? [];
  const amount = row.other_platform_fees_usd == null ? null : convert(Number(row.other_platform_fees_usd), row, cur);
  const total = Object.values(parts).reduce((sum, value) => sum + Math.abs(Number(value)), 0);
  const disposalPending = issues.includes("disposal");
  const missing = issues.includes("legacy");
  const check = issues.some(k => ["match", "unlisted", "period", "sales", "packing"].includes(k));
  const status = row.other_platform_fees_usd != null ? "缺汇率" : missing ? "缺明细" : check ? "待核对" : issues.includes("promotion") ? "缺数据" : "暂无明细";
  const entries = [
    ["customPromotionFee", "站外推广费", missing || issues.includes("promotion") ? "缺明细" : issues.some(k => ["sales", "match", "period", "unlisted"].includes(k)) ? "待核对" : "无发生额"],
    ["packingFee", "打包费", missing ? "缺明细" : issues.includes("packing") ? "待核对头程" : "无独立明细"],
    ["disposalCost", "弃置货本", disposalPending ? "账期待核对" : "暂未计入"],
    ["sample", "样品费", "规则未定"],
  ];
  return <ProfitTip title="其他平台费用（仅展示，不扣费）" detail={entries.map(([key, label, status]) => {
      const value = parts[key] == null ? null : Number(parts[key]);
      const converted = convert(value, row, cur);
      return <div key={key}>
        <span>{label}</span>
        <span>{value == null ? status : converted == null ? "缺汇率" : <FinMoney value={converted} cur={cur} />}</span>
        <span>{converted != null && value != null && total && !missing && !check && !issues.includes("promotion") ? (100 * Math.abs(value) / total).toFixed(2) + "%" : "—"}</span>
      </div>;
    })}
    note={disposalPending ? "账期提示不代表本 SKU 已弃置。请核对库存批次和原订单，已扣且未冲回的货本不再扣。无法追溯时暂不扣，移除只计操作费。" : missing ? warnings.legacy : "占比仅按已确认的费用计算。"}>
    <span>{amount == null ? <span className={status === "待核对" ? "sp-reason sp-reason--check" : "sp-reason"}>{status}</span> : <FinMoney value={amount} cur={cur} />}</span>
  </ProfitTip>;
}
