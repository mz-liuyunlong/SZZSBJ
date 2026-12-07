/** WFS 店铺设置（Rocky 2026-12-08）：建 WFS 货件时自动带出的默认值，按店铺保存。 */
import { BackendRequestError, backendRequest } from "@/api/backendApi";

export const storeSettingsPrefix = "/api/pmc/wfs/store-settings";
/** 「全部店铺通用」那一行的 store_id。 */
export const COMMON_STORE = "*";

export type Transport = "LTL" | "SMALL_PARCEL" | "FTL";
export type CarrierOpt = "own" | "wm";
export interface ReturnAddress { address_line1: string; city: string; state_code: string; postal_code: string; country_code: "US" }
export interface DefaultValues {
  transport: Transport; ship_date_offset: number; pallet_boxes: number; mixed_boxes: number;
  carrier_opt: CarrierOpt; its: boolean; return_address: ReturnAddress | null;
}
export interface StoreDefaultsRow extends DefaultValues {
  store_id: string; store_name: string | null; source_account_ref: string;
  /** store = 本店铺单独设置；common = 沿用（或就是）全部店铺通用；default = 系统默认值 */
  level: "store" | "common" | "default"; updated_by: string | null; updated_by_name: string | null; updated_at: string | null;
}
export interface StoreDefaultsList { common: StoreDefaultsRow[]; items: StoreDefaultsRow[]; can_manage: boolean }
export interface StoreDefaultsBody extends DefaultValues { reason?: string; source_account_ref?: string }

export const listStoreSettings = (signal?: AbortSignal) => backendRequest<StoreDefaultsList>(storeSettingsPrefix, { signal });
export const saveStoreSettings = (storeId: string, body: StoreDefaultsBody) =>
  backendRequest<StoreDefaultsRow>(`${storeSettingsPrefix}/${encodeURIComponent(storeId)}`, { method: "PUT", body: JSON.stringify(body) });

export const transportOptions: { value: Transport; label: string }[] = [
  { value: "LTL", label: "LTL 零担" },
  { value: "SMALL_PARCEL", label: "小包裹" },
  { value: "FTL", label: "FTL 整车" },
];
export const carrierOptions: { value: CarrierOpt; label: string }[] = [
  { value: "own", label: "自有承运人" },
  { value: "wm", label: "Walmart 合作承运人" },
];

export const isCommon = (r: StoreDefaultsRow) => r.store_id === COMMON_STORE;
/** 来源列：通用行看自己有没有保存；店铺行看是本店铺单独设置还是沿用通用。 */
export const sourceLabel = (r: StoreDefaultsRow): { text: string; color?: string } => {
  if (isCommon(r)) return r.level === "default" ? { text: "系统默认" } : { text: "已设置", color: "blue" };
  if (r.level === "store") return { text: "本店铺", color: "blue" };
  return r.level === "default" ? { text: "沿用通用（系统默认）" } : { text: "沿用通用" };
};

export function storeSettingsError(error: unknown): string {
  if (error instanceof BackendRequestError) {
    if (error.status === 403) return "没有权限，或这家店铺不在你的数据范围内（查看和修改分开授权）";
    if (error.status === 409) return "刚被别人改过，或能看到多个来源账号时要指明「全部店铺通用」属于哪一个；请刷新后再改";
    if (error.status === 422) return "请检查填写的内容（州代码两位大写字母、邮编 5 位）";
  }
  return "加载或保存失败，请重试";
}
