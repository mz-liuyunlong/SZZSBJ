import { useRef, useState } from "react";
import { Button, Input, Typography } from "antd";
import { CheckOutlined, CloseOutlined, EditOutlined } from "@ant-design/icons";
import { BackendRequestError } from "@/api/backendApi";
import { updateShopifyPrice, updateWooProductPrice } from "./wooCommerceProductsApi";
import type { WooProductRow } from "./wooCommerceProductTypes";

const { Text } = Typography;
const messages: Record<string, string> = {
  WOO_PRICE_CHANGED_REFRESH: "价格已变化，请先刷新数据",
  WOO_PRICE_PROMOTION_REVIEW: "存在促销价，请先核对促销设置",
  WOO_PRICE_PRODUCT_TYPE_UNSUPPORTED: "非普通商品，暂不支持修改",
  WOO_SYNC_ALREADY_RUNNING: "店铺正在同步，请稍后重试",
  WOO_PRICE_DB_NOT_WRITABLE: "当前数据库不可写，未修改独立站价格",
  WOO_ENCRYPTION_KEY_UNAVAILABLE: "当前后端加密密钥不可用，未修改独立站价格",
  WOO_CREDENTIAL_UNAVAILABLE: "店铺密钥无法解密，未修改独立站价格",
  WOO_PRICE_WRITE_UNVERIFIED: "写入结果待核验，请先刷新确认实际价格后再提交",
  WOO_PRICE_CURRENCY_CHANGED: "独立站币种已变化，请先同步",
  SHOPIFY_PRICE_CHANGED_REFRESH: "线上价格或商品信息已变化，请先同步 Shopify 商品",
  SHOPIFY_BUSY: "Shopify 正在同步、上架或改价，请稍后再试",
  SHOPIFY_PRICE_UNVERIFIED: "改价结果待核验，请先同步 Shopify 商品再确认",
  SHOPIFY_PRICE_REJECTED: "Shopify 拒绝改价，请核对商品设置",
  SHOPIFY_DISABLED: "请先核对店铺启用状态和同步结果",
  FORBIDDEN: "没有修改价格的权限",
};
const format = (v: string) => Number.isFinite(Number(v)) && v !== "" ? Number(v).toFixed(2) : "—";

export default function WooPriceEditCell({ row, onSaved }: { row: WooProductRow; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(row.price);
  const [current, setCurrent] = useState(row.price);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // PRICE_EDIT_REQUEST_ONLY_LOCK_V5
  const sending = useRef(false);
  const valid = /^[0-9]{1,12}(?:\.[0-9]{1,2})?$/.test(draft) && Number(draft) > 0;
  const canEdit = row.canEditPrice === true && row.currency === "USD" && current !== "" && row.status !== "missing" && row.status !== "trash";
  const save = async () => {
    if (!canEdit || !valid || sending.current || !row.currency) return;
    if (Number(draft) === Number(current)) { setEditing(false); return; }
    sending.current = true; setBusy(true); setError("");
    try {
      const result = row.platform === "shopify"
        ? await updateShopifyPrice(row, draft, current)
        : await updateWooProductPrice(row.storeId, row.id, draft, current, row.currency);
      setCurrent(result.price); setEditing(false); onSaved();
    } catch (e) {
      const code = e instanceof BackendRequestError ? e.code ?? "" : "";
      const definitelyNotWritten = ["WOO_PRICE_DB_NOT_WRITABLE", "WOO_ENCRYPTION_KEY_UNAVAILABLE", "WOO_CREDENTIAL_UNAVAILABLE"].includes(code);
      const unknown = !(e instanceof BackendRequestError) || e.status === 0 || (e.status >= 500 && !definitelyNotWritten);
      setError(messages[code] ?? (unknown ? "写入结果待核验，请先刷新确认实际价格后再提交" : `修改失败：${code || "请求错误"}`));
    } finally { sending.current = false; setBusy(false); }
  };
  return <div onClick={e => e.stopPropagation()}>
    {editing && canEdit ? <div style={{ display: "flex", alignItems: "center", gap: 4, width: "100%", maxWidth: 160, marginLeft: "auto" }}>
      <Input autoFocus onFocus={event => event.target.select()} size="small" inputMode="decimal" aria-label="新独立站售价" value={draft} disabled={busy} onChange={e => setDraft(e.target.value)} onPressEnter={() => void save()} style={{ minWidth: 88, width: 0, flex: "1 1 0", textAlign: "right", fontVariantNumeric: "tabular-nums" }} />
      <Button type="primary" size="small" style={{ width: 24, minWidth: 24, padding: 0, flex: "0 0 24px" }} aria-label="保存价格" icon={<CheckOutlined />} loading={busy} disabled={busy || !valid} onClick={() => void save()} />
      <Button type="text" size="small" style={{ width: 24, minWidth: 24, padding: 0, flex: "0 0 24px" }} aria-label="取消价格修改" icon={<CloseOutlined />} disabled={busy} onClick={() => { setEditing(false); setError(""); }} />
    </div> : <div style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 3, whiteSpace: "nowrap" }}>
      <Text strong>{current && row.currency ? `${row.currency} ${format(current)}` : "—"}</Text>
      {canEdit && <Button type="link" size="small" aria-label="修改价格" title="修改当前独立站商品价格" icon={<EditOutlined />} disabled={busy} onClick={() => { setDraft(Number(current) === Number(format(current)) ? format(current) : current); setError(""); setEditing(true); }} />}
    </div>}
    {!editing && row.regularPrice && row.regularPrice !== current && <div><Text delete type="secondary">{format(row.regularPrice)}</Text></div>}
    {error && <Text type="danger" style={{ fontSize: 12 }}>{error}</Text>}
  </div>;
}
