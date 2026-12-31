import { LazyFee } from "./LazyFee";
import { ProfitTip } from "./ProfitTip";
import { FinMoney } from "../FinanceBoardFrame";
import type { Currency } from "./profitCurrency";
import type { ApiProfitRow } from "./settlementProfitApi";

const warnings: Record<string, string> = {
  legacy: "未生成推广费入账快照，请核对关账状态并重算未关账月份",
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
  return <span>其他平台费用待核对（{issues.map(k => warnings[k] ?? "来源异常").join("、")}）</span>;
}

export function PlatformFees({ row, cur }: { row: ApiProfitRow; cur: Currency }) {
  const parts = row.fee_parts?.other_platform_fees_usd ?? {};
  const issues = row.platform_fee_issues ?? [];
  const shown = row.display?.values.other_platform_fees_usd;
  const amount = row.display ? (shown == null ? null : Number(shown)) :
    row.other_platform_fees_usd == null ? null : cur === "USD" ? Number(row.other_platform_fees_usd) : null;
  const components = row.display?.components.other_platform_fees_usd;
  const disposalPending = issues.includes("disposal");
  const missing = issues.includes("legacy");
  const check = issues.some(k => ["match", "unlisted", "period", "sales", "packing"].includes(k));
  const status = row.other_platform_fees_usd != null ? "缺汇率" : missing ? "缺明细" : check ? "待核对" : issues.includes("promotion") ? "缺数据" : "暂无明细";
  if (!row.fee_parts && row.display?.fields.includes("other_platform_fees_usd")) {
    return <LazyFee row={row} render={loaded => <PlatformFees row={loaded} cur={cur} />}>
      {amount == null ? status : <FinMoney value={amount} cur={cur} />}
    </LazyFee>;
  }
  const entries = [
    ["customPromotionFee", parts.customPromotionFee != null ? "站外推广费（已计入）" : "站外推广费", missing || issues.includes("promotion") ? "缺明细" : issues.some(k => ["sales", "match", "period", "unlisted"].includes(k)) ? "待核对" : "无发生额"],
    ["packingFee", "打包费（仅展示）", missing ? "缺明细" : issues.includes("packing") ? "待核对头程" : "无独立明细"],
    ["disposalCost", "弃置货本", disposalPending ? "账期待核对" : "暂未计入"],
    ["sample", "样品费", "规则未定"],
  ];
  return <ProfitTip title="其他平台费用明细" detail={<>{entries.map(([key, label, status]) => {
      const value = parts[key] == null ? null : Number(parts[key]);
      const converted = components?.[key]?.amount;
      return <div key={key}>
        <span>{label}</span>
        <span>{value == null ? status : converted == null ? "缺汇率" : <FinMoney value={Number(converted)} cur={cur} />}</span>
        <span>{components?.[key]?.percent != null ? components[key].percent + "%" : "—"}</span>
      </div>;
    })}{row.offsite_details?.map((d, i) => <div key={i}>
      <span>{d.order ? d.day + " · " + d.order : "按销售额分摊"} {d.msku}</span>
      <FinMoney value={Number(d.usd)} cur="USD" />
      <span>{d.captured && "采集 " + new Date(d.captured).toLocaleString("zh-CN", { timeZone: "Asia/Taipei" })}</span>
    </div>)}</>}
    note={disposalPending ? "账期提示不代表本 SKU 已弃置。请核对库存批次和原订单，已扣且未冲回的货本不再扣。无法追溯时暂不扣，移除只计操作费。" : missing ? warnings.legacy : "占比仅按已确认的费用计算。"}>
    <span>{amount == null ? <span className={status === "待核对" ? "sp-reason sp-reason--check" : "sp-reason"}>{status}</span> : <FinMoney value={amount} cur={cur} />}</span>
  </ProfitTip>;
}
