import ReportExportButton from "@/pages/products/components/ReportExportButton";
import "./trackingSharedCommittedSearch.css";
import CommittedSearch from "@/components/report-table/CommittedSearch";
import { TrackingSystemRecommendation, TrackingTriggeredRules } from "./TrackingRuleSignals";
import { trackingPurchaseEntry, type TrackingEntry } from "./trackingPurchaseActions";
// PR337_TRACKING_EDITABLE_PENDING_V4
// PR337_TRACKING_OUTCOME_LOCK_V3
import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Segmented, Tag, Tooltip, Select, Popconfirm, message } from "antd";
import dayjs from "dayjs";
import ReportDateRangePicker from "@/shared/date/ReportDateRangePicker";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import ManagementStatCards from "@/components/report-table/ManagementStatCards";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import { ImageCell, ProductIdentityCell, SkuMskuIdentityCell } from "@/components/report-table/cells";
import ReportFacetSelect from "@/shared/report-filters";
import { suggestion, type Config, type Product } from "./newProductModel";
import { trackingOwner, type TrackingDrillFilter } from "./trackingBoardDrilldown";
import { listTrackingProducts, saveTrackingArchive } from "./newProductBusinessApi";
import { runWithoutBackendRequestBusy } from "@/shared/network/backendRequestBusy";
import { toPersistedProduct } from "./newProductRealAdapter";
import NewProductRemarkCell from "./NewProductRemarkCell";
import "./newProductTrackingReport.css";

// PR337_TRACKING_COMPONENTS_V1 — page-specific composition of shared components.
type Props = {
  canExport: boolean;
  products: Product[];
  config: Config;
  onReview: (id: string, sourceRow?: Product, entry?: TrackingEntry) => void;
  drill?: TrackingDrillFilter | null;
  onClearDrill?:()=>void;
};

type DisplayProduct = Product & {
  imageUrl?: string | null;
  image?: string | null;
  msku?: string | null;
  storeName?: string | null;
  store?: string | null;
};

type StatKey = "all" | "success" | "failure" | "undecided";

function NewProductTrackingReport({ config, onReview, drill=null, onClearDrill, canExport }: Props) {
  const [period, setPeriod] = useState<30 | 60 | 180>(30);
  const [archiveStatus,setArchiveStatus]=useState<"active"|"archived">("active");
  const [archiveBusy,setArchiveBusy]=useState<string|null>(null);
  const queryClient=useQueryClient();
  // The parent keys this report by drill identity; inherit its dates on entry.
  // The existing API owns the date population and all counts, not the current UI page.
  const [dateRange, setDateRange] = useState<[string,string] | undefined>(
    () => drill ? [drill.from, drill.to] : undefined,
  );
  const [grades, setGrades] = useState<string[]>(() => drill?.kind==='grade'&&drill.value?[drill.value]:[]);
  const [owners,setOwners] = useState<string[]>(() => drill?.kind==='owner'&&drill.value?[drill.value]:[]);
  const [skuSources,setSkuSources] = useState<string[]>([]);
  const [search,setSearch] = useState(() => drill?.kind==='item'?drill.value??'':'');
  const [stat, setStat] = useState<StatKey>("all");
  // NP_TRACKING_GLOBAL_SORT_V7: server-owned order, not a page-local comparator.
  const [sortBy,setSortBy]=useState<"default"|"initial_grade"|"wfs_inventory"|"listing_days"|"tracking_start">("default");
  const [sortOrder,setSortOrder]=useState<"asc"|"desc">("asc");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [scrollY, setScrollY] = useState(360);
  const viewport = useRef<HTMLDivElement>(null);

  const listingQuery=useQuery({
    queryKey:['np-tracking','listings',page,pageSize,owners,grades,skuSources,search,stat,period,drill,dateRange,archiveStatus,sortBy,sortOrder,"sort-v10"],
    // This read has a table-local spinner; unrelated requests keep their normal global busy state.
    queryFn:({signal})=>runWithoutBackendRequestBusy(()=>listTrackingProducts({
      page,page_size:pageSize,keyword:search,owners:owners.join(','),grades:grades.join(','),sku_sources:skuSources.join(','),
      outcome:stat,period,drill_kind:drill?.kind,drill_value:drill?.value,
      sort_by:sortBy,sort_order:sortOrder,
      parent_category:drill?.parentCategory,from:dateRange?.[0],to:dateRange?.[1],archive_status:archiveStatus,
    },{signal})),
    placeholderData: previous => previous &&
      JSON.stringify((previous.applied_sku_sources ?? []).slice().sort()) === JSON.stringify(skuSources.slice().sort())
      ? keepPreviousData(previous) : undefined,
    staleTime:15_000,retry:1,
  });
  const sortConfirmed=sortBy==="default" || (listingQuery.data?.applied_sort?.version===10 &&
    listingQuery.data.applied_sort.by===sortBy && listingQuery.data.applied_sort.order===sortOrder);
  const filtered=(listingQuery.isError||!sortConfirmed?[]:(listingQuery.data?.items??[])).map(toPersistedProduct);
  // NP_TRACKING_LISTING_DAYS_V8: same saved value is displayed, sorted and exported.
  // SKU_SOURCE_TAGS_HOTFIX_V2
  const skuSourceTags = new Map(
    (listingQuery.data?.items ?? []).map(row => {
      const listing = row.listing;
      const identity = `${listing.source_account_ref}::${listing.store_id}::${listing.item_id}`;
      const tags = Array.isArray(listing.product_tags)
        ? listing.product_tags
        : [];

      const sources = tags.flatMap((value: unknown) => {
        if (!value || typeof value !== "object") return [];

        const tag = value as Record<string, unknown>;
        const label = tag.label ?? tag.name ?? tag.tag_name;
        const color = tag.color ?? tag.tag_color;

        if (
          typeof label !== "string" ||
          !["小批量测品", "代采测品", "直接打品"].includes(label)
        ) return [];

        return [{
          label,
          color: typeof color === "string" ? color : undefined,
        }];
      });

      return [
        identity,
        Array.from(
          new Map(sources.map(tag => [tag.label, tag])).values()
        ),
      ] as const;
    })
  );

  const listingDays=new Map((listingQuery.data?.items??[]).map(row=>[
    String(`${row.listing.source_account_ref}::${row.listing.store_id}::${row.listing.item_id}`),
    row.tracking_listing_days,
  ] as const));
  // NP_TRACKING_SORT_CONTRACT_V10: the start-date sort uses the displayed date.
  const periodMetrics = new Map((listingQuery.data?.items ?? []).map(row => [
    String(`${row.listing.source_account_ref}::${row.listing.store_id}::${row.listing.item_id}`),
    row.tracking_period?.days === period ? row.tracking_period : undefined,
  ] as const));
  const trackingStarts=new Map((listingQuery.data?.items??[]).map(row=>[
    String(`${row.listing.source_account_ref}::${row.listing.store_id}::${row.listing.item_id}`),
    row.tracking_start_date,
  ] as const));
  const initialGrades=new Map((listingQuery.data?.items??[]).map(row=>[
    String(`${row.listing.source_account_ref}::${row.listing.store_id}::${row.listing.item_id}`),
    row.tracking_initial_grade,
  ] as const));
  const changeArchive=async(row:Product)=>{
    if(!row.backend || archiveBusy || listingQuery.isFetching || listingQuery.isPlaceholderData)return;
    const state=row.backend.trackingArchive;
    if(!state){message.error("归档状态未加载，请确认后端已更新");return;}
    setArchiveBusy(row.id);
    try{
      await saveTrackingArchive(row.backend.identity,!state.archived,state.version);
      setPage(1);
      await queryClient.invalidateQueries({queryKey:["np-tracking"]});
      message.success(state.archived?"已恢复归档":"已归档");
    }catch(error){message.error(error instanceof Error?error.message:"归档操作失败，请刷新后重试");}
    finally{setArchiveBusy(null);}
  };
  const ownerOptions=listingQuery.data?.owner_options??[];
  const gradeOptions=listingQuery.data?.grade_options??[];
  const skuSourceOptions=listingQuery.data?.sku_source_options ??
    ["小批量测品", "代采测品", "直接打品"].map(value => ({value,label:value}));

  useEffect(() => {
    const node = viewport.current;
    if (!node) return;
    const update = () => {
      // Reserve the table header/pagination within the actual flex viewport.
      const available = Math.max(140, node.clientHeight - 88);
      setScrollY((previous) => Math.abs(available - previous) > 1 ? available : previous);
    };
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    observer?.observe(node);
    window.addEventListener("resize", update);
    update();
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", update);
    };
  }, []);
  const changeStat = (key: StatKey) => {
    setStat((current) => current === key && key !== "all" ? "all" : key);
    setPage(1);
  };


  // PR337_SIX_RESULT_CARDS_V1
  const countByOutcome = (key: StatKey): number =>
    listingQuery.data?.counts[key] ?? 0;

  const cards = [
    {
      key: "all" as const,
      title: "全部商品",
      subtitle: "当前跟踪商品",
      value: countByOutcome("all"),
      tone: "normal" as const,
      icon: <span>▣</span>,
    },
    {
      key: "success" as const,
      title: "打品成功",
      subtitle: "当前判定成功",
      value: countByOutcome("success"),
      tone: "success" as const,
      icon: <span>✓</span>,
    },
    {
      key: "failure" as const,
      title: "打品失败",
      subtitle: "当前判定失败",
      value: countByOutcome("failure"),
      tone: "danger" as const,
      icon: <span>×</span>,
    },
    {
      key: "undecided" as const,
      title: "未判定",
      subtitle: "尚未确认打品结果",
      value: countByOutcome("undecided"),
      tone: "normal" as const,
      icon: <span>•</span>,
    },
  ];

  const columns: ProColumns<Product>[] = [
    { title: "图片", key: "image", width: 64, align: "center",
      render: (_unused, row) => {
        const item = row as DisplayProduct;
        return <ImageCell image={item.imageUrl ?? item.image ?? undefined}
          alt={row.name} label={`图片：${row.name}`} thumbnailSize={42} />;
      },
    },
    { title: "商品ID / 品名", key: "identity", dataIndex: "item", width: 207,
      render: (_unused, row) => <ProductIdentityCell productId={row.item} productName={row.name} />,
    },
    { title: "SKU / MSKU", key: "skuMsku", width: 148,
      render: (_unused, row) => <SkuMskuIdentityCell sku={row.sku}
        msku={(row as DisplayProduct).msku || "—"} />,
    },

    {
      title: "SKU来源",
      key: "skuSourceTags",
      width: 120,
      render: (_, row) => {
        const tags = skuSourceTags.get(row.id) ?? [];

        if (!tags.length) return "—";

        return (
          <span style={{
            display: "flex",
            flexWrap: "wrap",
            gap: 4,
          }}>
            {tags.map(tag => (
              <Tag
                key={tag.label}
                color={tag.color}
                style={{ marginInlineEnd: 0 }}
              >
                {tag.label}
              </Tag>
            ))}
          </span>
        );
      },
    },

    { title: "店铺 / 负责人", key: "storeOwner", width: 157,
      render: (_unused, row) => {
        const item = row as DisplayProduct;
        return <div><div className="np-tracking-cell-main">{item.storeName || item.store || "—"}</div>
          <div className="np-tracking-cell-sub">负责人：{trackingOwner(row)}</div></div>;
      },
    },
    { title: "初始评级", key: "initialGrade", dataIndex: "initialGrade", width: 88, sorter: true,
      sortDirections: ["descend","ascend"],
      sortOrder: sortBy==="initial_grade" ? (sortOrder==="asc"?"ascend":"descend") : null,
      render: (_unused, row) => {
        // PR337's Mock does not persist an immutable initial-grade snapshot.
        const value = initialGrades.get(row.id) ?? "待评分";
        const textClass = value === "S" ? "s" : value === "A" ? "a" :
          value === "B" ? "b" : value === "C" ? "c" : "d";
        return <Tooltip title="有初始评级快照时优先使用；缺失时以当前评分作模拟参考">
          <span className={`np-tracking-grade np-tracking-grade--${textClass}`}>{value==="待评分"?"待评分":`${value} 级`}</span>
        </Tooltip>;
      },
    },
    { title: "建议量 / 批准量", key: "qty", width: 151,
      render: (_unused, row) => <div>
        <div className="np-tracking-cell-main">{row.backend ? (row.backend.suggestedQty ?? "—") : suggestion(row, config)} / {row.actualQty > 0 ? row.actualQty : "—"} 件</div>
        <div className="np-tracking-cell-sub">建议 / 已有采购数量</div>
      </div>,
    },
    { title: "追踪起点", key: "arrival", dataIndex: "arrival", width: 142, sorter: true,
      sortDirections: ["descend","ascend"],
      sortOrder: sortBy==="tracking_start" ? (sortOrder==="asc"?"ascend":"descend") : null,
      render: (_unused, row) => {
        const start=trackingStarts.has(row.id) && trackingStarts.get(row.id)!==undefined ? trackingStarts.get(row.id) : row.arrival;
        return <div>
        <div className="np-tracking-cell-main">{start || "等待到货 / 可售"}</div>
        {start && <div className="np-tracking-cell-sub">{row.backend?'WFS首次可售日期':'到货日期（示例）'}</div>}
      </div>; },
    },
    { title: "上架天数", key: "listingDays", dataIndex: "listingDays", width: 100, sorter: true,
      sortDirections: ["descend","ascend"],
      sortOrder: sortBy==="listing_days" ? (sortOrder==="asc"?"ascend":"descend") : null,
      render: (_unused, row) => {
        const days=listingDays.get(row.id);
        return <span>{days==null?"—":`${days} 天`}</span>;
      },
    },
    {
      title: `${period}天销量`,
      key: "periodSales",
      width: 112,
      render: (_, row) => {
        const metrics = periodMetrics.get(row.id);
        return <div>
          <div className="np-tracking-cell-main">{metrics?.sales_qty ?? "—"}</div>
          {metrics?.elapsed != null && metrics.elapsed < period &&
            <div className="np-tracking-cell-sub">已统计 {metrics.elapsed} 天</div>}
        </div>;
      },
    },
    { title: `${period}天利润率`, key: "margin", width: 115,
      render: (_, row) => {
        const margin = periodMetrics.get(row.id)?.gross_margin_pct;
        return margin == null ? "—" : `${Number(margin).toFixed(2)}%`;
      },
    },
    { title: "ACOS", key: "acos", width: 79,
      render: (_unused, row) => <span>{row.backend ? (row.backend.available.acos && row.acos !== null ? `${Number(row.acos).toFixed(2)}%` : '—') : `${Number(row.acos60 || row.acos || 0).toFixed(2)}%`}</span>,
    },
    { title: "WFS库存", key: "inventory", dataIndex: "inventory", width: 105, sorter: true,
      sortOrder: sortBy==="wfs_inventory" ? (sortOrder==="asc"?"ascend":"descend") : null,
      render: (_unused, row) => <strong>{row.backend && !row.backend.available.inventory ? '—' : `${row.inventory} 件`}</strong>,
    },
    // PR337_RULE_SIGNAL_POPOVER_V1 — system advice never writes human decisions.
    { title: "系统建议", key: "trackingSystemRecommendation", width: 140,
      render: (_unused, row) => <TrackingSystemRecommendation product={row} />,
    },
    { title: "触发规则", key: "trackingTriggeredRules", width: 174,
      render: (_unused, row) => <TrackingTriggeredRules product={row} />,
    },
    { title: "打品结果", key: "outcome", dataIndex: "tracking", width: 138,
      render: (_unused, row) => {
        const undecided = row.tracking === "等待开售" || row.tracking === "未判定";
        if (undecided) {
          const launched = row.backend ? Boolean(row.backend.firstWfsDate) : Boolean(row.launch?.trim() && row.arrival?.trim());
          return <div><Tag>未判定</Tag>
            <div className="np-tracking-cell-sub">
              {launched ? "已开售 · 待人工判定" : "等待开售 · 可人工判定"}
            </div>
          </div>;
        }
        const color = row.tracking === "打品成功" ? "green" :
          row.tracking === "打品失败" ? "red" :
          "default";
        return <Tag color={color}>{row.tracking || "未判定"}</Tag>;
      },
    },
    { title: "备注", key: "performanceRemark", width: 190,
      render: (_unused, row) => <NewProductRemarkCell key={row.id} product={row} scope="tracking"
        disabled={listingQuery.isFetching || listingQuery.isPlaceholderData} />,
    },
    { title: "操作", key: "actions", width: 238, fixed: "right",
      render: (_unused, row) => {
        const terminal = ["打品成功", "打品失败"].includes(row.tracking);
        // Manual result entry does not require a first WFS date.
        const archive=row.backend?.trackingArchive;
        const isView=Boolean(archive?.archived)||!row.backend;
        const label=isView?"查看结果":terminal?"修改结果":"人工判定";
        const purchaseEntry = trackingPurchaseEntry(row);

        return (
          <div style={{display:"flex", alignItems:"center", gap:8, whiteSpace:"nowrap"}}>
          <Button
            type="link"
            size="small"
            disabled={listingQuery.isPlaceholderData || listingQuery.isFetching}
            onClick={() => onReview(row.id, row, "review")}
            style={{
              paddingInline: 2,
              minWidth: 0,
              height: 30,
              fontSize: 13,
              fontWeight: 500,
              color: isView ? "#667085" : "#1677ff",
              background: "transparent",
              border: "none",
              boxShadow: "none",
            }}
          >
            {label}
          </Button>
          {purchaseEntry && <Button type="link" size="small"
            disabled={listingQuery.isPlaceholderData || listingQuery.isFetching}
            onClick={() => onReview(row.id, row, purchaseEntry.mode)}
            style={{paddingInline:2, minWidth:0, height:30, fontSize:13, fontWeight:500}}>
            {purchaseEntry.label}
          </Button>}
          {archive && <Popconfirm title={archive.archived?"恢复该商品的打品跟踪？":"归档该 Listing？"}
            description={archive.archived?"恢复后按当前打品结果重新参与统计。":"归档后不参与打品统计，原结果和采购记录保留。"}
            okText={archive.archived?"恢复":"归档"} cancelText="取消" onConfirm={()=>changeArchive(row)}
            disabled={Boolean(archiveBusy)||listingQuery.isFetching||listingQuery.isPlaceholderData}>
            <Tooltip title={archive.archived?"恢复归档":"归档"}>
              <Button type="link" size="small" aria-label={archive.archived?"恢复归档":"归档"}
                style={{paddingInline:2,minWidth:0,height:30,fontSize:13,fontWeight:500}}
                loading={archiveBusy===row.id} disabled={Boolean(archiveBusy)||listingQuery.isFetching||listingQuery.isPlaceholderData}>
                {archive.archived?"恢复归档":"归档"}
              </Button>
            </Tooltip>
          </Popconfirm>}
          </div>
        );
      },
    },
  ];

  return <div className="np-tracking-report">
    {archiveStatus==="active" && <ManagementStatCards ariaLabel="打品跟踪统计" className="np-tracking-summary"
      cards={cards} activeKey={stat} onCardClick={changeStat} />}
    <div className="np-tracking-toolbar" aria-label="打品筛选">
      <Select size="small" aria-label="归档状态" style={{width:108,flex:"0 0 auto"}}
        value={archiveStatus} options={[{label:"未归档",value:"active"},{label:"已归档",value:"archived"}]}
        onChange={(value:"active"|"archived")=>{setArchiveStatus(value);setStat("all");setPage(1);}}/>
      <ReportFacetSelect mode="multiple" ariaLabel="负责人" placeholder="全部负责人"
        value={owners} options={ownerOptions} unit="人"
        onChange={(value)=>{setOwners(Array.isArray(value)?value:[]);setPage(1);}} />

      <ReportFacetSelect mode="multiple" ariaLabel="初始评级" placeholder="全部初始评级"
        value={grades} options={gradeOptions} unit="级"
        onChange={(value) => { setGrades(Array.isArray(value) ? value : []); setPage(1); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="SKU来源" placeholder="全部SKU来源"
        value={skuSources} options={skuSourceOptions} unit="项"
        onChange={value=>{setSkuSources(Array.isArray(value)?value:[]);setPage(1);}} />
      <ReportDateRangePicker
        aria-label="打品日期范围"
        allowClear
        placeholder={["开始日期","结束日期"]}
        value={dateRange ? [dayjs(dateRange[0]),dayjs(dateRange[1])] : null}
        style={{width:290,flex:"0 0 auto"}}
        onChange={dates=>{
          // Commit only a complete range or an explicit clear.
          if (dates === null) setDateRange(undefined);
          else if (dates[0] && dates[1]) {
            setDateRange([dates[0].format("YYYY-MM-DD"),dates[1].format("YYYY-MM-DD")]);
          } else return;
          setPage(1);
        }}
      />
      <CommittedSearch
        className="np-tracking-committed-search"
        typeAriaLabel="搜索类型"
        typeOptions={[{ value: "all", label: "全部" }]}
        typeValue="all"
        inputAriaLabel={"搜索商品ID、SKU或品名"}
        inputPlaceholder={"搜索商品ID / SKU / 品名"}
        inputValue={search}
        onCommit={({ keyword }) => { setSearch(keyword); setPage(1); }}
      />
      <Button size="small" onClick={()=>{setOwners([]);setGrades([]);setSkuSources([]);setSearch('');setStat('all');setSortBy("default");setSortOrder("asc");setArchiveStatus('active');setDateRange(undefined);setPage(1);onClearDrill?.();}}>重置</Button>
      {canExport && <ReportExportButton report="tracking" filters={{
        keyword:search,owners:owners.join(","),grades:grades.join(","),sku_sources:skuSources.join(","),outcome:stat,period,
        sort_by:sortBy,sort_order:sortOrder,
        drill_kind:drill?.kind,drill_value:drill?.value,parent_category:drill?.parentCategory,
        start_date:dateRange?.[0],end_date:dateRange?.[1],archive_status:archiveStatus,
      }}/>}
      <div className="np-tracking-period">
        <span className="np-tracking-period-label">数据周期（从追踪起点算起）：</span>
        <Segmented
          className="np-tracking-period-control"
          options={[
            { label: "30天", value: 30 },
            { label: "60天", value: 60 },
            { label: "180天", value: 180 },
          ]}
          value={period}
          onChange={(value) => {
            setPeriod(value as 30 | 60 | 180);
            setPage(1);
          }}
        />
      </div>
    </div>
    {listingQuery.isError&&<div role="alert">{listingQuery.error instanceof Error?listingQuery.error.message:"打品详情读取失败，请刷新重试"}</div>}
    {drill&&<div className="np-tracking-board-scope" role="status">
      <Tag closable onClose={()=>{setOwners([]);setGrades([]);setSkuSources([]);setSearch('');setDateRange(undefined);setPage(1);onClearDrill?.();}}>
        来自打品看板：{drill.label}（{dateRange ? `${dateRange[0]} 至 ${dateRange[1]}` : "不限日期"}）
      </Tag>
    </div>}
    <div ref={viewport} className="np-tracking-shell-viewport">
      <ReportTableShell label="打品跟踪明细表" className="np-tracking-report-shell">
        <ProTable<Product>
          className="np-tracking-protable"
          rowKey="id"
          columns={columns}
          dataSource={filtered}
          onChange={(_pagination,_filters,sorter,extra)=>{
            if(extra?.action && extra.action!=="sort")return;
            const active=Array.isArray(sorter)?sorter.find(item=>item.order):sorter;
            const field=active?.columnKey??active?.field;
            const key=Array.isArray(field)?String(field[0]??""):String(field??"");
            const next=active?.order ? (
              key==="initialGrade"?"initial_grade":key==="inventory"?"wfs_inventory":
              key==="listingDays"?"listing_days":key==="arrival"?"tracking_start":"default"
            ):"default";
            setSortBy(next);
            setSortOrder(active?.order==="descend"?"desc":"asc");
            setPage(1);
          }}
          loading={listingQuery.isFetching}
          search={false}
          options={false}
          toolBarRender={false}
          scroll={{ x: 2063, y: scrollY }}
          pagination={{
            current: page,
            pageSize,
            total: listingQuery.data?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: ["20", "50"],
            showTotal: (total, range) => `显示 ${range[0]}–${range[1]} 条，共 ${total} 条`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage);
              setPageSize(nextSize);
            },
          }}
        />
      </ReportTableShell>
    </div>
  </div>;
}

export default NewProductTrackingReport;
