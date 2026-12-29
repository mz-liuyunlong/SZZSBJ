import { useEffect, useState } from "react";
import { Popover, Typography } from "antd";
import { EyeOutlined } from "@ant-design/icons";
import type { WooProductRow } from "./wooCommerceProductTypes";
import { fetchWooDescription, type WooDescription } from "./wooCommerceProductsApi";

const { Text } = Typography;
const dateFormatter = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
});

export function WooCreatedAtCell({ value }: { value: string }) {
  if (!value || !Number.isFinite(Date.parse(value))) return <Text type="secondary">—</Text>;
  const day = dateFormatter.format(new Date(value));
  return <div title="日期（北京时间）">{day}</div>;
}

export function WooStockCell({ row }: { row: WooProductRow }) {
  const { stockStatus, stockQuantity, manageStock } = row;
  if (row.platform === "shopify" && manageStock === false) return <Text type="secondary">未跟踪库存</Text>;
  const label = stockStatus === "instock" ? "有货" : stockStatus === "outofstock" ? "缺货" : stockStatus === "onbackorder" ? "可预订" : "未确认";
  const tone = stockStatus === "outofstock" ? "danger" : stockStatus === "onbackorder" ? "warning" : stockStatus === "instock" ? "success" : "secondary";
  // Never invent quantity from a stock flag; a reported zero is meaningful.
  const showQuantity = stockQuantity != null && manageStock !== false;
  return <div title={manageStock === false ? "独立站未启用数量库存管理" : undefined}>
    <Text type={showQuantity && stockStatus === "instock" && stockQuantity === 0 ? "warning" : tone}>{showQuantity && stockStatus === "instock" ? `${stockQuantity} 件` : label}</Text>
    {showQuantity && stockStatus === "instock" && stockQuantity === 0 && <div><Text type="warning">库存状态冲突</Text></div>}
    {showQuantity && stockStatus !== "instock" && <div className="woo-products__muted">{stockQuantity} 件</div>}
    {!showQuantity && manageStock === true && <div><Text type="warning">数量未返回</Text></div>}
    {!showQuantity && manageStock == null && stockStatus === "instock" && <div className="woo-products__muted">数量未确认</div>}
  </div>;
}

export function WooDescriptionCell({ row }: { row: WooProductRow }) {
  // Key the state by product identity and sync timestamp so a recycled table cell cannot show another product.
  return <DescriptionContent key={`${row.platform ?? "woo"}:${row.storeId}:${row.id}:${row.lastSyncedAt}`} row={row} />;
}

function DescriptionContent({ row }: { row: WooProductRow }) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<WooDescription | null>(null);
  const [error, setError] = useState(false);
  const truncated = row.descriptionTruncated === true;
  useEffect(() => {
    if (!open || !truncated || detail) return;
    const controller = new AbortController();
    void fetchWooDescription(row.storeId, row.id, controller.signal, row.platform).then(value => {
      if (!controller.signal.aborted) setDetail(value);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [open, truncated, detail, row.platform, row.storeId, row.id]);
  const points = detail?.points ?? row.points ?? [];
  const count = row.pointCount ?? points.length;
  const short = detail?.shortDescription ?? row.shortDescription ?? "";
  const long = detail?.longDescription ?? row.longDescription ?? "";
  const hasLong = row.descriptionLength > 0;
  const hasContent = count > 0 || Boolean(short) || hasLong;
  const content = <div style={{ width: 420, maxWidth: "80vw", maxHeight: 380, overflow: "auto", overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>
    <Text strong>五点描述（识别 {count} 条）</Text>
    {points.length ? <ol style={{ paddingInlineStart: 22, margin: "4px 0 12px" }}>{points.map((point, index) => <li key={index}>{point}</li>)}</ol> : <div style={{ marginBottom: 12 }}><Text type="secondary">未识别到明确五点结构</Text></div>}
    <Text strong>短描述</Text><div style={{ margin: "4px 0 12px" }}>{short || "—"}</div>
    <Text strong>长描述</Text><div style={{ marginTop: 4 }}>{long || (hasLong ? "等待新版接口返回描述" : "—")}</div>
    {truncated && !detail && <div><Text type={error ? "warning" : "secondary"}>{error ? "完整描述读取失败，关闭后重新打开重试" : "正在读取完整描述…"}</Text></div>}
  </div>;
  const summary = <div>
    <div><Text type={count === 5 ? "success" : count ? "warning" : "secondary"}>{count ? `五点 ${count}/5` : "五点未识别"}</Text>{hasContent && <EyeOutlined style={{ marginLeft: 6, color: "#1677ff" }} />}</div>
    <div><Text type={hasLong ? "success" : "secondary"}>{hasLong ? "长描述已填写" : "长描述未填写"}</Text></div>
  </div>;
  return hasContent ? <Popover trigger={["hover", "focus"]} placement="right" content={content} open={open} onOpenChange={next => { if (next && !open) setError(false); setOpen(next); }}><span tabIndex={0} style={{ display: "block", cursor: "help" }} aria-label="查看完整商品描述">{summary}</span></Popover> : summary;
}
