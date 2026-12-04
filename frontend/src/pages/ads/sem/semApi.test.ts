import dayjs from "dayjs";
import { describe, expect, it } from "vitest";
import { BackendRequestError } from "@/api/backendApi";
import { ctrPercent, defaultBaseFilter, emptyCopy, freshnessText, num, periodText, semErrorText, semQuery, storeOptions } from "./semApi";
import { toCampaignRows } from "./semCampaignRows";

const metrics = { impressions: 10, clicks: 1, ctr: "0.1000", ad_spend: "2.00", sales: "8.00", roas: "4.0000" };

describe("defaultBaseFilter", () => {
  it("defaults to daily, USD, the 1st of this month through today, all stores", () => {
    expect(defaultBaseFilter(dayjs("2026-12-02"))).toEqual({ granularity: "day", start: "2026-12-01", end: "2026-12-02", currency: "USD", storeIds: [] });
  });
});

describe("semQuery", () => {
  it("repeats store_id and leaves out empty searches", () => {
    const query = semQuery({ ...defaultBaseFilter(dayjs("2026-12-02")), storeIds: ["9001", "9002"], page: 2, pageSize: 100, campaign: "  ", skuOrItem: " SYN-1 ", owner: undefined });
    const params = new URLSearchParams(query.slice(1));
    expect(params.getAll("store_id")).toEqual(["9001", "9002"]);
    expect(params.get("sku_or_item")).toBe("SYN-1");
    expect(params.has("campaign")).toBe(false);
    expect(params.has("owner")).toBe(false);
    expect(params.get("page")).toBe("2");
    expect(params.get("page_size")).toBe("100");
  });

  it("sends no paging for the billing page", () => {
    const params = new URLSearchParams(semQuery(defaultBaseFilter(dayjs("2026-12-02"))).slice(1));
    expect([...params.keys()]).toEqual(["granularity", "start", "end", "currency"]);
  });
});

describe("text helpers", () => {
  it("turns decimal strings into numbers and keeps null", () => {
    expect(num("-12.50")).toBe(-12.5);
    expect(num(null)).toBeNull();
    expect(num("")).toBeNull();
  });

  it("labels periods by granularity", () => {
    expect(periodText("2026-11-30", "day")).toBe("2026-11-30");
    expect(periodText("2026-11-30", "week")).toBe("2026-11-30 起一周");
    expect(periodText("2026-11-01", "month")).toBe("2026-11");
    expect(periodText("2026-01-01", "year")).toBe("2026");
  });

  it("points to the task center before the first sync", () => {
    expect(freshnessText({ latest_report_date: null, latest_invoice_date: null, last_synced_at: null })).toContain("任务中心");
    const text = freshnessText({ latest_report_date: null, latest_invoice_date: "2026-11-30", last_synced_at: "2026-12-01T09:38:00Z" });
    expect(text).toContain("扣费记录到 2026-11-30");
    expect(text).toContain("效果报表还没下载");
  });

  it("explains known errors in plain words", () => {
    expect(semErrorText(new BackendRequestError(422, "SEM_RANGE_INVALID"))).toContain("日期区间");
    expect(semErrorText(new BackendRequestError(403, "FORBIDDEN"))).toContain("超级管理员");
    expect(semErrorText(new Error("boom"))).toBe("加载失败，请稍后重试");
  });
});

describe("toCampaignRows", () => {
  it("nests items under their campaign and drops the expand arrow when there are none", () => {
    const rows = toCampaignRows([
      { period: "2026-11-30", store_id: "9001", store_name: "SYN01", campaign_id: "1", campaign_name: "活动一", metrics, items: [
        { item_id: "900001", sku: "SYN-1", local_sku: "L-1", product_name: "测试品", owner: "负责人甲", metrics },
      ] },
      { period: "2026-11-30", store_id: "9002", store_name: null, campaign_id: "2", campaign_name: null, metrics, items: [] },
    ]);
    expect(rows[0].kind).toBe("campaign");
    expect(rows[0].itemCount).toBe(1);
    expect(rows[0].children?.[0]).toMatchObject({ kind: "item", itemId: "900001", productName: "测试品", key: "2026-11-30|9001|1|900001" });
    expect(rows[1].storeName).toBe("9002");
    expect("children" in rows[1]).toBe(false);
  });
});

describe("显示小工具", () => {
  it("点击率比率转百分数", () => {
    expect(ctrPercent("0.0500")).toBeCloseTo(5);
    expect(ctrPercent(null)).toBeNull();
  });

  it("空态文案：加载中 / 有筛选 / 区间没数据", () => {
    const noun = { title: "没有数据", filtered: "当前筛选下没有", empty: "区间里没有" };
    expect(emptyCopy(true, true, noun)).toEqual({ title: "正在加载", text: "正在按当前筛选取数，请稍候" });
    expect(emptyCopy(false, true, noun)).toEqual({ title: "没有数据", text: "当前筛选下没有" });
    expect(emptyCopy(false, false, noun)).toEqual({ title: "没有数据", text: "区间里没有" });
  });

  it("店铺选项：维表没有的店显示店铺 ID 并注明", () => {
    expect(storeOptions([{ store_id: "9001", store_name: "SYN01" }, { store_id: "9002", store_name: null }])).toEqual([
      ["9001", "SYN01"],
      ["9002", "9002（店铺维表无此店）"],
    ]);
    expect(storeOptions(undefined)).toEqual([]);
  });
});
