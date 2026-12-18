import { describe, expect, it } from "vitest";
import report from "./NewProductPerformanceReport.tsx?raw";
import trackingReport from "./NewProductTrackingReport.tsx?raw";
import cell from "./NewProductRemarkCell.tsx?raw";
import api from "./newProductBusinessApi.ts?raw";

describe("performance remark contract", () => {
  it("keeps a single editable column across phases", () => {
    expect(report).toContain('title: "备注", key: "performanceRemark"');
    expect(report).toContain('<NewProductRemarkCell');
    expect(cell).toContain('trigger="click"');
    expect(cell).toContain('maxLength={500}');
    expect(cell).toContain('draft.trim(), version');
  });
  it("opens and submits through the ordinary persisted editor without preview branches", () => {
    expect(cell).toContain('current?.remark || "添加备注"');
    expect(cell).toContain('setDraft(current?.remark ?? "")');
    expect(cell).toContain('setVersion(current?.version ?? 0)');
    expect(cell).toContain('if (busy.current || disabled || !identity || current===undefined || Array.from(draft).length > 500) return;');
    expect(cell).toContain('await savePerformanceRemark(identity, draft.trim(), version, scope)');
    expect(cell).toContain('style={{resize:"none"}}');
    expect(cell).toContain('if (busy.current || (next && (disabled || !identity || current===undefined))) return;');
    expect(cell).not.toContain('canPersist');
    expect(cell).not.toContain('type="warning"');
    expect(cell).not.toContain('type="info"');
    expect(cell).toContain('{error && <Alert type="error"');
    expect(report).toContain('<NewProductRemarkCell key={row.id} product={row} />');
  });
  it("uses only explicit write and exact-key cache updates", () => {
    expect(api).toContain('/api/new-products/performance/remark');
    expect(api).toContain('row.listing.source_account_ref===identity.source_account_ref');
    expect(api).toContain('row.listing.store_id===identity.store_id');
    expect(api).toContain('row.listing.item_id===identity.item_id');
    expect(api).toContain('refetchType:"none"');
  });
});

describe("tracking shared remark", () => {
  it("uses the existing cell on the tracking list and the persisted shared endpoint", () => {
    expect(trackingReport).toContain('title: "备注", key: "performanceRemark"');
    expect(trackingReport).toContain('scope="tracking"');
    expect(api).toContain('?scope=tracking');
    expect(api).toContain('queryClient.setQueriesData<TrackingListPage>');
    expect(api).toContain('queryKey:["np-tracking","listings"]');
  });
});
