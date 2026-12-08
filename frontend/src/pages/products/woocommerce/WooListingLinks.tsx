import { Button, Popover, Tooltip } from "antd";
import { GlobalOutlined } from "@ant-design/icons";
import type { LinkedWoo } from "./useWooListingLinks";

function safeLink(url: string | null): string | undefined {
  if (!url) return undefined;
  try { const u = new URL(url); if (["https:","http:"].includes(u.protocol) && !u.username && !u.password) return u.href; } catch { /* Do not link an invalid URL. */ }
  return undefined;
}
export function WooListingLinkBadge({links, compact = false}: {links: LinkedWoo[] | undefined; compact?: boolean}) {
  if (!links?.length) return compact ? (
    <Tooltip title={links ? "未查到已确认的独立站商品关联（不代表未上架）" : "关联状态尚未确认"}>
      <span style={{ color: "#8c8c8c", fontSize: 12 }}>{links ? "未关联" : "—"}</span>
    </Tooltip>
  ) : null;
  return <Popover trigger={compact ? "click" : "hover"} title="已关联独立站商品" content={<div style={{maxWidth:340}}>{links.map((r,i)=>{
    const href=safeLink(r.url);
    return <div key={`${r.woo_product_id}:${r.store_name}:${i}`} style={{marginBottom:4}}>
      <div>{href ? <a href={href} target="_blank" rel="noopener noreferrer">{r.store_name} · {r.woo_product_id}</a> : <span>{r.store_name} · {r.woo_product_id}</span>}</div>
      <div>{r.price!==null && r.currency ? `${r.currency} ${r.price}` : "价格未知"} · {r.publish_status==="publish"?"已发布":r.publish_status??"状态未知"} · {r.stock_status==="instock"?"有货":r.stock_status??"库存未知"}</div>
      <div style={{color:"#888",fontSize:12}}>最近同步 {r.last_synced_at.slice(0,10)}</div>
    </div>;
  })}</div>}>{compact ? (
    <Button type="text" size="small" aria-label={`查看 ${links.length} 个关联独立站商品`}
      icon={<GlobalOutlined />} style={{ color: "#1677ff", paddingInline: 6, background: "#edf5ff", borderRadius: 6 }}>
      {links.length}
    </Button>
  ) : <span style={{color:"#1677ff",cursor:"help",fontSize:12}}>独立站 {links.length}</span>}</Popover>;
}
