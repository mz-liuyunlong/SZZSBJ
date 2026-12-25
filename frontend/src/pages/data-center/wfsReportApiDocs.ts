import type { ApiDocLevel } from "./apiDocsTypes";

const scope = {
  store_id: "101",
  store_code: "CN2501",
  report_type: "WFS_STORAGE_FEE",
  start: "2026-11-14",
  end: "2026-11-27",
};
const storage = { store_id: scope.store_id, start: scope.start, end: scope.end };
const selection = { store_ids: ["101"], storage_periods: [storage] };
const params = [
  { name: "store_ids", type: "string[]", required: true, description: "已授权且可运行的店铺编号" },
  {
    name: "settlement",
    type: "object",
    required: false,
    description: "start、end 为含首尾的业务日期，最多 45 天",
  },
  {
    name: "storage_periods",
    type: "object[]",
    required: false,
    description: "从可选账期中传入 store_id、start、end，起止日均计入。两类报表至少选一类",
  },
];
export const wfsReportApiDocs: ApiDocLevel = {
  name: "财务 WFS 补拉",
  desc: "单店或多店定向补拉，确认一次后按所选范围自动跟进，执行与重试复核来源及店铺。财务页另需页面、金额、primary 和店铺，全量另需 sync 和全店",
  apis: [
    {
      suffix: "options",
      title: "查询可补拉店铺",
      method: "GET" as const,
      body: null,
      params: [],
      result: {
        stores: { "101": "CN2501" }, store_names: { "101": "CN2501-示例店铺" },
        storage_periods: [{ ...storage, state: "missing" }], diagnostic: null, schedule_cron: null,
      },
      fields: "stores、store_names、storage_periods、diagnostic、schedule_cron",
    },
    {
      suffix: "preview",
      title: "预览店铺与实际期间",
      method: "POST" as const,
      body: selection,
      params,
      result: [{ ...scope, action: "check_provider" }],
      fields: "store_id、store_code、report_type、start、end、action",
    },
    {
      suffix: "backfill",
      title: "提交定向补拉",
      method: "POST" as const,
      body: { ...selection, confirmed: [scope], reason: "仓储费对账" },
      params: [
        ...params,
        { name: "idempotency_key", type: "string", required: false, description: "同一提交重传时复用" },
        {
          name: "confirmed",
          type: "object[]",
          required: true,
          description: "预览结果中的范围字段（去除 action）",
        },
        { name: "reason", type: "string", required: true, description: "操作原因" },
      ],
      result: {
        run_id: "00000000-0000-4000-8000-000000000001",
        trigger_type: "backfill",
        status: "queued",
        retry_of_run_id: null,
      },
      fields: "run_id、trigger_type、status、retry_of_run_id",
    },
  ].map((item) => {
    const path = "/api/integrations/sync-configs/{config_id}/wfs-report-" + item.suffix;
    return {
      id: "finance-wfs-report-" + item.suffix,
      moduleKey: "data_center",
      moduleName: "数据中心",
      levelName: "财务 WFS 补拉",
      levelDesc: "可用店铺、预览、提交",
      method: item.method,
      title: item.title,
      path,
      purpose: item.title,
      requestMode: item.method === "GET" ? "无请求体" : "JSON",
      successReturn: item.fields,
      scenario: "任务中心 → 财务 → 沃尔玛 WFS 费用报表自动拉取",
      authScope: "action:data-center:task-center:execute + source_account + store",
      bodyParams: item.params,
      queryParams: [],
      returnFields: [
        {
          name: "data",
          type: item.suffix === "preview" ? "array" : "object",
          required: true,
          description: item.fields,
        },
      ],
      requestExample: { method: item.method, url: path, body: item.body },
      responseExample: {
        success: true,
        data: item.result,
        meta: {
          source_objects: [
            item.suffix === "options"
              ? "gov_integration_sync_configs"
              : item.suffix === "preview"
                ? "ops_walmart_wfs_report_jobs"
                : "gov_integration_sync_runs",
          ],
        },
        error: null,
        request_id: "example",
      },
    };
  }),
};
