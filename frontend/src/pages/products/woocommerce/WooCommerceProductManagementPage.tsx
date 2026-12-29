import WooPriceEditCell from "./WooPriceEditCell";
import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Card, Empty, Tag, Typography } from "antd";
import { ExportOutlined } from "@ant-design/icons";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { ImageCell, CopyableTextCell } from "@/components/report-table/cells";
import ConnectedSearch from "@/components/report-table/ConnectedSearch";
import ResetButton from "@/components/report-table/ResetButton";
import { REPORT_TABLE_DEFAULT_PAGE_SIZE, REPORT_TABLE_PAGE_SIZE_OPTIONS } from "@/components/report-table/pagination";
import ReportFacetSelect, { type ReportFilterOption, type ReportFacetSelectValue } from "@/shared/report-filters";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";
import type { WooProductRow } from "./wooCommerceProductTypes";
import { fetchSiteCatalog, type Platform, type SiteCatalog } from "./siteCatalog";
import { BackendRequestError } from "@/api/backendApi";
import { WooDescriptionCell, WooStockCell, WooCreatedAtCell } from "./WooProductFieldCells";
import WooCommercePublishRulesPreview from "./WooCommercePublishRulesPreview";
import WooPublishRecordsDrawer from "./WooPublishRecordsDrawer";
import "./WooCommerceProductManagementPage.css";

const { Text } = Typography;
// WOO_LINKED_LISTING_FIELDS_V1: one source order shared by all five columns.
type WooLinkedSource = WooProductRow["sources"][number];
const wooSourceKey = (source: WooLinkedSource) => JSON.stringify([source.account, source.storeId, source.itemId]);
const wooListingMoney = (amount?: string | null, currency?: string | null) =>
  amount == null || amount === "" ? "—" : `${currency ? currency + " " : ""}${Number.isFinite(Number(amount)) ? Number(amount).toFixed(2) : amount}`;
// Same slot height across all linked columns, including wrapped long identifiers.
// Conservative character budgets leave room for cell padding and the copy icon.
const wooSourceLines = (value: string, budget: number) => Math.max(1, Math.ceil(Array.from(value).reduce((n, ch) => n + (ch.charCodeAt(0) > 255 ? 2 : 1), 0) / budget));
const wooSourceHeight = (source: WooLinkedSource) => Math.max(44, 6 + 20 * Math.max(
  wooSourceLines(source.storeName, 16) + wooSourceLines(source.itemId, 16),
  wooSourceLines(source.msku || "—", 13),
  wooSourceLines(source.brand || "—", 10),
  wooSourceLines(wooListingMoney(source.salePrice, source.saleCurrency), 9),
  wooSourceLines(wooListingMoney(source.strikePrice, source.strikeCurrency), 10),
));
function WooLinkedCells({ sources, field }: { sources: WooProductRow["sources"]; field: "source" | "msku" | "brand" | "salePrice" | "strikePrice" }) {
  if (!sources.length) return <Text type="secondary">—</Text>;
  return <div style={{ minWidth: 0 }}>{sources.map((source, index) => <div key={wooSourceKey(source)} style={{ height: wooSourceHeight(source), boxSizing: "border-box", display: "flex", flexDirection: "column", justifyContent: "center", minWidth: 0, lineHeight: "20px", overflowWrap: "anywhere", borderTop: index ? "1px solid rgba(128,128,128,.16)" : undefined }}>
    {field === "source" ? <><div>{source.storeName}</div>{source.url ? <a href={source.url} target="_blank" rel="noopener noreferrer">{source.itemId}</a> : <span>{source.itemId}</span>}</> :
      field === "msku" ? (source.msku ? <CopyableTextCell text={source.msku} label="Listing MSKU" containerStyle={{ display: "inline-flex", width: "100%", minWidth: 0, alignItems: "center" }} textStyle={{ flex: "1 1 auto", minWidth: 0, whiteSpace: "normal", overflowWrap: "anywhere", overflow: "visible", textOverflow: "clip" }} /> : <Text type="secondary">—</Text>) :
      field === "brand" ? (source.brand || <Text type="secondary">—</Text>) :
      <span style={{ fontVariantNumeric: "tabular-nums" }}>{field === "salePrice" ? wooListingMoney(source.salePrice, source.saleCurrency) : wooListingMoney(source.strikePrice, source.strikeCurrency)}</span>}
  </div>)}</div>;
}

// WOO_LINK_REASON_V1: backend diagnosis, not a client-side guess.
const wooLinkReasonDisplay = {
  SKU_EMPTY: { label: "独立站SKU未填写", color: "#CF1322" },
  SKU_NOT_FOUND_IN_LISTING: { label: "Listing中无此SKU", color: "#D48806" },
  NO_OWN_BRAND_LISTING: { label: "该品牌无对应Listing", color: "#8C8C8C" },
  WOO_BRAND_REVIEW: { label: "独立站品牌待确认", color: "#D48806" },
  NOT_PUBLISHED_OR_NO_URL: { label: "未发布或无商品链接", color: "#8C8C8C" },
  SAME_SITE_ALREADY_LINKED: { label: "同站已有其他商品关联", color: "#8C8C8C" },
  MATCH_PENDING: { label: "品牌SKU匹配，待建立关联", color: "#D48806" },
} as const;

function WooLinkReasonCell({ reason }: { reason: WooProductRow["linkReason"] }) {
  const display = reason ? wooLinkReasonDisplay[reason] : undefined;
  return <Text style={{ color: display?.color ?? "#8C8C8C" }}>{display?.label ?? "关联原因未返回"}</Text>;
}

const statuses = [{ value: "all", label: "全部商品" }, { value: "publish", label: "已发布" }, { value: "draft", label: "草稿" }, { value: "pending", label: "待审核" }, { value: "private", label: "私密" }, { value: "other", label: "其他状态" }];
const statusLabel = (status: string) => status === "missing" ? "独立站未返回" : statuses.find(item => item.value === status)?.label ?? status;


type Props = { page: NavigationPage; canManage: boolean; permissions?: readonly string[] };
export default function WooCommerceProductManagementPage({page,canManage,permissions=[]}: Props) {
  const [platform,setPlatform] = useState<Platform>("all");
  const shopify = platform === "Shopify";
  const may = (action: string) => canManage || permissions.includes("action:products:woocommerce-product-management:" + action);
  const [catalog, setCatalog] = useState<SiteCatalog>({items: [], total: 0, summary: {}, stores: [], brands: []});
  const [rulesPreviewOpen, setRulesPreviewOpen] = useState(false);
  const [recordsOpen, setRecordsOpen] = useState(false);
  const [settledRequest, setSettledRequest] = useState<{ query: URLSearchParams; error: string } | null>(null);
  const [reload, setReload] = useState(0);
  const [keyword, setKeyword] = useState("");
  const [searchDraft, setSearchDraft] = useState("");
  const [searchType, setSearchType] = useState("all");
  const [appliedSearchType, setAppliedSearchType] = useState("all");
  const [brand, setBrand] = useState<string[]>([]);
  const [linkStatus, setLinkStatus] = useState("all");
  const [status, setStatus] = useState("all");
  const [current, setCurrent] = useState(1);
  const [pageSize, setPageSize] = useState(REPORT_TABLE_DEFAULT_PAGE_SIZE);
  const [sortKey, setSortKey] = useState("createdAt");
  const [sortOrder, setSortOrder] = useState<"ascend" | "descend">("descend");
  // Each filter/refresh change creates a new request identity. Derive loading
  // from that identity so effects only update state when the request settles.
  const request = useMemo(() => {
    const query = new URLSearchParams({page:String(current), page_size:String(pageSize), keyword, search_type:appliedSearchType, status, sort_key:sortKey, sort_order:sortOrder});
    for (const [key, values] of [["brand",brand]] as const) values.forEach(v => query.append(key,v));
    if (linkStatus !== "all") query.set("link_status", linkStatus);
    return { query, current, pageSize, reload };
  }, [reload, keyword, appliedSearchType, brand, linkStatus, status, current, pageSize, sortKey, sortOrder]);
  const loading = settledRequest?.query !== request.query;
  const error = loading ? "" : settledRequest?.error ?? "";
  useEffect(() => {
    const controller = new AbortController();
    void fetchSiteCatalog(platform, request.query, controller.signal).then(data => {
      if (!controller.signal.aborted) {
        setCatalog(data);
        setSettledRequest({ query: request.query, error: "" });
        if (request.current > Math.max(1, Math.ceil(data.total / request.pageSize))) setCurrent(1);
      }
    }).catch(err => {
      if (!controller.signal.aborted) {
        setCatalog({items:[],total:0,summary:{},stores:[],brands:[]});
        setSettledRequest({ query: request.query, error: err instanceof BackendRequestError ? String(err.code || "BACKEND_ERROR") : "NETWORK_ERROR" });
      }
    });
    return () => controller.abort();
  }, [request, platform]);
  const {items:rows, brands} = catalog;
  const applyFacet = (setter: (values: string[]) => void, value: ReportFacetSelectValue) => {
    setter(Array.isArray(value) ? value : typeof value === "string" ? [value] : []);
    setCurrent(1);
  };
  const facet = (label: string, value: string[], options: ReportFilterOption[], setter: (values: string[]) => void) => (
    <ReportFacetSelect mode="multiple" ariaLabel={label} placeholder={label} value={value} options={options} onChange={next => applyFacet(setter, next)} />
  );
  const columns: ProColumns<WooProductRow>[] = [
    { title: <span style={{ display: "block", textAlign: "center" }}>图片</span>, key: "image", width: 76, fixed: "left", align: "center", onCell: () => ({ style: { verticalAlign: "middle" } }), render: (_, row) => <div style={{ display: "flex", alignItems: "center", justifyContent: "center", width: 48, margin: "0 auto" }}>{row.imageUrl ? <ImageCell src={row.imageUrl} alt={row.name} label="商品主图" thumbnailSize={48} /> : <span className="woo-products__image-pending" aria-label="主图链接尚未采集">—</span>}</div> },
    { title: "平台", key: "platform", width: 142, render: (_,row) => row.platform === "shopify" ? <Tag color="green">Shopify</Tag> : <Tag color="purple">WooCommerce</Tag> },
    { title: "名称", key: "name", /* WOO_IMAGE_WIDTH_V2: flexible name column */ sorter: true, sortOrder: sortKey === "name" ? sortOrder : null, render: (_, row) => <div className="woo-products__name"><div className="woo-products__title" title={row.name}>{row.name}</div><div className="woo-products__subline"><span>ID: {row.id}</span>{row.url && <a href={row.url} target="_blank" rel="noopener noreferrer" aria-label="打开独立站商品"><ExportOutlined /> 独立站</a>}</div></div> },
    { title: "独立站SKU", dataIndex: "sku", key: "sku", width: 190, /* WOO_SKU_FULL_V1 */ sorter: true, sortOrder: sortKey === "sku" ? sortOrder : null, render: (_, row) => row.sku ? <CopyableTextCell text={row.sku} label="独立站SKU" containerStyle={{ display: "inline-flex", width: "100%", minWidth: 0, alignItems: "center" }} textStyle={{ flex: "1 1 auto", minWidth: 0, whiteSpace: "normal", overflowWrap: "anywhere", overflow: "visible", textOverflow: "clip" }} /> : <Text type="danger">未填写</Text> },
    { title: "独立站店铺", key: "store", width: 150, sorter: true, sortOrder: sortKey === "store" ? sortOrder : null, render: (_, row) => <span title={row.store}>{row.store}</span> },
    { title: "发布状态", key: "status", width: 100, sorter: true, sortOrder: sortKey === "status" ? sortOrder : null, render: (_, row) => <span title={`最近同步: ${row.lastSyncedAt}`} className={`woo-products__status ${row.status === "publish" ? "woo-products__status--published" : ""}`}><i aria-hidden="true" />{statusLabel(row.status)}</span> },
    { title: "独立站售价", key: "price", width: 176, align: "right", sorter: true, sortOrder: sortKey === "price" ? sortOrder : null, render: (_, row) => <WooPriceEditCell key={`${row.platform ?? "woo"}:${row.storeId}:${row.id}:${row.variantId ?? ""}:${row.lastSyncedAt}:${row.price}`} row={row} onSaved={() => setReload(n => n + 1)} /> },
    { title: "独立站品牌", key: "brand", width: 130, sorter: true, sortOrder: sortKey === "brand" ? sortOrder : null, render: (_, row) => row.brands.length ? row.brands.join("、") : <Text type="danger">未填写</Text> },
    { title: "独立站库存", key: "stock", width: 110, sorter: true, sortOrder: sortKey === "stock" ? sortOrder : null, render: (_, row) => row.platform === "shopify" ? "—" : <WooStockCell row={row} /> },
    { title: "独立站图片数量", key: "images", width: 130, align: "center", sorter: true, sortOrder: sortKey === "images" ? sortOrder : null, render: (_, row) => row.platform === "shopify" ? "—" : <Text type={row.images === 0 ? "danger" : undefined}>{row.images} 张</Text> },
    { title: "独立站描述", key: "description", width: 150, render: (_, row) => row.platform === "shopify" ? "—" : <WooDescriptionCell row={row} /> },
    { title: "Walmart店铺 / 商品ID", key: "sources", width: 210, render: (_, row) => row.platform === "shopify" ? "—" : row.sources.length ? <WooLinkedCells sources={row.sources ?? []} field="source" /> : <WooLinkReasonCell reason={row.linkReason} /> },
    { title: "Listing MSKU", key: "listingMsku", width: 180, render: (_, row) => <WooLinkedCells sources={row.sources ?? []} field="msku" /> },
    { title: "Listing品牌", key: "listingBrand", width: 130, render: (_, row) => <WooLinkedCells sources={row.sources ?? []} field="brand" /> },
    { title: "Listing售价", key: "listingSalePrice", width: 120, align: "right", render: (_, row) => <WooLinkedCells sources={row.sources ?? []} field="salePrice" /> },
    { title: "Listing划线价", key: "listingStrikePrice", width: 130, align: "right", render: (_, row) => <WooLinkedCells sources={row.sources ?? []} field="strikePrice" /> },
    { title: "发布时间", key: "createdAt", width: 120, sorter: true, sortOrder: sortKey === "createdAt" ? sortOrder : null, render: (_, row) => <WooCreatedAtCell value={row.createdAt} /> },
  ];
  const reset = () => { setPlatform("all"); setKeyword(""); setSearchDraft(""); setSearchType("all"); setAppliedSearchType("all"); setBrand([]); setLinkStatus("all"); setStatus("all"); setSortKey("createdAt"); setSortOrder("descend"); setCurrent(1); };
  const visibleColumns = columns.map(column => {
    if (shopify && ["brand","images","stock","createdAt"].includes(String(column.key))) return {...column,sorter:false};
    return column;
  });
  const summary = statuses.filter(item => !shopify || !["pending","private"].includes(item.value)).map(item => ({ ...item, count: catalog.summary[item.value] ?? 0 }));
  return <PageShell page={page}>
    <Card size="small" className="woo-products">
      <div className="woo-products__heading"><h1>独立站产品</h1><div><Button loading={loading} onClick={() => setReload(n => n + 1)}>刷新数据</Button> {!shopify && may("publish-records") && <Button onClick={() => setRecordsOpen(true)}>刊登记录</Button>} {!shopify && may("rules-view") && <Button onClick={() => setRulesPreviewOpen(true)}>自动刊登规则</Button>}</div></div>
      {catalog.warning && <Alert type="warning" showIcon message={catalog.warning} />}
      {error && <Alert type="error" showIcon message={`商品读取失败：${error}`} />}
      <div className="woo-products__summary" aria-label="发布状态筛选">
        {summary.map(item => <Button key={item.value} type="text" className={`woo-products__metric ${status === item.value ? "woo-products__metric--active" : ""}`} aria-pressed={status === item.value} onClick={() => { setStatus(item.value); setCurrent(1); }}><span>{item.label}</span><strong>{item.count}</strong></Button>)}
      </div>
      <div className="woo-products__toolbar" role="search" aria-label="独立站商品筛选">
        <ReportFacetSelect ariaLabel="平台" placeholder="全部平台" value={platform === "all" ? undefined : platform}
          options={["WooCommerce","Shopify"].map(value=>({label:value,value}))} showSearch={false}
          onChange={value=>{setPlatform(value==="WooCommerce" || value==="Shopify" ? value : "all"); setCurrent(1);setLinkStatus("all");setBrand([]);setStatus("all");setSortKey("createdAt");setSortOrder("descend");}} />
        {!shopify && facet("品牌", brand, [...brands.map(value => ({ value, label: value })), { value: "missing", label: "品牌未填写" }], setBrand)}
        {!shopify && <ReportFacetSelect ariaLabel="商品ID关联状态" placeholder="商品ID关联状态" value={linkStatus === "all" ? undefined : linkStatus} options={[{ value: "linked", label: "已关联" }, { value: "unlinked", label: "未关联" }]} showSearch={false} onChange={next => { setLinkStatus(next === "linked" || next === "unlinked" ? next : "all"); setCurrent(1); }} />}
        <ConnectedSearch typeAriaLabel="搜索类型" typeOptions={[{value:"all",label:"全部"},{value:"name",label:"名称"},{value:"sku",label:"SKU"},{value:"id",label:"商品ID"}]} typeValue={searchType} inputAriaLabel="搜索商品" inputPlaceholder="名称 / SKU / 商品ID" inputValue={searchDraft} onTypeChange={setSearchType} onInputChange={setSearchDraft} onSearch={() => { setKeyword(searchDraft.trim()); setAppliedSearchType(searchType); setCurrent(1); }} />
        <ResetButton onClick={reset} />
      </div>
      <ReportTableShell label="独立站商品列表" className="woo-products__table-shell">
        <ProTable<WooProductRow> rowKey={row => `${row.platform ?? "woo"}:${row.storeId}:${row.id}:${row.variantId ?? ""}`} loading={loading} columns={visibleColumns} dataSource={rows} onChange={(_, __, sorter) => { const value = Array.isArray(sorter) ? sorter[0] : sorter; const key = String(value?.columnKey ?? "createdAt"); const order = value?.order === "ascend" ? "ascend" : "descend"; if (key !== sortKey || order !== sortOrder) { setSortKey(key); setSortOrder(order); setCurrent(1); } }} search={false} options={false} tableAlertRender={false} toolBarRender={false} bordered size="small" tableLayout="fixed" scroll={{ x: Math.max(2422, columns.reduce((total, column) => total + (typeof column.width === "number" ? column.width : 320), 0)), y: "100%" }} locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={error ? "商品读取失败" : shopify ? "暂无匹配的变体，请检查筛选或在任务中心同步 Shopify 商品" : "没有符合条件的商品"} /> }} pagination={{ current, pageSize, total: catalog.total, showSizeChanger: true, showQuickJumper: true, pageSizeOptions: REPORT_TABLE_PAGE_SIZE_OPTIONS.map(String), showTotal: total => `共 ${total.toLocaleString()} 条数据`, onChange: (next, size) => { setCurrent(size === pageSize ? next : 1); setPageSize(size); } }} />
      </ReportTableShell>
    </Card>
    <WooPublishRecordsDrawer open={may("publish-records") && recordsOpen} onClose={() => setRecordsOpen(false)} />
    <WooCommercePublishRulesPreview canEdit={may("rules-edit")} open={may("rules-view") && rulesPreviewOpen} onClose={() => setRulesPreviewOpen(false)} />
  </PageShell>;
}
