import { DestinationSummary, DestinationTags, WarehouseFilters } from "./DestinationTags";
import { DownloadOutlined, PrinterOutlined } from "@ant-design/icons";
import { cancelShipment, refreshShipment } from "./createdShipmentsApi";
import { Checkbox } from "antd";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, DatePicker, Input, Modal, Table, Select, Space, Typography, message } from "antd";
import dayjs from "dayjs";
import { useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import ManagementStatCards from "@/components/report-table/ManagementStatCards";
import ResetButton from "@/components/report-table/ResetButton";
import { pendingOptions, pendingError, type BoardRow } from "./pendingCreationApi";
import { creationError, downloadCreationLabel, printCreationLabel } from "./creationApi";
import { arrivalSourceText, canViewBoard, statusGroupText, typeText } from "./shipmentBoardApi";
import CreationRecords from "./CreationRecords";
import CreatedShipmentsTable from "./CreatedShipmentsTable";
import { platformStatus, ready, batchLabels, createdList, dispatchName, exportRows, type Filters, type Summary } from "./createdShipmentsApi";
import "./PendingCreationPage.css";

const cards = [
  ["all", "全部货件", "全", "normal"], ["unlinked", dispatchName.unlinked, "待", "warning"],
  ["linked", dispatchName.linked, "联", "normal"], ["shipped", dispatchName.shipped, "发", "success"],
  ["attention", "箱唛待处理", "!", "danger"],
] as const;
const options = (names: Record<string, string>) => Object.entries(names).map(([value, label]) => ({ value, label }));

export default function CreatedShipmentsPage({ scope, permissions, onTrack, selectedStore, onStoreChange, active: visible = true, updated, notice, onRefresh }: {
  scope: string; permissions: readonly string[]; updated?: string; notice?: string; active?: boolean;
  selectedStore?: string; onStoreChange?: (store?: string) => void;
  onTrack?: (record: { store: string; shipment: string }) => void; onRefresh?: () => void;
}) {
  const [params] = useSearchParams();
  const initialShipment = params.get("shipment") ?? "";
  const client = useQueryClient();
  const [messages, holder] = message.useMessage();
  const [filters, setFilters] = useState<Filters>({ store_id: params.get("store_id") ?? undefined, keyword: initialShipment, hide_tests: !!onTrack && !initialShipment });
  const [keyword, setKeyword] = useState(initialShipment);
  const [paging, setPaging] = useState({ page: 1, size: 20 });
  const [selected, select] = useState<string[]>([]);
  if (onStoreChange && filters.store_id !== selectedStore) {
    setFilters({ ...filters, store_id: selectedStore, destination: undefined });
    setPaging({ ...paging, page: 1 });
    select([]);
  }
  const [record, open] = useState<BoardRow>();
  const [target, setTarget] = useState<BoardRow>();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const may = (action: string) => permissions.includes("*") || permissions.includes("action:pmc:wfs-pending-packing:" + action);
  const base = ["wfs-created-shipments", scope, !!onTrack];
  const list = useQuery({ enabled: visible, queryKey: [...base, filters, paging], retry: false, refetchInterval: 60000,
    queryFn: ({ signal }) => createdList(filters, paging.page, paging.size, signal) });
  const stores = useQuery({ enabled: visible, queryKey: ["wfs-pending-creation", scope, "options"], retry: false,
    queryFn: ({ signal }) => pendingOptions(signal) });
  const data = list.isError ? undefined : list.data;
  const rows = data?.items ?? [];
  const chosen = rows.filter(r => selected.includes(r.key) && ready(r));
  const disabled = !chosen.length || chosen.length !== selected.length || busy || list.isFetching;
  const error = list.error ? pendingError(list.error).replaceAll("待创建货件", "已创建货件") : undefined;
  const changePage = (page: number, size: number) => { setPaging({ page, size }); select([]); };
  const update = (patch: Filters, reset = false) => {
    if (reset || "store_id" in patch) onStoreChange?.(patch.store_id);
    setFilters(reset ? { hide_tests: !!onTrack } : { ...filters, ...patch });
    changePage(1, paging.size);
    if (reset) setKeyword("");
  };
  const refresh = async () => {
    onRefresh?.();
    select([]);
    await Promise.all([client.invalidateQueries({ queryKey: base }), client.invalidateQueries({ queryKey: ["wfs-pending-creation", scope] })]);
  };
  async function approveCancellation() {
    if (!target || !reason.trim() || lock.current || !may("cancel")) return;
    lock.current = true;
    setBusy(true);
    try {
      const { data } = await cancelShipment(target, reason);
      setTarget(undefined);
      void messages.info(data.state === "cancelled" ? "整单已取消" : "已申请取消，平台核实整单取消后才可重建。");
      await refresh();
    } catch { void messages.error("取消申请未确认，请刷新原单并核实网关及权限。"); }
    finally { lock.current = false; setBusy(false); }
  }
  async function refreshStatus(row: BoardRow) {
    if (lock.current) return;
    lock.current = true; setBusy(true);
    try {
      const { data } = await refreshShipment(row);
      await refresh();
      void messages.success(data.cancelled ? (data.released_boxes ? "已取消，已退回 " + data.released_boxes + " 箱" : "已取消，箱子已退回") : "平台状态已更新");
    } catch { void messages.error("未能核实整票状态，请稍后刷新。"); }
    finally { lock.current = false; setBusy(false); }
  }
  async function file(items: BoardRow[], action: "download" | "print") {
    if (lock.current || !may(action) || !items.length || !items.every(ready)) return;
    lock.current = true;
    setBusy(true);
    try {
      const row = items[0];
      if (items.length > 1) await batchLabels(items, action);
      else await (action === "print" ? printCreationLabel : downloadCreationLabel)(row.ticket!.operation_id, row.shipment_id!);
      void messages.success(action === "print" ? "已下载打印文件并记录打印次数" : "已下载箱唛");
    } catch (e) {
      void messages.error(creationError(e, action));
    } finally {
      await refresh();
      lock.current = false;
      setBusy(false);
    }
  }
  const active = filters.label_filter && filters.dispatch_filter ? "custom"
    : filters.label_filter === "attention" ? "attention" : filters.label_filter ? "custom" : filters.dispatch_filter ?? "all";
  return <>
    {holder}
    <div className="wfs-create wfs-created">
      <Card size="small" className="wfs-create__page-card">
        <div className="wfs-create__title-row">
          <div><h1>货件管理</h1>
            <Typography.Text type="secondary">{updated ? "入仓进度更新于 " + updated : "本系统货件可操作，领星历史仅供查询"}</Typography.Text>
          </div>
          <Space wrap>
            {data?.distribution && <DestinationSummary rows={data.distribution} />}
            <Button disabled={busy || list.isFetching} onClick={() => void refresh()}>刷新</Button>
          </Space>
        </div>
        {notice && <Alert type="info" showIcon message={notice} />}
        <div className="wfs-create__toolbar" role="search" aria-label="已创建货件筛选">
          <Select allowClear showSearch optionFilterProp="label" aria-label="店铺" placeholder="全部店铺" style={{ width: 185 }}
            options={stores.data?.data.stores} loading={stores.isFetching} value={filters.store_id} onChange={store_id => update({ store_id, destination: undefined })} />
          <Checkbox checked={!!filters.cancelled_only} onChange={e => update({ cancelled_only: e.target.checked, in_transit: undefined, status_group: undefined })}>仅看已取消</Checkbox>
          <Select allowClear aria-label="货件类型" placeholder="全部货件类型" value={filters.shipment_type}
            options={options({ normal: "普通货件", its: "ITS 中转" })} onChange={shipment_type => update({ shipment_type, destination: undefined })} />
          <Select allowClear aria-label="发货状态" placeholder="发货状态" value={filters.dispatch_filter}
            options={options(dispatchName)} onChange={dispatch_filter => update({ dispatch_filter })} />
          <Select allowClear aria-label="箱唛状态" placeholder="箱唛状态" value={filters.label_filter}
            options={options({ attention: "待处理", ready: "待打印", printed: "已打印" })} onChange={label_filter => update({ label_filter })} />
          <Select allowClear showSearch aria-label="目的仓 FC" placeholder="目的仓 FC" value={filters.destination}
            options={data?.destinations.map(value => ({ value }))} onChange={destination => update({ destination })} />
          <WarehouseFilters value={filters} update={update} />
          {onTrack && <>
            <Select allowClear aria-label="入仓状态" placeholder="入仓状态" value={filters.status_group}
              options={options(statusGroupText)} onChange={status_group => update({ status_group, cancelled_only: undefined })} />
            <Select allowClear aria-label="入库类型" placeholder="入库类型" value={filters.tracking_type}
              options={options(typeText)} onChange={tracking_type => update({ tracking_type })} />
            <Select allowClear aria-label="到仓日来源" placeholder="到仓日来源" value={filters.arrival_source}
              options={options(arrivalSourceText)} onChange={arrival_source => update({ arrival_source })} />
            <Checkbox checked={!!filters.in_transit} onChange={e => update({ in_transit: e.target.checked, cancelled_only: undefined })}>只看在途</Checkbox>
            <Checkbox checked={!filters.hide_tests} onChange={e => update({ hide_tests: !e.target.checked })}>显示测试单</Checkbox>
          </>}
          <DatePicker.RangePicker aria-label="创建时间" placeholder={["创建开始", "创建结束"]}
            value={filters.created_from ? [dayjs(filters.created_from), dayjs(filters.created_to)] : null}
            onChange={v => update({ created_from: v?.[0]?.format("YYYY-MM-DD"), created_to: v?.[1]?.format("YYYY-MM-DD"), destination: undefined })} />
          <Input.Search style={{ flex: "1 1 315px" }} aria-label="搜索已创建货件" placeholder="货件号 / 打包单 / SKU / SP 单号 / 运单号"
            value={keyword} allowClear enterButton="查询" onChange={e => setKeyword(e.target.value)} onSearch={value => update({ keyword: value.trim() })} />
          <ResetButton aria-label="重置已创建货件筛选" onClick={() => update({}, true)} />
        </div>
        {stores.isError && <Alert type="warning" message="店铺选项加载失败，请刷新" />}
        <ManagementStatCards<Summary | "custom"> ariaLabel="已创建货件统计" className="wfs-created__cards" activeKey={active}
          cards={cards.map(([key, title, icon, tone]) => ({ key, title, icon: <span>{icon}</span>, tone, subtitle: "", value: data?.created_counts[key] ?? "—" }))}
          onCardClick={key => update({ dispatch_filter: key === "all" || key === "attention" || key === "custom" ? undefined : key, label_filter: key === "attention" ? "attention" : undefined })} />
        {notice && <Alert type="info" showIcon message={notice} />}
        <div className="wfs-create__toolbar">
          {may("download") && <Button icon={<DownloadOutlined />} disabled={disabled} onClick={() => void file(chosen, "download")}>批量下载箱唛</Button>}
          {may("print") && <Button icon={<PrinterOutlined />} disabled={disabled} onClick={() => void file(chosen, "print")}>批量打印箱唛</Button>}
          {(may("download") || may("print")) && <Typography.Text type="secondary">已选 {chosen.length} 个货件</Typography.Text>}
          <div className="wfs-create__toolbar-actions">{may("download") && <Button disabled={!rows.length || busy} onClick={() => void exportRows(rows).catch(() => messages.error("导出失败"))}>导出本页</Button>}</div>
        </div>
        {error && <Alert type="error" message={error} action={<Button onClick={() => void refresh()}>重试</Button>} />}
        <div className="wfs-create__table-wrap">
          <CreatedShipmentsTable onTrack={onTrack} cancel={row => { setReason(""); setTarget(row); }} refreshStatus={refreshStatus} {...paging} rows={rows} total={data?.total ?? 0} loading={list.isFetching} error={error}
            selected={selected} select={select} busy={busy || list.isFetching} may={may} open={open} file={file} onPage={changePage} />
        </div>
      </Card>
    </div>
    {target?.ticket && <Modal open title="审批取消整张 Walmart 入仓单" okText="确认取消整单" cancelText="返回"
      okButtonProps={{ danger: true, disabled: !reason.trim() }} confirmLoading={busy}
      onCancel={() => { if (!busy) setTarget(undefined); }} onOk={approveCancellation}>
      <p>{target.store_name} · {target.ticket.inbound_order_id} · {target.ticket.boxes} 箱</p>
      <p>影响全部子货件 {target.ticket.shipments?.map(s => s.shipment_id).join("、")}</p>
      <Alert type="warning" message="平台取消后无法撤销。核实全部取消后，需在待创建货件重新建单并更换箱唛。" />
      <Input.TextArea placeholder="请填写取消原因" maxLength={300} value={reason} onChange={e => setReason(e.target.value)} />
    </Modal>}
    {record?.source === "lingxing" && <Modal open width={820} footer={null}
      title={`领星历史货件 · ${record.shipment_id}`} onCancel={() => open(undefined)}>
      <p>{record.store_name ?? record.store_id} · {record.fc ?? "目的仓未知"} <DestinationTags info={record.destination_info} /> · {platformStatus(record) || "状态未知"}</p>
      <Table size="small" pagination={{ pageSize: 10 }} scroll={{ x: 680 }}
        dataSource={record.history_items?.map((item, key) => ({ ...item, key }))}
        locale={{ emptyText: "暂无商品明细" }}
        columns={[
          { title: "SKU", dataIndex: "sku" }, { title: "MSKU", dataIndex: "msku" },
          { title: "GTIN", dataIndex: "gtin" }, { title: "品名", dataIndex: "product_name" },
          { title: "申报件数", dataIndex: "declared_qty", width: 100, render: value => value ?? "—" },
        ]} />
    </Modal>}
    {record && record.source !== "lingxing" && <CreationRecords orderId={record.order_id} storeId={record.store_id ?? undefined} rows={rows} rowsFresh={list.isSuccess && !list.isFetching}
      rowsError={list.isError} scope={scope} permissions={permissions} canRecover={action => ["download", "print", "labels"].includes(action) && may(action)}
      canViewBoard={canViewBoard(permissions)} onClose={() => open(undefined)} onRefresh={refresh} />}
  </>;
}
