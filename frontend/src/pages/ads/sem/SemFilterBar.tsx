/**
 * SEM 两页共用的筛选条（Rocky 2026-12-01）：按日 / 周 / 月 / 年 一个下拉 + 日期区间（默认当月 1 日到今天）+ 店铺 + 币种 + 重置。
 * 只用公共组件：ReportFacetSelect、ReportDateRangePicker、ResetButton。
 */
import dayjs, { type Dayjs } from "dayjs";
import type { ReactNode } from "react";
import ResetButton from "@/components/report-table/ResetButton";
import ReportDateRangePicker from "@/shared/date/ReportDateRangePicker";
import ReportFacetSelect from "@/shared/report-filters";
import { CURRENCY_TEXT, GRANULARITY_TEXT, type Currency, type Granularity, type SemBaseFilter } from "./semApi";

export interface SemFilterBarProps {
  value: SemBaseFilter;
  /** 店铺选项：[店铺 ID, 店铺名]，名称来自统一店铺表 */
  stores: [string, string][];
  onChange: (patch: Partial<SemBaseFilter>) => void;
  onReset: () => void;
  /** 本页自己的筛选（放在店铺、币种后面、重置前面） */
  extra?: ReactNode;
}

function SemFilterBar({ value, stores, onChange, onReset, extra }: SemFilterBarProps) {
  const range: [Dayjs, Dayjs] = [dayjs(value.start), dayjs(value.end)];
  return (
    <>
      <ReportFacetSelect ariaLabel="时间粒度" placeholder="按日" value={value.granularity} showSearch={false} allowClear={false}
        options={(Object.keys(GRANULARITY_TEXT) as Granularity[]).map((key) => ({ value: key, label: GRANULARITY_TEXT[key] }))}
        onChange={(next) => { if (typeof next === "string") onChange({ granularity: next as Granularity }); }} />
      <ReportDateRangePicker aria-label="日期区间" allowClear={false} value={range}
        onChange={(next) => { if (next?.[0] && next[1]) onChange({ start: next[0].format("YYYY-MM-DD"), end: next[1].format("YYYY-MM-DD") }); }} />
      <ReportFacetSelect mode="multiple" ariaLabel="店铺" placeholder="店铺" unit="家" value={value.storeIds}
        options={stores.map(([id, name]) => ({ value: id, label: name }))}
        onChange={(next) => onChange({ storeIds: Array.isArray(next) ? next : [] })} />
      <ReportFacetSelect ariaLabel="币种" placeholder="美元" value={value.currency} showSearch={false} allowClear={false}
        options={(Object.keys(CURRENCY_TEXT) as Currency[]).map((key) => ({ value: key, label: CURRENCY_TEXT[key] }))}
        onChange={(next) => { if (next === "USD" || next === "CNY") onChange({ currency: next }); }} />
      {extra}
      <ResetButton onClick={onReset} />
    </>
  );
}

export default SemFilterBar;
