import { useState } from "react";
import { Alert, Button, Descriptions, Space, Tag, Typography } from "antd";
import { backendRequest } from "@/api/backendApi";

interface EvaluationPreviewData {
  listing_id: string;
  rule_version: number;
  cutoff_la: string;
  current_stage: string | null;
  current_grade: string | null;
  candidate_stage: string | null;
  candidate_grade: string | null;
  grade_on_stage: string | null;
  proposed_stage: string | null;
  proposed_grade: string | null;
  grade_action: "publish" | "clear" | "keep" | "workflow_pending";
  weighted_daily_qty: string | null;
  short_valid: number;
  medium_valid: number;
  short_profit: string | null;
  medium_profit: string | null;
  weighted_margin: string | null;
  startup_valid_days: number | null;
  repair_valid_days: number | null;
  consecutive_low_stock_days: number;
  inferred_stock_days: number;
  workflow_event: string | null;
  workflow_stage: string | null;
  workflow_action: string;
  workflow_reason: string | null;
  stage_reason: string;
  grade_reason: string;
  blockers: string[];
  publication_allowed: false;
}

const reasons: Record<string, string> = {
  INFERENCE_USES_ITEM_SALES_WITHOUT_DAILY_WFS_FBM_SPLIT: "库存推算使用每日销售的商品总销量，尚未核实履约拆分",
  FIRST_WFS_SELLABLE_DATE_MISSING: "首次WFS可售日期缺失",
  WAITING_FOR_FIRST_WFS_SELLABLE_DATE: "等待首次WFS可售日期",
  STARTUP_OBSERVATION_INCOMPLETE: "启动观察天数不足",
  STARTUP_DATE_OR_COUNT_UNKNOWN: "启动期起算日期缺失",
  STARTUP_LONG_STOCKOUT_POLICY_PENDING: "启动期长期断货恢复规则待确认",
  WEIGHTED_DAILY_SALES_BELOW_THRESHOLD: "加权日均销量低于滞销阈值",
  LOW_STOCK_DURATION_MET: "连续低库存达到断货门槛",
  LOW_STOCK_OBSERVATION: "低库存观察中",
  GROWTH_DECLINE_OR_STABLE_FALLBACK: "按销量增长、下滑或稳定规则判断",
  LOW_TURNOVER_LOSS: "滞销且亏损，候选D级",
  LOW_TURNOVER_NONLOSS: "滞销且不亏损，候选E级",
  MIXED_PROFIT_POLICY_PENDING: "两个利润窗口盈亏不一致，判断规则待确认",
  FINANCIAL_COVERAGE_INSUFFICIENT: "自然日窗口存在未核实财务日期",
  GRADE_FIRST_WFS_DATE_UNVERIFIED: "首次可售日期未核实，不补造开售前经营数据",
  GRADE_WINDOW_PRECEDES_FIRST_WFS: "自然日窗口包含首次可售前日期",
  MEDIUM_MARGIN_ONLY: "短期无经营活动，使用中期实际利润率",
  NO_REVENUE_NO_ACTIVITY: "两个窗口均无经营活动，非滞销阶段暂不评级",
  MARGIN_UNDEFINED: "销售额分母不足，无法计算利润率",
  STOCKOUT_RECOVERY_NOT_VERIFIED: "截止日库存恢复尚未核实",
  STOCKOUT_RECOVERY_DURATION_UNKNOWN: "断货持续时间证据不足",
  RUNNING_CLEARANCE_STAGE_MISMATCH: "进行中的清货与当前生命周期不一致，待核实审批和人工状态",
  GRADE_FINANCIAL_DATES_MISSING: "自然日窗口存在未核实财务日期",
  GRADE_COST_INCOMPLETE: "成本数据不完整",
  GRADE_ALL_STORE_AD_TOTAL_UNAVAILABLE: "每日销售全店广告金额缺失",
  GRADE_ALL_STORE_AD_TOTAL_INVALID: "每日销售全店广告金额异常",
  STAGE_NOT_RATED: "此生命周期不参与评级",
  WEIGHTED_MARGIN: "按加权毛利率评级",
  COMPLIANT_DISPOSAL_REQUIRED: "侵权库存待合规核实",
  FORCED_CLEARANCE_METHOD_NOT_CONFIGURED: "自动清货方式尚未配置",
  APPROVED_QUANTITY_NOT_VERIFIED: "清货实际销量尚未达到审批数量或销量未核实，继续保留清货期",
  SYSTEM_APPROVAL_UNVERIFIED: "原系统清货审批单未核实，禁止自动归档",
  RESULT_REVERSAL_REQUIRES_RECONCILIATION: "结果反转，需要核对已存在的清货或归档",
  MANUAL_STAGE_PROTECTED: "人工设置的生命周期受保护",
  WORKFLOW_OR_MANUAL_PROTECTED: "业务流程或人工阶段受保护",
  ACTIVE_NEW_PRODUCT_TESTING: "依据新品管理实际测评状态归入测品期",
  ACTIVE_NEW_PRODUCT_PROMOTION: "依据实际打品跟踪业务状态归入打品期",
  CURRENT_INVENTORY_UNKNOWN: "当前库存未知",
  TURNOVER_COVERAGE_INSUFFICIENT: "自然日销量窗口存在未核实日期",
  TREND_COVERAGE_INSUFFICIENT: "销量趋势证据不足",
  REPAIR_COUNT_UNKNOWN: "修复期起算日期未知",
  REPAIR_OBSERVATION_INCOMPLETE: "修复观察未完成",
  MONITOR_ABNORMAL_DURATION_MET: "划线价或购物车异常达到持续时间门槛",
  MONITOR_RECOVERY_NOT_VERIFIED: "划线价或购物车尚未连续正常达到恢复门槛",
  ACTUAL_STOCK_UNKNOWN: "真实库存未知",
};
const events: Record<string, string> = { testing_pass: "测评通过", testing_fail: "测评失败", promotion_pass: "打品成功", promotion_fail: "打品失败" };
const actions: Record<string, string> = { publish: "候选发布", clear: "候选清除", keep: "保留", workflow_pending: "等待业务流程" };
const display = (value: string | number | null | undefined) => value == null || value === "" ? "—" : String(value);
const explain = (code: string | null) => code ? (reasons[code] ?? code) : "—";

export default function ListingEvaluationPreview({ listingId }: { listingId: string }) {
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<EvaluationPreviewData | null>(null);
  const [error, setError] = useState(false);
  const load = async () => {
    setLoading(true); setError(false); setData(null);
    try {
      const result = await backendRequest<EvaluationPreviewData>(`/api/listings/evaluation-candidate-preview?listing_id=${encodeURIComponent(listingId)}`);
      if (result.data.listing_id !== listingId || result.data.publication_allowed !== false) throw new Error("Evaluation preview scope mismatch");
      setData(result.data);
    } catch { setError(true); }
    finally { setLoading(false); }
  };
  return <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px solid #e5e7eb", maxWidth: 580 }}>
    <Space><Button size="small" onClick={() => void load()} loading={loading}>规则试算</Button><Typography.Text type="secondary">只读 · 不发布</Typography.Text></Space>
    {error && <Alert type="warning" showIcon message="规则试算读取失败" description="请确认本地后端已更新、预览开关和数据权限正常。正式结果未修改。" style={{ marginTop: 8 }} />}
    {data && <div style={{ marginTop: 8 }}>
      <Alert type="info" showIcon message={`候选计算结果 · 规则 ${data.rule_version} · 截止 ${data.cutoff_la}`} description="试算使用与任务中心相同的规则版本及业务日期；业务流程证据为当前状态。" />
      <Descriptions size="small" column={2} bordered style={{ marginTop: 8 }} items={[
        { key: "stage", label: "当前生命周期", children: display(data.current_stage) },
        { key: "grade", label: "当前等级", children: display(data.current_grade) },
        { key: "stage2", label: "计算候选阶段", children: <Tag>{display(data.candidate_stage)}</Tag> },
        { key: "grade2", label: "计算候选等级", children: <Tag>{display(data.candidate_grade)}</Tag> },
        { key: "gradeStage", label: "评级所属阶段", children: display(data.grade_on_stage) },
        { key: "action", label: "等级动作", children: actions[data.grade_action] ?? data.grade_action },
        { key: "turn", label: "加权日均销量", children: display(data.weighted_daily_qty) },
        { key: "valid", label: "短期 / 中期已核实日期数", children: `${data.short_valid} / ${data.medium_valid}` },
        { key: "profit", label: "短期 / 中期利润", children: `${display(data.short_profit)} / ${display(data.medium_profit)} USD` },
        { key: "margin", label: "加权利润率", children: data.weighted_margin == null ? "—" : `${data.weighted_margin}%` },
        { key: "startup", label: "启动 / 修复自然日", children: `${display(data.startup_valid_days)} / ${display(data.repair_valid_days)}` },
        { key: "stock", label: "连续低库存自然日 / 推算日", children: `${data.consecutive_low_stock_days} / ${data.inferred_stock_days}` },
        { key: "event", label: "当前新品结果", children: data.workflow_event ? (events[data.workflow_event] ?? data.workflow_event) : "—" },
        { key: "eventStage", label: "业务候选阶段", children: display(data.workflow_stage) },
        { key: "proposed", label: "可提交候选阶段 / 等级", span: 2, children: `${display(data.proposed_stage)} / ${display(data.proposed_grade)}` },
        { key: "stageReason", label: "阶段依据", span: 2, children: explain(data.stage_reason) },
        { key: "gradeReason", label: "等级依据", span: 2, children: explain(data.grade_reason) },
        { key: "workflowReason", label: "业务联动依据", span: 2, children: explain(data.workflow_reason) },
      ]} />
      {!!data.blockers.length && <Alert type="warning" showIcon message="待核实证据" description={<ul style={{ margin: 0, paddingLeft: 18 }}>{data.blockers.map(code => <li key={code}>{explain(code)}</li>)}</ul>} style={{ marginTop: 8 }} />}
    </div>}
  </div>;
}
