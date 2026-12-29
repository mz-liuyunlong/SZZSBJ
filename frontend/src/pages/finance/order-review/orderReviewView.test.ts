import { describe, expect, it } from "vitest";
import { DEFAULT_FILTERS, exportBody, lineBody, parsePeriod, periodValue, splitSearch, type ApiCostSource, type ApiLine, type ApiPeriod } from "./orderReviewApi";
import {
  actionText, batchGroupsOf, cellEditState, cellPrefill, collapsePeriodValues, dateValue, entryMskuOf, expandPeriodValues, localTime, orderScopesOf, parseImportRows, periodOptionsOf, periodPickerOptions,
  requestKeyFor, revertStage, scopeRefOf, sourceKindText, sourceParts, storeLabel, queuedText,
} from "./orderReviewView";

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

  it("每个结算日先一行「回款日（N 家店）」，下面逐期列（Rocky 2026-12-08）", () => {
    expect(periodPickerOptions(periods, [], "2026-11-17").map((o) => [o.value, o.label])).toEqual([
      ["date:2026-11-17", "2026-11-17（2 家店 · 最新）"],
      ["9001|k1", "2026-11-17 · SYN01（最新）"],
      ["9002|k2", "2026-11-17 · SYN02（最新）"],
      ["date:2026-11-03", "2026-11-03（2 家店）"],
      ["9003|k3", "2026-11-03 · 9003（店铺维表无此店）"],
      ["9001|k0", "2026-11-03 · SYN01"],
    ]);
    // 选了店铺：只算这些店
    expect(periodPickerOptions(periods, ["9001"]).map((o) => o.label)).toEqual(["2026-11-17（1 家店）", "2026-11-17 · SYN01", "2026-11-03（1 家店）", "2026-11-03 · SYN01"]);
  });

  it("勾结算日 = 这天全部店铺；全选了的结算日显示成一行，没选全的照旧逐期", () => {
    expect(expandPeriodValues([dateValue("2026-11-17"), "9001|k0", "9001|k1"], periods, [])).toEqual(["9002|k2", "9001|k1", "9001|k0"]);
    expect(expandPeriodValues([dateValue("2026-11-17")], periods, ["9002"])).toEqual(["9002|k2"]);
    expect(collapsePeriodValues(["9002|k2", "9001|k1", "9001|k0"], periods, [])).toEqual([dateValue("2026-11-17"), "9001|k0"]);
    expect(collapsePeriodValues(["9001|k0"], periods, ["9001"])).toEqual([dateValue("2026-11-03")]);
    expect(collapsePeriodValues([], periods, [])).toEqual([]);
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

  it("来源类型只列类型、不带件数，同类型只写一次，多种用顿号连（Rocky 2026-12-08）", () => {
    const sources = [
      { kind: "shipment", scope_ref: "shipping:SP1", quantity: "2" },
      { kind: "shipment", scope_ref: "shipping:SP2", quantity: "1" },
      { kind: "last_received", scope_ref: "order:9000001", quantity: "1" },
    ] as ApiCostSource[];
    expect(sourceKindText(sources)).toBe("发货单、最近签收");
    expect(sourceKindText([])).toBe("");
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
    // 带上列设置里选中的列（按页面顺序），只导这些列（Rocky 2026-12-08）
    expect(exportBody(filters, ["purchaseOrder", "msku"]).columns).toEqual(["purchaseOrder", "msku"]);
    expect(exportBody(filters, [])).not.toHaveProperty("columns");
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

describe("第三批：批量录成本的范围、导入表格的解析", () => {
  const scopeOf = (row: { store_id: string; sku: string | null; fulfillment_type: "wfs" | "seller"; ref: string | null }) =>
    row.ref ? [{ msku: "M1", shipping_list_code: row.ref, label: `M1 × 发货单 ${row.ref}` }] : [];

  it("同一本地 SKU 一组：按 店铺 × MSKU × 单据 去重，没范围的行只计跳过", () => {
    const plan = batchGroupsOf([
      { store_id: "9001", sku: "S1", fulfillment_type: "wfs" as const, ref: "SP1" },
      { store_id: "9001", sku: "S1", fulfillment_type: "seller" as const, ref: "SP1" },
      { store_id: "9002", sku: "S1", fulfillment_type: "wfs" as const, ref: "SP1" },
      { store_id: "9001", sku: "S1", fulfillment_type: "wfs" as const, ref: null },
    ], scopeOf);
    if (!("groups" in plan)) throw new Error("expected groups");
    expect(plan.groups.map((g) => [g.title, g.seller])).toEqual([["本地 SKU S1", true]]);
    expect([plan.scopes, plan.skipped]).toEqual([2, 1]);
    expect(plan.groups[0].scopes.map((s) => [s.store_id, s.rows, s.seller])).toEqual([["9001", 2, true], ["9002", 1, false]]);
  });

  it("不同本地 SKU 分组各填各的价；没有本地 SKU 的按 MSKU 成组（Rocky 2026-12-08 方案 A）", () => {
    const row = (sku: string | null, ref: string, fulfillment_type: "wfs" | "seller" = "wfs") => ({ store_id: "9001", sku, fulfillment_type, ref });
    const plan = batchGroupsOf([row("S1", "SP1"), row("S2", "SP2", "seller"), row(null, "SP3"), row("S1", "SP4")], scopeOf);
    if (!("groups" in plan)) throw new Error("expected groups");
    expect(plan.groups.map((g) => [g.title, g.scopes.length, g.seller])).toEqual([
      ["本地 SKU S1", 2, false], ["本地 SKU S2", 1, true], ["MSKU M1（无本地 SKU）", 1, false],
    ]);
    expect(plan.scopes).toBe(4);
  });

  it("发货单号和出库单号刚好一样：是两张单据，分开录（#399 复审第 1 项）", () => {
    const twoKinds = () => [
      { msku: "M1", shipping_list_code: "ABC001", label: "M1 × 发货单 ABC001" },
      { msku: "M1", outbound_order_no: "ABC001", label: "M1 × 出库单 ABC001" },
    ];
    const plan = batchGroupsOf([{ store_id: "9001", sku: "S1", fulfillment_type: "seller" as const }], twoKinds);
    if (!("groups" in plan)) throw new Error("expected groups");
    expect(plan.groups[0].scopes.map(scopeRefOf)).toEqual(["shipping:ABC001", "outbound:ABC001"]);
    expect(scopeRefOf({ platform_order_no: "900001" })).toBe("order:900001");
  });

  it("请求编号：内容没变沿用上次的，变了才换新（#399 复审）", () => {
    const slot = { current: null };
    const first = requestKeyFor(slot, "A");
    expect(requestKeyFor(slot, "A")).toBe(first);
    const second = requestKeyFor(slot, "B");
    expect(second).not.toBe(first);
    expect(requestKeyFor(slot, "B")).toBe(second);
  });

  it("没勾选、都没范围、超过一次上限：给出原因", () => {
    const row = (sku: string | null, ref: string | null) => ({ store_id: "9001", sku, fulfillment_type: "wfs" as const, ref });
    expect(batchGroupsOf([], scopeOf)).toEqual({ error: "先勾选订单行" });
    expect(batchGroupsOf([row("S1", null)], scopeOf)).toMatchObject({ error: expect.stringContaining("没有可录入的范围") });
    const many = Array.from({ length: 501 }, (_, i) => row("S1", `SP${i}`));
    expect(batchGroupsOf(many, scopeOf)).toMatchObject({ error: expect.stringContaining("一次最多录 500 个范围") });
  });

  it("导入表格（PR-B 只按订单录）：表头带说明也认，订单号必填，金额至少一项且不小于 0，旧模板提示重新下载", () => {
    const storeIdOf = (v: string) => (v === "SYN01" || v === "9001" ? "9001" : null);
    const rows = parseImportRows([
      { "店铺（必填）": "SYN01", "MSKU（必填）": "M1", "订单号（必填：客户订单号或采购订单号）": "900000000000000001", "采购价（三项至少填一项）": "29", 头程: "13.87", "原因（选填）": "" },
      { 店铺: "9001", MSKU: "M2", 订单号: "129000000000000002", 采购价: "1,234.5", "尾程（自发货）": " 6.5 ", 原因: "补尾程" },
      { 店铺: "不存在", MSKU: "M3", 订单号: "9", 采购价: "1" },
      { 店铺: "SYN01", MSKU: "M4", 发货单号: "SP4", 采购价: "1" },
      { 店铺: "SYN01", MSKU: "M5", 订单号: "9" },
      { 店铺: "SYN01", MSKU: "M6", 订单号: "9", 采购价: "-1" },
      { 店铺: "SYN01", MSKU: "", 订单号: "9", 采购价: "1" },
      { 店铺: "SYN01", MSKU: "M8", 订单号: "", 采购价: "1" },
      { 店铺: "SYN01", MSKU: "M9", 平台订单号: "900000000000000009", 采购价: "1", __rowNum__: 11 }, // 旧模板的平台订单号也认；用真实行号
      { 店铺: "SYN01", MSKU: "M10", 订单号: "1.29E+17", 采购价: "1" }, // Excel 把长订单号改成了科学计数
    ], storeIdOf);
    expect(rows.map((r) => [r.row, r.error])).toEqual([
      [2, null], [3, null], [4, "找不到这个店铺（填店铺名或店铺编号）"], [5, "现在只按订单录：这是旧模板，请重新下载模板，填订单号"],
      [6, "采购价 / 头程 / 尾程至少填一项"], [7, "金额要是不小于 0 的数字"], [8, "MSKU 没填"], [9, "订单号没填（客户订单号或采购订单号）"], [12, null],
      [11, "订单号格式不对：Excel 可能把长数字改成了科学计数，请把订单号列设成文本后重填"],
    ]);
    // 空白 = 这一项不改，不是 0
    expect(rows[1].item?.head_cny).toBeNull();
    expect(rows[0].item).toEqual({ store_id: "9001", scope: { msku: "M1", shipping_list_code: null, outbound_order_no: null, platform_order_no: "900000000000000001" }, purchase_cny: "29.0000", head_cny: "13.8700", last_leg_cny: null, reason: null });
    expect(rows[1].item).toEqual({ store_id: "9001", scope: { msku: "M2", shipping_list_code: null, outbound_order_no: null, platform_order_no: "129000000000000002" }, purchase_cny: "1234.5000", head_cny: null, last_leg_cny: "6.5000", reason: "补尾程" });
  });
});

describe("PR-B：按订单录、成本格", () => {
  const base = {
    msku: "M1", line_kind: "sale", fulfillment_type: "wfs", review_status: "pending", platform_order_no: "900001",
    purchase: { amount: "3", currency_code: "CNY" }, head: { amount: "3.5", currency_code: "CNY" }, last_leg: null,
    cost_sources: [{ kind: "shipment", msku: "M1", scope_ref: "shipping:SP1" }], cost_entry: null,
  } as unknown as ApiLine;
  const withSources = (cost_sources: ApiCostSource[], extra: Partial<ApiLine> = {}) => ({ ...base, cost_sources, ...extra }) as ApiLine;

  it("录入用的 MSKU 和计算规则同一取法：段的 MSKU，段没有用行的；不止一个返回空", () => {
    expect(entryMskuOf(base)).toBe("M1");
    expect(entryMskuOf(withSources([{ kind: "missing" }], { msku: "M9" }))).toBe("M9");
    expect(entryMskuOf(withSources([{ kind: "shipment", msku: "A" }, { kind: "shipment", msku: "B" }]))).toBeNull();
    expect(entryMskuOf(withSources([], { msku: null }))).toBeNull();
  });

  it("批量每行按订单录；退款行、没有 MSKU 的行跳过", () => {
    expect(orderScopesOf(base)).toEqual([{ msku: "M1", platform_order_no: "900001", label: "M1 × 订单 900001" }]);
    expect(orderScopesOf({ ...base, line_kind: "refund" } as ApiLine)).toEqual([]);
    expect(orderScopesOf(withSources([], { msku: null }))).toEqual([]);
  });

  it("成本格能不能改：没权限不显示；WFS 的尾程不显示；已审 / 退款 / 没 MSKU 置灰写原因；待审、自动通过、退回可改", () => {
    expect(cellEditState(base, "purchase", false)).toBeNull();
    expect(cellEditState(base, "last_leg", true)).toBeNull();
    expect(cellEditState({ ...base, fulfillment_type: "seller" } as ApiLine, "last_leg", true)).toEqual({});
    expect(cellEditState({ ...base, review_status: "final_passed" } as ApiLine, "head", true)).toEqual({ reason: "已审核的行先退回再改" });
    expect(cellEditState({ ...base, line_kind: "refund" } as ApiLine, "head", true)?.reason).toContain("退款行");
    expect(cellEditState(withSources([], { msku: null }), "head", true)?.reason).toContain("先补 Listing 映射");
    expect(cellEditState(withSources([{ kind: "cancelled_refund" }]), "head", true)?.reason).toContain("同期卖出又取消");
    expect(orderScopesOf(withSources([{ kind: "cancelled_refund" }]))).toEqual([]);
    for (const status of ["pending", "auto", "rejected"] as const) expect(cellEditState({ ...base, review_status: status } as ApiLine, "purchase", true)).toEqual({});
  });

  it("固定值预填每件均价，混合段只提示，人工值优先", () => {
    const amount = {
      unit: { amount: "17.5000", currency_code: "CNY" }, total: { amount: "35.0000", currency_code: "CNY" },
      can_prefill: true, sample_quantity: "4", applicable_quantity: "2", reason: null,
    };
    const line = { ...withSources([{ kind: "fixed_value", msku: "M1" }]),
      fixed_value_suggestion: { start: "2026-10-01", end: "2026-12-31", amounts: { purchase: amount } },
    };
    expect(cellPrefill(line, "purchase")).toBe(17.5);
    expect(cellPrefill({ ...line, cost_entry: { purchase_cny: "19" } } as ApiLine, "purchase")).toBe(19);
    amount.can_prefill = false;
    expect(cellPrefill(line, "purchase")).toBeNull();
  });

  it("小框预填：录过的取录入值；固定值无建议留空；其他取格子当前值", () => {
    expect(cellPrefill(base, "head")).toBe(3.5);
    expect(cellPrefill(withSources([{ kind: "fixed_value", msku: "M1" }]), "purchase")).toBeNull();
    const entered = { ...base, cost_entry: { id: "e", purchase_cny: "4.7000", head_cny: null, last_leg_cny: null, actor_id: "u", created_at: "2026-12-11T00:00:00Z" } } as ApiLine;
    expect(cellPrefill(entered, "purchase")).toBe(4.7);
    expect(cellPrefill(entered, "head")).toBe(3.5);
  });
});

describe("录成本后的提示：排队的期", () => {
  it("没有排队不加字，有排队写明几期稍后自动重算", () => {
    expect(queuedText(0)).toBe("");
    expect(queuedText(undefined)).toBe("");
    expect(queuedText(2)).toBe("，2 期稍后自动重算（约几十秒，刷新可见）");
    expect(queuedText(2, true)).toBe("，2 期待自动重算恢复后再算");
    expect(queuedText(0, true)).toBe("");
  });
});
