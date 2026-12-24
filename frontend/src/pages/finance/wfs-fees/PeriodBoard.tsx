import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ReviewActions, ReviewLabel } from "./ReviewActions";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Space, Tag, Tooltip } from "antd";
import type { ProColumns } from "@ant-design/pro-components";
import { backendRequest } from "@/api/backendApi";
import ReportFacetSelect from "@/shared/report-filters";
import ResetButton from "@/components/report-table/ResetButton";
import FinanceBoardFrame, { FinMoney } from "../FinanceBoardFrame";
import BoardTable from "../payout-recon/BoardTable";
import { collapsePeriodValues, expandPeriodValues, periodPickerOptions } from "../order-review/orderReviewView";
import { type ApiBillPeriod, ROOT_KEY, num, wfsErrorText, useFeeTypes } from "./wfsFeesApi";

const labels = {
  edit_conflict: "编辑待复核",
  matched: "总额一致",
  diff: "超出容差",
  bill_only: "仅账单",
  report_only: "仅报表",
  unassigned: "未归期",
  pending_period: "账期待更新",
  currency_error: "币种异常",
  no_fees: "暂无费用",
  missing_report: "缺少报表",
};
type Status = keyof typeof labels;
interface Amounts {
  bill_amount: string | null;
  report_amount: string | null;
  delta: string | null;
  bill_rows: number;
  report_rows: number;
  status: Status;
}
interface Category extends Amounts {
  fee_type: string;
  verified_reason: string | null;
}
export interface Period extends Amounts {
  review_status: string;
  review_version: number;
  snapshot: string;
  rule_version: string | null;
  first_actor: string | null;
  final_actor: string | null;
  review_comment: string;
  closed: boolean;
  changed_after_review: boolean;
  blocker: string | null;
  final_blocker: string | null;
  can_finalize: boolean;
  bill_month: string | null;
  store_id: string;
  store_code: string;
  report_key: string | null;
  report_date: string | null;
  period_start_date: string | null;
  period_end_date: string | null;
  original_total: string | null;
  edited_rows: number;
  differences: number;
  unresolved: number;
  categories: Category[];
  missing_sources: string[];
}
interface Result {
  months: string[];
  items: Period[];
  total: number;
  counts: Partial<Record<Status, number>>;
}

function usePeriods(params: URLSearchParams) {
  const query = params.toString();
  return useQuery({
    queryKey: [...ROOT_KEY, "reconciliation", query],
    retry: false,
    queryFn: async () => (await backendRequest<Result>(`/api/finance/wfs-fees/periods/reconciliation?${query}`)).data,
  });
}

function amountColumns<T extends Amounts>(): ProColumns<T>[] {
  return (["bill_amount", "report_amount", "delta"] as const).map((key, i) => ({
    key,
    title: ["账单金额", "生效合计", "差额"][i],
    width: 122,
    align: "right",
    render: (_, row) => (
      <Tooltip title={row[key] == null ? "缺少可比较数据" : `USD ${row[key]}`}>
        <span>
          <FinMoney value={num(row[key])} cur="USD" />
        </span>
      </Tooltip>
    ),
  }));
}

function badge(row: Amounts) {
  const color =
    row.status === "matched"
      ? "green"
      : row.status === "diff"
        ? "red"
        : row.status === "no_fees"
          ? "default"
          : "orange";
  return (
    <Tag bordered={false} color={color}>
      {labels[row.status]}
    </Tag>
  );
}

export function PeriodList({
  periods,
  actions,
  notice,
}: {
  periods: ApiBillPeriod[];
  actions: ReactNode;
  notice: ReactNode;
}) {
  const [params, navigate] = useSearchParams();
  const stores = params.getAll("store_id");
  const options = periods.flatMap((p) =>
    p.report_key && p.report_date
      ? [
          {
            store_id: p.store_id,
            store_name: p.store_code,
            period_key: p.report_key,
            report_date: p.report_date,
          },
        ]
      : [],
  );
  const names = new Map(periods.map((p) => [p.store_id, p.store_code]));
  const latest = options.find((p) => !stores.length || stores.includes(p.store_id))?.report_date;
  const chosen = collapsePeriodValues(params.getAll("period"), options, stores);
  const filters = new URLSearchParams();
  for (const [key, value] of params)
    if (["store_id", "period", "month", "status", "review_status", "finalizable", "page", "page_size"].includes(key))
      filters.append(key, value);
  const result = usePeriods(filters);
  const [selected, setSelected] = useState<React.Key[]>([]);
  const keyOf = (p: Period) => JSON.stringify([p.store_id, p.report_key]);
  const chosenRows = (result.data?.items ?? []).filter((p) => selected.includes(keyOf(p)));
  const active =
    result.data?.items.some((p) => p.rule_version) || params.has("finalizable") || params.has("review_status");
  const current = Number(params.get("page")) || 1;
  const size = Number(params.get("page_size")) || 50;
  const wrapper = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const body = wrapper.current?.querySelector(".ant-table-body");
    if (body && result.data) body.scrollTop = Number(params.get("offset")) || 0;
  }, [params, result.data]);

  function set(values: Record<string, string[]>) {
    const next = new URLSearchParams(filters);
    setSelected([]);
    next.delete("page");
    for (const [key, list] of Object.entries(values)) {
      next.delete(key);
      list.forEach((v) => next.append(key, v));
    }
    navigate(next, { replace: true });
  }
  function open(p: Period, view: string) {
    const next = new URLSearchParams(filters);
    next.set("view", view);
    next.set("store", p.store_id);
    next.set("key", p.report_key ?? "");
    next.set("offset", String(wrapper.current?.querySelector(".ant-table-body")?.scrollTop ?? 0));
    navigate(next);
  }
  const columns: ProColumns<Period>[] = [
    { key: "store", title: "店铺", width: 100, fixed: "left", render: (_, p) => p.store_code },
    { key: "date", title: "账单日", width: 110, fixed: "left", render: (_, p) => p.report_date ?? "未归期" },
    { key: "month", title: "账单月", width: 92, dataIndex: "bill_month" },
    {
      key: "period",
      title: "账期",
      width: 198,
      render: (_, p) => (p.period_start_date ? `${p.period_start_date} 至 ${p.period_end_date ?? "—"}` : "—"),
    },
    ...amountColumns<Period>(),
    {
      key: "original",
      title: "报表原额",
      width: 125,
      align: "right",
      render: (_, p) => <FinMoney value={num(p.original_total)} cur="USD" />,
    },
    { key: "edited", title: "已编辑", width: 86, dataIndex: "edited_rows" },
    {
      key: "status",
      title: "对账状态",
      width: 112,
      render: (_, p) => (
        <Tooltip
          title={p.missing_sources
            .map((s) => ({ storage: "仓储费", inbound: "入库运输费", settlement: "结算报表" })[s])
            .join("、")}
        >
          {badge(p)}
        </Tooltip>
      ),
    },
    {
      key: "diff",
      title: "分类差异",
      width: 96,
      render: (_, p) =>
        p.differences ? (
          <Button type="link" size="small" onClick={() => open(p, "diff")}>
            {p.differences} 类
          </Button>
        ) : (
          "—"
        ),
    },
    { key: "approval", title: "审批状态", width: 120, render: (_, p) => <ReviewLabel p={p} /> },
    { key: "count", title: "报表笔数", width: 94, dataIndex: "report_rows" },
    { key: "todo", title: "待归属", width: 90, dataIndex: "unresolved" },
    {
      key: "actions",
      title: "操作",
      width: active ? 236 : 130,
      fixed: "right",
      render: (_, p) => (
        <Space size={0}>
          {p.rule_version && <ReviewActions rows={[p]} onDone={() => setSelected([])} />}
          <Button type="link" size="small" onClick={() => open(p, "lines")}>
            详情
          </Button>
          <Button type="link" size="small" onClick={() => open(p, "categories")}>
            分类对账
          </Button>
        </Space>
      ),
    },
  ];
  const toolbar = (
    <>
      <Button type="primary">账期列表</Button>
      <Button onClick={() => navigate({ view: "lines" })}>费用明细</Button>
      <ReportFacetSelect
        mode="multiple"
        ariaLabel="店铺"
        placeholder="店铺"
        value={stores}
        unit="家"
        options={Array.from(names, ([value, label]) => ({ value, label }))}
        onChange={(v) => set({ store_id: Array.isArray(v) ? v : [], period: [] })}
      />
      <ReportFacetSelect
        mode="multiple"
        ariaLabel="账期"
        placeholder="账期"
        value={chosen}
        unit="期"
        popupWidth={330}
        options={periodPickerOptions(options, stores, latest)}
        onChange={(v) => set({ period: expandPeriodValues(Array.isArray(v) ? v : [], options, stores) })}
      />
      <ReportFacetSelect
        ariaLabel="账单月"
        placeholder="账单月"
        value={params.get("month") ?? undefined}
        options={(result.data?.months ?? []).map((value) => ({ value, label: value }))}
        onChange={(v) => set({ month: typeof v === "string" ? [v] : [] })}
      />
      <ReportFacetSelect
        ariaLabel="对账状态"
        placeholder="对账状态"
        value={params.get("status") ?? undefined}
        options={Object.entries(labels).map(([value, label]) => ({ value, label }))}
        onChange={(v) => set({ status: typeof v === "string" ? [v] : [] })}
      />
      {active && (
        <>
          <ReportFacetSelect
            ariaLabel="审批状态"
            placeholder="审批状态"
            value={params.get("review_status") ?? undefined}
            options={Object.entries({
              pending: "待初审",
              auto_first: "自动初审",
              first_passed: "人工初审",
              final_passed: "已终审",
              rejected: "已退回",
            }).map(([value, label]) => ({ value, label }))}
            onChange={(v) => set({ review_status: typeof v === "string" ? [v] : [] })}
          />
          <Checkbox
            checked={params.has("finalizable")}
            onChange={(e) => set({ finalizable: e.target.checked ? ["true"] : [] })}
          >
            仅看可终审
          </Checkbox>
          <ReviewActions rows={chosenRows} batch onDone={() => setSelected([])} />
        </>
      )}
      <ResetButton
        onClick={() => {
          setSelected([]);
          navigate({}, { replace: true });
        }}
      />
      {actions}
    </>
  );
  const counts = result.data?.counts ?? {};
  return (
    <div className="fin-wfs__periods" ref={wrapper}>
      <FinanceBoardFrame
        title="WFS 费用明细"
        subtitle="账期对账 · USD · 差额为账单金额减生效合计"
        preview={false}
        loading={result.isPending}
        toolbar={toolbar}
        summary={
          <>
            <div className="fin-wfs__stats">
              <Button type={!params.has("status") ? "primary" : "default"} onClick={() => set({ status: [] })}>
                全部账期 {Object.values(counts).reduce((a, b) => a + b, 0)}
              </Button>
              {(Object.keys(labels) as Status[])
                .filter((s) => counts[s] || params.get("status") === s)
                .map((s) => (
                  <Button
                    key={s}
                    type={params.get("status") === s ? "primary" : "default"}
                    onClick={() => set({ status: [s] })}
                  >
                    {labels[s]} {counts[s] ?? 0}
                  </Button>
                ))}
            </div>
            {notice}
          </>
        }
      >
        {result.error ? (
          <Alert
            showIcon
            type="error"
            message={wfsErrorText(result.error)}
            action={<Button onClick={() => void result.refetch()}>重试</Button>}
          />
        ) : (
          <BoardTable<Period>
            label="WFS 账期对账"
            rowKey={keyOf}
            rowSelection={
              active
                ? {
                    selectedRowKeys: selected,
                    onChange: (keys) => setSelected(keys),
                    getCheckboxProps: (p) => ({ disabled: !p.rule_version || p.closed }),
                  }
                : undefined
            }
            rows={result.data?.items ?? []}
            columns={columns}
            resizeKey="finance-wfs-periods"
            pageSize={size}
            emptyTitle="没有账期"
            emptyText="请检查当前筛选条件或账单同步情况"
            serverPage={{
              current,
              pageSize: size,
              total: result.data?.total ?? 0,
              pageSizeOptions: ["20", "50", "100"],
              onChange: (p, n) => set({ page: [String(n === size ? p : 1)], page_size: [String(n)] }),
            }}
          />
        )}
      </FinanceBoardFrame>
    </div>
  );
}

export function PeriodDetail({ children }: { children: ReactNode }) {
  const [params, navigate] = useSearchParams();
  const [onlyDiff, setOnlyDiff] = useState(params.get("view") === "diff");
  const categories = params.get("view") !== "lines";
  const store = params.get("store")!;
  const key = params.get("key");
  const query = new URLSearchParams({ store_id: store });
  if (key) query.set("report_key", key);
  else query.set("status", "unassigned");
  const result = usePeriods(query);
  const types = useFeeTypes();
  const p = result.data?.items[0];
  function go(view: string, fee?: string) {
    const next = new URLSearchParams(params);
    next.set("view", view);
    if (fee) next.set("fee", fee);
    else next.delete("fee");
    navigate(next);
  }
  function back() {
    const next = new URLSearchParams(params);
    for (const field of ["view", "store", "key", "fee"]) next.delete(field);
    navigate(next);
  }
  const columns: ProColumns<Category>[] = [
    {
      key: "type",
      title: "费用类型",
      width: 205,
      render: (_, c) => types.data?.find((t) => t.code === c.fee_type)?.name ?? c.fee_type,
    },
    ...amountColumns<Category>(),
    { key: "bill", title: "账单笔数", width: 90, dataIndex: "bill_rows" },
    { key: "report", title: "报表笔数", width: 90, dataIndex: "report_rows" },
    { key: "status", title: "状态", width: 110, render: (_, c) => badge(c) },
    { key: "reason", title: "核实说明", width: 170, ellipsis: true, dataIndex: "verified_reason" },
    {
      key: "action",
      title: "操作",
      width: 105,
      fixed: "right",
      render: (_, c) => (
        <Button type="link" onClick={() => go("lines", c.fee_type)}>
          查看明细
        </Button>
      ),
    },
  ];
  return (
    <div className="fin-wfs__detail">
      <div className="fin-wfs__context">
        <Button onClick={back}>← 返回账期列表</Button>
        <strong>
          {p?.store_code ?? store} · {p?.report_date ?? (key ? "账期" : "未归期")}
        </strong>
        <Button type={categories ? "default" : "primary"} onClick={() => go("lines")}>
          费用明细
        </Button>
        <Button type={categories ? "primary" : "default"} onClick={() => go("categories")}>
          费用分类对账
        </Button>
        {p && (
          <>
            <span>
              账单 <FinMoney value={num(p.bill_amount)} cur="USD" />
            </span>
            <span>
              生效 <FinMoney value={num(p.report_amount)} cur="USD" />
            </span>
            <span>
              差额 <FinMoney value={num(p.delta)} cur="USD" />
            </span>
            {badge(p)}
            {p.rule_version && (
              <>
                <ReviewLabel p={p} />
                <ReviewActions rows={[p]} />
              </>
            )}
            {!categories && p.differences > 0 && (
              <Button type="link" onClick={() => go("diff")}>
                查看差异（{p.differences} 类）
              </Button>
            )}
          </>
        )}
      </div>
      {result.error ? (
        <Alert type="error" message={wfsErrorText(result.error)} />
      ) : !p ? (
        <Alert type="info" message={result.isPending ? "正在加载账期" : "账期已变更，请返回列表刷新"} />
      ) : categories ? (
        <FinanceBoardFrame
          title="费用分类对账"
          preview={false}
          toolbar={
            <Checkbox checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)}>
              只看差异
            </Checkbox>
          }
        >
          <BoardTable<Category>
            label="费用分类对账"
            rowKey="fee_type"
            rows={p.categories.filter((c) => !onlyDiff || c.status !== "matched")}
            columns={columns}
            pageSize={20}
            emptyTitle={onlyDiff ? "没有分类差异" : "暂无分类数据"}
            emptyText="可返回查看账期明细"
          />
        </FinanceBoardFrame>
      ) : (
        children
      )}
    </div>
  );
}
