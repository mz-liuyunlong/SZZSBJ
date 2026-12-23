/** 打印打包单（Rocky 2026-11-05，模板 v2）：所有状态同一版，一张单一页。
 * 上方信息和商品区由系统带出；装箱明细固定 5 行、全部由仓库手填；签字只写在纸上。
 * 点「打印」时先记一次打印（后端打印记录），再打开浏览器打印对话框；打开对话框就算一次。 */
import { Alert, Button, Space, Typography } from "antd";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { recordPrints, type PrintCount } from "./packingWarehouseApi";
import type { PackingWarehouseRow } from "./packingWarehouseTypes";
import "./PackingPrintSheet.css";


const defaultPackingNote = "单品贴 60×40 标签，有包装直接贴标，裸装需套快递袋后贴标。每个外箱需贴 SKU 标签。";
const dash = (value: string | number | null | undefined) => (value === null || value === undefined || value === "" ? "-" : String(value));
const customs = (value: boolean | null) => (value === true ? "报关" : value === false ? "不报关" : "未知");
const pad = (n: number) => String(n).padStart(2, "0");
const stamp = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
const Box = ({ size = "" }: { size?: "" | "w" | "s" }) => <span className={`pk-print__sq ${size ? `pk-print__sq--${size}` : ""}`} />;
const Check = () => <span className="pk-print__ck" />;
const Times = () => <span className="pk-print__x">×</span>;

export function PackingPrintPage({ row, printedAt, count }: { row: PackingWarehouseRow; printedAt: Date; count: number | null }) {
  const note = row.current_note?.text?.trim() || defaultPackingNote;
  return <section className="pk-print__page" aria-label={`打包单 ${row.pk}`}>
    <h1>打包单 {row.pk}</h1>
    <div className="pk-print__sub">惠州仓库 · 打印时间 {stamp(printedAt)} · 第 {count ?? "-"} 次打印</div>
    <div className="pk-print__meta">
      <div><b>审批日期：</b>{dash(row.approved_date)}</div>
      <div><b>店铺：</b>{row.store_name ? `${row.store_name}${row.store_id ? `（${row.store_id}）` : ""}` : dash(row.store_id)}</div>
      <div><b>打包状态：</b>{row.status === "packed" ? "已打包" : "待打包"}</div>
      <div><b>入库单：</b>{dash(row.inbound_order_sn)}</div>
      <div><b>采购单：</b>{row.purchase_order_sns.length ? row.purchase_order_sns.join("、") : "-"}</div>
      <div><b>草稿号：</b>{row.draft_nos?.length ? row.draft_nos.join("、") : "-"}</div>
      <div><b>到仓日期：</b>{dash(row.arrival_date)}</div>
      <div><b>是否报关：</b>{customs(row.customs_value)}</div>
      <div><b>审批数量：</b>{row.approved_quantity} 件</div>
    </div>
    <div className="pk-print__remark"><b>备注：</b><span>{note}</span></div>
    <div className="pk-print__box">
      <div className="pk-print__cap">商品与产品标签</div>
      <table>
        <thead><tr><th>图片</th><th>品名 / SKU</th><th>ItemID / MSKU</th><th>审批数量</th><th>产品标签条码号（GTIN）</th><th>产品标签粘贴处</th></tr></thead>
        <tbody><tr>
          <td><div className="pk-print__img">{row.product_image_url ? <img src={row.product_image_url} alt={`${row.sku} 产品图`} /> : null}</div></td>
          <td>{dash(row.product_name)}<br />{row.sku}</td>
          <td>{dash(row.item_id)}<br />{dash(row.msku)}</td>
          <td>{row.approved_quantity}</td>
          <td>
            <div className="pk-print__gtin">{row.gtin ?? "-"}</div>
            {!row.gtin && <div className="pk-print__warn">缺 GTIN</div>}
            <div className="pk-print__line"><Check />标签与条码号一致</div>
            <div className="pk-print__line">条码审核员：<span className="pk-print__signline pk-print__signline--short" /></div>
          </td>
          <td><div className="pk-print__label">产品标签粘贴处</div></td>
        </tr></tbody>
      </table>
    </div>
    <div className="pk-print__box">
      <div className="pk-print__cap">装箱明细（仓库手填，尾箱单独一行）</div>
      <table className="pk-print__pack">
        <thead><tr><th>行</th><th>包装</th><th>长 × 宽 × 高（cm）</th><th>箱数</th><th>每箱件数</th><th>单箱毛重（kg）</th><th>快递袋规格</th><th>快递袋数量（个）</th></tr></thead>
        <tbody>
          {[1, 2, 3, 4, 5].map((n) => <tr key={n}>
            <td>{n}</td><td><Check />原箱 <Check />换箱</td><td><Box /><Times /><Box /><Times /><Box /></td>
            <td><Box size="s" /></td><td><Box size="s" /></td><td><Box size="w" /></td><td><Check />不用 <Box /><Times /><Box /></td><td><Box size="s" /></td>
          </tr>)}
          <tr className="pk-print__tot"><td colSpan={3}>合计</td><td><Box size="s" /> 箱</td><td><Box size="s" /> 件</td><td><Box size="w" /> kg</td><td /><td><Box size="s" /> 个</td></tr>
        </tbody>
      </table>
    </div>
    <div className="pk-print__sign">
      <div>拉货员：<span className="pk-print__signline" /></div>
      <div>复查员：<span className="pk-print__signline" />{"\u3000"}日期：<span className="pk-print__signline pk-print__signline--short" /></div>
    </div>
    <div className="pk-print__foot"><span>系统打包单 {row.pk} · 版本 {row.version}</span><span>第 1 / 1 页</span></div>
  </section>;
}

interface Props { rows: PackingWarehouseRow[]; onClose: () => void; onPrinted: (counts: PrintCount[]) => void }

/** Full-screen preview; only this layer is printed (see PackingPrintSheet.css). */
export default function PackingPrintSheet({ rows, onClose, onPrinted }: Props) {
  const [counts, setCounts] = useState<Record<string, number | null>>(() => Object.fromEntries(rows.map((r) => [r.id, (r.print_count ?? 0) + 1])));
  const [printedAt, setPrintedAt] = useState(() => new Date());
  const [busy, setBusy] = useState(false);
  const [warning, setWarning] = useState<string>();
  const [printRequested, setPrintRequested] = useState(0);
  useEffect(() => { document.body.classList.add("pk-print-open"); return () => document.body.classList.remove("pk-print-open"); }, []);
  useEffect(() => { if (printRequested) window.print(); }, [printRequested]);
  const print = async () => {
    setBusy(true); setWarning(undefined); setPrintedAt(new Date());
    try {
      const result = (await recordPrints(rows.map((r) => r.id))).data;
      setCounts(Object.fromEntries(result.items.map((i) => [i.order_id, i.print_count])));
      onPrinted(result.items);
    } catch {
      // 打印不该被卡住：次数没记上时照样打印，次数印成「-」。
      setCounts(Object.fromEntries(rows.map((r) => [r.id, null])));
      setWarning("打印次数没有记上（可能是网络或登录问题），本次照样可以打印，纸上的次数会印成「-」。");
    } finally { setBusy(false); setPrintRequested((n) => n + 1); }
  };
  return createPortal(<div className="pk-print-root" role="dialog" aria-label="打印打包单">
    <div className="pk-print__bar">
      <Space wrap>
        <Typography.Text strong>打印打包单（{rows.length} 张）</Typography.Text>
        <Typography.Text type="secondary">点「打印」会记一次打印次数，打开打印对话框就算一次；每张单单独一页。</Typography.Text>
        <Button type="primary" loading={busy} onClick={() => void print()}>打印</Button>
        <Button onClick={onClose} disabled={busy}>关闭</Button>
      </Space>
      {warning && <Alert type="warning" showIcon message={warning} />}
    </div>
    {rows.map((row) => <PackingPrintPage key={row.id} row={row} printedAt={printedAt} count={counts[row.id] ?? null} />)}
  </div>, document.body);
}
