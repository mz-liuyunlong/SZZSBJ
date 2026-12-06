/** 耗材清单（纸箱 / 快递袋 / 打包单价）. Everyone on the page reads it; writes need 维护耗材清单. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { backendRequest } from "@/api/backendApi";
import { warehousePrefix } from "./packingWarehouseApi";
import type { BoxInput } from "./packingWarehouseTypes";

export type MaterialKind = "carton" | "bag";
export interface MaterialPrice { unit_price: string; effective_from: string; reason: string | null; created_by: string; created_at: string }
export interface PackingMaterial {
  id: string; kind: MaterialKind; spec: string; length_cm: string; width_cm: string; height_cm: string | null; color: string | null;
  is_active: boolean; sort_no: number; current_price: string | null; current_effective_from: string | null; prices: MaterialPrice[]; updated_by: string; updated_at: string;
  /** 来源（迁移 0110）：catalog = 正式录入，warehouse_custom = 仓库现场新增；price_missing = 还没设过单价 */
  source?: "catalog" | "warehouse_custom"; created_by?: string; created_by_name?: string; created_at?: string | null; created_from_order_pk?: string | null; price_missing?: boolean;
}
export interface LaborRate { month: string; unit_price: string; reason: string | null; created_by: string; created_at: string }
export interface PackingMaterials {
  materials: PackingMaterial[]; labor_rates: LaborRate[];
  labor_current: { month: string; unit_price: string | null; rate_month: string | null; estimated: boolean }; can_manage: boolean;
  can_create_custom?: boolean; affected_orders?: number | null; newly_priced_orders?: number | null;
}
export interface CustomMaterialBody { kind: MaterialKind; length_cm: number; width_cm: number; height_cm?: number | null; color?: string | null; order_id: string; unit_price?: number | null }
export interface MaterialCreateBody { kind: MaterialKind; length_cm: number; width_cm: number; height_cm?: number | null; color?: string | null; unit_price: number; effective_from: string; reason?: string | null }
export interface PriceBody { unit_price: number; effective_from: string; reason?: string | null }
export interface LaborBody { month: string; unit_price: number; reason?: string | null }

const base = `${warehousePrefix}`;
const post = <T,>(path: string, body: unknown) => backendRequest<T>(`${base}${path}`, { method: "POST", body: JSON.stringify(body) });
export const getPackingMaterials = (signal?: AbortSignal) => backendRequest<PackingMaterials>(`${base}/materials`, { signal });
export type MaterialWrite =
  | { kind: "create"; body: MaterialCreateBody }
  | { kind: "price"; id: string; body: PriceBody }
  | { kind: "active"; id: string; active: boolean }
  | { kind: "labor"; body: LaborBody };
export function writePackingMaterials(write: MaterialWrite) {
  if (write.kind === "create") return post<PackingMaterials>("/materials", write.body);
  if (write.kind === "price") return post<PackingMaterials>(`/materials/${encodeURIComponent(write.id)}/prices`, write.body);
  if (write.kind === "active") return post<PackingMaterials>(`/materials/${encodeURIComponent(write.id)}/active`, { is_active: write.active });
  return post<PackingMaterials>("/labor-rates", write.body);
}

/** 填写装箱时新增自定义规格（单价选填）；已有同规格就返回那一条。 */
export const createCustomMaterial = (body: CustomMaterialBody) =>
  backendRequest<{ material_id: string; created: boolean; materials: PackingMaterials }>(`${base}/materials/custom`, { method: "POST", body: JSON.stringify(body) });

/** 「未设单价」提醒清单（只有耗材维护人能拿到内容）；上线后飞书 / 钉钉推送用同一个接口的数据。 */
export interface UnpricedMaterial { id: string; kind: MaterialKind; spec: string; source: string; created_by_name: string | null; created_at: string; created_from_order_pk: string | null; days_waiting: number; orders: number }
export const getUnpricedMaterials = (signal?: AbortSignal) => backendRequest<{ items: UnpricedMaterial[]; total: number }>(`${base}/materials/unpriced`, { signal });
export const useUnpricedMaterials = (scope: string) => useQuery({ queryKey: ["domestic-packing-materials", scope, "unpriced"], queryFn: ({ signal }) => getUnpricedMaterials(signal), staleTime: 60000 });

export function usePackingMaterials(scope: string, enabled = true) {
  const client = useQueryClient(); const key = ["domestic-packing-materials", scope];
  const query = useQuery({ queryKey: key, queryFn: ({ signal }) => getPackingMaterials(signal), enabled, staleTime: 60000 });
  const write = useMutation({
    mutationFn: writePackingMaterials,
    onSuccess: async (data) => {
      client.setQueryData(key, data);
      void client.invalidateQueries({ queryKey: [...key, "unpriced"] });
      // Fees are computed on read; refresh the warehouse list so 打包费 follows the new prices.
      await client.invalidateQueries({ queryKey: ["domestic-packing-warehouse", scope] });
    },
  });
  const custom = useMutation({
    mutationFn: createCustomMaterial,
    onSuccess: (data) => { client.setQueryData(key, { ...data, data: data.data.materials }); void client.invalidateQueries({ queryKey: [...key, "unpriced"] }); },
  });
  return { query, write, custom };
}

const reasons: Record<string, string> = {
  MATERIAL_SPEC_EXISTS: "同一规格已在清单里（快递袋长宽不分前后）",
  MATERIAL_DISABLED: "这个耗材已停用，请换一个或先启用",
  MATERIAL_NOT_FOUND: "所选耗材不存在，请刷新耗材清单",
  CARTON_DIMENSIONS_CHANGED: "换箱的尺寸取自纸箱清单，不能手改",
  LEGACY_BOXES: "上线前装箱的单不计打包费",
  LEGACY_BOXES_LOCKED: "上线前已装箱完成的单不能再改装箱",
  MATERIAL_PRICE_MISSING: "所选耗材在计价日还没有单价",
  LABOR_RATE_MISSING: "还没有维护打包单价",
};
export const materialReason = (reason: string) => reasons[reason] ?? reason;

/** 54×40×35 纸箱 / 25×35 快递袋（灰黑色）; spec text comes from the backend. */
export const materialLabel = (m: PackingMaterial) => `${m.spec}${m.color ? ` ${m.color}` : ""}${m.source === "warehouse_custom" ? "（仓库新增）" : ""}${m.is_active ? "" : "（已停用）"}`;
/** 「正式录入 · 张三 · 2026-11-05」/「仓库新增 · 李四 · PKxxxx · 2026-11-05」 */
export const materialSource = (m: PackingMaterial) => [m.source === "warehouse_custom" ? "仓库新增" : "正式录入", m.created_by_name || m.created_by, m.created_from_order_pk, m.created_at?.slice(0, 10)].filter(Boolean).join(" · ");
export const yuan = (value: string | number | null | undefined, digits = 2) =>
  value === null || value === undefined || value === "" ? "—" : `¥${Number(value).toFixed(digits)}`;

/** 一件一个袋（Rocky 2026-11-04）: with a bag picked, bags per box = units per box; no bag = 0. */
export const bagsPerBox = (line: Pick<BoxInput, "bag_material_id" | "units_per_box"> | undefined) =>
  line?.bag_material_id ? Number(line.units_per_box ?? 0) : 0;

/** Estimate shown while typing: Σ (换箱 ? 纸箱价 × 箱数 : 0) + 袋价 × 每箱件数 × 箱数, at today's prices. */
export function estimateMaterialFee(lines: BoxInput[] | undefined, byId: Map<string, PackingMaterial>): number | null {
  let total = 0;
  for (const line of lines ?? []) {
    const boxes = Number(line.boxes ?? 0);
    if (line.packaging_mode === "replaced" && line.carton_material_id) {
      const price = byId.get(line.carton_material_id)?.current_price; if (price == null) return null;
      total += Number(price) * boxes;
    }
    if (line.bag_material_id && bagsPerBox(line) > 0) {
      const price = byId.get(line.bag_material_id)?.current_price; if (price == null) return null;
      total += Number(price) * bagsPerBox(line) * boxes;
    }
  }
  return total;
}
