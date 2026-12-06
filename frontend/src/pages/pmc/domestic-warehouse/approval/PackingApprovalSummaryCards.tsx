/** Approval counts as cards; 审批超时 toggles the overdue filter, 已审 opens the approval history. */
import ManagementStatCards, { type ManagementStatCardItem } from "@/components/report-table/ManagementStatCards";
import type { PackingSummary } from "./packingApprovalApi";

export type PackingApprovalCardKey = "pending" | "overdue" | "blocked" | "decided";

export default function PackingApprovalSummaryCards({ summary, overdueActive, onCardClick }: {
  summary?: PackingSummary; overdueActive: boolean; onCardClick: (key: PackingApprovalCardKey) => void;
}) {
  const values: [PackingApprovalCardKey, string, number | undefined, string, "normal" | "warning"][] = [
    ["pending", "待审批", summary?.pending, "当前筛选范围内待审的打包单", "normal"],
    ["overdue", "审批超时", summary?.overdue, "点击只看超时 / 再次点击取消", "warning"],
    ["blocked", "待补资料", summary?.blocked, "缺资料，补齐后才能审批", "warning"],
    ["decided", "已审", summary ? summary.approved + summary.rejected : undefined, "已通过 + 已驳回，点击看审批记录", "normal"],
  ];
  const cards: ManagementStatCardItem<PackingApprovalCardKey>[] = values.map(([key, title, value, subtitle, tone]) => ({
    key, title, subtitle, value: value ?? "—", unit: "张", tone, layout: "leading",
    icon: <span className="management-stat-card__mark">{title[0]}</span>,
  }));
  return <ManagementStatCards<PackingApprovalCardKey> ariaLabel="打包单审批统计" className="domestic-board__summary"
    cards={cards} activeKey={(overdueActive ? "overdue" : "") as PackingApprovalCardKey} onCardClick={onCardClick} />;
}
