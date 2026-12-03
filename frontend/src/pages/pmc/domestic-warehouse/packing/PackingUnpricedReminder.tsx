/** 「未设单价」每日提醒（Rocky 2026-11-05）：耗材维护人打开仓库打包页就看到，可关到当天，第二天再提醒，直到全部补价。
 * 系统还没有能发出去的通知渠道；上线后在「设置」里配飞书 / 钉钉，由那边按同一份清单（GET /materials/unpriced）推送。 */
import { Alert, Button } from "antd";
import dayjs from "dayjs";
import { useState } from "react";
import { useUnpricedMaterials } from "./packingMaterialsApi";

const storageKey = (scope: string) => `domestic-packing:unpriced-reminder:${scope}`;
const today = () => dayjs().format("YYYY-MM-DD");
const readDismissed = (scope: string) => { try { return window.localStorage.getItem(storageKey(scope)); } catch { return null; } };

export default function PackingUnpricedReminder({ scope, onOpen }: { scope: string; onOpen: () => void }) {
  const query = useUnpricedMaterials(scope);
  const [dismissed, setDismissed] = useState(() => readDismissed(scope));
  const items = query.data?.data.items ?? [];
  if (!items.length || dismissed === today()) return null;
  const oldest = Math.max(...items.map((i) => i.days_waiting));
  const orders = items.reduce((n, i) => n + i.orders, 0);
  const list = items.slice(0, 3).map((i) => `${i.kind === "carton" ? "纸箱" : "快递袋"} ${i.spec}${i.created_by_name ? `（${i.created_by_name}${i.created_from_order_pk ? ` · ${i.created_from_order_pk}` : ""}）` : ""}`).join("、");
  const close = () => { try { window.localStorage.setItem(storageKey(scope), today()); } catch { /* 本机存不了就只关这一次 */ } setDismissed(today()); };
  return <Alert type="warning" showIcon closable onClose={close} role="status"
    message={`有 ${items.length} 个耗材规格还没设单价${oldest > 0 ? `（最早的已等 ${oldest} 天）` : ""}${orders ? `，用到它们的 ${orders} 张单打包费暂时算不出` : ""}`}
    description={<>{list}{items.length > 3 ? ` 等 ${items.length} 个` : ""}。关掉后今天不再提醒，明天还会提醒，直到全部设好单价。</>}
    action={<Button size="small" type="primary" onClick={onOpen}>去设单价</Button>} />;
}
