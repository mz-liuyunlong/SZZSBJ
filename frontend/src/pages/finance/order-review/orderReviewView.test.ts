import { describe, expect, it } from "vitest";
import { DEFAULT_FILTERS, exportBody, lineBody, parsePeriod, periodValue, splitSearch, type ApiCostSource, type ApiPeriod } from "./orderReviewApi";
import { actionText, localTime, periodOptionsOf, revertStage, sourceParts, storeLabel } from "./orderReviewView";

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
    // 选项的值 = 店铺 + 期编号（期编号只在店铺内唯一）
    expect(periodOptionsOf(periods, ["9001"]).map((o) => o.value)).toEqual(["9001|k1", "9001|k0"]);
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

  it("一个值模糊，多个值精确；1000 个值放请求体", () => {
    const one = lineBody({ ...DEFAULT_FILTERS, searchField: "msku", searchValues: ["SYN"] });
    expect([one.search_field, one.search_values, one.search_exact]).toEqual(["msku", ["SYN"], false]);
    const values = Array.from({ length: 1000 }, (_, i) => `SYN-${i}`);
    const many = lineBody({ ...DEFAULT_FILTERS, searchField: "document_no", searchValues: values });
    expect(many.search_values).toHaveLength(1000);
    expect(many.search_exact).toBe(true);
  });

  it("新筛选带上；没填的为空", () => {
    const body = lineBody({ ...DEFAULT_FILTERS, fulfillmentTypes: ["seller"], sourceKinds: ["missing", "fixed_value"], hasSource: "no" });
    expect(body.fulfillment_types).toEqual(["seller"]);
    expect(body.source_kinds).toEqual(["missing", "fixed_value"]);
    expect(body.has_source).toBe("no");
    const empty = lineBody(DEFAULT_FILTERS);
    expect([empty.has_source, empty.search_field]).toEqual([null, null]);
  });

  it("期按 店铺 + 期编号 成对传（期编号只在店铺内唯一）", () => {
    const value = periodValue("9001", "k|1");
    expect(parsePeriod(value)).toEqual({ store_id: "9001", period_key: "k|1" });
    expect(lineBody({ ...DEFAULT_FILTERS, periods: [value] }).periods).toEqual([{ store_id: "9001", period_key: "k|1" }]);
  });
});

describe("第二批：导出、撤销、备注的小工具", () => {
  it("导出的请求体同查询的筛选和排序，但不带分页", () => {
    const filters = { ...DEFAULT_FILTERS, periods: [periodValue("9001", "k1")], statuses: ["pending" as const], sortBy: "store_name", page: 3 };
    const body = exportBody(filters);
    expect(body).not.toHaveProperty("page");
    expect(body).not.toHaveProperty("page_size");
    const queryKeys = Object.keys(lineBody(filters)).filter((key) => key !== "page" && key !== "page_size");
    expect(Object.keys(body).sort()).toEqual(queryKeys.sort());
    expect([body.sort_by, body.statuses]).toEqual(["store_name", ["pending"]]);
    expect(body.periods).toEqual([{ store_id: "9001", period_key: "k1" }]);
  });

  it("审核动作的中文", () => {
    expect(actionText("first", "pass")).toBe("初审通过");
    expect(actionText("final", "reject")).toBe("终审退回");
    expect(actionText("final", "revert")).toBe("撤销终审");
  });

  it("时间按本机时区显示到分钟；空值、坏值原样", () => {
    const at = new Date(2026, 11, 3, 9, 5);
    expect(localTime(at.toISOString())).toBe("2026-12-03 09:05");
    expect(localTime(null)).toBe("");
    expect(localTime("坏值")).toBe("坏值");
  });

  it("行上撤销：已终审撤终审、已初审或退回撤初审，没权限不显示", () => {
    const all = { review1: true, review2: true };
    expect(revertStage("final_passed", all)).toBe("final");
    expect(revertStage("first_passed", all)).toBe("first");
    expect(revertStage("rejected", all)).toBe("first");
    expect(revertStage("pending", all)).toBeUndefined();
    expect(revertStage("auto", all)).toBeUndefined();
    expect(revertStage("final_passed", { review1: true, review2: false })).toBeUndefined();
    expect(revertStage("first_passed", { review1: false, review2: true })).toBeUndefined();
  });
});
