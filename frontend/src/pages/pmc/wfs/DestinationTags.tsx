import { Button, Modal, Select, Space, Table, Tag, Tooltip } from "antd";
import { useState } from "react";
import type { DestinationCount, DestinationFilters, DestinationInfo } from "./destinationTypes";

const status = { exception: "分仓异常", normal: "正常", pending: "待返回" };
import { warehouseNames as kinds } from "./destinationTypes";
const options = (labels: Record<string, string>) => Object.entries(labels).map(([value, label]) => ({ value, label }));

export function DestinationTags({ info }: { info?: DestinationInfo | null }) {
  if (!info) return null;
  if (info.status === "pending") return <Tag>待返回</Tag>;
  const abnormal = info.status === "exception";
  return <Space size={2} wrap>
    <Tooltip title={info.basis === "preview" ? "按 Walmart 本次预览的可分拣属性推定" : info.basis === "verified" ? "按 WFS 仓库分布图匹配" : "缺少明确仓型资料"}>
      <Tag color={info.kind === "bulky" ? "purple" : info.kind === "standard" ? "blue" : undefined}>{kinds[info.kind]}</Tag>
    </Tooltip>
    <Tag color={abnormal ? "red" : "green"}>{abnormal ? "分仓异常 · 非 LAX2T" : "正常"}</Tag>
  </Space>;
}

export function WarehouseFilters({ value, update }: { value: DestinationFilters; update: (patch: DestinationFilters) => void }) {
  return <>
    <Select allowClear aria-label="分仓状态" placeholder="分仓状态" style={{ width: 136 }} options={options(status)}
      value={value.route_status} onChange={route_status => update({ route_status })} />
    <Select allowClear aria-label="仓型" placeholder="仓型" style={{ width: 136 }} options={options(kinds)}
      value={value.warehouse_kind} onChange={warehouse_kind => update({ warehouse_kind })} />
  </>;
}

export function DestinationSummary({ rows }: { rows: DestinationCount[] }) {
  const [open, setOpen] = useState(false);
  const sorted = [...rows].sort((a, b) => b.active - a.active || b.total - a.total || a.fc.localeCompare(b.fc));
  const exceptions = rows.filter(r => r.destination_info.status === "exception");
  const active = exceptions.reduce((sum, r) => sum + r.active, 0);
  return <>
    <Button type="link" onClick={() => setOpen(true)}>目的仓分布 · 进行中异常 {active} 票</Button>
    <Modal open={open} onCancel={() => setOpen(false)} footer={<Button onClick={() => setOpen(false)}>关闭</Button>} width={730} title="目的仓分布">
      <p>按当前筛选统计。进行中不含已关闭、已取消货件。默认仓 LAX2T。</p>
      <Table size="small" rowKey="fc" dataSource={sorted} pagination={false} scroll={{ x: 580, y: 380 }}
        columns={[
          { title: "目的仓", render: (_, r) => r.fc || "—" },
          { title: "仓型 / 分仓状态", render: (_, r) => <DestinationTags info={r.destination_info} /> },
          { title: "进行中", dataIndex: "active", align: "right" },
          { title: "货件数", dataIndex: "total", align: "right" },
        ]} />
    </Modal>
  </>;
}
