import { describe, expect, it } from "vitest";
import { DEFAULT_FILTERS, lineQuery, splitSearch, type ApiCostSource, type ApiPeriod } from "./orderReviewApi";
import { periodOptionsOf, sourceParts, storeLabel } from "./orderReviewView";

const period = (store_id: string, store_name: string | null, period_key: string, report_date: string) =>
  ({ store_id, store_name, period_key, report_date }) as ApiPeriod;

describe("期的下拉：回款日 · 店铺名", () => {
  const periods = [
    period("9002", "SYN02", "k2", "2026-11-17"),
    period("9001", "SYN01", "k1", "2026-11-17"),
    period("9001", "SYN01", "k0", "2026-11-03"),
    period("9003", null, "k3", "2026-11-03"),
  ];

  it("回款日从新到旧、同一天按店铺名；最新的标出来；维表没有的店显示店铺 ID", () => {
    expect(periodOptionsOf(periods, [], "2026-11-17").map((o) => o.label)).toEqual([
      "2026-11-17 · SYN01（最新）",
      "2026-11-17 · SYN02（最新）",
      "2026-11-03 · 9003（店铺维表无此店）",
      "2026-11-03 · SYN01",
    ]);
  });

  it("选了店铺只列这些店的期", () => {
    expect(periodOptionsOf(periods, ["9001"]).map((o) => o.value)).toEqual(["k1", "k0"]);
  });

  it("店铺名为空时显示店铺 ID 并注明", () => {
    expect(storeLabel({ store_id: "9009", store_name: null })).toBe("9009（店铺维表无此店）");
  });
});

describe("成本来源拆成来源类型 / 单据号", () => {
  it("同一类型同一单据的段合并、件数相加；不同单据分开", () => {
    const sources = [
      ...Array.from({ length: 6 }, () => ({ kind: "shipment", scope_ref: "shipping:SP1", quantity: "6" })),
      { kind: "missing", scope_ref: "order:9000001", quantity: "1" },
      { kind: "refund", scope_ref: null, quantity: null },
    ] as ApiCostSource[];
    expect(sourceParts(sources)).toEqual([
      { kind: "shipment", kindText: "发货单", ref: "SP1", quantity: 36 },
      { kind: "missing", kindText: "无来源", ref: "9000001", quantity: 1 },
      { kind: "refund", kindText: "退款冲回", ref: "", quantity: null },
    ]);
  });
});

describe("搜索", () => {
  it("按空白、逗号、分号拆开，去空去重", () => {
    expect(splitSearch(" A1, A2\nA1；A3 ;; ")).toEqual(["A1", "A2", "A3"]);
  });

  it("一个值模糊（不带 search_exact），多个值精确", () => {
    const one = new URLSearchParams(lineQuery({ ...DEFAULT_FILTERS, searchField: "msku", searchValues: ["SYN"] }));
    expect(one.get("search_field")).toBe("msku");
    expect(one.getAll("search")).toEqual(["SYN"]);
    expect(one.has("search_exact")).toBe(false);
    const many = new URLSearchParams(lineQuery({ ...DEFAULT_FILTERS, searchField: "document_no", searchValues: ["SP1", "SP2"] }));
    expect(many.getAll("search")).toEqual(["SP1", "SP2"]);
    expect(many.get("search_exact")).toBe("true");
  });

  it("新筛选带上；没填的不带", () => {
    const q = new URLSearchParams(lineQuery({ ...DEFAULT_FILTERS, fulfillmentTypes: ["seller"], sourceKinds: ["missing", "fixed_value"], hasSource: "no" }));
    expect(q.getAll("fulfillment_types")).toEqual(["seller"]);
    expect(q.getAll("source_kinds")).toEqual(["missing", "fixed_value"]);
    expect(q.get("has_source")).toBe("no");
    const empty = new URLSearchParams(lineQuery(DEFAULT_FILTERS));
    expect(empty.has("has_source")).toBe(false);
    expect(empty.has("search_field")).toBe(false);
  });
});
