/** Warehouse tab orchestrates local APIs; business rules stay on the server. */
import { SettingOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Space, Typography, message } from "antd";
import { useRef, useState } from "react";
import RuntimeColumnConfigDrawer from "@/components/report-table/RuntimeColumnConfigDrawer";
import { usePageStateCache } from "@/shared/page-state/pageStateCache";
import PackingMaterialsDrawer from "./PackingMaterialsDrawer";
import PackingUnpricedReminder from "./PackingUnpricedReminder";
import PackingPrintSheet from "./PackingPrintSheet";
import PackingWarehouseSummaryCards from "./PackingWarehouseSummaryCards";
import { usePackingMaterials } from "./packingMaterialsApi";
import { activePackingWarehouseCard, readPackingWarehouseColumns, writePackingWarehouseColumns, type PackingWarehouseCardKey } from "./packingWarehouseColumns";
import PackingWarehouseTable, { type WarehouseDialogKind } from "./PackingWarehouseTable";
import PackingWarehouseToolbar from "./PackingWarehouseToolbar";
import PackingWarehouseActionDialog from "./PackingWarehouseActionDialog";
import PackingWarehouseDetails from "./PackingWarehouseDetails";
import { usePackingWarehouse } from "./packingWarehouseQueries";
import { labelError, openProductLabel, warehouseError, warehouseSyncLabel } from "./packingWarehouseApi";
import { ReviewOrderModal } from "../approval/ReviewOrderModal";
import { initialPackingWarehouseFilters, packingWarehouseDefaultKeys, packingWarehouseFields, packingWarehouseFixedKeys, type PackingWarehouseFilters, type PackingWarehouseRow, type WarehouseAction, type WarehouseFields } from "./packingWarehouseTypes";
import "./PackingWarehousePanel.css";
const permissions = { boxes: "packing-boxes-save", done: "packing-done", customs: "packing-customs", notes: "packing-note", unpacked: "packing-unpacked-dispose", rebox: "packing-rebox", "supplemental-inbound": "packing-supplement-ib", "supplemental-sync": "packing-supplement-sync" };
export default function PackingWarehousePanel({ preferenceScope }: { preferenceScope: string }) {
  const scope = `domestic-packing:${preferenceScope}`;
  const [filters, setFilters] = usePageStateCache<PackingWarehouseFilters>(`${scope}:filters`, initialPackingWarehouseFilters);
  const [pagination, setPagination] = usePageStateCache(`${scope}:pagination`, { page: 1, pageSize: 50 });
  const [widths, setWidths] = usePageStateCache<Record<string, number>>(`${scope}:widths`, {});
  const [columnKeys, setColumnKeys] = useState<string[]>(() => readPackingWarehouseColumns(preferenceScope));
  const [columnsOpen, setColumnsOpen] = useState(false);
  const [materialsOpen, setMaterialsOpen] = useState<false | "all" | "unpriced">(false);
  const materials = usePackingMaterials(preferenceScope).query.data?.data.materials;
  const materialSpecs = Object.fromEntries((materials ?? []).map((m) => [m.id, m.spec]));
  const [selected, setSelected] = useState<{ id: string; kind: WarehouseDialogKind }>();
  // 勾选多张一起打印；翻页后保留勾选（按 id 记住整行，打印时用当时的数据）。
  const [picked, setPicked] = useState<Record<string, PackingWarehouseRow>>({});
  const [switching, setSwitching] = useState<PackingWarehouseRow>();
  const [printing, setPrinting] = useState<PackingWarehouseRow[]>();
  const [customsDraft, setCustomsDraft] = useState<Record<string, boolean | null>>({});
  const retry = useRef<{ signature: string; key: string } | undefined>(undefined);
  const [messages, context] = message.useMessage();
  const api = usePackingWarehouse(filters, pagination.page, pagination.pageSize, preferenceScope);
  const grants = api.user.data?.permissions ?? [];
  const can = (kind: WarehouseDialogKind | "customs") => {
    if (kind === "detail") return true;
    return grants.includes("*") || grants.includes(`action:pmc:domestic-warehouse-board:${permissions[kind]}`);
  };
  const commitFilters = (next: PackingWarehouseFilters) => {
    if (next.approvedFrom && next.approvedTo && next.approvedFrom > next.approvedTo) { void messages.warning("开始日期不能晚于结束日期"); return; }
    setFilters(next); setPagination({ ...pagination, page: 1 });
  };
  const submit = async (row: PackingWarehouseRow, action: WarehouseAction, fields: WarehouseFields) => {
    const command = { source_account_ref: row.source_account_ref, expected_version: row.version, ...fields };
    const signature = JSON.stringify({ id: row.id, action, command });
    if (retry.current?.signature !== signature) retry.current = { signature, key: crypto.randomUUID() };
    try { const response = await api.write.mutateAsync({ id: row.id, action, body: { ...command, idempotency_key: retry.current.key } }); setSelected(undefined); const result = response.data;
      if (action === "supplemental-sync") void messages[result.command_outcome === "ready" ? "success" : "warning"](warehouseSyncLabel(result.variance_case?.last_sync_code));
      else if (result.command_outcome === "blocked") void messages.warning("已记录超发待补入库，尚未放行；实际完成状态未改变");
      else void messages.success(action === "done" ? "打包完成，已进入已打包待发" : "已保存"); return true; }
    catch (error) { void messages.error(warehouseError(error)); return false; }
  };
  const changeCustoms = async (row: PackingWarehouseRow, value: boolean | null) => {
    setCustomsDraft((current) => ({ ...current, [row.id]: value }));
    await submit(row, "customs", { value });
    setCustomsDraft((current) => { const next = { ...current }; delete next[row.id]; return next; });
  };
  // 产品标签：先在点击时开好新窗口（不被拦），取到 PDF 再放进去；成功后计一次打开。
  const openLabel = async (row: PackingWarehouseRow) => {
    const target = window.open("", "_blank");
    try {
      const counted = await openProductLabel(row.id, target);
      if (!counted) void messages.warning("标签已打开，但打开次数没记上，可刷新后再看");
      void api.refresh();
    } catch (error) { target?.close(); void messages.error(labelError(error)); }
  };
  const select = (rows: PackingWarehouseRow[], on: boolean) => setPicked((current) => {
    const next = { ...current };
    for (const row of rows) { if (on) next[row.id] = row; else delete next[row.id]; }
    return next;
  });
  const error = api.list.error ?? api.summary.error;
  const stats = api.summary.data?.data;
  const pickedRows = Object.values(picked);
  return <section className="domestic-packing" aria-label="仓库打包内容">{context}
    <Card size="small" className="domestic-board__toolbar-card"><PackingWarehouseToolbar filters={filters} onChange={commitFilters} onReset={() => commitFilters(initialPackingWarehouseFilters())} storeOptions={api.options.data?.data.stores ?? []} optionsLoading={api.options.isFetching} /></Card>
    {error && <Alert type="error" showIcon message={warehouseError(error)} action={<Button onClick={() => void api.refresh()}>重试</Button>} />}
    {api.options.error && <Alert type="warning" message="店铺选项加载失败" action={<Button onClick={() => void api.options.refetch()}>重试店铺选项</Button>} />}
    {api.user.error && <Alert type="warning" message="操作权限加载失败，暂不开放写入，请刷新登录状态" />}
    <PackingUnpricedReminder scope={preferenceScope} onOpen={() => setMaterialsOpen("unpriced")} />
    <PackingWarehouseSummaryCards summary={stats} active={activePackingWarehouseCard(filters)} onCardClick={(key: PackingWarehouseCardKey) => {
      if (key === "todo" || key === "packed") commitFilters({ ...filters, status: key, exception: undefined });
      else if (key === "overpack") commitFilters({ ...filters, status: "all", exception: filters.exception === "overpack" ? undefined : "overpack" });
    }} />
    <Space className="domestic-packing__summary"><Typography.Text type="secondary">仅展示已审批 PK</Typography.Text><Button onClick={() => void api.refresh()}>刷新仓库列表</Button><Button onClick={() => setMaterialsOpen("all")}>耗材清单</Button>
      <Button disabled={!pickedRows.length} onClick={() => setPrinting(pickedRows)}>打印打包单（{pickedRows.length}）</Button>
      {pickedRows.length > 0 && <Button type="link" onClick={() => setPicked({})}>清空勾选</Button>}
      <Button aria-label="列配置" icon={<SettingOutlined aria-hidden="true" />} onClick={() => setColumnsOpen(true)} /></Space>
    <div className="domestic-board__table-wrap"><PackingWarehouseTable onSwitch={grants.includes("*") || grants.includes("action:pmc:domestic-warehouse-board:packing-approve") ? setSwitching : undefined} columnKeys={columnKeys} materialSpecs={materialSpecs} rows={api.list.error ? [] : api.list.data?.data.items ?? []} total={api.list.error ? 0 : api.list.data?.data.total ?? 0} loading={api.list.isFetching} busy={api.write.isPending} customsDraft={customsDraft} can={can} onAction={(row, kind) => { retry.current = undefined; setSelected({ id: row.id, kind }); }} onNoteSave={(row, fields) => { retry.current = undefined; return submit(row, "notes", fields); }} onCustomsChange={(row, value) => { retry.current = undefined; void changeCustoms(row, value); }} pagination={pagination} widths={widths} sort={filters.sort}
      onPagination={(page, pageSize) => setPagination({ page, pageSize })} onResize={(key, width) => setWidths({ ...widths, [key]: width })} onSort={(sort) => commitFilters({ ...filters, sort })}
      onPrint={(row) => setPrinting([row])} onLabel={(row) => { void openLabel(row); }} selectedIds={Object.keys(picked)} onSelect={select} /></div>
    <RuntimeColumnConfigDrawer open={columnsOpen} groups={[{ title: "仓库打包字段", fields: packingWarehouseFields.map(({ key, title }) => ({ key, title })) }]}
      fixedKeys={packingWarehouseFixedKeys} defaultKeys={packingWarehouseDefaultKeys} appliedKeys={columnKeys}
      onApply={(keys) => { setColumnKeys(keys); writePackingWarehouseColumns(preferenceScope, keys); }} onClose={() => setColumnsOpen(false)}
      onSaveTemplate={() => void messages.info("列配置仅保存在当前浏览器")} />
    <PackingMaterialsDrawer key={materialsOpen === "unpriced" ? "unpriced" : "all"} open={!!materialsOpen} unpricedOnly={materialsOpen === "unpriced"} scope={preferenceScope} onClose={() => setMaterialsOpen(false)} />
    {switching && <ReviewOrderModal action="switch" row={{ ...switching, qty: switching.approved_quantity }}
      close={() => setSwitching(undefined)} saved={notice => { void messages.success(notice); setSwitching(undefined); setPicked({}); void api.refresh(); }} />}
    {printing && <PackingPrintSheet rows={printing} onClose={() => setPrinting(undefined)} onPrinted={() => { void api.refresh(); }} />}
    {selected && (selected.kind === "detail" ? <PackingWarehouseDetails key={selected.id} id={selected.id} scope={preferenceScope} onClose={() => setSelected(undefined)} /> : <PackingWarehouseActionDialog id={selected.id} kind={selected.kind} scope={preferenceScope} busy={api.write.isPending} onCancel={() => setSelected(undefined)} onSubmit={submit} />)}
  </section>;
}
