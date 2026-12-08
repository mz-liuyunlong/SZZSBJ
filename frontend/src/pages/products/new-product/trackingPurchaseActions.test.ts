import { describe, expect, it } from "vitest";
import type { Product } from "./newProductModel";
import { pendingTrackingPurchase, trackingMarginText, trackingPurchaseEntry } from "./trackingPurchaseActions";
import page from "./NewProductPages.tsx?raw";
import report from "./NewProductTrackingReport.tsx?raw";

const product = (tracking: string, status?: string, firstStatus?: string) => ({
  tracking, requestQty: 10, margin: 5.502574236568956,
  backend: {available: {margin: true}, purchaseStatus: firstStatus, purchaseId: "first",
    trackingReplenishment: status ? {id: "replenishment", status, requested_qty: 20, approved_qty: null} : null},
}) as unknown as Product;

describe("independent tracking operations", () => {
  it.each(["未判定", "等待开售", "继续观察", "需要优化", "打品失败"])("does not offer purchase on %s", result => {
    expect(trackingPurchaseEntry(product(result))).toBeNull();
  });
  it("offers a new purchase for locked success", () => {
    expect(trackingPurchaseEntry(product("打品成功"))).toEqual({mode:"purchase",label:"申请采购"});
    expect(trackingPurchaseEntry(product("打品成功", "approved"))?.mode).toBe("purchase");
    expect(trackingPurchaseEntry(product("打品成功", "rejected"))?.label).toBe("重新申请");
  });
  it("shows pending replenishment or initial request instead of another submit", () => {
    expect(trackingPurchaseEntry(product("打品成功", "submitted"))?.mode).toBe("viewPurchase");
    expect(pendingTrackingPurchase(product("打品成功", "submitted"))?.quantity).toBe(20);
    expect(pendingTrackingPurchase(product("打品成功", "approved", "submitted"))?.id).toBe("first");
    expect(trackingPurchaseEntry(product("打品成功", "rejected", "submitted"))?.mode).toBe("viewPurchase");
  });
  it("preserves existing pending purchases after rejudgment and blocks new purchases for archived rows", () => {
    expect(trackingPurchaseEntry(product("打品失败", "submitted"))?.mode).toBe("viewPurchase");
    const p=product("打品成功");
    expect(trackingPurchaseEntry({...p,backend:{...p.backend!,trackingArchive:{archived:true,version:1}}})).toBeNull();
  });
  it("does not offer mock purchase", () => {
    expect(trackingPurchaseEntry({...product("打品成功"),backend:undefined})).toBeNull();
  });
  it("formats only verified finite margin values", () => {
    const p=product("打品成功");
    expect(trackingMarginText(p)).toBe("5.50%");
    expect(trackingMarginText({...p,margin:-992.2123})).toBe("-992.21%");
    expect(trackingMarginText({...p,margin:NaN})).toBe("—");
    expect(trackingMarginText({...p,backend:{...p.backend!,available:{margin:false}}})).toBe("—");
  });
  it("keeps the read-only result separate and preserves combined confirmation", () => {
    expect(page).toContain('modal === "review" && trackingEntry === "review"');
    expect(page).toContain('const trackingSelectedSuccess=!reviewReadOnly && trackingChosenResult==="打品成功"');
    expect(page).toContain('同时提交采购申请');
    expect(page).toContain('确认结果并申请采购');
    expect(page).toContain('saveReview("打品成功", "",');
    expect(report).toContain('onReview(row.id, row, purchaseEntry.mode)');
    expect(report).toContain('disabled={listingQuery.isPlaceholderData || listingQuery.isFetching}');
  });
});
