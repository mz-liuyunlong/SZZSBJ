/** Warehouse packing counts as clickable cards; each card applies the matching status filter. */
import ManagementStatCards, { type ManagementStatCardItem } from "@/components/report-table/ManagementStatCards";
import type { PackingWarehouseCardKey } from "./packingWarehouseColumns";

interface Summary { todo: number; packed: number; overpack_blocked?: number; unpacked_pending?: number }


export default function PackingWarehouseSummaryCards({ summary, active, onCardClick }: {
  summary?: Summary; active: PackingWarehouseCardKey | ""; onCardClick: (key: PackingWarehouseCardKey) => void;
}) {
  const values: [PackingWarehouseCardKey, string, number | undefined, string, "normal" | "warning"][] = [
    ["todo", "待打包", summary?.todo, "已审批、仓库还没打包完成", "normal"],
    ["packed", "已打包待发", summary?.packed, "打包完成、还没发货", "normal"],
    ["overpack", "超发待补入库", summary?.overpack_blocked, "多装了，等补入库单", "warning"],
    ["unpacked", "未装待处置", summary?.unpacked_pending, "少装的件数还没选处置方式", "warning"],
  ];
  const cards: ManagementStatCardItem<PackingWarehouseCardKey>[] = values.map(([key, title, value, subtitle, tone]) => ({
    key, title, subtitle, value: value ?? "—", unit: "张", tone, layout: "leading",
    icon: <span className="management-stat-card__mark">{title[0]}</span>,
  }));
  return <ManagementStatCards<PackingWarehouseCardKey> ariaLabel="仓库打包统计" className="domestic-board__summary"
    cards={cards} activeKey={active as PackingWarehouseCardKey} onCardClick={onCardClick} />;
}
