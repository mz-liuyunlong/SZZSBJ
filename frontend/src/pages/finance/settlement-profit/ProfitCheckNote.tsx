import { useQuery } from "@tanstack/react-query";
import { Button, Modal, Segmented } from "antd";
import { useState } from "react";
import { backendRequest } from "@/api/backendApi";
import { hasPermission } from "@/shared/permissions/mockAccess";
import { ROOT_KEY as ordersKey, type ApiPeriod } from "../order-review/orderReviewApi";
import { ROOT_KEY as wfsKey } from "../wfs-fees/wfsFeesApi";
import type { Period } from "../wfs-fees/PeriodBoard";
import { isReadDenied, monthOf, useReconcile, type ApiStoreOption } from "./settlementProfitApi";
import { adCheck, adText, countText, expectedPeriods, keyOf, orderCounts, usd, wfsCounts, type Expected } from "./profitChecks";

const sources = {
  order: ["订单", "page:finance:order-review:view", "/finance/order-review"],
  wfs: ["WFS", "page:finance:wfs-fees:view", "/finance/wfs-fees"],
  ads: ["站外广告 ADS", "page:ads:billing:view", "/ads/sem/ads-billing"],
  sem: ["站内 SEM", "page:ads:sem-billing:view", "/ads/sem/billing"],
} as const;
type Source = keyof typeof sources;
const keys = Object.keys(sources) as Source[];

async function loadWfs(month: string, stores: string[]) {
  const params = new URLSearchParams({ month, page_size: "100" });
  stores.forEach(id => params.append("store_id", id));
  const rows: Period[] = [];
  for (let page = 1; ; page++) {
    params.set("page", String(page));
    const { data } = await backendRequest<{ items: Period[]; total: number }>(
      "/api/finance/wfs-fees/periods/reconciliation?" + params,
    );
    rows.push(...data.items);
    if (rows.length >= data.total) return rows;
    if (!data.items.length || !Number.isInteger(data.total)) throw new Error("账期列表不完整");
  }
}

type Props = {
  month: string; stores: string[]; period: string; options: ApiStoreOption[];
  permissions?: readonly string[]; userId?: number;
};

export default function ProfitCheckNote({ month, stores, period, options, permissions, userId }: Props) {
  const [detail, setDetail] = useState<Source | null>(null);
  const expected = expectedPeriods(options, stores, period);
  const allowed = (s: Source) => hasPermission(permissions, sources[s][1])
    && (s !== "wfs" || hasPermission(permissions, "field:finance:wfs-fees:amount"));
  const scope = stores.join(",");
  const orders = useQuery({
    queryKey: [...ordersKey, "profit", userId, scope], enabled: allowed("order") && !!expected.length, retry: false,
    queryFn: async () => (await backendRequest<{ items: ApiPeriod[] }>(
      "/api/finance/order-review/periods" + (scope ? "?store_ids=" + encodeURIComponent(scope) : ""),
    )).data.items,
  });
  const wfs = useQuery({
    queryKey: [...wfsKey, "profit", userId, month, scope], enabled: allowed("wfs") && !!expected.length, retry: false,
    queryFn: () => loadWfs(monthOf(month), stores),
  });
  const ads = useReconcile({ bill_month: month, store_id: scope || undefined },
    (allowed("ads") || allowed("sem")) && !!expected.length, userId);
  const byOrder = new Map(orders.data?.filter(r => !r.bill_month || r.bill_month.startsWith(month))
    .map(r => [keyOf(r.store_id, r.period_key), r]));
  const byWfs = new Map(wfs.data?.map(r => [keyOf(r.store_id, r.report_key ?? ""), r]));
  const byAd = new Map(ads.data?.map(r => [keyOf(r.store_id, r.period_key), r]));
  function status(s: Source, rows: Expected[], detailed = false) {
    if (!allowed(s)) return "无权限";
    if (!rows.length) return "暂无账期";
    const query = s === "order" ? orders : s === "wfs" ? wfs : ads;
    if (query.isError) return isReadDenied(query.error) ? "无权限" : "读取失败";
    if (query.isPending) return "加载中";
    const ids = rows.map(r => keyOf(r.store, r.key));
    if (s === "order") return countText(ids.map(id => orderCounts(byOrder.get(id))), "行");
    if (s === "wfs") return countText(ids.map(id => wfsCounts(byWfs.get(id))), "期");
    const results = ids.map(id => adCheck(byAd.get(id), s === "sem"));
    const one = results[0];
    return rows.length === 1 && one && detailed
      ? "账单 " + usd(one.charge) + " · 花费 " + usd(one.spend) + " · 差额 " + usd(one.difference)
      : adText(results);
  }
  const available = keys.filter(allowed);
  const active = detail && allowed(detail) ? detail : null;
  return (
    <section className="sp-checks" aria-label="数据核对情况">
      <strong>数据核对情况</strong>
      {keys.map(s => {
        const result = status(s, expected);
        const difference = (s === "ads" || s === "sem") && result.startsWith("差异");
        return <Button type="text" key={s} disabled={!allowed(s)} danger={difference} onClick={() => setDetail(s)}>
          {sources[s][0]} {result}
        </Button>;
      })}
      <span>公司分摊费用 未启用</span>
      <Button type="link" disabled={!available.length} onClick={() => setDetail(available[0])}>查看明细</Button>
      <Modal title={"数据核对情况 · " + monthOf(month)} width={820} open={!!active} footer={null} onCancel={() => setDetail(null)}>
        {active && <>
          <Segmented value={active} options={available.map(s => ({ value: s, label: sources[s][0] }))} onChange={setDetail} />
          <p>按所选店铺和账期核对，不受商品搜索影响。仅展示来源状态。</p>
          {(active === "ads" || active === "sem") && <p>按结算快照比较账单扣款与投放花费，汇总差异取各期差额绝对值之和。发票请到来源页核实。</p>}
          {!expected.length ? "暂无账期" : <div className="sp-check-list"><table>
            <thead><tr><th>店铺</th><th>账期</th><th>核对结果</th><th>来源</th></tr></thead>
            <tbody>{expected.map(r => <tr key={keyOf(r.store, r.key)}>
              <td>{r.name}</td><td>{r.label}</td><td>{status(active, [r], true)}</td>
              <td><a href={"#" + sources[active][2] + (active === "wfs"
                ? "?" + new URLSearchParams({ view: "lines", store: r.store, key: r.key }) : "")}
                onClick={() => setDetail(null)}>查看{sources[active][0]} ↗</a></td>
            </tr>)}</tbody>
          </table></div>}
        </>}
      </Modal>
    </section>
  );
}
