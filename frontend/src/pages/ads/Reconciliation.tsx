import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Card,
  DatePicker,
  Descriptions,
  Empty,
  Flex,
  Pagination,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tag,
  Typography,
} from "antd";
import dayjs from "dayjs";
import { backendRequest, BackendRequestError } from "@/api/backendApi";
import type { Invoice } from "./AdsBillingPage";

type Store = { store_code: string; store_name: string };
type Debit = {
  posted: string;
  amount: string;
  start: string | null;
  end: string | null;
  complete: boolean | null;
  corroborated: boolean;
  settlement_credit: string;
  net_debit: string | null;
  credit_conflict: boolean;
  is_credit: boolean;
};
const payments = {
  credit: "待信用卡流水",
  pending: "待支付",
  failed: "支付失败",
  missing: "缺少扣款证据",
  candidate: "账单关联待确认",
  ambiguous: "候选冲突",
};
type Evidence = {
  invoice: Invoice;
  in_month: boolean;
  included: boolean;
  charges: string | null;
  due: string;
  balanced: boolean;
  payment_difference: string | null;
  payment: keyof typeof payments;
  candidates: Debit[];
};
type Cycle = {
  store: Store;
  start: string;
  end: string;
  delivery: string;
  spend: string | null;
  difference: string | null;
  issues: string[];
  missing_days: number;
  invoices: Evidence[];
};
type Report = {
  stores: Store[];
  total: number;
  checked_at: string;
  cycles: Cycle[];
  unlinked: { store: Store; debit: Debit }[];
  totals: {
    invoices: number;
    delivery: string;
    credit: string;
    tax: string;
    due: string;
    card: string;
    balance: string;
    observed: string | null;
    settlement_credit: string;
    observed_net: string | null;
    pending: number;
    failed: number;
  };
};
const reasons = [
  ...Object.values(payments),
  "未关联流水",
  "消耗覆盖不足",
  "消耗金额差异",
  "账单金额异常",
  "结算报表分页不全",
  "结算报表未获取",
  "缺少唯一平台行",
  "账期重叠",
];
const storeLabel = (s: Store) => s.store_name + "（" + s.store_code + "）";
const usd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const money = (v: string | null) => (v === null ? "—" : usd.format(Number(v)));
function DebitLine({ d }: { d: Debit }) {
  return (
    <Space wrap>
      <strong>
        {d.posted} · {money(d.amount)}
      </strong>
      {Number(d.settlement_credit) > 0 && (
        <>
          <Tag color="cyan">抵扣返还 +{money(d.settlement_credit)}</Tag>
          <strong>净扣款 {money(d.net_debit)}</strong>
        </>
      )}
      {d.credit_conflict && <Tag color="orange">抵扣组合待核实</Tag>}
      {d.is_credit ? null : d.corroborated ? (
        <span>
          扣款周期 {d.start} 至 {d.end}
        </span>
      ) : (
        <Tag color="orange">缺少唯一平台行</Tag>
      )}
      <Tag color={d.complete ? "green" : "orange"}>
        {d.complete === null
          ? "结算报表未获取"
          : d.complete
            ? "结算报表分页完整"
            : "结算报表分页不全"}
      </Tag>
    </Space>
  );
}
function InvoiceEvidence({
  item,
  open,
}: {
  item: Evidence;
  open: (i: Invoice) => void;
}) {
  const i = item.invoice;
  return (
    <Card
      size="small"
      title={
        <Space wrap>
          <Button type="link" onClick={() => open(i)}>
            账单 {i.invoice_id}
          </Button>
          {i.transaction_date} ·{" "}
          {i.payment_method === "SELLER_CENTER_DEDUCTION"
            ? "卖家余额"
            : "信用卡"}
          {!item.in_month && <Tag>跨月参考 · 不计当月</Tag>}
          {item.in_month && !item.included && (
            <Tag>其他支付方式 · 不计小计</Tag>
          )}
          {item.balanced ? (
            <Tag color="green">账单明细已对平</Tag>
          ) : (
            <Tag color="red">账单金额异常</Tag>
          )}
        </Space>
      }
      extra={
        <Button size="small" onClick={() => open(i)}>
          活动明细
        </Button>
      }
    >
      <Flex gap={24} wrap>
        <Descriptions
          size="small"
          column={2}
          style={{ flex: "1 1 420px" }}
          items={[
            ["投放", i.total_delivery_amount],
            ["明细收费", item.charges],
            ["抵扣", i.credit_amount],
            ["税费", i.tax_amount],
            ["交易金额", i.amount],
            ["含税应付", item.due],
          ].map(([label, value]) => ({
            key: label ?? "",
            label,
            children: money(value),
          }))}
        />
        <Flex vertical gap={6} style={{ flex: "1 1 320px" }}>
          <Space wrap size={4}>
            {item.payment_difference != null && (
              <Tag color="green">
                金额已对平 · 差额 {money(item.payment_difference)}
              </Tag>
            )}
            {item.payment === "candidate" && (
              <Tag color="blue">
                {Number(item.candidates[0]?.settlement_credit) > 0
                  ? "扣款与抵扣组合候选"
                  : "唯一同额候选"}
              </Tag>
            )}
            <Tag color={item.payment === "failed" ? "red" : "gold"}>
              {payments[item.payment]}
            </Tag>
          </Space>
          {item.candidates.map((d, n) => (
            <DebitLine key={n} d={d} />
          ))}
          <Typography.Text type="secondary">
            {item.candidates.length
              ? "按交易日前后 31 天内的同店扣款比对。缺少共同交易编号，尚未核销。"
              : item.payment === "credit"
                ? "平台显示已付，尚无银行流水。"
                : item.payment === "missing"
                  ? "未找到同额扣款，请检查跨期、合并或拆分扣款。"
                  : "暂不计入已付金额。"}
          </Typography.Text>
        </Flex>
      </Flex>
    </Card>
  );
}
export default function Reconciliation({
  issues,
  userId,
  open,
}: {
  issues: boolean;
  userId: string;
  open: (i: Invoice) => void;
}) {
  const [month, setMonth] = useState(() =>
    new Intl.DateTimeFormat("sv-SE", {
      year: "numeric",
      month: "2-digit",
      timeZone: "Asia/Taipei",
    }).format(new Date()),
  );
  const [store, setStore] = useState<string>();
  const [method, setMethod] = useState<string>();
  const [reason, setReason] = useState<string>();
  const [pages, setPages] = useState([1, 1]);
  const page = pages[issues ? 1 : 0];
  const params = new URLSearchParams({
    month,
    page: String(page),
    page_size: "10",
  });
  if (method) params.set("method", method);
  if (store) params.set("store_code", store);
  if (issues && reason) params.set("issue", reason);
  const q = useQuery({
    queryKey: ["ads-reconciliation", userId, params.toString()],
    queryFn: async () =>
      (
        await backendRequest<Report>(
          "/api/ads/billing/reconciliation?" + params,
        )
      ).data,
    retry: false,
    gcTime: 0,
  });
  const data = q.isError ? undefined : q.data;
  const t = data?.totals;
  return (
    <>
      <Flex wrap gap={12} align="center" justify="space-between">
        <Space wrap>
          <DatePicker
            picker="month"
            aria-label="交易月"
            allowClear={false}
            value={dayjs(month + "-01")}
            onChange={(v) => {
              setMonth(v.format("YYYY-MM"));
              setPages([1, 1]);
            }}
          />
          <Select
            aria-label="对账店铺"
            style={{ width: 230 }}
            allowClear
            placeholder="全部授权店铺"
            value={store}
            onChange={(v) => {
              setStore(v);
              setPages([1, 1]);
            }}
            options={data?.stores.map((s) => ({
              label: storeLabel(s),
              value: s.store_code,
            }))}
          />
          <Select
            aria-label="对账支付方式"
            allowClear
            style={{ width: 160 }}
            placeholder="全部支付方式"
            value={method}
            options={[
              { value: "CREDIT_CARD_PANGAEA", label: "信用卡" },
              { value: "SELLER_CENTER_DEDUCTION", label: "卖家余额" },
            ]}
            onChange={(v) => {
              setMethod(v);
              setPages([1, 1]);
            }}
          />
          {issues && (
            <Select
              aria-label="差异原因"
              allowClear
              style={{ width: 190 }}
              placeholder="全部差异原因"
              options={reasons.map((value) => ({ value, label: value }))}
              value={reason}
              onChange={(v) => {
                setReason(v);
                setPages([1, 1]);
              }}
            />
          )}
        </Space>
        <Space>
          {data && (
            <Typography.Text type="secondary">
              核对时间{" "}
              {new Date(data.checked_at).toLocaleString("zh-CN", {
                timeZone: "Asia/Taipei",
              })}
            </Typography.Text>
          )}
          <Button loading={q.isFetching} onClick={() => void q.refetch()}>
            刷新对账
          </Button>
        </Space>
      </Flex>
      {q.isError ? (
        <Alert
          type="warning"
          showIcon
          message={
            q.error instanceof BackendRequestError && q.error.status === 403
              ? "缺少财务、店铺或来源权限，无法查看对账。"
              : "对账读取失败，请核对店铺映射后重试。"
          }
        />
      ) : !data || !t ? (
        <Spin />
      ) : (
        <>
          <Card
            size="small"
            title={
              (method ? "支付方式小计 · " : "交易月汇总 · ") +
              t.invoices +
              " 张账单 · USD"
            }
            extra={"待支付 " + t.pending + " · 失败 " + t.failed}
          >
            <Flex wrap gap={20} justify="space-between">
              {[
                ["投放总额", t.delivery],
                ["广告抵扣", t.credit],
                ["税费", t.tax],
                ["含税应付", t.due],
                ["平台已付 · 余额", t.balance],
                ["待卡流水 · 已付", t.card],
                ["入账月已见扣款", t.observed],
                ["入账月抵扣返还", t.settlement_credit],
                ["入账月净扣款", t.observed_net],
              ].map(([label, v]) => (
                <Statistic
                  key={label}
                  title={label}
                  value={money(v)}
                  valueStyle={{ fontSize: 19 }}
                />
              ))}
            </Flex>
          </Card>
          <Typography.Text type="secondary">
            {issues
              ? "点击账期展开核对证据。差异筛选仅影响下方结果。"
              : "按交易月汇总全部状态。"}
            账期按完整周期核对，差额为归店消耗减投放。扣款按入账月汇总，净扣款只减去已核对的抵扣返还。缺数或抵扣冲突显示
            —。系统只核对金额和提示异常，初审、终审和核销由财务人员操作。
          </Typography.Text>
          {data.total === 0 && <Empty description="当前条件下没有对账记录" />}
          {data.cycles.length > 0 && (
            <Table<Cycle>
              key={String(issues) + params.toString()}
              size="middle"
              pagination={false}
              scroll={{ x: 1020 }}
              dataSource={data.cycles}
              rowKey={(c) => [c.store.store_code, c.start, c.end].join("/")}
              expandable={{
                defaultExpandAllRows: !issues,
                expandRowByClick: issues,
                expandedRowRender: (c) => (
                  <Flex vertical gap={8}>
                    {c.invoices.map((item) => (
                      <InvoiceEvidence
                        key={item.invoice.id}
                        item={item}
                        open={open}
                      />
                    ))}
                  </Flex>
                ),
              }}
              columns={[
                { title: "店铺", render: (_, c) => storeLabel(c.store) },
                {
                  title: "广告账期",
                  render: (_, c) => c.start + " 至 " + c.end,
                },
                {
                  title: "归店消耗",
                  align: "right",
                  render: (_, c) => money(c.spend),
                },
                {
                  title: "账期投放",
                  align: "right",
                  render: (_, c) => money(c.delivery),
                },
                {
                  title: "消耗差额",
                  align: "right",
                  render: (_, c) =>
                    c.difference === null ? (
                      <Tag>
                        {c.missing_days
                          ? "缺 " + c.missing_days + " 天"
                          : "重叠"}
                      </Tag>
                    ) : (
                      <Tag color={Number(c.difference) === 0 ? "green" : "red"}>
                        {Number(c.difference) !== 0 &&
                        Math.abs(Number(c.difference)) < 0.005
                          ? "差额不足 $0.01"
                          : money(c.difference)}
                      </Tag>
                    ),
                },
                {
                  title: "核对事项",
                  width: 240,
                  render: (_, c) => (
                    <Space wrap size={4}>
                      {c.issues.map((s) => (
                        <Tag
                          key={s}
                          color={
                            s.includes("异常") || s.includes("失败")
                              ? "red"
                              : "orange"
                          }
                        >
                          {s}
                        </Tag>
                      ))}
                    </Space>
                  ),
                },
              ]}
            />
          )}
          {data.unlinked.length > 0 && (
            <Card size="small" title="入账月未关联流水">
              {data.unlinked.map(({ store: s, debit: d }, n) => (
                <Flex key={n} gap={14} wrap>
                  <strong>{storeLabel(s)}</strong>
                  {d.is_credit
                    ? "广告抵扣流水"
                    : Number(d.amount) >= 0
                      ? "冲销或调整"
                      : "扣款"}
                  <DebitLine d={d} />
                </Flex>
              ))}
            </Card>
          )}
          <Pagination
            current={page}
            total={data.total}
            pageSize={10}
            showSizeChanger={false}
            onChange={(v) => setPages(issues ? [pages[0], v] : [v, pages[1]])}
          />
        </>
      )}
    </>
  );
}
