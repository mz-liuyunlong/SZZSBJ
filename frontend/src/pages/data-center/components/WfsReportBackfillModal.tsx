import { Alert, Button, Checkbox, DatePicker, Form, Input, Modal, Select } from "antd";
import dayjs from "dayjs";
import { useEffect, useRef, useState } from "react";
import { backendRequest } from "@/api/backendApi";
import { formatSyncTaskOperationError } from "../syncTaskOperationMessages";

type StoragePeriod = {
  store_id: string;
  start: string;
  end: string;
  state: "missing" | "covered" | "partial" | "active" | "review";
};
const rangeKey = (row: StoragePeriod) => row.start + " ～ " + row.end;
const states = {
  missing: "待拉",
  covered: "已覆盖",
  partial: "部分重叠",
  active: "处理中",
  review: "待核",
};
type Options = {
  stores: Record<string, string>;
  store_names?: Record<string, string>;
  storage_periods?: StoragePeriod[];
  diagnostic: string | null;
  schedule_cron: string | null;
};
type PreviewRow = {
  store_id: string;
  store_code: string;
  report_type: "SETTLEMENT" | "WFS_STORAGE_FEE";
  start: string;
  end: string;
  action: keyof typeof actions;
};
const actions = {
  check_provider: "先查已有报表，缺少时申请",
  resume: "续跑已有任务",
  imported: "已导入",
  empty: "已有空报表",
  conflict: "同类其他期间正在运行",
  review: "需人工复核",
};
const errors: Record<string, string> = {
  WFS_REPORT_GRANTED_STORES_NOT_READY: "已授权店铺中没有可运行的店铺，请核对网关授权和系统店铺映射。",
  WFS_REPORT_PREVIEW_CHANGED: "店铺映射或期间已变更，请重新预览。",
  WFS_REPORT_ALLOWLIST_EMPTY: "尚未配置 WFS 公共网关试点店铺，旧线路白名单也为空。",
  WFS_REPORT_HOSTS_MISSING: "白名单店铺缺少已配置的子服务器，请联系线路负责人。",
  WFS_REPORT_MAPPING_MISSING: "可用线路与店铺映射不匹配。",
  WALMART_FINANCE_ROUTE_INVALID: "财务 WFS 网关选店配置无效，请联系配置负责人。",
  WFS_STORE_SERVER_V3_REQUIRED: "当前网关模式不支持已登记的财务子服务器线路。",
  DATA_SCOPE_DENIED: "当前账号没有所选店铺的执行权限。",
  WFS_REPORT_INVALID_SETTLEMENT_RANGE: "结算报表限已结束的洛杉矶业务日，含首尾最多 45 天。",
  WFS_REPORT_INVALID_STORAGE_PERIOD: "账期已变化，请重新打开补拉窗口选择实际结算账期。",
  WFS_REPORT_RANGE_BLOCKED: "已有任务冲突或报表需人工复核，请重新预览。",
};

export default function WfsReportBackfillModal({
  configId,
  preset,
  onCancel,
  onSubmitted,
}: {
  configId: string;
  preset?: { stores: string[]; settlement?: [string, string]; storage?: [string, string] };
  onCancel: () => void;
  onSubmitted: () => void;
}) {
  const base = "/api/integrations/sync-configs/" + configId + "/wfs-report-";
  const [form] = Form.useForm();
  const [options, setOptions] = useState<Options>();
  const [stores, setStores] = useState<string[]>([]);
  const [types, setTypes] = useState<string[]>([]);
  const [period, setPeriod] = useState<[string, string]>();
  const [ranges, setRanges] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [rows, setRows] = useState<PreviewRow[]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submission = useRef<string>(undefined);
  const choices = Object.entries(options?.stores ?? {})
    .map(([value, code]) => {
      const name = options?.store_names?.[value];
      const label = name
        ? name.startsWith(code)
          ? name
          : code + " · " + name
        : code + " · " + value + "（店铺维表无此店）";
      return { value, label };
    })
    .sort((a, b) => a.label.localeCompare(b.label));
  const periods = (options?.storage_periods ?? []).filter((p) => stores.includes(p.store_id));
  const groups = new Map<string, StoragePeriod[]>();
  for (const p of periods) {
    const key = rangeKey(p);
    groups.set(key, [...(groups.get(key) ?? []), p]);
  }
  const rangeOptions = Array.from(groups, ([value, entries]) => {
    const counts = Object.entries(states).flatMap(([state, label]) => {
      const count = entries.filter((p) => p.state === state).length;
      return count ? [label + " " + count + " 店"] : [];
    });
    return {
      value,
      label: value + " · " + counts.join("，"),
      disabled: !entries.some((p) => p.state === "missing"),
    };
  }).sort((a, b) => b.value.localeCompare(a.value));
  const selected = periods
    .filter((p) => ranges.includes(rangeKey(p)) && p.state === "missing")
    .map(({ store_id, start, end }) => ({ store_id, start, end }));
  const noPeriod = stores.filter((id) => !periods.some((p) => p.store_id === id));

  const settlement = types.includes("SETTLEMENT");
  const storage = types.includes("WFS_STORAGE_FEE");
  const ready =
    stores.length > 0 &&
    types.length > 0 &&
    (!settlement || period) &&
    !!options && !options.diagnostic && (!storage || selected.length > 0) &&
    (!storage || selected.length + (settlement ? stores.length : 0) <= 200) &&
    reason.trim();
  const blocked = rows?.some(
    (row) =>
      row.action === "conflict" ||
      row.action === "review" ||
      (row.report_type === "WFS_STORAGE_FEE" && row.action !== "check_provider")
  );

  useEffect(() => {
    const controller = new AbortController();
    backendRequest<Options>(base + "options", { signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        setOptions(data);
        if (preset) {
          const ids = preset.stores.filter((id) => Object.hasOwn(data.stores, id));
          if (ids.length !== preset.stores.length) {
            setError("部分店铺不在当前授权或线路范围，已排除，请重新核对。");
          }
          const dates = preset.settlement;
          const storageRange = preset.storage;
          const available = data.storage_periods?.find((p) =>
            ids.includes(p.store_id) && p.state === "missing" &&
            p.start === storageRange?.[0] && p.end === storageRange?.[1]);
          const selectedTypes = [...(dates ? ["SETTLEMENT"] : []), ...(available ? ["WFS_STORAGE_FEE"] : [])];
          const keys = available ? [rangeKey(available)] : [];
          setStores(ids);
          setTypes(selectedTypes);
          setPeriod(dates);
          setRanges(keys);
          form.setFieldsValue({
            stores: ids, types: selectedTypes, storagePeriods: keys,
            range: dates?.map((value) => dayjs(value)),
          });
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(formatSyncTaskOperationError(err));
      });
    return () => controller.abort();
  }, [base, form, preset]);

  const submit = async () => {
    if (!ready || busy || blocked) return;
    const selection = {
      store_ids: stores,
      ...(settlement && period ? { settlement: { start: period[0], end: period[1] } } : {}),
      ...(storage ? { storage_periods: selected } : {}),
    };
    setBusy(true);
    setError("");
    try {
      if (rows) {
        submission.current ??= Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
        const confirmed = rows.map(({ store_id, store_code, report_type, start, end }) => ({
          store_id,
          store_code,
          report_type,
          start,
          end,
        }));
        await backendRequest(base + "backfill", {
          method: "POST",
          body: JSON.stringify({
            ...selection,
            reason: reason.trim(),
            confirmed,
            idempotency_key: submission.current,
          }),
        });
        onSubmitted();
      } else {
        const response = await backendRequest<PreviewRow[]>(base + "preview", {
          method: "POST",
          body: JSON.stringify(selection),
        });
        setRows(response.data);
      }
    } catch (err) {
      setRows(undefined);
      setError(errors[(err as Error).message] ?? formatSyncTaskOperationError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      title="补拉 WFS 费用报表"
      onCancel={onCancel}
      maskClosable={!busy}
      closable={!busy}
      keyboard={!busy}
      onOk={submit}
      okText={rows ? "确认补拉" : "预览范围"}
      confirmLoading={busy}
      cancelButtonProps={{ disabled: busy }}
      okButtonProps={{ disabled: !ready || blocked || !!options?.diagnostic }}
    >
      <Form
        form={form}
        layout="vertical"
        disabled={busy}
        onValuesChange={() => {
          submission.current = undefined;
          setRows(undefined);
          setError("");
        }}
      >
        {options?.diagnostic && (
          <Alert type="warning" message={errors[options.diagnostic] ?? options.diagnostic} />
        )}
        {options && (
          <Alert
            type="info"
            message={
              options.schedule_cron && options.schedule_cron !== "*/5 * * * *"
                ? "本次补拉确认一次即可，后台自动跟进。日常定时只设 00:30 会错过自动排期。"
                : "确认一次即可关闭窗口。后台自动跟进所选报表，无需开启日常定时。请在任务记录查看入库结果或待核原因。"
            }
          />
        )}
        <Form.Item
          label="店铺"
          required
          extra={choices.length === 1 ? "当前仅 1 家可用，请核对 WFS 线路及账号店铺权限。" : undefined}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Form.Item name="stores" noStyle>
              <Select
                mode="multiple"
                showSearch
                allowClear
                optionFilterProp="label"
                maxTagCount={2}
                style={{ flex: 1, minWidth: 0 }}
                placeholder="按店铺代码或中文名搜索，可多选"
                loading={!options && !error}
                options={choices}
                onChange={(ids: string[]) => {
                  setStores(ids);
                  const remaining = ranges.filter((key) =>
                    groups.get(key)?.some((p) => ids.includes(p.store_id) && p.state === "missing")
                  );
                  form.setFieldValue("storagePeriods", remaining);
                  setRanges(remaining);
                }}
              />
            </Form.Item>
            <Button
              disabled={
                busy || !choices.length || choices.length > 100 || stores.length === choices.length
              }
              onClick={() => {
                const ids = choices.map(({ value }) => value);
                form.setFieldValue("stores", ids);
                setStores(ids);
                submission.current = undefined;
                setRows(undefined);
                setError("");
              }}
            >
              全选（{choices.length}）
            </Button>
          </div>
        </Form.Item>
        <Form.Item label="报表类型" name="types" required>
          <Checkbox.Group
            onChange={(v) => setTypes(v.map(String))}
            options={[
              { label: "结算报表", value: "SETTLEMENT" },
              { label: "仓储费报表", value: "WFS_STORAGE_FEE" },
            ]}
          />
        </Form.Item>
        {settlement && (
          <Form.Item name="range" label="结算起止日期（最多 45 天）" required>
            <DatePicker.RangePicker onChange={(v, labels) => setPeriod(v ? labels : undefined)} />
          </Form.Item>
        )}
        {storage && (
          <Form.Item
            name="storagePeriods"
            label="仓储费结算账期"
            required
            extra={
              stores.length === 0
                ? "请先选择店铺"
                : noPeriod.length
                  ? "暂无已结束的实际账期：" + noPeriod.map((id) => options?.stores[id]).join("、")
                  : "仅补拉所选账期中缺少明细的店铺。已覆盖、处理中或部分重叠的店铺自动跳过。"
            }
          >
            <Select
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="选择已结束的账期，可多选"
              disabled={busy || !stores.length}
              options={rangeOptions}
              notFoundContent="暂无可选账期"
              onChange={setRanges}
            />
          </Form.Item>
        )}
        {storage && selected.length + (settlement ? stores.length : 0) > 200 && (
          <Alert type="warning" message="每次最多 200 份报表，请减少店铺或账期。" />
        )}
        <Form.Item name="reason" label="补拉原因" required>
          <Input.TextArea
            rows={2}
            maxLength={1000}
            onChange={(event) => setReason(event.target.value)}
          />
        </Form.Item>
      </Form>
      {rows && (
        <ul aria-label="实际补拉范围">
          {rows.map((row) => (
            <li key={[row.store_id, row.report_type, row.start, row.end].join("/")}>
              {choices.find((choice) => choice.value === row.store_id)?.label ?? row.store_code} ·{" "}
              {row.report_type === "SETTLEMENT" ? "结算" : "仓储"} · {row.start} ～ {row.end} ·{" "}
              {actions[row.action]}
            </li>
          ))}
        </ul>
      )}
      {error && <Alert type="error" message={error} />}
    </Modal>
  );
}
