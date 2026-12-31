import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Input, InputNumber, Modal, Popconfirm, Select, Space, Spin, Typography, message } from "antd";
import { backendRequest } from "@/api/backendApi";
import { monthOf, SP_ROOT_KEY, spErrorText, useSpRefresh } from "./settlementProfitApi";

const url = "/api/finance/settlement-profit/sample-fees";
const labels = {
  empty: "未录入", allocated: "已分摊", revoked: "已撤销",
  pending_sales: "待分摊，整月暂无正销售额", pending_fx: "待分摊，请补齐账单月汇率",
  pending_recalc: "待整月重算",
};
type Revision = {
  id: string; amount: string; currency_code: string; version: number; revoked: boolean;
  actor: string; created_at: string; reason: string;
};
type Ledger = {
  history: Revision[]; allocated_usd: string | null; allocated_cny: string | null;
  locked: boolean; status: keyof typeof labels;
};
type Props = {
  month: string; initialStore?: string; options: {label: string; value: string}[];
  editable: boolean; userId?: string | number;
};
const money = (amount: string | null) => amount == null ? "—" : Number(amount).toFixed(2);

export default function SampleFees({ month, initialStore, options, editable, userId }: Props) {
  const [open, setOpen] = useState(false);
  const [store, setStore] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [notice, holder] = message.useMessage();
  const refresh = useSpRefresh();
  const result = useQuery({
    queryKey: [...SP_ROOT_KEY, "sample-fees", userId, month, store],
    enabled: open && !!store, retry: false, refetchOnWindowFocus: false,
    queryFn: async ({ signal }) => (await backendRequest<Ledger>(
      url + "?store_id=" + store + "&bill_month=" + month, { signal },
    )).data,
  });
  const save = async (body: Record<string, unknown>, revokeId?: string) => {
    if (!store || busy) return;
    setBusy(true);
    try {
      const { data } = await backendRequest<Ledger>(revokeId ? url + "/" + revokeId + "/revoke" : url, {
        method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ ...body, store_id: store, bill_month: month }),
      });
      void notice.success("样品费" + labels[data.status]);
      await refresh();
    } catch (error) {
      void notice.error(spErrorText(error));
      await result.refetch();
    } finally { setBusy(false); }
  };
  return <>
    {holder}
    <Button onClick={() => {
      setStore(options.find(o => o.value === initialStore)?.value ?? (options.length === 1 ? options[0].value : undefined));
      setOpen(true);
    }}>{editable ? "费用录入" : "样品费记录"}</Button>
    <Modal open={open} width={590} title={monthOf(month) + " · 样品费"} destroyOnHidden
      footer={null} onCancel={() => !busy && setOpen(false)} closable={!busy}>
      <Space direction="vertical" size={16} style={{ width: "100%" }}>
        <Select aria-label="样品费店铺" style={{ width: "100%" }} showSearch optionFilterProp="label"
          placeholder="选择店铺" options={options} value={store} onChange={setStore} disabled={busy} />
        <Typography.Text type="secondary">按整月商品销售额占比分摊，不减退款。保存后重算该店全部账期。</Typography.Text>
        {store && (result.isFetching ? <Spin /> : result.isError ? <Alert type="error" message={spErrorText(result.error)} />
          : result.data && <Editor key={store + "-" + result.data.history[0]?.version}
              ledger={result.data} editable={editable} busy={busy} save={save} />)}
      </Space>
    </Modal>
  </>;
}

function Editor({ ledger, editable, busy, save }: {
  ledger: Ledger; editable: boolean; busy: boolean;
  save: (data: Record<string, unknown>, revokeId?: string) => Promise<void>;
}) {
  const latest = ledger.history[0];
  const current = latest?.revoked ? undefined : latest;
  const version = latest?.version ?? 0;
  const [amount, setAmount] = useState<string | null>(current?.amount ?? null);
  const [currency, setCurrency] = useState(current?.currency_code ?? "CNY");
  const [reason, setReason] = useState("");
  const valid = amount !== null && /^\d{1,14}(\.\d{1,4})?$/.test(amount);
  return <>
    <Alert showIcon type={ledger.status.startsWith("pending") ? "warning" : "info"}
      message={(ledger.locked ? "月结已锁定 · " : "") + labels[ledger.status]}
      description={ledger.status === "allocated" && "整月合计 " + money(ledger.allocated_cny) + " CNY / " + money(ledger.allocated_usd) + " USD"} />
    {editable && !ledger.locked && <>
      <Space>
        <span>店铺月总额</span>
        <InputNumber<string> stringMode aria-label="样品费总额" placeholder="填写总额" value={amount}
          onChange={setAmount} disabled={busy} style={{ width: 190 }} />
        <Select aria-label="样品费币种" options={[{ value: "CNY" }, { value: "USD" }]}
          value={currency} onChange={setCurrency} disabled={busy} />
      </Space>
      {amount !== null && !valid && <Typography.Text type="danger">请输入非负金额，最多 14 位整数、4 位小数。</Typography.Text>}
      <Input aria-label="样品费备注" placeholder="备注（撤销时必填）" value={reason} maxLength={500}
        onChange={e => setReason(e.target.value)} disabled={busy} />
      <Space>
        <Popconfirm title={"确认整月样品费为 " + amount + " " + currency + "？"}
          description="本次金额将替换原总额并更新利润。" okText="确认保存" cancelText="取消"
          onConfirm={() => save({ amount, currency_code: currency, reason, version })}>
          <Button type="primary" disabled={!valid || busy}>保存并分摊</Button>
        </Popconfirm>
        {current && <Popconfirm title="撤销整月样品费并重算利润？" okText="确认撤销" cancelText="取消"
          onConfirm={() => save({ reason, version }, current.id)}>
          <Button danger disabled={!reason.trim() || busy}>撤销样品费</Button>
        </Popconfirm>}
      </Space>
    </>}
    {ledger.history.length > 0 && <section style={{ maxHeight: 230, overflow: "auto" }}>
      <Typography.Text strong>操作记录</Typography.Text>
      {ledger.history.map(r => <div key={r.id} style={{ marginTop: 10, overflowWrap: "anywhere" }}>
        V{r.version} · {r.revoked ? "撤销" : "录入"} {money(r.amount)} {r.currency_code} · {r.actor} · {new Date(r.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Taipei" })}
        {r.reason && <div>{r.reason}</div>}
      </div>)}
    </section>}
  </>;
}
