import { DestinationTags, WarehouseFilters, DestinationSummary } from "./DestinationTags";
/**
 * WFS 货件管理。作业数据按实时记录展示，入仓进度与产品视角取当前发布版本。
 * 到仓日、可售日、类型的规则见「规则说明」（和后端同一份常量）。沃尔玛签收（PR-2）、众壹（PR-3）
 * 没接入时照常显示，顶部写明「未接入」。
 */
import CreatedShipmentsPage from "./CreatedShipmentsPage";
import { canViewBoard } from "./shipmentBoardApi";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Descriptions, Drawer, Input, Segmented, Select, Space, Table, Tag, Tooltip, Typography } from "antd";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import {
  arrivalSourceText, boardError, getBoardMeta, getShipment, listProducts, listShipments, listingStateText, segmentText, statusGroupText, typeText,
  type ProductFilters, type ProductRow, type Segment, type ShipmentFilters, type ShipmentRow, type ShipmentType, type StatusGroup,
} from "./shipmentBoardApi";

type View = "shipments" | "products";
const sourceNames: Record<string, string> = {
  lingxing_shipments: "领星货件", lingxing_shipping_lists: "领星发货单", cost_valuation_flow: "WFS 成本计价流水", walmart: "沃尔玛签收", zhongyi: "众壹",
};
const stateText = { not_connected: "未接入", ok: "正常", failed: "最近一次同步失败", stale: "超过 2 天没同步" } as const;
const time = (v?: string | null) => (v ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Taipei", dateStyle: "short", timeStyle: "short" }).format(new Date(v)) : "—");
const day = (v?: string | null) => v ?? "—";
const initialShipments = (): ShipmentFilters => ({ keyword: "", show_cancelled: false, show_test: false });
const initialProducts = (): ProductFilters => ({ keyword: "" });

type StoreOption = { store_id: string; store_name: string | null };

function storeLabel(row: { store_id: string; store_name?: string | null }) {
  return <Tooltip title={row.store_id}>{row.store_name || row.store_id}</Tooltip>;
}

type ManagementProps = { page: NavigationPage; scope?: string; permissions?: readonly string[] };
export default function ShipmentBoardPage({ page, scope = "anonymous", permissions }: ManagementProps) {
  const [params] = useSearchParams();
  const canOperate = permissions?.includes("*") || permissions?.includes("page:pmc:wfs-pending-packing:view");
  const access = canOperate ? permissions : undefined;
  const key = JSON.stringify([scope, params.get("store_id"), params.get("shipment"), !!access]);
  if (access && !canViewBoard(access)) {
    return <PageShell page={page}><CreatedShipmentsPage key={key} scope={scope} permissions={access} /></PageShell>;
  }
  return <BoardViews key={key} page={page} scope={scope} permissions={access} />;
}

function BoardViews({ page, scope = "anonymous", permissions }: ManagementProps) {
  const [params] = useSearchParams();
  const [view, setView] = useState<View>("shipments");
  const [shipmentFilters, setShipmentFilters] = useState<ShipmentFilters>(() => ({ ...initialShipments(), store_id: params.get("store_id") ?? undefined, keyword: params.get("shipment") ?? "" }));
  const [productFilters, setProductFilters] = useState<ProductFilters>(() => ({ ...initialProducts(), store_id: params.get("store_id") ?? undefined }));
  const [pagination, setPagination] = useState({ page: 1, size: 50 });
  // 从链接带了店铺号 + 货件号过来时直接打开详情（只在进页面时读一次，不在 effect 里 setState）
  const [detail, setDetail] = useState<{ store: string; shipment: string } | undefined>(() => {
    const store = params.get("store_id"); const shipment = params.get("shipment");
    return store && shipment ? { store, shipment } : undefined;
  });
  const [rulesOpen, setRulesOpen] = useState(false);
  const base = ["wfs-shipment-board", scope];
  const meta = useQuery({ queryKey: [...base, "meta"], queryFn: ({ signal }) => getBoardMeta(signal), retry: false, refetchInterval: 300000 });
  const shipments = useQuery({ queryKey: [...base, "shipments", shipmentFilters, pagination], enabled: !permissions && view === "shipments", retry: false,
    queryFn: ({ signal }) => listShipments(shipmentFilters, pagination.page, pagination.size, signal) });
  const products = useQuery({ queryKey: [...base, "products", productFilters, pagination], enabled: view === "products", retry: false,
    queryFn: ({ signal }) => listProducts(productFilters, pagination.page, pagination.size, signal) });
  const info = meta.data?.data;
  const counts = info?.counts ?? {};
  const managing = !!permissions && view === "shipments";
  const active = view === "shipments" ? shipments : products;
  const error = active.error ?? meta.error;
  const notices = Object.entries(info?.sources ?? {}).filter(([, s]) => s.state !== "ok")
    .map(([key, s]) => `${sourceNames[key] ?? key}：${stateText[s.state]}${s.last_sync_at ? `（最近成功 ${time(s.last_sync_at)}）` : ""}`);
  const commitShipments = (next: ShipmentFilters) => { setShipmentFilters(next); setPagination((p) => ({ ...p, page: 1 })); };
  const commitProducts = (next: ProductFilters) => { setProductFilters(next); setPagination((p) => ({ ...p, page: 1 })); };
  const empty = info && !info.published;
  return <PageShell page={page} headerActions={<Space>
        <Segmented<View> aria-label="视角" value={view} options={[{ value: "shipments", label: "货件" }, { value: "products", label: "产品" }]}
          onChange={(v) => { setView(v); setPagination((p) => ({ ...p, page: 1 })); }} />

    <Button onClick={() => setRulesOpen(true)}>规则说明</Button>
    {!managing && <Button onClick={() => { void meta.refetch(); void active.refetch(); }}>刷新</Button>}
  </Space>}>
    {permissions && <div hidden={!managing} className="shipment-management-workspace">
      <CreatedShipmentsPage scope={scope} permissions={permissions} onTrack={setDetail}
        selectedStore={productFilters.store_id} onStoreChange={store_id => commitProducts({ ...productFilters, store_id })}
        active={managing} onRefresh={() => void meta.refetch()}
        updated={info?.published ? time(info.built_at) : undefined}
        notice={meta.error ? boardError(meta.error) : empty ? "尚无入仓进度，货件仍可正常处理" :
          info?.last_failure ? "最近一次计算失败，入仓进度沿用上次结果" : notices.join("；")} />
    </div>}
    {!managing && <Card size="small">
      <Space direction="vertical" style={{ width: "100%" }}>
        <Typography.Text type="secondary">
          {info?.published ? `数据更新于 ${time(info.built_at)}（按 ${info.as_of_date} 计算）` : "还没有数据"}
        </Typography.Text>
        {info?.last_failure && <Alert type="warning" showIcon message={`最近一次计算失败于 ${time(info.last_failure.built_at)}，页面显示的是上一份结果`} />}
        {notices.length > 0 && <Alert type="info" showIcon message={notices.join("；")} />}
        {Number(counts.unmapped ?? 0) > 0 && <Alert type="warning" showIcon message={`有 ${counts.unmapped} 张货件的店铺没对上，暂不显示`} />}
        {Number(counts.listing_unknown ?? 0) > 0 && <Alert type="info" showIcon message={`有 ${counts.listing_unknown} 张货件创建较早、上架流水还没同步到，按「上架未知」显示`} />}
        {Number(counts.fc_without_state ?? 0) > 0 && <Alert type="info" showIcon message={`有 ${counts.fc_without_state} 个 FC 还没有州，按地区未知（美东最长周期）估`} />}
        {error && <Alert type="error" showIcon message={boardError(error)} />}
        {empty && <Alert type="info" showIcon message="还没有数据，请先在任务中心运行领星 WFS 货件、发货单同步" />}
        {view === "shipments" ? <ShipmentToolbar stores={info?.stores} value={shipmentFilters} onChange={commitShipments} />
          : <ProductToolbar stores={info?.stores} value={productFilters} onChange={commitProducts} />}
        {view === "shipments" && shipments.data?.data.distribution && <DestinationSummary rows={shipments.data.data.distribution} />}
        {view === "shipments"
          ? <Table<ShipmentRow> size="small" rowKey="id" loading={shipments.isFetching} dataSource={shipments.data?.data.items ?? []} scroll={{ x: 1500 }}
              pagination={{ current: pagination.page, pageSize: pagination.size, total: shipments.data?.data.total ?? 0, showSizeChanger: true, pageSizeOptions: [20, 50, 100, 200], onChange: (p, s) => setPagination({ page: s !== pagination.size ? 1 : p, size: s }) }}
              onRow={(r) => ({ onClick: () => setDetail({ store: r.store_id, shipment: r.shipment_id }) })}
              columns={[
                { title: "店铺", width: 185, render: (_, r) => storeLabel(r) },
                { title: "货件号", dataIndex: "shipment_id", width: 130 },
                { title: "入库单号", dataIndex: "inbound_order_id", width: 160, render: (v) => v ?? "—" },
                { title: "类型", width: 120, render: (_, r) => <Space size={2}><Tag>{typeText[r.shipment_type]}</Tag>{r.is_test && <Tag>测试单</Tag>}</Space> },
                { title: "状态", width: 110, render: (_, r) => statusGroupText[r.status_group] },
                { title: "FC", width: 235, render: (_, r) => <>{r.fc_code ?? "—"}{r.region_unknown && "（地区未知）"}<div><DestinationTags info={r.destination_info} /></div></> },
                { title: "发货单", width: 150, render: (_, r) => r.main_shipping_list_code ? `${r.main_shipping_list_code}${r.other_shipping_list_codes.length ? ` 等 ${r.other_shipping_list_codes.length + 1} 张` : ""}` : "—" },
                { title: "发货日", width: 110, render: (_, r) => day(r.ship_date) },
                { title: "到仓日", width: 120, render: (_, r) => <Tooltip title={arrivalSourceText[r.arrival_source] ?? r.arrival_source}>{day(r.arrival_date)}</Tooltip> },
                { title: "预计可售", width: 110, render: (_, r) => r.listing_unknown ? "上架未知" : day(r.earliest_saleable_date) },
                { title: "申报 / 实发 / 已收 / 破损", width: 190, render: (_, r) => <span>{r.declared_qty} / {r.shipped_qty}{r.shipped_qty_missing ? "（实发未填）" : ""} / {r.received_qty}{r.received_qty_missing ? "（已收未填）" : ""} / {r.damaged_qty}</span> },
                { title: "打包单", width: 140, render: (_, r) => r.packing_order_pk ?? "—" },
                { title: "创建日", width: 110, render: (_, r) => (r.lx_created_at ? r.lx_created_at.slice(0, 10) : "—") },
              ]} />
          : <Table<ProductRow> size="small" rowKey="id" loading={products.isFetching} dataSource={products.data?.data.items ?? []} scroll={{ x: 1300 }}
              pagination={{ current: pagination.page, pageSize: pagination.size, total: products.data?.data.total ?? 0, showSizeChanger: true, pageSizeOptions: [20, 50, 100, 200], onChange: (p, s) => setPagination({ page: s !== pagination.size ? 1 : p, size: s }) }}
              columns={[
                { title: "店铺", width: 185, render: (_, r) => storeLabel(r) },
                { title: "ItemID", width: 140, render: (_, r) => r.item_id ?? <Tag>ItemID 未知</Tag> },
                { title: "MSKU / SKU", width: 180, render: (_, r) => `${r.msku ?? "—"} / ${r.local_sku ?? "—"}` },
                ...(["overdue", "d0_15", "d16_30", "d31_60", "over_60", "no_date"] as Segment[]).map((s) => ({
                  title: segmentText[s], width: 110, render: (_: unknown, r: ProductRow) => r[`seg_${s}` as keyof ProductRow] as number,
                })),
                { title: "在途货件", dataIndex: "in_transit_shipments", width: 90 },
                { title: "已签收未上架", dataIndex: "signed_not_listed_qty", width: 110 },
                { title: "最早可售", width: 110, render: (_, r) => day(r.earliest_saleable_date) },
              ]} />}
      </Space>
    </Card>}
    {detail && <ShipmentDrawer store={detail.store} shipment={detail.shipment} scope={scope} onClose={() => setDetail(undefined)} />}
    <Drawer open={rulesOpen} width={560} title="规则说明" onClose={() => setRulesOpen(false)}>
      <Typography.Paragraph>到仓日：有实际取实际（这一柜的众壹签收、本货件的沃尔玛签收取较早）；没有就按 众壹预计入仓 › 实际到港 + 到港周期 › 实际开船 + 航程 + 到港周期 › 预计到港 + 到港周期 › 领星预计到货（早于发货日的不算）› 发货日 + 地区兜底 的顺序取第一个有的。地区未知按美东最长周期估。</Typography.Paragraph>
      <Typography.Paragraph>可售日：已上架取首批上架日；没上架 = 到仓日 + 10 天。产品分段按「可售日 − 今天」。</Typography.Paragraph>
      <Typography.Paragraph>沃尔玛异常入库：没有发货单、实发都是 0、已收 &gt; 0、已关闭或收货中，且沃尔玛签收 − 创建 ≤ 3 天（或沃尔玛申报 = 已收 = 领星申报）；不算在途。条件不够的标「类型待确认」，照常算在途。</Typography.Paragraph>
      <pre style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>{JSON.stringify(info?.rules ?? {}, null, 2)}</pre>
    </Drawer>
  </PageShell>;
}

function ShipmentToolbar({ value, onChange, stores }: { stores?: StoreOption[]; value: ShipmentFilters; onChange: (v: ShipmentFilters) => void }) {
  return <Space wrap role="search" aria-label="货件筛选">
    <Select allowClear showSearch aria-label="店铺" placeholder="店铺名称 / ID" style={{ width: 215 }}
      value={value.store_id} onChange={(id) => onChange({ ...value, store_id: id })}
      optionFilterProp="label" options={stores?.map(({ store_id, store_name }) => ({
        value: store_id, label: store_name ? [store_name, store_id].join(" · ") : store_id,
      }))} />
    <WarehouseFilters value={value} update={patch => onChange({ ...value, ...patch })} />
    <Select allowClear aria-label="状态" placeholder="全部状态" style={{ width: 140 }} value={value.status_group}
      options={(Object.keys(statusGroupText) as StatusGroup[]).map((k) => ({ value: k, label: statusGroupText[k] }))} onChange={(v?: StatusGroup) => onChange({ ...value, status_group: v })} />
    <Select allowClear aria-label="类型" placeholder="全部类型" style={{ width: 150 }} value={value.shipment_type}
      options={(Object.keys(typeText) as ShipmentType[]).map((k) => ({ value: k, label: typeText[k] }))} onChange={(v?: ShipmentType) => onChange({ ...value, shipment_type: v })} />
    <Select allowClear aria-label="到仓日来源" placeholder="到仓日来源" style={{ width: 200 }} value={value.arrival_source}
      options={Object.entries(arrivalSourceText).map(([k, label]) => ({ value: k, label }))} onChange={(v?: string) => onChange({ ...value, arrival_source: v })} />
    <Input.Search allowClear aria-label="搜索货件" placeholder="货件号 / 入库单号 / 发货单号 / MSKU" style={{ width: 280 }} defaultValue={value.keyword} onSearch={(keyword) => onChange({ ...value, keyword })} />
    <Checkbox checked={value.in_transit === true} onChange={(e) => onChange({ ...value, in_transit: e.target.checked ? true : undefined })}>只看在途</Checkbox>
    <Checkbox checked={value.show_cancelled} onChange={(e) => onChange({ ...value, show_cancelled: e.target.checked })}>显示已取消</Checkbox>
    <Checkbox checked={value.show_test} onChange={(e) => onChange({ ...value, show_test: e.target.checked })}>显示测试单</Checkbox>
  </Space>;
}

function ProductToolbar({ value, onChange, stores }: { stores?: StoreOption[]; value: ProductFilters; onChange: (v: ProductFilters) => void }) {
  return <Space wrap role="search" aria-label="产品筛选">
    <Select allowClear showSearch aria-label="店铺" placeholder="店铺名称 / ID" style={{ width: 215 }}
      value={value.store_id} onChange={(id) => onChange({ ...value, store_id: id })}
      optionFilterProp="label" options={stores?.map(({ store_id, store_name }) => ({
        value: store_id, label: store_name ? [store_name, store_id].join(" · ") : store_id,
      }))} />
    <Select allowClear aria-label="分段" placeholder="全部分段" style={{ width: 200 }} value={value.segment}
      options={(Object.keys(segmentText) as Segment[]).map((k) => ({ value: k, label: segmentText[k] }))} onChange={(v?: Segment) => onChange({ ...value, segment: v })} />
    <Input.Search allowClear aria-label="搜索产品" placeholder="ItemID / MSKU / SKU" style={{ width: 240 }} defaultValue={value.keyword} onSearch={(keyword) => onChange({ ...value, keyword })} />
  </Space>;
}

function ShipmentDrawer({ store, shipment, scope, onClose }: { store: string; shipment: string; scope: string; onClose: () => void }) {
  const query = useQuery({ queryKey: ["wfs-shipment-board", scope, "detail", store, shipment], queryFn: ({ signal }) => getShipment(store, shipment, signal), retry: false });
  const row = query.data?.data.shipment;
  return <Drawer open width={980} title={`货件 ${shipment}`} onClose={onClose}>
    {query.error && <Alert type="error" showIcon message={boardError(query.error)} />}
    {row && <Descriptions size="small" column={3} bordered items={[
      { key: "store", label: "店铺", children: row.store_name ? [row.store_name, row.store_id].join(" · ") : row.store_id },
      { key: "type", label: "类型", children: typeText[row.shipment_type] },
      { key: "status", label: "状态", children: `${statusGroupText[row.status_group]}（${row.shipment_status ?? "—"}）` },
      { key: "inbound", label: "入库单号", children: row.inbound_order_id ?? "—" },
      { key: "fc", label: "FC / 地区", children: <>{row.fc_code ?? "—"} / {row.region ?? "未知"} <DestinationTags info={row.destination_info} /></> },
      { key: "lists", label: "发货单", children: [row.main_shipping_list_code, ...row.other_shipping_list_codes].filter(Boolean).join("、") || "—" },
      { key: "ship", label: "发货日", children: day(row.ship_date) },
      { key: "arrival", label: "到仓日", children: `${day(row.arrival_date)}（${arrivalSourceText[row.arrival_source] ?? row.arrival_source}）` },
      { key: "signed", label: "沃尔玛签收", children: day(row.walmart_signed_date) },
      { key: "packing", label: "打包单", children: row.packing_order_pk ?? "—" },
      { key: "transit", label: "在途", children: row.in_transit ? "是" : "否" },
      { key: "created", label: "创建", children: time(row.lx_created_at) },
    ]} />}
    <Table size="small" rowKey="id" style={{ marginTop: 16 }} loading={query.isFetching} pagination={false} dataSource={query.data?.data.items ?? []} columns={[
      { title: "MSKU", dataIndex: "msku" }, { title: "GTIN", dataIndex: "gtin" }, { title: "ItemID", render: (_, r) => r.item_id ?? "—" },
      { title: "申报 / 实发 / 已收 / 破损", render: (_, r) => `${r.declared_qty} / ${r.shipped_qty} / ${r.received_qty} / ${r.damaged_qty}` },
      { title: "已上架", render: (_, r) => `${r.listed_qty}${r.first_listed_date ? `（首批 ${r.first_listed_date}）` : ""}${r.listed_date_unknown ? "（上架日未知）" : ""}` },
      { title: "上架状态", render: (_, r) => listingStateText[r.listing_state] ?? r.listing_state },
      { title: "可售日", render: (_, r) => day(r.saleable_date) },
      { title: "已签收未上架", dataIndex: "signed_not_listed_qty" },
    ]} />
  </Drawer>;
}
