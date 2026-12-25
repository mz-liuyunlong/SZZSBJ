import type { ApiDocModule } from "./apiDocsTypes";
const path = "/api/ads/billing/reconciliation";
export const adsReconciliationDocs: ApiDocModule = {
  key: "ads-reconciliation",
  name: "广告对账",
  icon: "📊",
  desc: "ADS 账单与结算证据",
  levels: [
    {
      name: "只读核对",
      desc: "按广告账期比对",
      apis: [
        {
          id: "ads-reconciliation",
          moduleKey: "ads-reconciliation",
          moduleName: "广告对账",
          levelName: "只读核对",
          levelDesc: "按交易月查询",
          method: "GET",
          title: "ADS 账期与付款核对",
          path,
          purpose:
            "按交易月核对完整账期。扣款与同日同周期的广告抵扣返还须双源唯一，按净扣款列候选，不自动审核或核销。",
          requestMode: "GET 查询参数",
          successReturn: "统一响应，USD 金额为十进制字符串",
          scenario: "广告 SEM → ADS账单 → 广告对账",
          authScope:
            "page:ads:billing:view + page:finance:settlement-profit:view，primary、ads:店铺编码及正式店铺权限交集。仅看账单需账单页、ads 来源和对应店铺",
          queryParams: [
            {
              name: "month",
              type: "string",
              required: true,
              description: "交易月 YYYY-MM",
            },
            {
              name: "store_code",
              type: "string",
              required: false,
              description: "已授权店铺编码",
            },
            {
              name: "method",
              type: "string",
              required: false,
              description: "CREDIT_CARD_PANGAEA 或 SELLER_CENTER_DEDUCTION",
            },
            {
              name: "issue",
              type: "string",
              required: false,
              description: "差异原因，如候选冲突",
            },
            {
              name: "page",
              type: "integer",
              required: false,
              description: "从 1 开始",
            },
            {
              name: "page_size",
              type: "integer",
              required: false,
              description: "1–100，默认 10",
            },
          ],
          bodyParams: [],
          returnFields: [
            {
              name: "totals",
              type: "object",
              required: true,
              description: "分页和差异过滤前的月汇总",
            },
            {
              name: "cycles",
              type: "array",
              required: true,
              description:
                "完整账期、发票与候选。payment_difference 为余额金额差，complete 为报表完整性，corroborated 为平台行证据",
            },
            {
              name: "unlinked",
              type: "array",
              required: true,
              description: "当月未关联流水",
            },
            {
              name: "total",
              type: "integer",
              required: true,
              description: "筛选后的账期及未关联流水数",
            },
          ],
          requestExample: {
            method: "GET",
            url: path,
            query: { month: "2026-11" },
          },
          responseExample: {
            success: true,
            data: {
              version: "v1",
              currency_code: "USD",
              stores: [],
              checked_at: "2026-12-01T00:00:00Z",
              totals: {
                invoices: 0,
                delivery: "0",
                credit: "0",
                tax: "0",
                due: "0",
                card: "0",
                balance: "0",
                observed: null,
                settlement_credit: "0",
                observed_net: null,
                pending: 0,
                failed: 0,
              },
              cycles: [],
              unlinked: [],
              total: 0,
            },
            error: null,
            meta: { source: "ads_billing" },
            request_id: "example",
          },
        },
      ],
    },
  ],
};
