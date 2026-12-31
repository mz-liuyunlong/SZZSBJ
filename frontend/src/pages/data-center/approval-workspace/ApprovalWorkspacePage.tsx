
import {
  isDemoApproval,
} from "./approvalDemoData";
import { decideNewProductPurchase, decideArr05Reason, fetchArr05NotifyOptions, type Arr05NotifyRecipient } from "./approvalApi";
import ApprovalBusinessDetailDrawer from "./components/ApprovalBusinessDetailDrawer";
import PurchaseApproveConfirmModal from "./components/PurchaseApproveConfirmModal";
import { Arr05FillModal } from "./components/Arr05WorkbenchModals";
/** Enterprise approval workbench. Reuses shared table, search and column components. */
import { Button, Card, Input, Modal, Popover, Segmented, Select, Space, Spin, Tooltip, message } from "antd";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { subscribeAuthSession } from "@/pages/auth/authSession";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import {
  ReloadOutlined,
  ArrowRightOutlined,
  FileTextFilled,
  CheckCircleOutlined,
  HistoryOutlined,
  SafetyCertificateOutlined,
  AppstoreOutlined,
  ShoppingCartOutlined,
  InboxOutlined,
  FileTextOutlined,
  TagOutlined,
  DollarCircleOutlined,
  DeleteOutlined,
} from "@ant-design/icons";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import PageShell from "@/components/page/PageShell";
import ReportTableShell from "@/components/report-table/ReportTableShell";
import ResizableColumnTitle from "@/components/report-table/ResizableColumnTitle";
import StatusTag from "@/shared/status/StatusTag";
import EmptyState from "@/shared/states/EmptyState";
import { formatMoney } from "@/shared/formatters/money";

import ApprovalDetailDrawer from "./components/ApprovalDetailDrawer";
import ClearanceApprovalDetailDrawer from "./components/ClearanceApprovalDetailDrawer";
import BulkApprovalModal from "./components/UnifiedBulkApprovalModal";
import { canBatchApprove } from "./batchApproval";
import type { ApprovalFilters, ApprovalItem, ApprovalTab } from "./approvalTypes";
import { approvalColumnFields, approvalTabs, riskNames, statusNames } from "./approvalTypes";
import { parseFollowLog } from "./followLog";
import { approvalBusinesses, approvalBusinessByKey, approvalBusinessLabel, type ApprovalBusinessKey } from "./approvalBusiness";
import type { NavigationPage } from "@/config/navigation";
import { hasPermission } from "@/shared/permissions/mockAccess";
import { createWorkbenchReader } from "./workbenchReadApi";
import { demoColumnsForBusiness } from "./approvalDemoPresentation";
import "./ApprovalWorkspacePage.css";

// WORKBENCH_UNIFIED_READ_V1: list, counts and purchase display evidence are one response.
const defaultFilters: ApprovalFilters = {
 tab: "my_submissions", view: "mine", page: 1, page_size: 50,
};
const defaultWidths: Record<string, number> = {
 reviewProduct: 200, reviewStoreOwner: 190, reviewSource: 130, reviewReason: 300,
   title: 280, approval_type: 138, business_ref: 200, follow_log: 300, risk_level: 110, amount: 128,
 case_opened_at: 165, follow_count: 105,
 applicant_id: 135, submitted_at: 173, status: 120, action: 94,
};
const statusTone: Record<string, "success" | "warning" | "error" | "default"> = {
 submitted: "warning", approved: "success", rejected: "error",
 info_required: "warning", withdrawn: "default", legacy_unverified: "warning",
};

/* APPROVAL_REFERENCE_UI_V5 */
const approvalBusinessIcons = {
 all: <AppstoreOutlined />,
 purchase: <ShoppingCartOutlined />,
 wfs: <InboxOutlined />,
 clearance: <FileTextOutlined />,
 listing: <TagOutlined />,
 disposal: <DeleteOutlined />,
 price: <DollarCircleOutlined />,
 finance: <DollarCircleOutlined />,
 newProduct: <FileTextOutlined />,
};

type WorkspaceProps = {
  page: NavigationPage;
  permissions: readonly string[];
};

export default function ApprovalWorkspacePage(props: WorkspaceProps) {
  const [session, setSession] = useState(0);
  useEffect(() => subscribeAuthSession(() => setSession(value => value + 1)), []);
  // A fresh workspace drops selections, open drawers and cached product evidence together.
  return <Workspace key={JSON.stringify([session, props.permissions])} {...props} />;
}

function Workspace({ page, permissions }: WorkspaceProps) {
  const [detailClient] = useState(() => new QueryClient());
  const [messageApi, holder] = message.useMessage();
  const [searchParams, setSearchParams] = useSearchParams();
  const arr05FillTarget = searchParams.get("arr05_target");
  const canViewWorkbench = hasPermission(permissions, "page:data-center:approval-workspace:view");
 const [filters, setFilters] = useState<ApprovalFilters>(defaultFilters);
 const [fetchWorkbenchRead] = useState(createWorkbenchReader);
 const [business, setBusiness] = useState<ApprovalBusinessKey>("all");
 const [businessCounts, setBusinessCounts] = useState<{
  signature: string;
  totals: Partial<Record<ApprovalBusinessKey, number>>;
 }>({ signature: "", totals: {} });
 const [rows, setRows] = useState<ApprovalItem[]>([]);
 const [count, setCount] = useState(0);
 const [loading, setLoading] = useState(true);
 const [loadError, setLoadError] = useState(false);
 const [selected, setSelected] = useState<ApprovalItem>();
 const [arr05Recipients, setArr05Recipients] = useState<Arr05NotifyRecipient[]>([]);
 const [arr05NotifyUserId, setArr05NotifyUserId] = useState<number>();
 const [arr05NotifyLoading, setArr05NotifyLoading] = useState(false);
  const [clearanceTableAction, setClearanceTableAction] =
    useState<{
      item: ApprovalItem;
      decision: "approved" | "rejected";
    } | null>(null);
 const [demoActionIntent, setDemoActionIntent] = useState<"approve" | "reject">();
 const [demoActionTarget, setDemoActionTarget] = useState<ApprovalItem>();
 const [demoActionNote, setDemoActionNote] = useState("");
 const [demoActionError, setDemoActionError] = useState(false);
 const [purchaseDecisionSaving,setPurchaseDecisionSaving] = useState(false);

 const [reviewOnly, setReviewOnly] = useState(false);
 const [directReviewAction, setDirectReviewAction] =
  useState<"approved" | "rejected">();
 const [reloadToken, setReloadToken] = useState(0);
 const [selectedBulkKeys, setSelectedBulkKeys] = useState<React.Key[]>([]);
 const [bulkRows, setBulkRows] = useState<ApprovalItem[]>([]);
 const canSelectBulk = (row: ApprovalItem) => filters.tab === "pending" && canBatchApprove(row, permissions);
 const selectedRows = rows.filter(row => selectedBulkKeys.includes(row.id) && canSelectBulk(row));
 const bulkEligible = !loading && !loadError && selectedRows.length > 0 && selectedRows.every(canSelectBulk);
 const columnKeys = approvalBusinessByKey[business].columns;
 const [widths, setWidths] = useState(defaultWidths);
 const countSignature = [
  filters.tab,
  filters.view ?? "all",
  filters.risk_level ?? "",
  filters.keyword ?? "",
  reloadToken,
 ].join("|");
 const change = useCallback((patch: Partial<ApprovalFilters>) => {
  setSelectedBulkKeys([]);
  setLoading(true);
  setFilters((f) => ({ ...f, ...patch, page: patch.page ?? 1 }));
 }, []);
 useEffect(() => {
  let active = true;
  if (!canViewWorkbench) return;
  void fetchWorkbenchRead(filters,reloadToken)
   .then((list) => {
    if (!active) return;
    setLoadError(false);
    setRows(list.data.items);
    setCount(list.meta.total);
    setBusinessCounts({signature:countSignature,totals:list.data.business_counts});
   }).catch(() => {
    if (active) {setLoadError(true);setRows([]);setCount(0);setBusinessCounts({signature:countSignature,totals:{}});void messageApi.error("审批数据加载失败");}
   }).finally(() => {if(active)setLoading(false);});
  return () => {active=false;};
 },[filters,reloadToken,countSignature,messageApi,fetchWorkbenchRead,canViewWorkbench]);
 useEffect(() => {
  if (demoActionTarget?.approval_type !== "arr05_reason" || demoActionIntent !== "reject") return;
  let active = true;
  void fetchArr05NotifyOptions()
   .then((data) => {
    if (!active) return;
    setArr05Recipients(data.notify_recipients);
    setArr05NotifyUserId(
     data.default_notify_user_id ?? data.notify_recipients[0]?.id,
    );
   })
   .catch(() => {
    if (active) setArr05Recipients([]);
   })
   .finally(() => {
    if (active) setArr05NotifyLoading(false);
   });
  return () => {active = false;};
 }, [demoActionTarget, demoActionIntent]);
 const reload = () => { setLoading(true); setReloadToken((current) => current + 1); };
 const columns = useMemo((): ProColumns<ApprovalItem>[] => {
  const openDecision = (item: ApprovalItem, action: "approve" | "reject") => {
    if (filters.tab !== "pending" || !item.can_review || item.requires_verification || isDemoApproval(item)) return;
    // V34: real clearance decisions are not Demo actions.
    if (item.approval_type === "clearance_request" && !isDemoApproval(item)) {
      // CLEARANCE_TABLE_ACTION_ISOLATED_V40
      setSelected(undefined);
      setDirectReviewAction(undefined);
      setReviewOnly(false);
      setClearanceTableAction({
        item,
        decision: action === "approve" ? "approved" : "rejected",
      });
      return;
    }

   if (item.approval_type !== "arr05_reason" && item.approval_type !== "new_product_purchase") {
     setDemoActionTarget(undefined);
     setDemoActionIntent(undefined);
     setSelected(item);
     setDirectReviewAction(action === "approve" ? "approved" : "rejected");
     setReviewOnly(true);
     return;
   }
   setSelected(undefined);
   setDirectReviewAction(undefined);
   setReviewOnly(false);
   setArr05NotifyUserId(undefined);
   setArr05Recipients([]);
   setArr05NotifyLoading(item.approval_type === "arr05_reason" && action === "reject");
   setDemoActionTarget(item);
   setDemoActionIntent(action);
   setDemoActionNote("");
   setDemoActionError(false);
  };
  const demoColumns = demoColumnsForBusiness(business, setSelected, filters.tab === "pending" ? openDecision : undefined);
  if (demoColumns) return demoColumns;
  const reviewClipped = {display:"block",width:"100%",minWidth:0,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"} as const;
  const reviewStacked = (main: string, secondary: string) => <div style={{width:"100%",minWidth:0,overflow:"hidden"}}>
    <Tooltip title={main}><strong style={reviewClipped}>{main}</strong></Tooltip>
    <Tooltip title={secondary}><small style={reviewClipped}>{secondary}</small></Tooltip>
  </div>;
  // NP_REVIEW_TABLE_FIELDS_20261203: only the newProduct category uses these keys.
  const map: Record<string, ProColumns<ApprovalItem>> = {
   reviewProduct: { key:"reviewProduct", render:(_,r) => reviewStacked(r.review_details?.sku || "—", r.review_details?.product_name || "商品待关联") },
   reviewStoreOwner: { key:"reviewStoreOwner", render:(_,r) => reviewStacked(r.review_details?.store_name || "—", r.review_details?.owner_name || "—") },
   reviewSource: { key:"reviewSource", render:(_,r) => <span>{r.review_details?.application_source === "operator" ? "运营主动申请" : "来源待确认"}</span> },
   reviewReason: { key:"reviewReason", render:(_,row) => <Tooltip title={<span style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{row.reason || "暂无申请说明"}</span>}><span style={{display:"-webkit-box",WebkitBoxOrient:"vertical",WebkitLineClamp:2,overflow:"hidden",overflowWrap:"anywhere"}}>{row.reason || "—"}</span></Tooltip> },
   approval_type: { key:"approval_type", render:(_,r) => <div className="approval-list__type"><span className={`approval-list__category approval-list__category--${r.approval_type === "wfs_case_abandon" ? "wfs" : "other"}`}>{approvalBusinessLabel(r.approval_type)}</span><span className="approval-list__reference" title={r.id}>{r.id.slice(0,8)}</span></div> },
   business_ref: { key:"business_ref", render:(_,r) => <Tooltip title={r.business_ref}><span className="approval-list__single-line">{r.business_ref || "—"}</span></Tooltip> },
   title: { key:"title", dataIndex:"title", render:(_,row) => <div className="approval-list__subject">
      <Tooltip title={row.title} placement="topLeft"><button type="button" onClick={() => setSelected(row)}>{row.title}</button></Tooltip>
      <Tooltip title={row.reason || "暂无申请说明"} placement="topLeft"><span>{row.reason || "暂无申请说明"}</span></Tooltip>
    </div> },
   follow_log: { key:"follow_log", render:(_,r) => {
    const logs = parseFollowLog(r.follow_log);
    if (!logs.length) return <span style={{ color: "#94a3b8" }}>暂无跟进记录</span>;
    const latest = logs[logs.length - 1];
    return <Popover
      placement="bottomLeft"
      trigger="hover"
      mouseEnterDelay={0.15}
      title={`完整运营跟进（${logs.length} 条）`}
      content={<div style={{ width: 420, maxWidth: "min(420px, 80vw)", maxHeight: 400, overflowY: "auto", overflowX: "hidden" }}>
        {[...logs].reverse().map((line,index) => <div key={index} style={{ padding: "10px 2px", borderBottom: index < logs.length-1 ? "1px solid #edf0f4" : undefined, overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>
          <div style={{ fontWeight: 600, marginBottom: 4, color: "#475569" }}>{`第 ${logs.length-index} 条跟进${index===0 ? " · 最新" : ""}`}</div>
          <div>{line}</div>
        </div>)}
      </div>}
    >
      <span style={{ display: "-webkit-box", WebkitBoxOrient: "vertical", WebkitLineClamp: 2, overflow: "hidden", overflowWrap: "anywhere", cursor: "help", lineHeight: "20px", maxHeight: 40 }}>{latest}</span>
    </Popover>;
  } },
   case_opened_at: {
     key: "case_opened_at",
     render: (_, r) => {
       if (!r.case_opened_at) return "—";
       const date = new Date(r.case_opened_at);
       return Number.isNaN(date.getTime())
         ? "—"
         : date.toLocaleString("zh-CN", {
             year: "numeric",
             month: "2-digit",
             day: "2-digit",
             hour: "2-digit",
             minute: "2-digit",
           });
     },
   },
   follow_count: {
     key: "follow_count",
     render: (_, r) =>
       r.follow_count == null
         ? "—"
         : `${r.follow_count} 次`,
   },
  risk_level: { key:"risk_level", render:(_,r) => <span className={`approval-list__risk approval-list__risk--${r.risk_level}`}><span className="approval-list__risk-dot"/>{riskNames[r.risk_level]}</span> },
   amount: { key:"amount", render:(_,r) => <div className="approval-list__money"><strong>{r.amount === null ? "—" : formatMoney(r.amount,{currency:r.currency_code || "USD"})}</strong><span>{r.amount === null ? "非金额事项" : "关联金额"}</span></div> },
   applicant_id: { key:"applicant_id", render:(_,r) => <div className="approval-list__applicant"><span>{r.applicant_name || "申请人待核实"}</span></div> },
   submitted_at: { key:"submitted_at", render:(_,r) => <div className="approval-list__time"><span>{r.submitted_at ? new Date(r.submitted_at).toLocaleString("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}) : "—"}</span></div> },
   status: { key:"status", render:(_,r) => <StatusTag label={statusNames[r.status]} semantic={statusTone[r.status]}/> },
   action: { key:"action", render:(_,r) => <div className="approval-list__actions">
     <Button size="small" type="text" onClick={() => setSelected(r)}>详情 <ArrowRightOutlined/></Button>
     {filters.tab === "pending" && r.can_review && !r.requires_verification && !isDemoApproval(r) && <>
       <Button size="small" onClick={() => openDecision(r,"approve")}>通过</Button>
       <Button size="small" danger ghost className="approval-list__reject-button" onClick={() => openDecision(r,"reject")}>驳回</Button>
     </>}
   </div> },
  };
  return columnKeys.map((key) => {
   const base = map[key]; const field = approvalColumnFields.find((f) => f.key === key);
   const width = widths[key] || 125;
   return { ...base, title: <ResizableColumnTitle label={field?.title || key} minWidth={90} width={width}
    onWidthChange={(next) => setWidths((current) => ({...current,[key]:next}))} />, width };
  });
 }, [business, columnKeys, widths, filters.tab]);


 return <QueryClientProvider client={detailClient}><PageShell page={page}>
  {holder}
  {canViewWorkbench && <div className="approval-workspace">
   <div className="approval-workspace__heading">
    <div><h3>审批工作台</h3><p>统一处理业务审批 · 所有审批结论均留痕</p></div>
    <Space>{selectedRows.length>0 && <Button type="primary" onClick={() => {
      if (!bulkEligible) { void messageApi.warning("所选事项含未接入、非待审批或无权限记录，请重新选择"); return; }
      setBulkRows(selectedRows);
     }}>批量审批（{selectedRows.length}）</Button>}</Space>
   </div>
   <Card className="approval-workspace__toolbar-card approval-workspace__v3-toolbar" size="small">
    <Segmented
     className="approval-workspace__primary-tabs"
     options={approvalTabs.map((tab) => ({
      ...tab,
      label: (
       <span className="approval-ref-status-label">
        {tab.value === "pending" ? <FileTextFilled /> :
         tab.value === "approved" ? <CheckCircleOutlined /> :
         <HistoryOutlined />}
        <span>{tab.label}</span>
       </span>
      ),
     }))}
     value={filters.tab}
     onChange={(value) => change({ tab: value as ApprovalTab, risk_level: undefined })}
    />
    <div className="approval-workspace__v3-businesses" aria-label="审批业务分类">
      {approvalBusinesses
       .filter(item => item.live && item.key !== "finance")
       .map(item=><Button size="small" key={item.key}
        type={business===item.key?"primary":"default"}
        onClick={()=>{setBusiness(item.key);change({approval_type:item.type});}}>
        <span className="approval-ref-business-icon">{approvalBusinessIcons[item.key]}</span>{item.label}
        <span className="approval-workspace__v3-count">
         {businessCounts.signature === countSignature ? (businessCounts.totals[item.key] ?? "—") : "…"}
        </span>
      </Button>)}
    </div>
    <div className="approval-workspace__v3-filters">
      <SafetyCertificateOutlined className="approval-ref-risk-icon" />
      <Select allowClear placeholder="风险等级" style={{width:120}} value={filters.risk_level}
        options={[{label:"高风险",value:"high"},{label:"中风险",value:"medium"},{label:"低风险",value:"low"}]}
        onChange={value=>change({risk_level:value as ApprovalFilters["risk_level"]})}/>
      <span className="approval-ref-divider" />
      <Button
       className="approval-ref-refresh"
       icon={<ReloadOutlined />}
       onClick={reload}
      >
       刷新
      </Button>


      <span className="approval-workspace__v3-status-hint">状态筛选</span>
    </div>
   </Card>
   <ReportTableShell label="审批任务列表" className="approval-workspace__table">
    {loading ? <Spin /> : loadError ? <EmptyState compact title="审批数据加载失败" description="请检查接口、权限或网络状态，点击刷新重试"/> : count === 0 ? <EmptyState compact title="暂无审批事项" description="当前状态下没有审批任务"/> :
     <ProTable<ApprovalItem> rowKey="id" columns={columns} dataSource={rows}
      rowSelection={!rows.some(canSelectBulk) ? false : {
        getCheckboxProps: (record) => ({
          disabled: !canSelectBulk(record),
        }),

       columnWidth:48,
       selectedRowKeys:selectedRows.map(row=>row.id),
       onChange:(keys)=>setSelectedBulkKeys(
          rows.filter(row =>
            keys.includes(row.id) && canSelectBulk(row)
          ).map(row=>row.id)
        ),
       preserveSelectedRowKeys:false,
      }}
      search={false} options={false} toolBarRender={false} bordered={false} size="small"
      tableLayout="fixed"
       scroll={{x:columns.reduce((sum, col) => sum + (typeof col.width === "number" ? col.width : 125), 48),y:"100%"}} pagination={{
       current:filters.page,pageSize:filters.page_size,total:count,
       showSizeChanger:true,pageSizeOptions:["20","50","100","200"],
       onChange:(p,s)=>change({page:p,page_size:s}),
      }}/>
    }
   </ReportTableShell>
  </div>}
  <BulkApprovalModal permissions={permissions} rows={bulkRows} onCancel={() => setBulkRows([])}
   onUpdated={() => {setSelectedBulkKeys([]);reload();}}/>
  <ApprovalBusinessDetailDrawer
    selected={selected?.approval_type === "new_product_purchase" ? selected : undefined}
    onClose={() => setSelected(undefined)}
     onAction={filters.tab !== "pending" || !selected?.can_review ? undefined : (item, action) => {
       if (item.approval_type !== "new_product_purchase" || !item.can_review || item.requires_verification) return;
       setDemoActionTarget(item);
       setDemoActionIntent(action);
       setDemoActionNote("");
       setDemoActionError(false);
     }}
   />
  <PurchaseApproveConfirmModal
    item={demoActionIntent === "approve" && demoActionTarget?.approval_type === "new_product_purchase" ? demoActionTarget : undefined}
    onCancel={() => {setDemoActionTarget(undefined);setDemoActionIntent(undefined);}}
    onSaved={() => {setSelected(undefined);setDemoActionTarget(undefined);setDemoActionIntent(undefined);reload();}}
  />
 <Modal
    className="approval-workspace__clearance-action-modal"
    open={Boolean(demoActionTarget && demoActionIntent && !(demoActionIntent === "approve" && demoActionTarget.approval_type === "new_product_purchase"))}
    centered
    width={410}
     title={demoActionTarget?.approval_type === "arr05_reason"
       ? (demoActionIntent === "approve" ? "ARR-05 原因审批通过" : "ARR-05 原因驳回")
       : (demoActionIntent === "approve" ? "审批通过" : "驳回申请")}
    okText={demoActionIntent === "approve" ? "确认通过" : "确认驳回"}
    cancelText="取消"
    okButtonProps={{ danger: demoActionIntent === "reject", loading:purchaseDecisionSaving, disabled: arr05NotifyLoading && demoActionTarget?.approval_type === "arr05_reason" }}
    destroyOnHidden
    onCancel={() => {
      setDemoActionTarget(undefined);
      setDemoActionIntent(undefined);
      setDemoActionNote("");
      setDemoActionError(false);
    }}
    onOk={async () => {
      if (!demoActionTarget?.can_review || !demoActionIntent || purchaseDecisionSaving) return;

      const note = demoActionNote.trim();

      if (demoActionIntent === "reject" && !note) {
        setDemoActionError(true);
        return;
      }

      if (demoActionTarget.approval_type === "arr05_reason") {
        setPurchaseDecisionSaving(true);
        try {
          const result = await decideArr05Reason(
            demoActionTarget.id,
            demoActionIntent === "approve" ? "approved" : "rejected",
            note,
            arr05NotifyUserId,
          );
          if (demoActionIntent === "approve") {
            void messageApi.success("ARR-05 审批已通过，进入下个 +3 天周期");
          } else if (result.hr_notified) {
            void messageApi.success(
              `已驳回，并已通知${result.notified_user_name ?? "所选人员"}`,
            );
          } else {
            void messageApi.warning(
              `已驳回，但通知${result.notified_user_name ?? "所选人员"}未发送：${result.hr_notify_error ?? "飞书未启用"}`,
            );
          }
          setDemoActionTarget(undefined);
          setDemoActionIntent(undefined);
          setDemoActionNote("");
          setDemoActionError(false);
          reload();
        } catch {
          void messageApi.error("ARR-05 审批失败：请检查权限、申请状态或重试");
        } finally {
          setPurchaseDecisionSaving(false);
        }
        return;
      }

      // Real new-product purchase uses the existing transactional purchase decision.
      if (demoActionTarget.approval_type === "new_product_purchase") {
        if (demoActionIntent === "reject" && note.length < 5) {
          setDemoActionError(true);return;
        }
        setPurchaseDecisionSaving(true);
        try {
          await decideNewProductPurchase(
            demoActionTarget.id,demoActionTarget.version,
            demoActionIntent === "approve" ? "approved" : "rejected",note
          );
          setDemoActionTarget(undefined);
          setDemoActionIntent(undefined);
          setDemoActionNote("");
          setDemoActionError(false);
          reload();
          setSelected(undefined);
          void messageApi.success("正式采购审批已保存");
        } catch {
          void messageApi.error("采购审批失败：请检查权限、版本或申请状态");
        } finally {setPurchaseDecisionSaving(false);}
        return;
      }

    }}
  >
    <div className="approval-workspace__clearance-action-body">
      {demoActionTarget?.approval_type === "arr05_reason" &&
        demoActionIntent === "reject" && (
          <div style={{ marginBottom: 12 }}>
            <label htmlFor="arr05-reject-notify-user">驳回时通知</label>
            <Select
              id="arr05-reject-notify-user"
              style={{ width: "100%", marginTop: 6 }}
              showSearch
              optionFilterProp="label"
              loading={arr05NotifyLoading}
              value={arr05NotifyUserId}
              onChange={(value) => setArr05NotifyUserId(value)}
              options={[...arr05Recipients]
                .sort(
                  (left, right) =>
                    Number(right.id === arr05Recipients.find((u) => u.username === "huangshaoru")?.id) -
                      Number(left.id === arr05Recipients.find((u) => u.username === "huangshaoru")?.id) ||
                    left.display_name.localeCompare(right.display_name, "zh-CN"),
                )
                .map((user) => ({
                  value: user.id,
                  label:
                    user.id === arr05Recipients.find((u) => u.username === "huangshaoru")?.id
                      ? `${user.display_name}（默认）`
                      : user.display_name,
                }))}
            />
          </div>
        )}
      <label htmlFor="clearance-table-action-note">
        {demoActionIntent === "approve"
          ? "审批意见（选填）"
          : "驳回原因 *"}
      </label>

      <Input.TextArea
        id="clearance-table-action-note"
        rows={4}
        value={demoActionNote}
        onChange={event => {
          setDemoActionNote(event.target.value);
          setDemoActionError(false);
        }}
        placeholder={demoActionIntent === "approve"
          ? "填写审批意见（选填）"
          : "请填写驳回原因"}
      />

      {demoActionError
        ? <div
            className="approval-workspace__clearance-action-error"
            role="alert"
          >
            请填写驳回原因
          </div>
        : null}
    </div>
  </Modal>

  {/* CLEARANCE_SINGLE_DRAWER_V42 */}
  <ClearanceApprovalDetailDrawer
    selected={
      clearanceTableAction?.item ??
      (selected?.approval_type === "clearance_request"
        ? selected
        : undefined)
    }
    directReviewAction={
      clearanceTableAction?.decision ??
      (selected?.approval_type === "clearance_request"
        ? directReviewAction
        : undefined)
    }
    onClose={() => {
      setClearanceTableAction(null);
      setSelected(undefined);
      setReviewOnly(false);
      setDirectReviewAction(undefined);
    }}
    onUpdated={() => {
      setClearanceTableAction(null);
      setSelected(undefined);
      setReviewOnly(false);
      setDirectReviewAction(undefined);
      reload();
    }}
  />

  <ApprovalDetailDrawer reviewOnly={reviewOnly} directReviewAction={directReviewAction}
   selected={selected && !isDemoApproval(selected) && selected.approval_type !== "clearance_request" && selected.approval_type !== "new_product_purchase" ? selected : undefined}
   canReview={filters.tab === "pending" && Boolean(selected?.can_review)}
   canAdmin={hasPermission(permissions, "*")}
   canSupplement={hasPermission(permissions, "action:warehouse:wfs-fee-alert:archive-request")}
   canPurchaseSupplement={hasPermission(permissions, "action:pmc:purchase-board:override")}
   onClose={() => { setSelected(undefined); setReviewOnly(false); setDirectReviewAction(undefined); }}
   onUpdated={reload}
  />
  <Arr05FillModal
    target={arr05FillTarget}
    open={Boolean(arr05FillTarget)}
    onClose={() => {
      const next = new URLSearchParams(searchParams);
      next.delete("arr05_target");
      setSearchParams(next, { replace: true });
    }}
    onSubmitted={reload}
  />
 </PageShell></QueryClientProvider>;
}

// SZZSBJ_PURCHASE_APPROVE_STORE_QTY_V1
