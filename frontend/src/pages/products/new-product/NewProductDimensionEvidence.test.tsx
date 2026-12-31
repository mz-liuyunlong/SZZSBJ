import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { confirmedScoringDefaults } from "./NewProductConfirmedScoring";
import NewProductDimensionEvidence from "./NewProductDimensionEvidence";
import type { Product } from "./newProductModel";

function render(source: string, start: string | null, count: number | null) {
  const product = {
    backend: {
      ruleVersion: 1,
      evaluation: { dimensions: { speed: count === null ? null : "4.30" } },
      scoringFacts: {
        speed_start_source: source, speed_start_la: start, speed_elapsed_days: 14,
        first_order_day: 1, effective_orders_14d: count, valid_orders_14d: 58,
      },
    },
  } as unknown as Product;
  return renderToStaticMarkup(
    <NewProductDimensionEvidence product={product} dimension="speed"
      parameters={confirmedScoringDefaults} loaded currentVersion={1}
      readOnly onRequestCorrection={() => ({ ok: false })} />,
  );
}

describe("新品出单速度", () => {
  it("标明开启时间来源并使用独立订单数", () => {
    const observed = render("observed", "2026-11-27", 1);
    expect(render("campaign_start", "2026-12-10", 1)).toContain("领星广告活动开始日");
    expect(observed).toContain("首次检测到广告开启");
    expect(observed).toContain("2026-11-27");
    expect(observed).toContain("第1天");
    expect(observed).toContain("1单");
    expect(observed).not.toContain("58单");
    expect(render("exact", "2026-11-27", 1)).not.toContain("首次检测");
  });
  it("未开或缺订单时不借用累计订单", () => {
    expect(render("pending", null, null)).toContain("领星广告活动开始日待核实");
    expect(render("observed", "2026-11-27", null)).toContain("订单数据待补齐");
  });
});
