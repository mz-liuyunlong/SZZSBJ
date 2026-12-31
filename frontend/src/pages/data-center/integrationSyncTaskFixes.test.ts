import { adBackfillWindow } from "@/pages/data-center/adReportTasks";
import { describe, expect, it, vi } from "vitest";
import { createIntegrationSyncManualRun, foldProductDetailDependencyRows, integrationRunDisplayStatus, listIntegrationSyncTasks, moduleForInterface, taskNameForInterface, wooTaskDisplayName } from "@/pages/data-center/integrationSyncTaskApi";
import { buildSyncScheduleViews } from "@/pages/data-center/syncTaskScheduleViews";
import type { SyncTaskRow } from "@/pages/data-center/syncTaskTypes";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/api/backendApi", () => ({ backendRequest: request }));

it("keeps the WFS pagination limit out of the backfill-day setting", async () => {
  const keys = ["wfsProfitOrder", "walmartReturnOrderList"];
  request.mockResolvedValueOnce({ data: { items: keys.map(key => ({
    id: key, provider: "lingxing", interface_key: key, display_name: key,
    request_kind: "offset_page", outbound_enabled: true,
  })) } }).mockResolvedValueOnce({ data: { items: keys.map(key => ({
    id: key, interface_id: key, source_account_ref: "primary",
    max_pages: 500, is_enabled: true,
  })) } }).mockResolvedValueOnce({ data: { latest_runs: [], today_stats: [] } });

  const { rows } = await listIntegrationSyncTasks();
  expect(rows.map(task => [task.interfaceKey, task.backfillDays])).toEqual([
    ["wfsProfitOrder", null],
    ["walmartReturnOrderList", 500],
  ]);
});

const row = (source: string, kind: string, state: SyncTaskRow["lastStatus"], runId: string): SyncTaskRow => ({
  id: `${source}-${kind}`,
  configId: `config-${source}-${kind}`,
  latestRunId: runId,
  scheduleCron: "0 0 * * *",
  backfillDays: 7,
  interfaceId: `iface-${kind}`,
  interfaceKey: kind,
  taskName: kind === "productList" ? "产品管理同步" : "产品详情同步",
  interfaceName: kind,
  provider: "lingxing",
  source,
  taskType: "offset_page",
  status: "enabled",
  module: "商品",
  autoSync: true,
  frequency: "0 0 * * *",
  nextRunAt: "2026-10-26T00:00:00Z",
  lastStatus: state,
  lastRunAt: "2026-10-26T00:00:00Z",
  lastRunFinishedAt: "2026-10-26T00:01:00Z",
  todaySuccess: 0, todayFailed: 0,
  todayRuns: 0,
  description: "",
  cycle: "日任务",
  workItemsPlanned: 1,
  workItemsSucceeded: state === "成功" ? 1 : 0,
  workItemsFailed: state === "失败" ? 1 : 0,
  recordsSeen: 0, recordsWritten: 0,
  errorCode: state === "失败" ? "SYNTHETIC_FAILURE" : null,
  dryRun: null, updatedAt: null,
  dailyRunCount: null, runTimes: [], weekDays: [], timeoutSeconds: null,
  maxFailureTimes: null, duplicatePolicy: null, retryEnabled: true,
  retryTimes: 2, retryInterval: null, notificationScenes: [],
  notificationChannels: [], notificationTargets: null,
});

describe("foldProductDetailDependencyRows", () => {
  it("folds only same-account dependencies and targets the failed child run", () => {
    const actual = foldProductDetailDependencyRows([
      row("a", "productList", "成功", "parent-a"),
      row("b", "productList", "成功", "parent-b"),
      row("a", "batchGetProductInfo", "失败", "child-a"),
      row("b", "batchGetProductInfo", "成功", "child-b"),
    ]);
    expect(actual).toHaveLength(2);
    expect(actual.find((item) => item.source === "a")?.latestRunId).toBe("child-a");
    expect(actual.find((item) => item.source === "a")?.lastStatus).toBe("失败");
    expect(actual.find((item) => item.source === "a")?.errorCode).toBe("SYNTHETIC_FAILURE");
    expect(actual.find((item) => item.source === "b")?.latestRunId).toBe("parent-b");
    expect(actual.find((item) => item.source === "b")?.lastStatus).toBe("成功");
  });

  it("keeps unmatched account child visible rather than folding across accounts", () => {
    const actual = foldProductDetailDependencyRows([
      row("a", "productList", "成功", "parent-a"),
      row("b", "batchGetProductInfo", "失败", "child-b"),
    ]);
    expect(actual).toHaveLength(2);
    expect(actual.find((item) => item.source === "b")?.latestRunId).toBe("child-b");
  });
});

describe("buildSyncScheduleViews", () => {
  it("separates today's occurrences and the next seven days", () => {
    const { day, week } = buildSyncScheduleViews([
      row("a", "productList", "成功", "parent-a"),
    ], new Date("2026-10-26T08:00:00Z"));
    expect(day).toHaveLength(1);
    expect(week).toHaveLength(7);
    expect(day[0].time).toBe("2026-10-26T00:00:00.000Z");
  });

  it("excludes disabled auto schedules", () => {
    const disabled = { ...row("a", "productList", "成功", "parent-a"), autoSync: false };
    expect(buildSyncScheduleViews([disabled], new Date("2026-10-26T08:00:00Z")).week).toHaveLength(0);
  });
});

describe("Cron preview safety", () => {
  it("shows only true weekly schedules in weekly-only view", () => {
    const daily = row("a", "productList", "成功", "a");
    const weeklyTask = { ...row("b", "productList", "成功", "b"), scheduleCron: "0 0 * * 1" };
    const result = buildSyncScheduleViews([daily, weeklyTask], new Date("2026-10-26T08:00:00Z"));
    expect(result.week).toHaveLength(8);
    expect(result.weekly).toHaveLength(1);
    expect(result.weekly[0].taskName).toBe(weeklyTask.taskName);
  });

  it("warns rather than silently truncating high-frequency daily schedules", () => {
    const minuteTask = { ...row("a", "productList", "成功", "a"), scheduleCron: "* * * * *" };
    const result = buildSyncScheduleViews([minuteTask], new Date("2026-10-26T08:00:00Z"));
    expect(result.day).toHaveLength(500);
    expect(result.dayTruncated).toBe(true);
  });

  it("requires both day-of-month and day-of-week for advanced Cron", () => {
    const task = { ...row("a", "productList", "成功", "a"), scheduleCron: "0 0 26 * 1" };
    const result = buildSyncScheduleViews([task], new Date("2026-10-26T08:00:00Z"));
    expect(result.week).toHaveLength(1);
    expect(result.weekly).toHaveLength(1);
  });
});

describe("moduleForInterface", () => {
  it("puts the Lingxing FX sync under the finance group", () => {
    expect(moduleForInterface({ interface_key: "lingxingFxRate" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "walmartBillStatementList" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "finShippingList" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "finShippingDetail" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "finWmsOutboundOrders" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "wfsCostValuationFlow" })).toBe("财务");
    expect(moduleForInterface({ interface_key: "productList" })).toBe("商品");
  });

  it("puts every PMC domestic-warehouse and WFS task under 仓库 with one naming style", () => {
    const names: Record<string, string> = {
      domesticWarehouseList: "国内仓－仓库资料同步",
      domesticInventoryDetails: "国内仓－库存明细同步",
      domesticBatchDetailList: "国内仓－批次库存同步",
      domesticBatchStatementList: "国内仓－批次流水同步",
      domesticWarehouseStatement: "国内仓－入库流水同步",
      wfsCreationResultPoll: "WFS 创建结果拉取",
      wfsShipmentList: "WFS 货件－货件列表同步",
      wfsShippingList: "WFS 货件－发货单同步",
    };
    for (const [key, name] of Object.entries(names)) {
      expect(moduleForInterface({ interface_key: key })).toBe("仓库");
      expect(taskNameForInterface({ interface_key: key, display_name: "batch board name" })).toBe(name);
    }
    expect(moduleForInterface({ interface_key: "purchaseOrderList" })).toBe("仓库");
  });
});

describe("WFS settlement run status", () => {
  const partial = {
    provider: "lingxing", interface_key: "wfsProfitOrder", status: "failed",
    error_code: "SYNC_WFS_STORE_PARTIAL", records_written: 100,
  };
  it("shows published WFS facts as partial and preserves retry semantics", () => {
    expect(integrationRunDisplayStatus(partial)).toBe("部分成功");
    expect(integrationRunDisplayStatus({ ...partial, records_written: 0 })).toBe("失败");
    expect(integrationRunDisplayStatus({
      ...partial, error_code: "SYNC_WFS_V2_ORDER_REVIEW_REQUIRED", records_written: 0,
    })).toBe("部分成功");
    expect(integrationRunDisplayStatus({
      ...partial, error_code: "SYNC_EXECUTION_TIMEOUT", records_written: 0,
    })).toBe("超时");
  });
  it("does not change other interfaces or ordinary success", () => {
    expect(integrationRunDisplayStatus({ ...partial, interface_key: "productList" })).toBe("失败");
    expect(integrationRunDisplayStatus({ ...partial, status: "succeeded" })).toBe("成功");
  });
});


describe("WooCommerce task labels", () => {
  it("does not rename the automatic publisher as a store catalog sync", () => {
    const publisher: SyncTaskRow = {
      ...row("system:woo-auto-publish", "woocommerceAutoPublish", "失败", "publish"),
      provider: "woocommerce", taskName: "WooCommerce商品同步 · em:woo-a",
    };
    expect(wooTaskDisplayName(publisher, new Map())).toBe("WooCommerce商品自动上架");
  });

  it("only appends the site label to the catalog sync", () => {
    const catalog: SyncTaskRow = {
      ...row("woo:12345678", "woocommerceProducts", "成功", "read"),
      provider: "woocommerce",
    };
    expect(wooTaskDisplayName(catalog, new Map([["woo:12345678", "AQDMZ"]])))
      .toBe("WooCommerce商品同步 · AQDMZ");
    expect(wooTaskDisplayName(catalog, new Map())).toBe("WooCommerce商品同步 · 12345678");
    const other = { ...catalog, interfaceKey: "other", taskName: "其他任务" };
    expect(wooTaskDisplayName(other, new Map())).toBe("其他任务");
  });
});


describe("独立广告任务", () => {
  it.each([
    ["walmartAdItemSpList", "SP 商品广告同步"],
    ["walmartAdItemSbList", "SB 品牌广告同步"],
    ["walmartAdItemSvList", "SV 视频广告同步"],
  ])("单独展示 %s", (interface_key, name) => {
    expect(moduleForInterface({ interface_key })).toBe("广告");
    expect(taskNameForInterface({ interface_key, display_name: "old" })).toBe(name);
  });

  it("补数日期使用洛杉矶本地日界线，支持夏令时切换", () => {
    expect(adBackfillWindow(["2026-03-08", "2026-03-08"])).toEqual({
      window_start: "2026-03-08T00:00:00-08:00",
      window_end: "2026-03-08T23:59:59-07:00",
    });
    expect(() => adBackfillWindow(["2026-01-01", "2026-02-01"])).toThrow();
  });
});


it("keeps finance replay scoped to one store and literal settlement dates", async () => {
  request.mockClear();
  const target = { store: "TEST01", revisit: true };
  await expect(createIntegrationSyncManualRun("cfg", "test", undefined, target)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
  request.mockResolvedValueOnce({ data: { id: "one" } });
  await createIntegrationSyncManualRun("cfg", "test", ["2026-11-01", "2026-11-14"], target);
  expect(request.mock.calls[0][0]).toBe("/api/integrations/sync-configs/cfg/backfill");
  expect(JSON.parse(request.mock.calls[0][1].body)).toMatchObject({
    offsite_store: "TEST01", revisit: true, window_start: "2026-11-01T00:00:00Z",
    window_end: "2026-11-14T23:59:59Z",
  });
});
