import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ProTable, type ProColumns } from "@ant-design/pro-components";
import {
  Alert,
  Button,
  Card,
  Col,
  DatePicker,
  Drawer,
  Flex,
  Input,
  Row,
  Select,
  Space,
  Statistic,
  Tag,
  Tabs,
  Typography,
} from "antd";
import type { Dayjs } from "dayjs";
import { BackendRequestError, backendRequest } from "@/api/backendApi";
import PageShell from "@/components/page/PageShell";
import type { NavigationPage } from "@/config/navigation";

import { fetchCurrentUser } from "@/pages/auth/authApi";
import { hasPermission } from "@/shared/permissions/mockAccess";
import Reconciliation from "./Reconciliation";

const base = "/api/ads/billing/invoices";
const card = "CREDIT_CARD_PANGAEA";
const balance = "SELLER_CENTER_DEDUCTION";
const methods: Record<string, string> = {
  [card]: "信用卡",
  [balance]: "卖家余额",
};
export interface Invoice {
  store_id: string;
  net_billable_amount: string;
  id: string;
  invoice_id: string;
  payment_method: string;
  payment_status: string;
  transaction_date: string;
  period_start: string;
  period_end: string;
  amount: string;
  credit_amount: string;
  tax_amount: string;
  total_delivery_amount: string;
}
interface Listing {
  is_preview?: boolean;
  last_success: string | null;
  stores: {
    store_id: string;
    store_code: string;
    store_name: string;
    advertiser_id: string;
  }[];
  currency_code: string;
  invoices: Invoice[];
}
interface Line {
  campaign_id: string;
  campaign_name: string;
  charge: string;
  ad_spend: string;
  source_system: string;
  source_system_id: string;
}

// Preserve four-place amounts through aggregation. Round only the displayed total.
function sum(values: string[]) {
  const units = values.reduce((total, raw) => {
    const [whole, fraction = ""] = raw.split(".");
    return total + BigInt(whole + fraction.padEnd(4, "0"));
  }, 0n);
  const cents = (units + 50n) / 100n;
  return (
    "$" +
    (cents / 100n).toLocaleString("en-US") +
    "." +
    String(cents % 100n).padStart(2, "0")
  );
}
const money = (value: string) => sum([value]);
const period = (i: Invoice) => i.period_start + " 至 " + i.period_end;
const status = (i: Invoice) =>
  i.payment_status === "PAID" ? (
    <Tag color="success">已支付</Tag>
  ) : (
    <Tag color={i.payment_status === "FAILED" ? "error" : "warning"}>
      {i.payment_status === "FAILED" ? "支付失败" : "待支付"}
    </Tag>
  );
function Metrics({ items }: { items: [string, string | number][] }) {
  return (
    <Row gutter={[16, 12]}>
      {items.map(([label, value]) => (
        <Col key={label} flex="auto">
          <Statistic title={label} value={value} />
        </Col>
      ))}
    </Row>
  );
}

function Detail({
  invoice,
  store,
  advertiser,
  close,
}: {
  invoice: Invoice;
  store: string;
  advertiser: string;
  close: () => void;
}) {
  const [search, setSearch] = useState("");
  const details = useQuery({
    queryKey: ["ads-invoice", invoice.id],
    queryFn: async () =>
      (await backendRequest<Line[]>(base + "/" + invoice.id)).data,
    retry: false,
  });
  const lines = (details.data ?? [])
    .map((line, index) => ({ ...line, index }))
    .filter((line) =>
      [line.campaign_id, line.campaign_name, line.source_system_id].some(
        (value) => value.toLowerCase().includes(search.trim().toLowerCase()),
      ),
    );
  const columns: ProColumns<Line>[] = [
    {
      title: "广告活动名称",
      dataIndex: "campaign_name",
      ellipsis: true,
      width: 260,
    },
    { title: "活动 ID", dataIndex: "campaign_id" },
    {
      title: "来源",
      dataIndex: "source_system",
      render: (_, l) => l.source_system.toUpperCase(),
    },
    { title: "来源 ID", dataIndex: "source_system_id" },
    {
      title: "广告花费",
      align: "right",
      render: (_, l) => money(l.ad_spend),
      sorter: (a, b) => Number(a.ad_spend) - Number(b.ad_spend),
    },
    {
      title: "收费金额",
      align: "right",
      render: (_, l) => money(l.charge),
      sorter: (a, b) => Number(a.charge) - Number(b.charge),
    },
  ];
  return (
    <Drawer
      open
      width={880}
      onClose={close}
      title={
        <Space>
          账单明细 {invoice.invoice_id}
          {status(invoice)}
        </Space>
      }
      extra={
        <Space>
          <Tag color="blue">{store}</Tag>广告主 {advertiser}
        </Space>
      }
    >
      <Flex vertical gap={18}>
        <Flex justify="space-between">
          <span>账期 {period(invoice)}</span>
          <span>交易日期 {invoice.transaction_date}</span>
          {methods[invoice.payment_method]}
        </Flex>
        <Card size="small">
          <Metrics
            items={[
              ["交易金额 (USD)", money(invoice.amount)],
              ["投放总额", money(invoice.total_delivery_amount)],
              ["广告抵扣", money(invoice.credit_amount)],
              ["税额", money(invoice.tax_amount)],
            ]}
          />
        </Card>
        <Typography.Text type="secondary">
          投放总额 {money(invoice.total_delivery_amount)} − 广告抵扣{" "}
          {money(invoice.credit_amount)} + 税额 {money(invoice.tax_amount)} =
          含税净额 {sum([invoice.net_billable_amount, invoice.tax_amount])}
        </Typography.Text>
        <Flex justify="space-between">
          <Typography.Text strong>
            广告活动明细 · {lines.length} 条
          </Typography.Text>
          <Input
            allowClear
            placeholder="搜索活动名称、活动 ID 或来源 ID"
            style={{ width: 310 }}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </Flex>
        {details.isError ? (
          <Alert type="error" message="明细加载失败，请刷新账单列表再试" />
        ) : (
          <ProTable<Line>
            key={search}
            rowKey="index"
            columns={columns}
            dataSource={lines}
            loading={details.isPending}
            size="middle"
            cardProps={false}
            search={false}
            options={false}
            pagination={{
              pageSize: 10,
              showSizeChanger: false,
              hideOnSinglePage: true,
            }}
          />
        )}
        {details.data && (
          <Typography.Text strong>
            {search ? "筛选后" : "全部"}明细收费合计
            {sum(lines.map((l) => l.charge))}
          </Typography.Text>
        )}
      </Flex>
    </Drawer>
  );
}

type Filters = {
  store?: string;
  search?: string;
  dates?: [Dayjs, Dayjs] | null;
  method?: string;
  credit?: "yes" | "no";
  status?: string;
};

export default function AdsBillingPage({ page }: { page: NavigationPage }) {
  const me = useQuery({ queryKey: ["auth", "current-user"], queryFn: fetchCurrentUser, staleTime: 0, refetchOnMount: "always" });
  const client = useQueryClient();
  useEffect(() => {
    if (me.isFetching || me.isError) {
      client.removeQueries({ queryKey: ["ads-billing-list"] });
      client.removeQueries({ queryKey: ["ads-reconciliation"] });
      client.removeQueries({ queryKey: ["ads-invoice"] });
    }
  }, [client, me.isFetching, me.isError]);
  if (me.isPending || me.isFetching) return <PageShell page={page}>正在核对权限…</PageShell>;
  if (me.isError || !me.data || !hasPermission(me.data.permissions, "page:ads:billing:view"))
    return <PageShell page={page}><Alert type="warning" message="无法读取广告账单" /></PageShell>;
  return <AuthorizedBilling key={JSON.stringify([me.data.id, me.data.permissions])} page={page} />;
}

function AuthorizedBilling({ page }: { page: NavigationPage }) {
  const [tab, setTab] = useState("list");
  const me = useQuery({
    queryKey: ["auth", "current-user"],
    queryFn: fetchCurrentUser,
    staleTime: 300000,
  });
  const canCompare = hasPermission(
    me.data?.permissions,
    "page:finance:settlement-profit:view",
  );
  const [filters, setFilters] = useState<Filters>({});
  const [active, open] = useState<Invoice>();
  const [current, setCurrent] = useState(1);
  const [size, setSize] = useState(10);
  const update = (changes: Filters) => {
    setFilters({ ...filters, ...changes });
    setCurrent(1);
  };
  const query = useQuery({
    queryKey: ["ads-billing-list", me.data?.id],
    enabled: hasPermission(me.data?.permissions, "page:ads:billing:view"),
    queryFn: async () => (await backendRequest<Listing>(base)).data,
    retry: false,
  });
  const data = query.data;
  const stores = new Map(data?.stores.map((s) => [s.store_id, s]));
  const label = (id: string) => {
    const s = stores.get(id);
    return s ? s.store_name + "（" + s.store_code + "）" : "—";
  };
  const rows = (data?.invoices ?? []).filter(
    (i) =>
      (!filters.store || filters.store === i.store_id) &&
      (!filters.search || i.invoice_id.includes(filters.search.trim())) &&
      (!filters.dates ||
        (i.transaction_date >= filters.dates[0].format("YYYY-MM-DD") &&
          i.transaction_date <= filters.dates[1].format("YYYY-MM-DD"))) &&
      (!filters.method || filters.method === i.payment_method) &&
      (!filters.status || filters.status === i.payment_status) &&
      (filters.credit === undefined ||
        (filters.credit === "yes") === Number(i.credit_amount) > 0),
  );
  const paid = (method: string) =>
    sum(
      rows
        .filter(
          (i) => i.payment_method === method && i.payment_status === "PAID",
        )
        .flatMap((i) => [i.net_billable_amount, i.tax_amount]),
    );
  const columns: ProColumns<Invoice>[] = [
    { title: "店铺", render: (_, i) => label(i.store_id), width: 180 },
    {
      title: "账单号",
      render: (_, i) => (
        <Typography.Link onClick={() => open(i)}>
          {i.invoice_id}
        </Typography.Link>
      ),
    },
    {
      title: "交易日期",
      dataIndex: "transaction_date",
      sorter: (a, b) => a.transaction_date.localeCompare(b.transaction_date),
    },
    { title: "账期", render: (_, i) => period(i), width: 220 },
    {
      title: "交易金额 (USD)",
      align: "right",
      render: (_, i) => <strong>{money(i.amount)}</strong>,
      sorter: (a, b) => Number(a.amount) - Number(b.amount),
    },
    {
      title: "广告抵扣",
      align: "right",
      render: (_, i) =>
        Number(i.credit_amount) > 0 ? money(i.credit_amount) : "—",
    },
    {
      title: "支付方式",
      render: (_, i) => methods[i.payment_method] ?? i.payment_method,
    },
    { title: "状态", render: (_, i) => status(i) },
    {
      title: "操作",
      fixed: "right",
      width: 100,
      render: (_, i) => (
        <Typography.Link onClick={() => open(i)}>查看明细</Typography.Link>
      ),
    },
  ];
  return (
    <PageShell page={page}>
      <Flex
        vertical
        gap={14}
        style={{ height: "100%", overflow: "auto", padding: 12 }}
      >
        {canCompare && (
          <Tabs
            activeKey={tab}
            onChange={(key) => {
              open(undefined);
              setTab(key);
            }}
            items={[
              { key: "list", label: "账单列表" },
              { key: "compare", label: "广告对账" },
              { key: "issues", label: "差异明细" },
            ]}
          />
        )}
        {canCompare && tab !== "list" ? (
          <Reconciliation
            issues={tab === "issues"}
            userId={String(me.data?.id)}
            open={open}
          />
        ) : (
          <>
            <Flex justify="space-between" align="center">
              <Typography.Title level={4} style={{ margin: 0 }}>
                ADS账单
              </Typography.Title>
              <Space>
                {data?.last_success && (
                  <Typography.Text type="secondary">
                    最近成功同步{" "}
                    {new Date(data.last_success).toLocaleString("zh-CN", {
                      timeZone: "Asia/Taipei",
                      hour12: false,
                    })}
                  </Typography.Text>
                )}
                <Button
                  onClick={() => void query.refetch()}
                  loading={query.isFetching}
                >
                  刷新
                </Button>
              </Space>
            </Flex>
            {data?.is_preview && (
              <Alert
                type="info"
                showIcon
                message="测试环境 · 以下为模拟账单，仅用于核对页面交互。紫鸟采集与定时同步已关闭。"
              />
            )}
            {query.isError &&
              (query.error instanceof BackendRequestError &&
              query.error.status === 403 ? (
                <Alert
                  type="info"
                  message="当前环境尚未开放 ADS 账单，或账号没有对应店铺的查看权限。"
                />
              ) : (
                <Alert type="error" message="账单加载失败，请稍后刷新" />
              ))}
            {!query.isError && (
              <>
                <Card size="small">
                  <Flex
                    wrap
                    gap={10}
                    align="center"
                    style={{ marginBottom: 18 }}
                  >
                    <Select
                      showSearch
                      optionFilterProp="label"
                      allowClear
                      placeholder="全部店铺"
                      style={{ width: 205 }}
                      options={
                        data?.stores.map((s) => ({
                          label: label(s.store_id),
                          value: s.store_id,
                        })) ?? []
                      }
                      value={filters.store}
                      onChange={(v) => update({ store: v })}
                    />
                    <Input
                      allowClear
                      placeholder="搜索账单号"
                      style={{ width: 160 }}
                      value={filters.search ?? ""}
                      onChange={(e) => update({ search: e.target.value })}
                    />
                    交易日期
                    <DatePicker.RangePicker
                      placeholder={["开始日期", "结束日期"]}
                      value={filters.dates ?? null}
                      onChange={(v) =>
                        update({ dates: v?.[0] && v[1] ? [v[0], v[1]] : null })
                      }
                    />
                    <Select
                      allowClear
                      placeholder="支付方式"
                      style={{ width: 115 }}
                      value={filters.method}
                      options={Object.entries(methods).map(
                        ([value, label]) => ({
                          value,
                          label,
                        }),
                      )}
                      onChange={(v) => update({ method: v })}
                    />
                    <Select
                      allowClear
                      placeholder="广告抵扣"
                      style={{ width: 110 }}
                      value={filters.credit}
                      options={[
                        { label: "有抵扣", value: "yes" },
                        { label: "无抵扣", value: "no" },
                      ]}
                      onChange={(v) => update({ credit: v })}
                    />
                    <Select
                      allowClear
                      placeholder="支付状态"
                      style={{ width: 110 }}
                      value={filters.status}
                      options={[
                        { label: "已支付", value: "PAID" },
                        { label: "待支付", value: "PENDING" },
                        { label: "支付失败", value: "FAILED" },
                      ]}
                      onChange={(v) => update({ status: v })}
                    />
                    <Button
                      onClick={() => {
                        setFilters({});
                        setCurrent(1);
                      }}
                    >
                      重置
                    </Button>
                  </Flex>
                  {data && (
                    <Metrics
                      items={[
                        ["交易金额合计 (USD)", sum(rows.map((i) => i.amount))],
                        ["账单数", rows.length],
                        ["信用卡已付账单净额", paid(card)],
                        ["余额已付账单净额", paid(balance)],
                        ["广告抵扣", sum(rows.map((i) => i.credit_amount))],
                      ]}
                    />
                  )}
                </Card>
                <ProTable<Invoice>
                  headerTitle={"账单列表 · " + rows.length + " 张"}
                  rowKey="id"
                  loading={query.isPending}
                  dataSource={rows}
                  columns={columns}
                  options={false}
                  search={false}
                  scroll={{ x: 1200 }}
                  size="middle"
                  pagination={{
                    current,
                    pageSize: size,
                    showSizeChanger: true,
                    showTotal: (n) => "共 " + n + " 张",
                    onChange: (p, n) => {
                      setSize(n);
                      setCurrent(p);
                    },
                  }}
                />
              </>
            )}
          </>
        )}
        {active && data && !query.isError && (
          <Detail
            key={active.id}
            invoice={active}
            store={label(active.store_id)}
            advertiser={stores.get(active.store_id)?.advertiser_id ?? "—"}
            close={() => open(undefined)}
          />
        )}
      </Flex>
    </PageShell>
  );
}
