import { requestId } from "./requestId";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Input, Modal, Space, Table, Tooltip, Typography } from "antd";
import { backendRequest } from "@/api/backendApi";
import { FinMoney } from "../FinanceBoardFrame";
import { ROOT_KEY, type ApiLine, num, wfsErrorText } from "./wfsFeesApi";

interface Preview {
  original: string;
  before: string;
  after: string;
  preview_token: string;
  category_before: string | null;
  category_after: string | null;
  delta_before: string | null;
  delta_after: string | null;
  portions: { line_id: string; msku: string; before: string; after: string }[];
}
interface Entry {
  version: number;
  actor: string;
  action: "edit" | "revoke";
  created_at: string;
  reason: string;
  evidence: string;
  preview: Preview;
}
const money = (value: string | null) => (
  <Tooltip title={value}>
    <span>
      <FinMoney cur="USD" value={num(value)} />
    </span>
  </Tooltip>
);

export default function AmountDialog({
  line,
  canEdit, canRevoke = false,
  onClose,
  onDone,
}: {
  line: ApiLine;
  canEdit: boolean; canRevoke?: boolean;
  onClose: () => void;
  onDone: () => void;
}) {
  const base = `/api/finance/wfs-fees/lines/${line.id}`;
  const [amount, setAmount] = useState(line.amount_usd);
  const [reason, setReason] = useState("");
  const [evidence, setEvidence] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ preview: Preview; key: string; body: string; undo: boolean }>();
  const history = useQuery({
    queryKey: [...ROOT_KEY, "edits", line.id],
    queryFn: async () => (await backendRequest<Entry[]>(base + "/amount-edits")).data,
    retry: false,
  });
  const disabled = busy || !reason.trim() || !evidence.trim();
  async function preview(undo: boolean) {
    setBusy(true);
    setError("");
    try {
      const target = { amount: undo ? null : amount.trim(), currency_code: "USD", expected_version: line.edit_version };
      const result = (
        await backendRequest<Preview>(base + "/amount-preview", { method: "POST", body: JSON.stringify(target) })
      ).data;
      setPending({
        preview: result,
        key: requestId(),
        undo,
        body: JSON.stringify({
          ...target,
          preview_token: result.preview_token,
          reason: reason.trim(),
          evidence: evidence.trim(),
          confirmed: true,
        }),
      });
    } catch (e) {
      setError(wfsErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function save() {
    if (!pending || busy) return;
    setBusy(true);
    setError("");
    try {
      await backendRequest<Entry>(base + "/amount-edits", {
        method: "POST",
        headers: { "Idempotency-Key": pending.key },
        body: pending.body,
      });
      onDone();
    } catch (e) {
      setError(wfsErrorText(e));
    } finally {
      setBusy(false);
    }
  }
  const p = pending?.preview;
  return (
    <Modal
      open
      title={pending ? "确认原行平账" : "费用金额与平账记录"}
      width={680}
      onCancel={onClose}
      closable={!busy}
      keyboard={!busy}
      maskClosable={false}
      footer={
        <Space>
          <Button disabled={busy} onClick={() => (pending ? setPending(undefined) : onClose())}>
            {pending ? "返回修改" : "关闭"}
          </Button>
          {(canEdit || (canRevoke && line.edited)) &&
            (pending ? (
              <Button loading={busy} type="primary" onClick={() => void save()}>
                {pending.undo ? "确认撤销" : "确认保存"}
              </Button>
            ) : (
              <>
                {line.edited && canRevoke && <Button danger disabled={disabled} onClick={() => void preview(true)}>预览撤销</Button>}
                {canEdit && <Button
                  type="primary"
                  disabled={disabled || !/^-?\d{1,14}(\.\d{1,4})?$/.test(amount.trim())}
                  onClick={() => void preview(false)}
                >
                  预览平账
                </Button>}
              </>
            ))}
        </Space>
      }
    >
      <Space direction="vertical" style={{ width: "100%" }} size={12}>
        <strong>
          {line.store_id} · {line.report_date} · {line.fee_type} · {line.source_ref || line.msku || line.po_number}
        </strong>
        <span>
          报表原额 {money(line.report_amount_usd)} 当前生效 {money(line.amount_usd)} USD
        </span>
        {line.edit_conflict && <Alert type="warning" message="来源发生变化，请核实原额与分摊后重新确认。" />}
        {error && <Alert type="error" message={error} />}
        {(canEdit || (canRevoke && line.edited)) && !pending && (
          <>
            <label>
              调整后金额（USD，扣款为负，最多四位小数）
              <Input
                aria-label="调整后金额"
                readOnly={!canEdit} value={amount}
                disabled={busy}
                onChange={(e) => setAmount(e.target.value)}
              />
            </label>
            <label>
              原因
              <Input.TextArea
                aria-label="平账原因"
                value={reason}
                maxLength={500}
                disabled={busy}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <label>
              凭证编号
              <Input
                aria-label="凭证编号"
                value={evidence}
                maxLength={255}
                disabled={busy}
                onChange={(e) => setEvidence(e.target.value)}
              />
            </label>
          </>
        )}
        {p && (
          <>
            <div>
              原行生效金额 {money(p.before)} → {money(p.after)}
            </div>
            <div>
              费用分类差额 {money(p.category_before)} → {money(p.category_after)}
            </div>
            <div>
              整期对账差额 {money(p.delta_before)} → {money(p.delta_after)}
            </div>
            <div>
              原因 {reason} 凭证 {evidence}
            </div>
            {p.portions.length > 0 && (
              <Table
                size="small"
                rowKey="line_id"
                dataSource={p.portions}
                pagination={{ pageSize: 5 }}
                columns={[
                  { title: "分摊 SKU", dataIndex: "msku" },
                  { title: "原分摊", render: (_, r) => money(r.before) },
                  { title: "确认后分摊", render: (_, r) => money(r.after) },
                ]}
              />
            )}
            <Alert type="warning" message="确认后本期将重新核对。报表原额和操作记录均保留。" />
          </>
        )}
        {!pending && (
          <>
            <Typography.Text strong>历史记录</Typography.Text>
            {history.error ? (
              <Alert type="error" message={wfsErrorText(history.error)} />
            ) : (
              <Table
                size="small"
                loading={history.isPending}
                rowKey="version"
                dataSource={history.data ?? []}
                pagination={{ pageSize: 4 }}
                columns={[
                  {
                    title: "时间 / 操作人",
                    render: (_, e) => (
                      <>
                        {new Date(e.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Taipei" })}
                        <br />
                        {e.actor}
                      </>
                    ),
                  },
                  {
                    title: "金额变化",
                    render: (_, e) => (
                      <>
                        {e.action === "edit" ? "编辑" : "撤销"} {money(e.preview.before)} → {money(e.preview.after)}
                      </>
                    ),
                  },
                  {
                    title: "原因 / 凭证",
                    render: (_, e) => (
                      <>
                        {e.reason}
                        <br />
                        {e.evidence}
                      </>
                    ),
                  },
                ]}
              />
            )}
          </>
        )}
      </Space>
    </Modal>
  );
}
