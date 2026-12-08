import { useRef, useState } from "react";
import { Alert, Button, Input, Popover } from "antd";
import { EditOutlined } from "@ant-design/icons";
import { savePerformanceRemark } from "./newProductBusinessApi";
import type { Product } from "./newProductModel";

/** Per-cell draft state avoids rerendering the entire performance table on typing. */
export default function NewProductRemarkCell({product,scope="performance",disabled=false}: {product:Product;scope?:"performance"|"tracking";disabled?:boolean}) {
  const current = product.backend?.performanceRemark;
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [version, setVersion] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const busy = useRef(false);
  const identity = product.backend?.identity;
  const changeOpen = (next:boolean) => {
    if (busy.current || (next && (disabled || !identity || current===undefined))) return;
    if (next) { setDraft(current?.remark ?? ""); setVersion(current?.version ?? 0); setError(""); }
    setOpen(next);
  };
  const submit = async () => {
    if (busy.current || disabled || !identity || current===undefined || Array.from(draft).length > 500) return;
    busy.current = true;
    setSaving(true); setError("");
    try {
      await savePerformanceRemark(identity, draft.trim(), version, scope);
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "备注保存失败");
    } finally { busy.current = false; setSaving(false); }
  };
  return <Popover trigger="click" placement="topRight" open={open} onOpenChange={changeOpen}
    content={<div style={{width:300,display:"grid",gap:12}}>
      <strong>编辑备注</strong>
      <Input.TextArea aria-label="商品备注" value={draft} onChange={e=>setDraft(e.target.value)}
        placeholder="请输入商品备注，留空保存可清空" rows={4} maxLength={500} showCount disabled={saving} style={{resize:"none"}}/>
      {error && <Alert type="error" showIcon message={error}/>}
      <div style={{display:"flex",justifyContent:"flex-end",gap:8}}>
        <Button size="small" onClick={()=>changeOpen(false)} disabled={saving}>取消</Button>
        <Button size="small" type="primary" loading={saving} disabled={disabled || !identity || current===undefined || Array.from(draft).length > 500} onClick={()=>void submit()}>保存</Button>
      </div>
    </div>}>
    <Button type="link" size="small" disabled={disabled || !identity || current===undefined} aria-label={current?.remark?"编辑备注":"添加备注"}
      style={{display:"inline-flex",alignItems:"center",gap:5,paddingInline:0,maxWidth:"100%",fontSize:13}}>
      <span style={{minWidth:0,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap",color:current?.remark?"#475467":undefined}}>{current?.remark || "添加备注"}</span>
      <EditOutlined style={{color:"#1677ff",flexShrink:0}}/>
    </Button>
  </Popover>;
}
