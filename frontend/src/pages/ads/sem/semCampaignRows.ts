import type { ApiCampaignRow, ApiMetrics } from "./semApi";

/** 表格一行：广告活动是父行，展开后每个商品一行（antd 树形表格，children 自动展开）。 */
export interface CampaignTableRow {
  key: string;
  kind: "campaign" | "item";
  period: string;
  storeName: string;
  campaignId: string;
  campaignName: string | null;
  itemId: string | null;
  sku: string | null;
  localSku: string | null;
  productName: string | null;
  owner: string | null;
  itemCount: number;
  metrics: ApiMetrics;
  children?: CampaignTableRow[];
}

export function toCampaignRows(rows: ApiCampaignRow[]): CampaignTableRow[] {
  return rows.map((row) => {
    const key = `${row.period}|${row.store_id}|${row.campaign_id}`;
    const storeName = row.store_name ?? row.store_id;
    const children: CampaignTableRow[] = row.items.map((item) => ({
      key: `${key}|${item.item_id}`,
      kind: "item",
      period: row.period,
      storeName,
      campaignId: row.campaign_id,
      campaignName: row.campaign_name,
      itemId: item.item_id,
      sku: item.sku,
      localSku: item.local_sku,
      productName: item.product_name,
      owner: item.owner,
      itemCount: 0,
      metrics: item.metrics,
    }));
    return {
      key,
      kind: "campaign",
      period: row.period,
      storeName,
      campaignId: row.campaign_id,
      campaignName: row.campaign_name,
      itemId: null,
      sku: null,
      localSku: null,
      productName: null,
      owner: null,
      itemCount: row.items.length,
      metrics: row.metrics,
      // 没有商品的活动不给 children，免得出现空的展开按钮
      ...(children.length ? { children } : {}),
    };
  });
}
