/** Filter toolbar for the read-only operations performance report. */
import { DatePicker, Radio, Select } from "antd";
import dayjs from "dayjs";
import { useMemo } from "react";
import ResetButton from "@/components/report-table/ResetButton";
import { disableFutureDate } from "@/shared/date/disableFutureDate";
import {
  PERFORMANCE_REPORT_PERIODS,
  type PerformanceReportPeriod,
  type PerformanceReportStoreOption,
} from "@/pages/sales/performance-report/performanceReportTypes";
import { describePerformanceRange, type PerformanceReportRange } from "@/pages/sales/performance-report/performanceReportPeriod";

export interface PerformanceReportToolbarProps {
  period: PerformanceReportPeriod;
  anchorDate: string;
  range: PerformanceReportRange;
  storeId?: string;
  ownerRef?: string;
  canViewAll: boolean;
  storeOptions: PerformanceReportStoreOption[];
  ownerOptions: string[];
  onPeriodChange: (period: PerformanceReportPeriod) => void;
  onAnchorDateChange: (anchorDate: string) => void;
  onStoreChange: (storeId?: string) => void;
  onOwnerChange: (ownerRef?: string) => void;
  onReset: () => void;
}

const SELECT_POPUP_CLASS = { popup: { root: "performance-report__select-dropdown" } };

function PerformanceReportToolbar({
  period,
  anchorDate,
  range,
  storeId,
  ownerRef,
  canViewAll,
  storeOptions,
  ownerOptions,
  onPeriodChange,
  onAnchorDateChange,
  onStoreChange,
  onOwnerChange,
  onReset,
}: PerformanceReportToolbarProps) {
  const storeSelectOptions = useMemo(() => {
    const options = storeOptions.map((store) => ({
      value: store.store_id,
      label: store.store_name ? `${store.store_name}（${store.store_id}）` : store.store_id,
    }));
    if (storeId && !options.some((option) => option.value === storeId)) {
      options.unshift({ value: storeId, label: `${storeId}（当前筛选）` });
    }
    return options;
  }, [storeId, storeOptions]);

  const ownerSelectOptions = useMemo(() => {
    const options = ownerOptions.map((owner) => ({ value: owner, label: owner }));
    if (ownerRef && !options.some((option) => option.value === ownerRef)) {
      options.unshift({ value: ownerRef, label: `${ownerRef}（当前筛选）` });
    }
    return options;
  }, [ownerOptions, ownerRef]);

  const datePicker = period === "month" ? (
    <DatePicker
      className="performance-report__date-picker"
      aria-label="业务月份"
      picker="month"
      allowClear={false}
      format="YYYY-MM"
      value={dayjs(anchorDate)}
      disabledDate={disableFutureDate}
      onChange={(value) => {
        if (value) onAnchorDateChange(value.startOf("month").format("YYYY-MM-DD"));
      }}
    />
  ) : (
    <DatePicker
      className="performance-report__date-picker"
      aria-label={period === "week" ? "业务周参考日" : "业务日期"}
      allowClear={false}
      format="YYYY-MM-DD"
      value={dayjs(anchorDate)}
      disabledDate={disableFutureDate}
      onChange={(value) => {
        if (value) onAnchorDateChange(value.format("YYYY-MM-DD"));
      }}
    />
  );

  return (
    <div className="performance-report__toolbar" role="search" aria-label="运营业绩报表筛选">
      <Radio.Group
        className="performance-report__period-switch"
        aria-label="报表周期"
        optionType="button"
        buttonStyle="solid"
        value={period}
        options={PERFORMANCE_REPORT_PERIODS}
        onChange={(event) => onPeriodChange(event.target.value as PerformanceReportPeriod)}
      />
      {datePicker}
      <span className="performance-report__range-hint" data-testid="performance-period-range">
        {describePerformanceRange(period, range)}
      </span>
      <Select
        className="performance-report__select"
        classNames={SELECT_POPUP_CLASS}
        aria-label="店铺"
        placeholder="全部店铺"
        allowClear
        showSearch
        optionFilterProp="label"
        value={storeId}
        options={storeSelectOptions}
        onChange={(value) => onStoreChange(typeof value === "string" && value ? value : undefined)}
      />
      {canViewAll && (
        <Select
          className="performance-report__select"
          classNames={SELECT_POPUP_CLASS}
          aria-label="负责人"
          placeholder="全部负责人"
          allowClear
          showSearch
          optionFilterProp="label"
          value={ownerRef}
          options={ownerSelectOptions}
          onChange={(value) => onOwnerChange(typeof value === "string" && value ? value : undefined)}
        />
      )}
      <ResetButton onClick={onReset} />
    </div>
  );
}

export default PerformanceReportToolbar;
