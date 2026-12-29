// 区分已定义但没有可用明细的金额、缺失的换算依据和需要人工核对的差异。
import { ProfitTip } from "./ProfitTip";

const reasons = {
  detail: ["缺明细", "当前没有可合并的完整明细或统一口径，合计暂不显示。"],
  legacy: ["未换算", "历史记录缺少可用于换算的明细，切换到美元可查看原金额。"],
  income: ["缺明细", "已有收入计算规则，当前账期没有可用于拆分的商品收入明细。保留原结算利润。"],
  subsidy: ["缺明细", "当前账期没有可用的费用分类明细，无法单列补贴。促销、退款和佣金仍显示原金额。"],
  margin: ["缺收益", "缺少销售收益，无法计算利润率。销售收益为零时显示 —。"],
  fx: ["缺汇率", "当前没有可用的换算汇率，请核对账单月资金汇率。"],
  mixed: ["汇率不一", "各店汇率不一致，无法用单一汇率换算合计。"],
  gap: ["缺数据", "来源数据不完整，暂不按零计算。"],
  cost: ["缺货本", "缺少该币种货本，请核对订单审核中的成本和原核算汇率。"],
  missing: ["缺金额", "原核算记录未提供该金额，暂不按零计算。"],
} as const;

export function ProfitReason({ kind }: { kind: keyof typeof reasons }) {
  const [label, detail] = reasons[kind];
  return <ProfitTip title={label} note={detail}><span className={kind === "mixed" ? "sp-reason sp-reason--check" : "sp-reason"}>{label}</span></ProfitTip>;
}
