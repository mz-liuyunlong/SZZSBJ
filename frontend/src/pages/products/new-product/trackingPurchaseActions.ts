import type { Product } from "./newProductModel";

export type TrackingEntry = "review" | "purchase" | "viewPurchase";
type PurchaseEntry = { mode: "purchase" | "viewPurchase"; label: string };

// Prefer the pending request, even if an older replenishment has finished.
// The original first-purchase fields and independent replenishment stay separate.
export function pendingTrackingPurchase(product: Product) {
  const backend = product.backend;
  if (!backend) return null;
  const latest = backend.trackingReplenishment;
  if (latest?.status === "submitted") return {
    id: latest.id, kind: "后续补货", quantity: latest.requested_qty,
  };
  if (backend.purchaseStatus === "submitted") return {
    id: backend.purchaseId ?? null, kind: "新品首采", quantity: product.requestQty,
  };
  return null;
}

export function trackingPurchaseEntry(product: Product): PurchaseEntry | null {
  if (!product.backend) return null;
  if (pendingTrackingPurchase(product)) return { mode: "viewPurchase", label: "查看采购" };
  if (product.backend.trackingArchive?.archived || product.tracking !== "打品成功") return null;
  return { mode: "purchase", label: product.backend.trackingReplenishment?.status === "rejected"
    ? "重新申请" : "申请采购" };
}

export function trackingMarginText(product: Product): string {
  return (product.backend && !product.backend.available.margin) || product.margin === null || !Number.isFinite(product.margin)
    ? "—" : `${product.margin.toFixed(2)}%`;
}
