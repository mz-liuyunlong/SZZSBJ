/** 一个打包单的创建记录（C2b）：每次确认创建一条，展开看每票的单号、货件号、FC、箱唛；可重试 / 立即回查 / 补取箱唛。 */
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Modal, Space, Table, Tag } from "antd";
import { useState } from "react";
import { Link } from "react-router-dom";
import { creationError, creationLabels, downloadCreationLabel, listCreationOperations, recoverCreation, type RecoverAction } from "./creationApi";
import { boardLink } from "./shipmentBoardApi";

const time = (v?: string | null) => v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—";

export default function CreationRecords({ orderId, storeId, scope, canRecover, canViewBoard = false, onClose, onRefresh }: {
  orderId: string; storeId?: string; scope: string; canRecover: (action: string) => boolean; canViewBoard?: boolean; onClose: () => void; onRefresh: () => Promise<unknown>;
}) {
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const query = useQuery({ queryKey: ["wfs-creation-records", scope, orderId, page], queryFn: ({ signal }) => listCreationOperations(orderId, page, signal), refetchInterval: 15000, retry: false });
  const perform = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(undefined);
    try { await action(); await query.refetch(); await onRefresh(); } catch (e) { setError(creationError(e)); }
    finally { setBusy(false); }
  };
  const act = (id: string, action: RecoverAction) => perform(() => recoverCreation(id, action));
  return <Modal open width={1000} title="创建记录" onCancel={onClose} footer={<Button onClick={onClose}>关闭</Button>}>
    {(error || query.error) && <Alert type="error" showIcon message={error ?? creationError(query.error)} />}
    <Button onClick={() => void query.refetch()} disabled={busy}>刷新记录</Button>
    <Table size="small" rowKey="id" loading={query.isFetching} dataSource={query.data?.data.items} pagination={{ current: page, pageSize: 10, total: query.data?.data.total, onChange: setPage }} columns={[
      { title: "确认创建", render: (_, r) => `${r.created_by_name ?? r.created_by} · ${time(r.created_at)}` },
      { title: "状态", render: (_, r) => <Tag>{creationLabels[r.state]}</Tag> },
      { title: "计划票数 / 实际货件数", render: (_, r) => `${r.tickets.length} / ${r.tickets.reduce((n, t) => n + t.shipments.length, 0)}` },
      { title: "操作", render: (_, r) => <Space size={0}>
        {r.tickets.some((t) => t.state === "FAILED") && !r.tickets.some((t) => ["QUEUED", "RUNNING", "UNKNOWN"].includes(t.state)) && canRecover("retry") && <Button type="link" size="small" disabled={busy} onClick={() => void act(r.id, "retry")}>重试</Button>}
        {r.tickets.some((t) => ["RUNNING", "UNKNOWN"].includes(t.state)) && canRecover("reconcile") && <Button type="link" size="small" disabled={busy} onClick={() => void act(r.id, "reconcile")}>立即回查</Button>}
        {r.tickets.some((t) => t.shipments.some((s) => s.label_state === "FAILED")) && canRecover("labels") && <Button type="link" size="small" disabled={busy} onClick={() => void act(r.id, "labels")}>补取箱唛</Button>}
      </Space> },
    ]} expandable={{ defaultExpandAllRows: true, expandedRowRender: (op) => <Table size="small" rowKey="id" pagination={false} dataSource={op.tickets} columns={[
      { title: "计划货件", dataIndex: "number" },
      { title: "单号", render: (_, t) => t.inbound_order_id ?? "提交后生成" },
      { title: "箱 / 件", render: (_, t) => `${t.allocation.boxes} / ${t.allocation.units}` },
      { title: "状态", render: (_, t) => <span>{creationLabels[t.state]}{t.state === "RUNNING" && t.polls !== null ? `（已查询 ${t.polls}/${t.max_polls} 次）` : ""}{t.error_message ? `：${t.error_message}` : ""}</span> },
      { title: "货件号 · FC · 箱唛", render: (_, t) => t.shipments.map((s) => <div key={s.shipment_id}>{s.shipment_id}{canViewBoard && <> <Link to={boardLink(s.shipment_id, storeId)}>去货件看板</Link></>} · {s.fc ?? "FC 待返回"} · {s.label_state === "READY" ? !canRecover("download") ? "箱唛已就绪" : <Button type="link" size="small" disabled={busy} onClick={() => void perform(() => downloadCreationLabel(op.id, s.shipment_id))}>下载箱唛</Button> : s.label_state === "FAILED" ? "箱唛获取失败" : "箱唛获取中"}</div>) },
    ]} /> }} />
  </Modal>;
}
