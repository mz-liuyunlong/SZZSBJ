import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Drawer, Empty, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { BackendRequestError } from "@/api/backendApi";
import { fetchWooPublishRecords, type WooPublishRecord } from "./wooCommerceProductsApi";

const states: Record<string, { label: string; color: string }> = {
  REVIEW: { label: "待补资料 / 核实", color: "orange" },
  EXISTING: { label: "已存在 · 跳过", color: "default" },
  PREPARED: { label: "已准备 · 尚未发送", color: "processing" },
  SUBMITTING: { label: "提交结果待确认", color: "processing" },
  UNKNOWN: { label: "远端结果未知", color: "warning" },
  REMOTE_VERIFIED: { label: "远端已确认", color: "processing" },
  SYNC_PENDING: { label: "待同步入库", color: "warning" },
  SUCCEEDED: { label: "刊登成功", color: "success" },
  FAILED: { label: "刊登失败", color: "error" },
  REJECTED: { label: "明确拒绝 · 可修正重试", color: "error" },
};
const reasons: Record<string, string> = {
  WOO_CREATE_INVALID_PARAM: "请求参数错误",
  WOO_CREATE_MISSING_PARAM: "缺少请求参数",
  WOO_CREATE_INVALID_JSON: "请求格式错误",
  WOO_CREATE_IMAGE_UPLOAD_ERROR: "远端图片上传失败",
  WOO_CREATE_INVALID_IMAGE_ID: "无效图片ID",
  PRICE_MISSING: "缺少有效售价",
  PRICE_CONFLICT: "Listing 售价冲突",
  TITLE_OR_IMAGE_MISSING: "缺少标题或图片",
  RETAIL_PRICE_INVALID: "计算售价异常",
  IDENTITY_REVIEW: "商品身份待核实",
  HISTORICAL_IDENTITY_REVIEW: "历史商品身份待核实",
  EXISTING_UNPUBLISHED: "独立站已有未发布商品",
  EXISTING_MULTIPLE: "本站存在重复商品，人工核实",
  WOO_PUBLISH_READBACK_FAILED: "远端读取失败",
  WOO_PUBLISH_READBACK_UNVERIFIED: "远端结果未确认",
  WOO_PUBLISH_LOCAL_SYNC_FAILED: "本地入库失败，只补同步",
};
const columns: ColumnsType<WooPublishRecord> = [
  { title: "Item ID", dataIndex: "item_id", width: 150 },
  { title: "目标独立站", dataIndex: "store_url", width: 180, render: value => value || "—" },
  { title: "刊登售价", dataIndex: "retail_price", width: 115,
    render: value => value == null ? "—" : `USD ${Number(value).toFixed(2)}` },
  { title: "状态", dataIndex: "state", width: 150,
    render: value => <Tag color={states[value]?.color ?? "default"}>{states[value]?.label ?? value}</Tag> },
  { title: "原因", dataIndex: "error_code", width: 230, render: value => value ? (reasons[value] ?? value) : "—" },
  { title: "独立站商品ID", dataIndex: "woo_product_id", width: 130, render: value => value ?? "—" },
  { title: "更新时间", dataIndex: "updated_at", width: 180,
    render: value => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false }) },
];

export default function WooPublishRecordsDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [reload, setReload] = useState(0);
  const query = useMemo(() => ({ page, pageSize, reload, open }), [page, pageSize, reload, open]);
  const [result, setResult] = useState<{
    query: typeof query; total: number; items: WooPublishRecord[]; error: string;
  } | null>(null);
  const loading = open && result?.query !== query;
  const error = !loading ? result?.error ?? "" : "";
  useEffect(() => {
    if (!query.open) return;
    const controller = new AbortController();
    void fetchWooPublishRecords(query.page, query.pageSize, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult({ query, ...data, error: "" });
    }).catch((err: unknown) => {
      if (controller.signal.aborted) return;
      const code = err instanceof BackendRequestError ? err.code ?? "BACKEND_ERROR" : "NETWORK_ERROR";
      setResult({ query, total: 0, items: [], error: String(code) });
    });
    return () => controller.abort();
  }, [query]);
  return <Drawer title="自动刊登记录" width="min(1280px, 100vw)" open={open} onClose={onClose}
    extra={<Button onClick={() => setReload(n => n + 1)} loading={loading}>刷新记录</Button>}>
    <Typography.Paragraph type="secondary">每个 Item ID × 独立站的最新刊登声明；旧版未指定站点的历史记录保留。未知结果只核查原站，不重复创建。完整执行批次请在任务中心查看。</Typography.Paragraph>
    {error && <Alert type="error" showIcon message={`读取刊登记录失败：${error}`} />}
    <Table<WooPublishRecord> rowKey="claim_id" columns={columns}
      size="small" bordered loading={loading} dataSource={loading ? [] : result?.items ?? []}
      scroll={{ x: 1135 }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={error ? "读取失败" : "暂无刊登记录"} /> }}
      pagination={{ current: page, pageSize, total: loading ? 0 : result?.total ?? 0,
        showSizeChanger: true, pageSizeOptions: [20, 50, 100, 200],
        onChange: (next, size) => { setPage(size === pageSize ? next : 1); setPageSize(size); } }} />
  </Drawer>;
}
