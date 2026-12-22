import { Alert, Checkbox, DatePicker, Form, Input, Modal, Select } from "antd";
import { useEffect, useRef, useState } from "react";
import { backendRequest } from "@/api/backendApi";
import { formatSyncTaskOperationError } from "../syncTaskOperationMessages";

type Options = {
  stores: Record<string, string>;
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
  WFS_REPORT_INVALID_STORAGE_MONTH: "请选择已结束的月份，上月仓储费从本月 3 日起可补拉。",
  WFS_REPORT_RANGE_BLOCKED: "已有任务冲突或报表需人工复核，请重新预览。",
};

export default function WfsReportBackfillModal({
  configId,
  onCancel,
  onSubmitted,
}: {
  configId: string;
  onCancel: () => void;
  onSubmitted: () => void;
}) {
  const base = "/api/integrations/sync-configs/" + configId + "/wfs-report-";
  const [options, setOptions] = useState<Options>();
  const [stores, setStores] = useState<string[]>([]);
  const [types, setTypes] = useState<string[]>([]);
  const [period, setPeriod] = useState<[string, string]>();
  const [month, setMonth] = useState("");
  const [reason, setReason] = useState("");
  const [rows, setRows] = useState<PreviewRow[]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submission = useRef<string>(undefined);
  const settlement = types.includes("SETTLEMENT");
  const storage = types.includes("WFS_STORAGE_FEE");
  const ready =
    stores.length > 0 &&
    types.length > 0 &&
    (!settlement || period) &&
    (!storage || month) &&
    reason.trim();
  const blocked = rows?.some((row) => row.action === "conflict" || row.action === "review");

  useEffect(() => {
    const controller = new AbortController();
    backendRequest<Options>(base + "options", { signal: controller.signal })
      .then((result) => setOptions(result.data))
      .catch((err) => {
        if (!controller.signal.aborted) setError(formatSyncTaskOperationError(err));
      });
    return () => controller.abort();
  }, [base]);

  const submit = async () => {
    if (!ready || busy || blocked) return;
    const selection = {
      store_ids: stores,
      ...(settlement && period ? { settlement: { start: period[0], end: period[1] } } : {}),
      ...(storage ? { storage_month: month } : {}),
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
        {options && options.schedule_cron !== "*/5 * * * *" && (
          <Alert
            type="info"
            message={
              options.schedule_cron
                ? "建议每 5 分钟推进一次。上海 01:00 前只推进已有任务，只设 00:30 会错过自动排期。"
                : "定时未开启。每次手动补拉只推进到期步骤，可稍后按原范围再次执行。"
            }
          />
        )}
        <Form.Item label="店铺" name="stores" required>
          <Select
            mode="multiple"
            placeholder="选择要补拉的店铺"
            loading={!options && !error}
            options={Object.entries(options?.stores ?? {}).map(([value, label]) => ({ value, label }))}
            onChange={setStores}
          />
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
          <Form.Item name="month" label="仓储费自然月" required>
            <DatePicker picker="month" onChange={(v) => setMonth(v?.format("YYYY-MM") ?? "")} />
          </Form.Item>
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
            <li key={row.store_code + row.report_type}>
              {row.store_code} · {row.report_type === "SETTLEMENT" ? "结算" : "仓储"} · {row.start} ～{" "}
              {row.end} · {actions[row.action]}
            </li>
          ))}
        </ul>
      )}
      {error && <Alert type="error" message={error} />}
    </Modal>
  );
}
